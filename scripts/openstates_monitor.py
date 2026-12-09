#!/usr/bin/env python3
"""
OpenStates Bill Monitor

Searches OpenStates API for tax/benefit-related bills and saves them to Supabase
for triage.

Usage:
    export OPENSTATES_API_KEY="your_api_key"
    export SUPABASE_URL="https://your-project.supabase.co"
    export SUPABASE_KEY="your_service_key"

    # Scan all states with standard keyword queries
    python scripts/openstates_monitor.py

    # Scan specific states
    python scripts/openstates_monitor.py --states NY,GA,CT

    # Single ad-hoc query
    python scripts/openstates_monitor.py --query "earned income tax credit"

    # Dry run (show what would be saved, don't write to Supabase)
    python scripts/openstates_monitor.py --dry-run

    # Backfill the 2027 sessions' prefiles, capped at 120 requests
    python scripts/openstates_monitor.py --since 2026-11-01 --max-requests 120

Get a free API key at: https://openstates.org/accounts/signup/

Rate limits (free tier): 10 requests/min, 250 requests/day.
An all-states scan uses one request per query page plus a page or two
for the legislative sessions, and every retry counts as a request.
--max-requests caps the total: each search reads at most an even share of
what is left, and the scan stops once it is used, before the daily quota
runs out (the status refresh shares it).

Each bill is read with its sponsorships, abstracts, versions and sources,
so a processed bill carries its sponsors, introduced date and a bill text
link, which App v3's bill overview shows.
"""

import os
import re
import sys
import hashlib
import argparse
import time
import requests
from datetime import UTC, datetime, timedelta

from bill_identity import ProcessedBills

# ============== Configuration ==============

OPENSTATES_API_KEY = os.environ.get("OPENSTATES_API_KEY")
OPENSTATES_BASE_URL = "https://v3.openstates.org"

# Search queries for PolicyEngine-relevant bills, in priority order. Each
# search reads at most an even share of the request budget left (see
# page_share), so a query with many pages cannot starve the ones after it;
# the order matters only when the budget is smaller than the searches.
SEARCH_QUERIES = [
    "income tax rate",
    "flat tax",
    "child tax credit",
    "earned income tax credit",
    "SNAP benefits",  # the only SNAP query
    "standard deduction",
    "tax bracket",
    "personal exemption",
    "child and dependent care credit",
    "tax rebate",
    "retirement income",
    "social security income tax",
    "property tax credit",
    "renters credit",
    "working families tax credit",
    "overtime income tax",
    "tip income",
    "EITC",
]

# OpenStates fields read with each bill (one request per page either way).
BILL_INCLUDES = ["sponsorships", "abstracts", "versions", "sources"]

# Default discovery window: bills OpenStates created in the last N days.
# The pipeline runs this every third day, so 45 days leaves room for missed
# runs; --since sets an explicit date for a backfill.
DEFAULT_SINCE_DAYS = 45
DEFAULT_MAX_REQUESTS = 150
# Most pages one search reads (20 bills a page), budget permitting.
MAX_PAGES_PER_SEARCH = 10

# All 50 US states + DC — OpenStates uses lowercase jurisdiction names
ALL_US_STATES = [
    "Alabama", "Alaska", "Arizona", "Arkansas", "California",
    "Colorado", "Connecticut", "Delaware", "Florida", "Georgia",
    "Hawaii", "Idaho", "Illinois", "Indiana", "Iowa",
    "Kansas", "Kentucky", "Louisiana", "Maine", "Maryland",
    "Massachusetts", "Michigan", "Minnesota", "Mississippi", "Missouri",
    "Montana", "Nebraska", "Nevada", "New Hampshire", "New Jersey",
    "New Mexico", "New York", "North Carolina", "North Dakota", "Ohio",
    "Oklahoma", "Oregon", "Pennsylvania", "Rhode Island", "South Carolina",
    "South Dakota", "Tennessee", "Texas", "Utah", "Vermont",
    "Virginia", "Washington", "West Virginia", "Wisconsin", "Wyoming",
    "District of Columbia",
]

# State name -> abbreviation mapping
STATE_ABBR = {
    "Alabama": "AL", "Alaska": "AK", "Arizona": "AZ", "Arkansas": "AR",
    "California": "CA", "Colorado": "CO", "Connecticut": "CT", "Delaware": "DE",
    "Florida": "FL", "Georgia": "GA", "Hawaii": "HI", "Idaho": "ID",
    "Illinois": "IL", "Indiana": "IN", "Iowa": "IA", "Kansas": "KS",
    "Kentucky": "KY", "Louisiana": "LA", "Maine": "ME", "Maryland": "MD",
    "Massachusetts": "MA", "Michigan": "MI", "Minnesota": "MN", "Mississippi": "MS",
    "Missouri": "MO", "Montana": "MT", "Nebraska": "NE", "Nevada": "NV",
    "New Hampshire": "NH", "New Jersey": "NJ", "New Mexico": "NM", "New York": "NY",
    "North Carolina": "NC", "North Dakota": "ND", "Ohio": "OH", "Oklahoma": "OK",
    "Oregon": "OR", "Pennsylvania": "PA", "Rhode Island": "RI", "South Carolina": "SC",
    "South Dakota": "SD", "Tennessee": "TN", "Texas": "TX", "Utah": "UT",
    "Vermont": "VT", "Virginia": "VA", "Washington": "WA", "West Virginia": "WV",
    "Wisconsin": "WI", "Wyoming": "WY", "District of Columbia": "DC",
}

# Reverse mapping: abbreviation -> jurisdiction name
ABBR_TO_STATE = {v: k for k, v in STATE_ABBR.items()}

# Target session year: the current year unless TARGET_SESSION_YEAR is set.
# Searches reach back to January of the previous year, which keeps two-year
# sessions and bills prefiled late in the year in view.
TARGET_SESSION_YEAR = int(
    os.environ.get("TARGET_SESSION_YEAR") or datetime.now(UTC).year
)


# ============== OpenStates API ==============

class RequestBudget:
    """Counts OpenStates HTTP requests, retries included, and refuses one
    past the cap."""

    def __init__(self, cap=None):
        self.cap = cap
        self.used = 0

    def exhausted(self):
        return self.cap is not None and self.used >= self.cap

    def remaining(self):
        """Requests left, or None without a cap."""
        return None if self.cap is None else max(0, self.cap - self.used)

    def spend(self):
        if self.exhausted():
            raise BudgetExhausted(f"request budget of {self.cap} used")
        self.used += 1


class BudgetExhausted(Exception):
    pass


BUDGET = RequestBudget()


def openstates_request(endpoint, params=None, max_retries=3):
    """Make a request to the OpenStates API v3 with retry on rate limit.

    Every HTTP attempt spends one request from BUDGET, so 429 and 5xx
    retries count against --max-requests; BudgetExhausted stops a retry
    the budget cannot pay for.
    """
    if not OPENSTATES_API_KEY:
        raise ValueError("OPENSTATES_API_KEY environment variable not set")

    headers = {"X-API-KEY": OPENSTATES_API_KEY}
    url = f"{OPENSTATES_BASE_URL}{endpoint}"

    for attempt in range(max_retries):
        BUDGET.spend()
        try:
            response = requests.get(url, headers=headers, params=params or {}, timeout=45)
        except requests.RequestException as e:
            wait = 5 * (attempt + 1)
            print(f"  Request failed ({e.__class__.__name__}), retrying in {wait}s...")
            time.sleep(wait)
            continue

        if response.status_code == 429:
            wait = 15 * (attempt + 1)  # 15s, 30s, 45s
            print(f"  Rate limited, waiting {wait}s...")
            time.sleep(wait)
            continue

        if response.status_code in {500, 502, 503, 504}:
            wait = 5 * (attempt + 1)
            print(f"  OpenStates {response.status_code}, retrying in {wait}s...")
            time.sleep(wait)
            continue

        response.raise_for_status()
        return response.json()

    # Final attempt without retry
    BUDGET.spend()
    response = requests.get(url, headers=headers, params=params or {}, timeout=45)
    response.raise_for_status()
    return response.json()


def search_bills_openstates(
    query,
    jurisdiction=None,
    session=None,
    per_page=20,
    max_pages=MAX_PAGES_PER_SEARCH,
    since=None,
):
    """
    Search for bills via OpenStates API.

    Args:
        query: Full text search term
        jurisdiction: State name (e.g., "New York") or None for all
        session: Session identifier (e.g., "2025-2026")
        per_page: Results per page (max 20 on free tier)
        max_pages: Maximum number of pages to fetch
        since: Only bills OpenStates created on or after this ISO date

    Returns:
        (bills, stop): the bill dicts read from OpenStates, and why the
        search ended before its last page: "budget" when the request budget
        ran out, "page_cap" when max_pages came first, "error" when a page
        failed, or None when every page was read.
    """
    params = {
        "q": query,
        "per_page": per_page,
        "sort": "updated_desc",
        # Only get bills from recent sessions (avoids old 2017-2018 results)
        "created_since": since or f"{TARGET_SESSION_YEAR - 1}-01-01",
        "include": BILL_INCLUDES,
    }
    if jurisdiction:
        params["jurisdiction"] = jurisdiction
    if session:
        params["session"] = session

    all_results = []

    for page in range(1, max_pages + 1):
        params["page"] = page
        if BUDGET.exhausted():
            print(f"  Request budget used; stopping '{query}' at page {page}")
            return all_results, "budget"
        try:
            data = openstates_request("/bills", params)
            results = data.get("results", [])
            all_results.extend(results)

            # Check if there are more pages
            pagination = data.get("pagination", {})
            total_pages = pagination.get("max_page", 1)
        except BudgetExhausted:
            # Retries of this page used the rest of the budget.
            print(f"  Request budget used; stopping '{query}' at page {page}")
            return all_results, "budget"
        except Exception as e:
            print(f"  Warning: Search page {page} failed for '{query}': {e}")
            return all_results, "error"

        if page >= total_pages:
            return all_results, None
        if page == max_pages:
            print(f"  Page cap: read {page} of {total_pages} pages for '{query}'")
            return all_results, "page_cap"

        # Free tier: 10 requests/min, so ~6s between requests
        time.sleep(6)

    return all_results, None


def page_share(searches_left):
    """Pages the next search may read: the request budget left, split
    evenly over the searches still to run (this one included), from 1 to
    MAX_PAGES_PER_SEARCH. A query with many pages cannot use up the budget
    of the queries after it, and pages a short query leaves unread go to
    the later ones."""
    remaining = BUDGET.remaining()
    if remaining is None:
        return MAX_PAGES_PER_SEARCH
    return max(1, min(MAX_PAGES_PER_SEARCH, remaining // max(1, searches_left)))


# ============== Legislative sessions ==============

def fetch_sessions():
    """Each state's legislative sessions from OpenStates, in one request.

    Returns {state code: {session identifier: session dict}}, where a
    session dict holds name, classification ("primary" or "special"),
    start_date and end_date. An empty dict when the request fails: bills
    are then saved without session dates.
    """
    results = []
    try:
        for page in range(1, 4):
            data = openstates_request(
                "/jurisdictions",
                {
                    "classification": "state",
                    "include": "legislative_sessions",
                    "per_page": 52,
                    "page": page,
                },
            )
            results.extend(data.get("results", []))
            if page >= (data.get("pagination") or {}).get("max_page", 1):
                break
    except (requests.RequestException, ValueError, BudgetExhausted) as e:
        print(f"Warning: could not read legislative sessions: {e}")
    return sessions_by_state(results)


def sessions_by_state(jurisdictions):
    """{state code: {identifier: session}} from /jurisdictions results."""
    out = {}
    for j in jurisdictions:
        state = STATE_ABBR.get(j.get("name", ""))
        if not state:
            continue
        out[state] = {
            s["identifier"]: s
            for s in j.get("legislative_sessions", [])
            if s.get("identifier")
        }
    return out


# ============== Normalize to processed_bills format ==============

def bill_sponsors(os_bill):
    """Sponsors as stored: primary sponsors first, each with party and district
    when OpenStates links the sponsor to a person."""
    sponsors = []
    for sp in os_bill.get("sponsorships") or []:
        person = sp.get("person") or {}
        role = person.get("current_role") or {}
        sponsors.append(
            {
                "name": sp.get("name") or person.get("name") or "",
                "primary": bool(sp.get("primary")),
                "classification": sp.get("classification") or "",
                "entity_type": sp.get("entity_type") or "",
                "party": person.get("party") or None,
                "district": role.get("district") or None,
                "chamber": role.get("org_classification") or None,
            }
        )
    sponsors.sort(key=lambda s: not s["primary"])
    return sponsors


def bill_text_url(os_bill):
    """A link to the bill's text: the latest version's PDF or HTML, else its
    first source page, else None."""
    versions = sorted(
        os_bill.get("versions") or [], key=lambda v: v.get("date") or ""
    )
    for version in reversed(versions):
        links = version.get("links") or []
        for media in ("application/pdf", "text/html"):
            for link in links:
                if link.get("media_type") == media and link.get("url"):
                    return link["url"]
        for link in links:
            if link.get("url"):
                return link["url"]
    for source in os_bill.get("sources") or []:
        if source.get("url"):
            return source["url"]
    return None


def session_fields(state, session_identifier, sessions):
    """Session dates and kind for a bill, from fetch_sessions() output."""
    session = (sessions.get(state) or {}).get(session_identifier) or {}
    return {
        "session_start_date": session.get("start_date") or None,
        "session_end_date": session.get("end_date") or None,
        "session_classification": session.get("classification") or None,
    }


def normalize_bill(os_bill, sessions=None):
    """
    Convert an OpenStates bill dict to our processed_bills format.

    OpenStates fields -> processed_bills columns. ``sessions`` is
    fetch_sessions() output; without it the session dates stay empty.
    """
    jurisdiction = os_bill.get("jurisdiction", {})
    jurisdiction_name = jurisdiction.get("name", "")
    state_abbr = STATE_ABBR.get(jurisdiction_name, "")

    # Bill identifier (e.g., "SB 168", "HB 3492")
    bill_number = os_bill.get("identifier", "")

    # Title — OpenStates uses "title" directly
    title = os_bill.get("title", "")

    # Description — check abstracts first, fall back to title
    abstracts = os_bill.get("abstracts", [])
    description = abstracts[0].get("abstract", "") if abstracts else title

    # OpenStates URL for the bill
    openstates_url = os_bill.get("openstates_url", "")

    # Session
    session = os_bill.get("session", "")

    # Latest action
    latest_action = os_bill.get("latest_action_description", "")
    latest_action_date = os_bill.get("latest_action_date", "")

    # Status — derive from latest action
    # We infer from latest_passage_date and classification
    latest_passage_date = os_bill.get("latest_passage_date")
    if latest_passage_date:
        status = "Passed"
    else:
        first_action = os_bill.get("first_action_date", "")
        status = "Introduced" if first_action else "Prefiled"

    # Generate a stable integer bill_id from OpenStates ID
    # (processed_bills.bill_id is INTEGER PK)
    os_id = os_bill.get("id", "")
    bill_id = _generate_bill_id(os_id)

    return {
        "bill_id": bill_id,
        "state": state_abbr,
        "bill_number": bill_number,
        "title": title,
        "description": description,
        "status": status,
        "status_date": latest_action_date or None,
        "last_action": latest_action,
        "last_action_date": latest_action_date or None,
        "official_url": openstates_url,
        "session_name": session,
        "legiscan_url": openstates_url,  # Reuses legacy column name for source URL
        "source": "openstates",
        "source_id": os_id,
        # App v3's bill overview: who introduced it, when, and its text.
        "sponsors": bill_sponsors(os_bill),
        # OpenStates gives a timestamp ("2026-11-16T05:00:00+00:00"); the
        # column is a date. The slice keeps the date as written, so it
        # expects midnight-local timestamps (05:00 UTC is midnight Eastern):
        # a late-evening local time written in UTC would land a day later.
        "introduced_date": (os_bill.get("first_action_date") or "")[:10] or None,
        "bill_text_url": bill_text_url(os_bill),
        **session_fields(state_abbr, session, sessions or {}),
    }


def _generate_bill_id(openstates_id):
    """
    Generate a stable integer from an OpenStates ID string.

    Uses first 8 bytes of MD5 hash, offset by 10M to avoid collisions
    with existing integer IDs (offset by 10M to avoid collisions).
    """
    hash_bytes = hashlib.md5(openstates_id.encode()).digest()
    # Take first 4 bytes as unsigned int, add offset
    int_id = int.from_bytes(hash_bytes[:4], "big") % 90_000_000 + 10_000_000
    return int_id


# ============== Relevance Filter ==============

# Text that puts a bill on the personal income tax. New York's real property
# tax credit (Tax Law 606(e), form IT-214) and circuit breaker credits are
# income tax credits, although they name a property tax.
INCOME_TAX_CONTEXT = (
    "income tax",
    "circuit breaker",
    "606 of the tax law",
    "tax law 606",
    "tax law section 606",
    "tax law § 606",
    "tax law §606",
)

# Overtime is in scope as an income tax exclusion or deduction; the more
# common labor law bills on overtime pay are not. These phrases name the
# tax change; bare "overtime" counts only next to income tax context.
OVERTIME_TAX_PHRASES = (
    "qualified overtime",
    "tax on overtime",
    "overtime income",
    "exclude overtime",
    "excludes overtime",
    "exclusion of overtime",
    "exclusion for overtime",
    "overtime exclusion",
    "exempt overtime",
    "exempts overtime",
    "deduction for overtime",
    "overtime deduction",
    "subtraction for overtime",
    "overtime subtraction",
)

# State-specific text that puts a bill on the personal income tax. New York
# bills often have a short title such as "Relates to the real property tax
# credit", and the summary need not cite section 606. In New York that credit
# is an income tax credit (Tax Law 606(e)); in other states it is usually a
# credit against a local property tax (see never_relevant).
STATE_INCOME_TAX_CONTEXT = {
    "NY": ("real property tax credit",),
}


def _bill_state(bill):
    """Two-letter state code of a raw OpenStates bill (from its jurisdiction)
    or a normalized one (its state); empty when the bill carries neither."""
    if bill.get("state"):
        return bill["state"].upper()
    jurisdiction = bill.get("jurisdiction")
    name = jurisdiction.get("name", "") if isinstance(jurisdiction, dict) else ""
    return STATE_ABBR.get(name, "")


def _has_word(text, words):
    """Whether text has any of words as a whole word or phrase, not inside a
    longer word ("corporate" does not match "incorporates")."""
    return any(re.search(rf"(?<!\w){re.escape(w)}(?!\w)", text) for w in words)


def is_relevant_bill(bill):
    """
    Filter to determine if a bill is relevant to PolicyEngine.
    Returns True if the bill seems worth reviewing.

    Accepts either raw OpenStates format or normalized format.
    """
    # Handle both OpenStates raw and normalized formats
    title_field = bill.get("title", "")
    desc_field = bill.get("description", "")

    # For raw OpenStates bills, also check abstracts
    abstracts = bill.get("abstracts", [])
    abstract_text = " ".join(a.get("abstract", "") for a in abstracts) if abstracts else ""

    title = (title_field + " " + desc_field + " " + abstract_text).lower()

    # Keywords that name a household income tax or benefit provision.
    relevant_keywords = [
        "income tax; reduce", "income tax; exclude",
        "income tax rate",
        "standard deduction",
        "eitc", "earned income tax credit", "earned income credit",
        "child tax credit", "child and dependent care", "child and dependent care credit",
        "personal exemption",
        "working families tax credit", "working families credit",
        "retirement income", "pension income", "pension exclusion",
        "social security benefits", "social security income",
        "renter's credit", "renters' credit", "renters credit", "rent rebate",
        "tip income", "qualified tips",
        # Income tax credits for sales tax paid, which the sales tax
        # exclusion below would otherwise drop: Maine's sales tax fairness
        # credit, Idaho's grocery credit, Hawaii's food/excise tax credit and
        # Colorado's sales tax refund.
        "sales tax fairness credit", "grocery credit", "grocery sales tax credit",
        "food/excise tax credit", "food excise tax credit", "sales tax refund",
        "sales tax paid on groceries", "food sales tax credit",
    ]

    # Household keywords that sales tax bills also use ("exempts items
    # purchased with SNAP benefits", "a flat tax on retail sales"). They keep
    # a bill that has no sales tax keyword (see the order at the end).
    weak_relevant_keywords = ["tax bracket", "flat tax", "snap benefit", "food stamp"]

    # Generic names for an income tax credit for sales tax paid. Business
    # bills use them too, so they keep a bill only when it also names the
    # income tax (Oklahoma's sales tax relief credit, a low-income sales tax
    # credit). Kansas's "food sales tax credit" is specific enough to be a
    # household keyword above.
    income_tax_sales_tax_credits = ["sales tax credit", "sales tax relief credit"]

    # Keywords that put a bill on the income tax without naming a household
    # provision. Broad on purpose (recall first; triage drops the noise). All
    # exclusions apply to them, including the production credits, industry
    # credits and sales taxes below.
    broad_keywords = [
        "personal income tax", "individual income tax", "state income tax",
        "income tax credit", "income tax exemption", "income tax deduction",
        "income tax rebate",
    ]

    # Local property tax credits (on a vehicle or a home's assessed value)
    # are out of scope even though they say "property tax credit". They are
    # dropped only when nothing in the text puts the bill on the income tax:
    # New York's real property tax credit is an income tax credit (see
    # STATE_INCOME_TAX_CONTEXT).
    never_relevant = ["personal property tax", "real property tax credit"]

    # Phrases that name a household income tax or credit change outright.
    # They are kept even when an exclusion below would match: a property tax
    # credit claimed on the income tax return, an income tax surcharge, or a
    # military retirement exclusion is in scope; property tax levies,
    # business surcharges and military benefits generally are not.
    always_relevant = [
        "property tax credit", "property tax relief credit", "homestead credit",
        "homestead property tax credit", "circuit breaker",
        "income tax surcharge", "surcharge on income",
        "military retirement", "military retired pay",
        "child and dependent care credit", "dependent care credit",
    ]

    # Keywords that indicate NOT relevant
    exclude_keywords = [
        # Business/corporate
        # New York City's unincorporated business tax, not every mention of
        # an unincorporated business ("earned income tax credit; income from
        # an unincorporated business" stays).
        "business tax credit", "tariff",
        "unincorporated business tax", "unincorporated business income tax",
        "enterprise zone", "investment tax credit",
        "franchise tax", "commercial", "employer tax credit",
        "industrial development", "business enterprises",
        "opportunity zone", "economic development",
        "thrift institution", "returnship", "phoenix employee",
        "businesses that develop", "local employment",
        "model management",
        # Industry credits, film and TV credits and sales taxes are below:
        # they drop only bills that name no household provision.
        # Local/property taxes
        "ad valorem", "county;",
        "school district", "municipal",
        "property tax", "star credit",
        # Developer/housing credits
        "housing tax credit", "low income housing", "lihtc",
        "at-risk development", "housing development fund",
        "rent stabiliz", "maximum rent",
        # Charitable/donation credits
        "law enforcement", "contributions to", "foster child support",
        "qualified education expense", "education expense tax credit",
        "qualified education donation", "education donation",
        "organ and tissue", "food rescue", "grocery donation",
        "food donation",
        # Government/authority
        "redevelopment authority", "governing authority",
        # Military
        "military", "active duty", "armed forces", "national guard",
        # Health/employer
        "health reimbursement arrangement", "employer health",
        "warming center",
        "medicaid", "teledentistry", "dentist",
        "certificate of need", "rural hospital", "sickle cell",
        "fertility", "peachcare",
        "health insurance affordability", "marketplace",
        # Education
        "quality basic education", "educational opportunity",
        "school choice", "school voucher",
        "education savings",
        # Procedural/administrative
        "levy and sale", "appeal and protest", "carryover", "carried forward",
        "any bill proposing", "voting requirement",
        "inheritance", "intestate succession",
        # Other
        "first responder", "volunteer tax credit",
        "sports betting", "gaming",
        "workforce-ready", "preceptor",
        "firearm", "safe storage",
        "rehabilitation of certified",
        "emergency power", "generator",
        "fire and emergency",
        "rural development", "disclosure and posting",
        # Disaster-specific
        "wildfire", "wildland fire", "bobcat fire", "fire exclusion",
        "landfill event", "disaster relief", "disaster exclusion",
        # Trust taxation
        "nongrantor trust", "grantor trust",
        # Climate
        "climate", "environmental conservation", "environmental",
        # Real estate
        "real property transfer", "transfer of real property",
        "transfer of certain real prop",
        # Not modeled
        "minimum wage", "homebuyer", "home buyer", "homeowner",
        "local income tax", "local tax collection",
        "caregiver", "poll worker",
        "work opportunity tax credit", "jobs development",
        "lead poisoning", "lead free home",
        "stock transfer", "gold star",
        "child care capital", "child care program capital",
        "opportunity account", "college preparation",
        "child psychiatry", "real property transfer",
        "irrigation", "utility bill",
        "long-term health", "landowner",
        "not-for-profit", "food service establishment",
        "child support",
        # Occupation-specific / behavior-specific
        "psychiatry", "psychiatric", "mental health services",
        "theft loss", "casualty loss",
        "premarital counseling", "stillbirth",
        # Niche credits/deductions
        "conservation contribution", "conservation credit",
        "long-term care insurance", "long-term care tax credit",
        # Administrative/procedural
        "check-off box", "surcharge",
        "signage", "food distributor",
        "emergency assistance", "incarcerated",
        "adoption", "transitional tax credit",
        "commissioner of", "department of social services",
        "to study", "extends provisions", "extends the effectiveness",
        "reissuance", "fraud victim",
        "aggregate funds", "installment payment",
        "foreign dependent",
        "identifies and enrolls", "to be used to purchase",
        "tax levy", "qualified expenses",
        "awareness week", "providing for the study",
        "gym membership", "fitness", "tithing",
        "urge congress",
        # Substances
        "cannabis", "marijuana", "vapor product", "tobacco", "alcoholic beverages",
    ]

    # Exclusions matched as whole words or phrases (_has_word), where a
    # substring would match inside other words: "aca" in "vacation",
    # "corporate" in "incorporates", "dental" in "incidental", "historic" in
    # "historical", "city of" in "capacity of", "the star" in "the start",
    # "school tax" in "preschool tax credit", "authority act" in "authority
    # action".
    exclude_words = [
        "aca", "corporate", "dental", "historic",
        "city of", "the star", "school tax", "school taxes",
        "authority act", "commission act", "every student act",
    ]

    # Film and TV production credits are often income tax credits. They drop
    # a bill that matches only broad_keywords ("Income tax credit for film
    # production"), not one that also names a household provision: an
    # omnibus bill that cuts the income tax rate or exempts overtime, or an
    # earned income tax credit for film workers.
    production_credit_keywords = [
        "film tax credit", "film,", "film production", "postproduction",
        "film and television", "television production",
        "entertainment production",
    ]

    # Other industry credits and sales taxes work the same way. An omnibus
    # bill can pair a household provision with one ("earned income tax
    # credit; hemp processing credit", "reduces the individual income tax
    # rate and the sales tax rate"); a bill about only the industry or the
    # sales tax, or with only broad income tax wording, still drops. A sales
    # tax also drops a bill whose only household words are the weak ones.
    # Corporate and local tax exclusions stay above: those bills often use
    # household words for a business or a local tax.
    industry_credit_keywords = [
        "agricultural tax credit", "timber",
        "beginning farmer", "farmer tax credit", "carbon farming",
        "farmers who use",
        "clean energy", "energy production", "energy investment",
        "aviation fuel", "hydroelectric", "motor fuel",
    ]
    sales_tax_keywords = ["sales and use tax", "sales tax", "retail sales"]
    late_exclude_keywords = production_credit_keywords + industry_credit_keywords
    # "hemp" as a word: not Hempstead (NY), Hemphill (TX) or Hempfield (PA).
    late_exclude_words = ["hemp"]

    income_tax_context = any(m in title for m in INCOME_TAX_CONTEXT) or any(
        m in title for m in STATE_INCOME_TAX_CONTEXT.get(_bill_state(bill), ())
    )

    if not income_tax_context and any(kw in title for kw in never_relevant):
        return False

    if any(kw in title for kw in always_relevant):
        return True

    if income_tax_context:
        # A property tax mention does not drop an income tax bill (an omnibus
        # bill, or an income tax credit for property taxes); the other
        # exclusions still do.
        exclude_keywords = [kw for kw in exclude_keywords if kw != "property tax"]

    if any(kw in title for kw in exclude_keywords) or _has_word(title, exclude_words):
        return False

    if any(kw in title for kw in relevant_keywords):
        return True

    # An overtime exclusion is a household provision too, so it also keeps a
    # bill that has a production or industry credit or a sales tax.
    if any(p in title for p in OVERTIME_TAX_PHRASES) or (
        income_tax_context and "overtime" in title
    ):
        return True

    # With the income tax named, the weak keywords and income tax credits
    # for sales tax paid are household provisions even beside a sales tax:
    # a tax swap ("replaces income tax brackets with a flat tax and raises
    # the sales tax"), or a sales tax credit claimed on the income tax return
    # under another name ("sales tax relief credit; individual income tax").
    if "income tax" in title and (
        any(kw in title for kw in weak_relevant_keywords)
        or any(kw in title for kw in income_tax_sales_tax_credits)
    ):
        return True

    if any(kw in title for kw in sales_tax_keywords):
        return False

    if any(kw in title for kw in weak_relevant_keywords):
        return True

    if any(kw in title for kw in late_exclude_keywords) or _has_word(
        title, late_exclude_words
    ):
        return False

    return any(kw in title for kw in broad_keywords)


# ============== Supabase Functions ==============

def get_supabase_client():
    """Get Supabase client."""
    try:
        from supabase import create_client
    except ImportError:
        print("Error: supabase package not installed. Run: pip install supabase")
        return None

    url = os.environ.get("SUPABASE_URL")
    key = os.environ.get("SUPABASE_KEY")
    if not url or not key:
        return None

    return create_client(url, key)


def get_processed_bills(supabase):
    """
    Load every processed bill into a session-aware index.

    A bill is already processed when its OpenStates-derived bill_id is
    stored, or when a row with the same state and normalized number comes
    from the same session (see bill_identity.same_session). Pages are read
    in bill_id order; unordered range reads can skip rows between pages.
    """
    processed = ProcessedBills()
    try:
        page_size = 1000
        offset = 0
        while True:
            result = (
                supabase.table("processed_bills")
                .select("bill_id, state, bill_number, session_name")
                .order("bill_id")
                .range(offset, offset + page_size - 1)
                .execute()
            )
            for row in result.data:
                processed.add(row)
            if len(result.data) < page_size:
                break
            offset += page_size
    except Exception as e:
        print(f"Warning: Could not fetch processed bills: {e}")
    return processed


# Columns added by scripts/sql/009_add_bill_intake_metadata.sql. Until that
# migration is applied, saves drop them (once per run, with a warning)
# rather than failing every bill.
INTAKE_COLUMNS = (
    "sponsors",
    "introduced_date",
    "bill_text_url",
    "session_start_date",
    "session_end_date",
    "session_classification",
)
_INTAKE_COLUMNS_MISSING = False


def _is_missing_column_error(err):
    text = str(err)
    return "PGRST204" in text or (
        "column" in text and any(c in text for c in INTAKE_COLUMNS)
    )


def save_processed_bill(supabase, bill_data, matched_query):
    """Save a normalized bill to Supabase processed_bills table."""
    global _INTAKE_COLUMNS_MISSING
    try:
        data = {
            "bill_id": bill_data["bill_id"],
            "state": bill_data["state"],
            "bill_number": bill_data["bill_number"],
            "title": bill_data["title"],
            "description": bill_data["description"],
            "status": bill_data["status"],
            "status_date": bill_data["status_date"],
            "last_action": bill_data["last_action"],
            "last_action_date": bill_data["last_action_date"],
            "official_url": bill_data["official_url"],
            "session_name": bill_data.get("session_name", ""),
            "legiscan_url": bill_data.get("legiscan_url", ""),
            "matched_query": matched_query,
        }
        if not _INTAKE_COLUMNS_MISSING:
            data.update({c: bill_data.get(c) for c in INTAKE_COLUMNS})
        try:
            supabase.table("processed_bills").upsert(data).execute()
        except Exception as e:
            if _INTAKE_COLUMNS_MISSING or not _is_missing_column_error(e):
                raise
            _INTAKE_COLUMNS_MISSING = True
            print(
                "  Warning: processed_bills has no intake columns yet "
                "(apply scripts/sql/009_add_bill_intake_metadata.sql); "
                "saving without sponsors, dates and text links"
            )
            for c in INTAKE_COLUMNS:
                data.pop(c, None)
            supabase.table("processed_bills").upsert(data).execute()
        return True
    except Exception as e:
        print(f"  Warning: Could not save to Supabase: {e}")
        return False


# ============== Scan Modes ==============

def run_search_scan(supabase, states, queries, dry_run, since=None, sessions=None):
    """
    Search-based scan: keyword queries across states (ad-hoc mode).

    Returns (new_bills, stats). Besides the skip counts, stats lists the
    queries the request budget skipped (never started) or cut short
    (partial), those stopped at their page cap with pages left, and those
    with a failed page.
    """
    processed = get_processed_bills(supabase)
    print(f"Previously processed: {len(processed)} bills")
    print()

    skipped_processed = 0
    skipped_irrelevant = 0
    candidate_bills = {}  # bill_id -> (normalized_bill, matched_query)

    skipped_queries = []  # the budget was used before the query started
    partial_queries = []  # the budget ran out partway through the query
    capped_queries = []  # stopped at the page cap with pages left
    failed_queries = []  # a page failed
    targets = states or [None]  # None: one search across all states
    searches_left = len(queries) * len(targets)

    for qi, query in enumerate(queries):
        if BUDGET.exhausted():
            skipped_queries.append(query)
            continue
        print(f"Searching: '{query}'")

        stops = set()
        for si, state_abbr in enumerate(targets):
            if BUDGET.exhausted():
                stops.add("budget")
                left = ", ".join(targets[si:])
                print(f"  Request budget used; not searched: {left}")
                break
            jurisdiction = state_abbr and ABBR_TO_STATE.get(state_abbr, state_abbr)
            results, stop = search_bills_openstates(
                query,
                jurisdiction=jurisdiction,
                max_pages=page_share(searches_left),
                since=since,
            )
            searches_left -= 1
            stops.add(stop)
            print(f"  {state_abbr or 'All states'}: {len(results)} results")

            for os_bill in results:
                normalized = normalize_bill(os_bill, sessions)

                if processed.contains(normalized):
                    skipped_processed += 1
                    continue

                if not is_relevant_bill(os_bill):
                    skipped_irrelevant += 1
                    continue

                candidate_bills[normalized["bill_id"]] = (normalized, query)

            # Delay between states within a query
            if si < len(targets) - 1 and not BUDGET.exhausted():
                time.sleep(6)

        if "budget" in stops:
            partial_queries.append(query)
        elif "page_cap" in stops:
            capped_queries.append(query)
        if "error" in stops:
            failed_queries.append(query)

        # Delay between queries (free tier: 10 req/min)
        if qi < len(queries) - 1 and not BUDGET.exhausted():
            time.sleep(6)

    new_bills = list(candidate_bills.values())
    stats = {
        "skipped_processed": skipped_processed,
        "skipped_irrelevant": skipped_irrelevant,
        "skipped_queries": skipped_queries,
        "partial_queries": partial_queries,
        "capped_queries": capped_queries,
        "failed_queries": failed_queries,
    }
    return new_bills, stats


# ============== Main ==============

def main():
    parser = argparse.ArgumentParser(description="Monitor OpenStates for relevant bills")
    parser.add_argument("--states", help="Comma-separated state codes (e.g., NY,GA,CT)")
    parser.add_argument("--dry-run", action="store_true", help="Show what would be saved without writing")
    parser.add_argument("--query", help="Run a single ad-hoc search query")
    parser.add_argument(
        "--since",
        help="Only bills OpenStates created on or after this date (YYYY-MM-DD); "
        f"default: the last {DEFAULT_SINCE_DAYS} days",
    )
    parser.add_argument(
        "--max-requests",
        type=int,
        default=DEFAULT_MAX_REQUESTS,
        help="Stop before this many OpenStates requests (free tier: 250 a day, "
        f"shared with the status refresh); default {DEFAULT_MAX_REQUESTS}",
    )
    args = parser.parse_args()

    if not OPENSTATES_API_KEY:
        print("Error: OPENSTATES_API_KEY environment variable not set")
        print("Get a free key at: https://openstates.org/accounts/signup/")
        return 1

    supabase = get_supabase_client()
    if not supabase:
        print("Error: SUPABASE_URL and SUPABASE_KEY environment variables required")
        return 1

    states = args.states.split(",") if args.states else None
    queries = [args.query] if args.query else SEARCH_QUERIES
    since = args.since or (
        datetime.now(UTC).date() - timedelta(days=DEFAULT_SINCE_DAYS)
    ).isoformat()
    BUDGET.cap = args.max_requests

    print("OpenStates Bill Monitor")
    print("=======================")
    if args.query:
        print(f"Query: '{args.query}'")
    else:
        print(f"Queries: {len(queries)} standard keywords")
    print(f"States: {states or 'All'}")
    print(f"Created since: {since}")
    print(f"Request budget: {BUDGET.cap}")
    print(f"Dry run: {args.dry_run}")
    print()

    sessions = fetch_sessions()
    print(f"Legislative sessions read for {len(sessions)} states")
    new_bills, stats = run_search_scan(
        supabase, states, queries, args.dry_run, since=since, sessions=sessions
    )

    # Summary
    print()
    print("Summary:")
    print(f"  Skipped (already in Supabase): {stats['skipped_processed']}")
    print(f"  Skipped (not relevant): {stats['skipped_irrelevant']}")
    print(f"  New relevant bills: {len(new_bills)}")
    print(f"  OpenStates requests: {BUDGET.used} of {BUDGET.cap}")
    for key, label in (
        ("skipped_queries", "Queries skipped for budget"),
        ("partial_queries", "Queries cut short by the budget (partial)"),
        ("capped_queries", "Queries stopped at their page cap"),
        ("failed_queries", "Queries with a failed page"),
    ):
        if stats[key]:
            print(f"  {label}: {', '.join(stats[key])}")
    print()

    if not new_bills:
        print("No new bills to process.")
        return 0

    # Show bills
    print("Bills to include:")
    for bill_data, matched_query in new_bills:
        state = bill_data["state"]
        bill_num = bill_data["bill_number"]
        title = bill_data["title"][:60]
        url = bill_data["official_url"]
        sponsors = ", ".join(sp["name"] for sp in bill_data["sponsors"][:3])
        print(f"  [{state} {bill_num}] {title}...")
        print(f"    {url}")
        print(
            f"    introduced {bill_data['introduced_date'] or '—'} · "
            f"sponsors: {sponsors or '—'} · text: {bill_data['bill_text_url'] or '—'}"
        )

    if args.dry_run:
        print()
        print(f"[DRY RUN] Would save {len(new_bills)} bills to Supabase")
        return 0

    # Save to Supabase
    saved = 0
    for bill_data, matched_query in new_bills:
        if save_processed_bill(supabase, bill_data, matched_query):
            saved += 1

    print()
    print(f"Done! Saved {saved} new bills to Supabase.")
    print("Run /triage-bills to score and create per-state GitHub issues.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
