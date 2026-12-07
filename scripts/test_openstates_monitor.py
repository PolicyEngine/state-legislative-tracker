"""Tests for the OpenStates intake (openstates_monitor.py): sponsors, bill text
links, session dates, the relevance filter, the request budget and the save
fallback before migration 009. No network. Run with:

    uv run --with pytest --with requests pytest scripts/test_openstates_monitor.py
"""

import sys
import types
from collections import Counter
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
sys.modules.setdefault("supabase", types.SimpleNamespace(create_client=None))

import openstates_monitor as om  # noqa: E402

# One OpenStates v3 bill with include=sponsorships,abstracts,versions,sources.
BILL = {
    "id": "ocd-bill/7f1c-2027-ga-hb12",
    "session": "2027_28",
    "jurisdiction": {
        "id": "ocd-jurisdiction/country:us/state:ga/government",
        "name": "Georgia",
    },
    "identifier": "HB 12",
    "title": "Income tax; retirement income exclusion; increase",
    "abstracts": [{"abstract": "Raises the retirement income exclusion to $100,000."}],
    "openstates_url": "https://openstates.org/ga/bills/2027_28/HB12/",
    "first_action_date": "2027-01-12T05:00:00+00:00",
    "latest_action_date": "2027-01-13",
    "latest_action_description": "House Second Readers",
    "sponsorships": [
        {
            "name": "Cosponsor Name",
            "primary": False,
            "classification": "cosponsor",
            "entity_type": "person",
            "person": {
                "name": "Cosponsor Name",
                "party": "Democratic",
                "current_role": {"district": "41", "org_classification": "lower"},
            },
        },
        {
            "name": "Primary Name",
            "primary": True,
            "classification": "primary",
            "entity_type": "person",
            "person": {
                "name": "Primary Name",
                "party": "Republican",
                "current_role": {"district": "7", "org_classification": "lower"},
            },
        },
        {
            "name": "Ways and Means",
            "primary": False,
            "classification": "cosponsor",
            "entity_type": "organization",
            "person": None,
        },
    ],
    "versions": [
        {
            "note": "As Introduced",
            "date": "2027-01-12",
            "links": [
                {
                    "url": "https://example.gov/hb12-intro.pdf",
                    "media_type": "application/pdf",
                }
            ],
        },
        {
            "note": "LC 1 2345S",
            "date": "2027-02-02",
            "links": [
                {"url": "https://example.gov/hb12-sub.html", "media_type": "text/html"},
                {
                    "url": "https://example.gov/hb12-sub.pdf",
                    "media_type": "application/pdf",
                },
            ],
        },
    ],
    "sources": [{"url": "https://example.gov/hb12"}],
}

JURISDICTIONS = [
    {
        "name": "Georgia",
        "legislative_sessions": [
            {
                "identifier": "2025_26",
                "name": "2025-2026 Regular Session",
                "classification": "primary",
                "start_date": "2025-01-13",
                "end_date": "2026-04-04",
            },
            {
                "identifier": "2027_28",
                "name": "2027-2028 Regular Session",
                "classification": "primary",
                "start_date": "2027-01-11",
                "end_date": None,
            },
        ],
    },
    {
        "name": "Puerto Rico",
        "legislative_sessions": [{"identifier": "2025-2028", "name": "x"}],
    },
]


def test_normalize_reads_sponsors_text_link_and_session():
    sessions = om.sessions_by_state(JURISDICTIONS)
    bill = om.normalize_bill(BILL, sessions)
    assert bill["state"] == "GA"
    assert bill["bill_number"] == "HB 12"
    assert bill["session_name"] == "2027_28"
    assert bill["introduced_date"] == "2027-01-12"
    # Primary sponsors first, with party and district from the person record;
    # a committee sponsor has neither.
    assert [s["name"] for s in bill["sponsors"]] == [
        "Primary Name",
        "Cosponsor Name",
        "Ways and Means",
    ]
    assert bill["sponsors"][0] == {
        "name": "Primary Name",
        "primary": True,
        "classification": "primary",
        "entity_type": "person",
        "party": "Republican",
        "district": "7",
        "chamber": "lower",
    }
    assert bill["sponsors"][2]["party"] is None
    # The latest version's PDF, not the introduced one and not the HTML.
    assert bill["bill_text_url"] == "https://example.gov/hb12-sub.pdf"
    assert bill["session_start_date"] == "2027-01-11"
    assert bill["session_end_date"] is None
    assert bill["session_classification"] == "primary"


def test_normalize_without_sessions_or_versions():
    bare = {k: v for k, v in BILL.items() if k not in ("versions", "sponsorships")}
    bill = om.normalize_bill(bare)
    assert bill["sponsors"] == []
    assert bill["bill_text_url"] == "https://example.gov/hb12"  # first source page
    assert bill["session_start_date"] is None
    nothing = {k: v for k, v in bare.items() if k != "sources"}
    assert om.normalize_bill(nothing)["bill_text_url"] is None


def test_sessions_by_state_skips_non_states():
    sessions = om.sessions_by_state(JURISDICTIONS)
    assert set(sessions) == {"GA"}
    assert set(sessions["GA"]) == {"2025_26", "2027_28"}


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Income tax; retirement income exclusion; increase", True),
        ("Homestead property tax credit; increase the maximum credit", True),
        ("Property tax relief credit for seniors on the income tax return", True),
        ("Income tax surcharge on incomes above $1 million", True),
        ("Military retirement income exclusion", True),
        ("Renters' credit; expand eligibility", True),
        ("Income tax; exclude overtime compensation", True),
        ("Property tax; ad valorem assessment of motor vehicles", False),
        ("Film tax credit; extend", False),
        ("Sales and use tax; exempt groceries", False),
        ("Surcharge on hotel stays", False),
        (
            'Modifies the senior citizens property tax relief "circuit breaker" credit',
            True,
        ),
        ("Authorizes a personal property tax credit for disabled veterans", False),
        ("Authorizes a real property tax credit for disabled veterans", False),
        ("An Act Increasing And Expanding The Property Tax Credit", True),
        # Income tax bills that name a property tax: New York's real property
        # tax credit (Tax Law 606(e)) is an income tax credit.
        (
            "Relates to the real property tax credit for qualified taxpayers "
            "under section 606 of the tax law",
            True,
        ),
        (
            "Increases the real property tax credit (circuit breaker) under the "
            "personal income tax",
            True,
        ),
        (
            "Income tax; child tax credit; increase; exempts certain personal "
            "property tax",
            True,
        ),
        ("Homeowners' property tax credit; personal income tax; eligibility", True),
        # Overtime: income tax exclusions pass, labor law bills do not.
        ("Requires overtime compensation for agricultural workers", False),
        ("Overtime pay for nurses; prohibits mandatory overtime", False),
        ("Exempts overtime pay from state taxation", True),
        ("Qualified overtime compensation deduction", True),
        ("Overtime compensation; income tax; subtraction", True),
        ("No tax on overtime act", True),
        # The exclusions still apply to the broad "income tax credit".
        ("Income tax credit for film production", False),
        # A film credit drops a bill only when nothing more specific than
        # broad income tax wording matches.
        ("Earned income tax credit; film production workers", True),
        ("Income tax rate reduction; film production tax credit", True),
        ("Child tax credit; film and television production credit", True),
        ("No tax on overtime; film production credit", True),
        ("Personal income tax credit for film production", False),
        ("Income tax credit; film production; revise provisions", False),
        # Only broad wording here, as in the film credit titles above, so the
        # keywords cannot tell it from a film credit bill.
        ("Relating to film production tax credit; income tax credit", False),
        # Industry credits and sales taxes work as film credits do: they drop
        # a bill only when it names no household provision.
        ("Earned income tax credit; sales and use tax exemption for groceries", True),
        ("Earned income tax credit; hemp processing credit", True),
        ("Earned income tax credit; clean energy credit", True),
        ("Sales tax; exemption for diapers", False),
        ("Hemp; industrial hemp licensing", False),
        ("Personal income tax credit for hemp growers", False),
        # Broad income tax wording and nothing more specific: only the late
        # industry and sales tax exclusions drop these.
        ("Personal income tax credit for timber harvesting", False),
        ("Income tax credit for clean energy systems", False),
        ("Income tax credit for retailers that collect sales tax", False),
        # SNAP, food stamps, a flat tax and tax brackets also appear in sales
        # tax bills, so a sales tax drops a bill whose only household words
        # are these. Without a sales tax they still keep it.
        ("Sales tax; exempts items purchased with SNAP benefits", False),
        ("Sales and use tax; food stamp purchases exempt", False),
        ("Sales tax; flat tax of 2 percent on retail sales", False),
        ("Retail sales tax; tax bracket schedule for vendors", False),
        ("Income tax; flat tax of 3.5 percent", True),
        ("SNAP benefits; increase the minimum allotment", True),
        # With the income tax named, a weak keyword keeps a tax swap bill
        # even beside a sales tax.
        ("Individual income tax; flat tax; increases sales tax", True),
        (
            "Relating to taxation; replaces income tax brackets with a flat tax "
            "and raises the sales tax",
            True,
        ),
        (
            "Personal income tax; consolidates tax brackets; sales and use tax on services",
            True,
        ),
        # Income tax credits for sales tax paid are household provisions
        # (ME, ID, HI, CO); a sales tax exemption is not.
        ("Individual income tax; sales tax fairness credit; increase", True),
        ("Personal income tax; grocery sales tax credit; increase", True),
        ("Income tax credit for sales tax paid on groceries", True),
        ("Grocery credit; increase the amount", True),
        ("Food/excise tax credit; make refundable", True),
        ("Sales tax refund; amounts by income tier", True),
        # Other names for the same credit: Kansas's food sales tax credit,
        # and generic names that need the income tax beside them.
        ("Kansas food sales tax credit; increase", True),
        ("Sales tax relief credit; individual income tax; Oklahoma", True),
        ("Personal income tax; sales tax credit for low-income households", True),
        ("Sales tax credit for vendors; timely filing", False),
        # "aca" is matched as a word, so "vacation", "academic" and "vacant"
        # no longer drop a bill; the ACA itself still does.
        ("Earned income tax credit; vacation pay", True),
        ("Child tax credit; academic year", True),
        ("Earned income tax credit; vacant property", True),
        ("Income tax credit; ACA premium assistance", False),
        # Corporate and local tax exclusions still come first, even with
        # household wording.
        ("Corporate income tax rate; reduce", False),
        ("Income tax; local income tax; county option", False),
        # New York City's unincorporated business tax credit is not modeled.
        ("Personal income tax; unincorporated business income tax credit", False),
        ("Unincorporated business tax; New York City; rate", False),
        # Other mentions of an unincorporated business keep the bill.
        ("Earned income tax credit; income from an unincorporated business", True),
        ("Child tax credit; unincorporated business owners", True),
        # Short exclusions match as whole words or phrases, not inside other
        # words: these bills used to drop.
        (
            "Standard deduction; incorporates federal changes to the Internal Revenue Code",
            True,
        ),
        ("Earned income tax credit; applies from the start of tax year 2027", True),
        ("Child tax credit; incidental expenses", True),
        ("Earned income tax credit; increases the capacity of the program", True),
        ("Child tax credit; preschool tax credit for families", True),
        ("Child tax credit; adjusts for historical inflation", True),
        ("Earned income tax credit; requires commission action on outreach", True),
        ("Personal income tax credit for residents of the town of Hempstead", True),
        # The exclusions themselves still drop.
        ("Dental insurance; income tax credit for premiums", False),
        ("Income tax credit for residents of the City of Buffalo", False),
        ("Income tax credit; the STAR program", False),
        ("Historic rehabilitation; income tax credit", False),
        ("School taxes; senior income tax credit", False),
        ("Housing Authority Act; income tax credit", False),
    ],
)
def test_relevance(title, expected):
    assert om.is_relevant_bill({"title": title}) is expected


def test_missouri_local_property_tax_credits_stay_out():
    # The bills the never-relevant rule was written for: credits against a
    # vehicle's or a home's local property tax, with no income tax in the text.
    vehicle = {
        "title": "Authorizes a personal property tax credit for disabled veterans",
        "abstracts": [
            {
                "abstract": "This act authorizes a credit against the personal "
                "property tax owed on one motor vehicle by a veteran with a "
                "service-connected disability, based on its assessed value."
            }
        ],
    }
    home = {
        "title": "Creates a real property tax credit for senior citizens",
        "abstracts": [
            {
                "abstract": "The credit equals the increase in the assessed value "
                "of the homestead since the year the owner turned 62."
            }
        ],
    }
    assert om.is_relevant_bill(vehicle) is False
    assert om.is_relevant_bill(home) is False
    # Also with the jurisdiction OpenStates sends: the New York rule below
    # does not reach Missouri.
    missouri = {
        "id": "ocd-jurisdiction/country:us/state:mo/government",
        "name": "Missouri",
    }
    assert om.is_relevant_bill({**vehicle, "jurisdiction": missouri}) is False
    assert om.is_relevant_bill({**home, "jurisdiction": missouri}) is False
    assert om.is_relevant_bill({**home, "state": "MO"}) is False


NEW_YORK = {
    "id": "ocd-jurisdiction/country:us/state:ny/government",
    "name": "New York",
}


def test_new_york_real_property_tax_credit_is_an_income_tax_credit():
    # Title and summary of NY S7542 (2015-2016) as shown on nysenate.gov. The
    # bill amends Tax Law 606, but neither text says "income tax" or "606".
    text = "Relates to establishing the residential real property tax credit."
    raw = {"title": text, "abstracts": [{"abstract": text}], "jurisdiction": NEW_YORK}
    assert om.is_relevant_bill(raw) is True
    # A normalized bill carries the state code instead of the jurisdiction.
    normalized = {"title": text, "description": text, "state": "NY"}
    assert om.is_relevant_bill(normalized) is True
    # The short title form quoted in the #243 review.
    short = {
        "title": "Relates to the real property tax credit",
        "jurisdiction": NEW_YORK,
    }
    assert om.is_relevant_bill(short) is True
    # Without a state, the text alone still drops, as in Missouri.
    assert om.is_relevant_bill({"title": text}) is False
    # New York does not keep a personal property tax credit.
    vehicle = {
        "title": "Authorizes a personal property tax credit for disabled veterans",
        "jurisdiction": NEW_YORK,
    }
    assert om.is_relevant_bill(vehicle) is False


def test_omnibus_bill_with_a_film_credit_stays_in():
    # An omnibus tax bill (made-up text): the income tax rate cut keeps it,
    # although its abstract also creates a film production credit.
    omnibus = {
        "title": "Relating to taxation",
        "abstracts": [
            {
                "abstract": "This act reduces the individual income tax rate from "
                "4.95% to 4.5%. It also creates an income tax credit for qualified "
                "film production expenses."
            }
        ],
    }
    assert om.is_relevant_bill(omnibus) is True
    # The same with an overtime deduction in place of the rate cut.
    overtime = {
        "title": "Relating to taxation",
        "abstracts": [
            {
                "abstract": "Creates a deduction for overtime pay and extends the "
                "film production credit."
            }
        ],
    }
    assert om.is_relevant_bill(overtime) is True


def test_omnibus_bill_with_a_sales_tax_change_stays_in():
    # The income tax rate cut keeps an omnibus bill that also cuts the sales
    # tax (made-up text). A sales tax bill whose only income tax wording is
    # broad still drops.
    omnibus = {
        "title": "Relating to taxation",
        "abstracts": [
            {
                "abstract": "Reduces the individual income tax rate and the "
                "sales tax rate."
            }
        ],
    }
    assert om.is_relevant_bill(omnibus) is True
    sales_only = {
        "title": "Relating to taxation",
        "abstracts": [
            {
                "abstract": "Reduces the state sales tax rate and creates an "
                "income tax credit for retailers that collect it."
            }
        ],
    }
    assert om.is_relevant_bill(sales_only) is False


class _Response:
    def __init__(self, payload, status_code=200):
        self.status_code = status_code
        self._payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self._payload


class _NothingProcessed:
    def __len__(self):
        return 0

    def contains(self, bill):
        return False


@pytest.fixture
def no_sleep(monkeypatch):
    sleeps = []
    monkeypatch.setattr(om, "OPENSTATES_API_KEY", "test")
    monkeypatch.setattr(om.time, "sleep", sleeps.append)
    monkeypatch.setattr(om, "get_processed_bills", lambda supabase: _NothingProcessed())
    return sleeps


def _serve_pages(monkeypatch, max_page):
    """Fake OpenStates /bills: ``max_page(query)`` pages for each query. Returns
    a Counter of the pages read per query."""
    pages = Counter()

    def get(url, headers, params, timeout):
        pages[params["q"]] += 1
        pagination = {"max_page": max_page(params["q"])}
        return _Response({"results": [BILL], "pagination": pagination})

    monkeypatch.setattr(om.requests, "get", get)
    return pages


def test_search_sends_includes_and_since(monkeypatch, no_sleep):
    seen = []
    monkeypatch.setattr(om, "BUDGET", om.RequestBudget(10))

    def get(url, headers, params, timeout):
        seen.append(dict(params))
        return _Response({"results": [BILL], "pagination": {"max_page": 1}})

    monkeypatch.setattr(om.requests, "get", get)
    results, stop = om.search_bills_openstates("retirement income", since="2026-11-01")
    assert results == [BILL]
    assert stop is None
    assert seen[0]["created_since"] == "2026-11-01"
    assert seen[0]["include"] == ["sponsorships", "abstracts", "versions", "sources"]
    assert om.BUDGET.used == 1


def test_budget_stops_pages_and_skips_later_queries(monkeypatch, no_sleep):
    monkeypatch.setattr(om, "BUDGET", om.RequestBudget(2))
    _serve_pages(monkeypatch, lambda q: 5)
    # Two of five pages, then the budget stops the search without an error.
    results, stop = om.search_bills_openstates("income tax rate")
    assert len(results) == 2
    assert stop == "budget"
    assert om.BUDGET.exhausted()
    with pytest.raises(om.BudgetExhausted):
        om.openstates_request("/bills")

    new_bills, stats = om.run_search_scan(None, None, ["flat tax", "tax bracket"], True)
    assert new_bills == []
    assert stats["skipped_queries"] == ["flat tax", "tax bracket"]


def test_page_share_reaches_every_query_at_peak_load(monkeypatch, no_sleep):
    # January: every query has 10 pages of new bills, and the day-3 cap is
    # 120 with one request spent on the sessions. Each query reads its share;
    # none is skipped, including "SNAP benefits" and the queries at the end.
    budget = om.RequestBudget(120)
    budget.used = 1
    monkeypatch.setattr(om, "BUDGET", budget)
    pages = _serve_pages(monkeypatch, lambda q: 10)
    _, stats = om.run_search_scan(None, None, om.SEARCH_QUERIES, True)
    assert set(pages) == set(om.SEARCH_QUERIES)
    assert min(pages.values()) == 119 // len(om.SEARCH_QUERIES)
    assert budget.used == 120
    assert stats["skipped_queries"] == []
    assert stats["partial_queries"] == []
    assert stats["capped_queries"] == om.SEARCH_QUERIES


def test_page_share_passes_unread_pages_to_later_queries(monkeypatch, no_sleep):
    monkeypatch.setattr(om, "BUDGET", om.RequestBudget(9))
    pages = _serve_pages(monkeypatch, lambda q: 1 if q == "a" else 10)
    _, stats = om.run_search_scan(None, None, ["a", "b", "c"], True)
    # "a" has one page of its three; "b" and "c" split the other eight.
    assert pages == {"a": 1, "b": 4, "c": 4}
    assert stats["capped_queries"] == ["b", "c"]


def test_snap_query_runs_early():
    # The only SNAP query; "EITC" repeats "earned income tax credit".
    assert om.SEARCH_QUERIES.index("SNAP benefits") < len(om.SEARCH_QUERIES) // 2


def test_retries_spend_the_budget(monkeypatch):
    calls = []
    monkeypatch.setattr(om, "OPENSTATES_API_KEY", "test")
    monkeypatch.setattr(om.time, "sleep", lambda s: None)
    statuses = iter([429, 503, 200])

    def get(url, headers, params, timeout):
        calls.append(url)
        return _Response({"results": []}, status_code=next(statuses))

    monkeypatch.setattr(om.requests, "get", get)
    monkeypatch.setattr(om, "BUDGET", om.RequestBudget(10))
    om.openstates_request("/bills")
    assert len(calls) == 3
    assert om.BUDGET.used == 3

    # A retry the budget cannot pay for is not sent.
    calls.clear()
    monkeypatch.setattr(
        om.requests,
        "get",
        lambda url, headers, params, timeout: calls.append(url) or _Response({}, 429),
    )
    monkeypatch.setattr(om, "BUDGET", om.RequestBudget(2))
    with pytest.raises(om.BudgetExhausted):
        om.openstates_request("/bills")
    assert len(calls) == 2


def test_budget_used_by_retries_marks_the_query_partial(monkeypatch, no_sleep):
    statuses = iter([429, 200])

    def get(url, headers, params, timeout):
        return _Response(
            {"results": [BILL], "pagination": {"max_page": 5}},
            status_code=next(statuses),
        )

    monkeypatch.setattr(om.requests, "get", get)
    monkeypatch.setattr(om, "BUDGET", om.RequestBudget(2))
    _, stats = om.run_search_scan(None, None, ["income tax rate"], True)
    assert stats["partial_queries"] == ["income tax rate"]
    assert stats["skipped_queries"] == []


def test_states_loop_stops_when_the_budget_is_used(monkeypatch, no_sleep):
    monkeypatch.setattr(om, "BUDGET", om.RequestBudget(2))
    pages = _serve_pages(monkeypatch, lambda q: 1)
    _, stats = om.run_search_scan(
        None, ["GA", "NY", "CT"], ["flat tax", "tax bracket"], True
    )
    # GA and NY use the budget; CT is not searched and nothing sleeps after.
    assert pages == {"flat tax": 2}
    assert stats["partial_queries"] == ["flat tax"]
    assert stats["skipped_queries"] == ["tax bracket"]
    assert no_sleep == [6]


class _FakeTable:
    def __init__(self, missing_columns):
        self.missing_columns = missing_columns
        self.saved = []
        self._pending = None

    def upsert(self, data):
        self._pending = dict(data)
        return self

    def execute(self):
        if self.missing_columns and any(c in self._pending for c in om.INTAKE_COLUMNS):
            raise Exception(
                "{'code': 'PGRST204', 'message': "
                "\"Could not find the 'sponsors' column\"}"
            )
        self.saved.append(self._pending)


class _FakeSupabase:
    def __init__(self, missing_columns):
        self.t = _FakeTable(missing_columns)

    def table(self, name):
        assert name == "processed_bills"
        return self.t


@pytest.fixture(autouse=True)
def _reset_missing_flag(monkeypatch):
    monkeypatch.setattr(om, "_INTAKE_COLUMNS_MISSING", False)


def test_save_writes_intake_columns():
    supabase = _FakeSupabase(missing_columns=False)
    bill = om.normalize_bill(BILL, om.sessions_by_state(JURISDICTIONS))
    assert om.save_processed_bill(supabase, bill, "retirement income")
    saved = supabase.t.saved[0]
    assert saved["sponsors"][0]["name"] == "Primary Name"
    assert saved["introduced_date"] == "2027-01-12"
    assert saved["bill_text_url"] == "https://example.gov/hb12-sub.pdf"
    assert saved["session_start_date"] == "2027-01-11"


def test_save_falls_back_once_before_migration_009(capsys):
    supabase = _FakeSupabase(missing_columns=True)
    bill = om.normalize_bill(BILL)
    assert om.save_processed_bill(supabase, bill, "q")
    assert om.save_processed_bill(supabase, bill, "q")
    assert len(supabase.t.saved) == 2
    assert all("sponsors" not in row for row in supabase.t.saved)
    # One warning for the run, not one per bill.
    assert capsys.readouterr().out.count("009_add_bill_intake_metadata.sql") == 1


def test_save_reports_other_errors():
    class Broken(_FakeTable):
        def execute(self):
            raise Exception("duplicate key value violates unique constraint")

    supabase = _FakeSupabase(missing_columns=False)
    supabase.t = Broken(False)
    assert om.save_processed_bill(supabase, om.normalize_bill(BILL), "q") is False
    assert om._INTAKE_COLUMNS_MISSING is False


def test_sessions_page_through_jurisdictions(monkeypatch):
    pages = []
    monkeypatch.setattr(om, "OPENSTATES_API_KEY", "test")
    monkeypatch.setattr(om, "BUDGET", om.RequestBudget(10))

    def request(endpoint, params=None, max_retries=3):
        pages.append(params["page"])
        rows = (
            JURISDICTIONS[:1]
            if params["page"] == 1
            else [
                {
                    "name": "Ohio",
                    "legislative_sessions": [
                        {"identifier": "136", "start_date": "2025-01-06"}
                    ],
                }
            ]
        )
        return {"results": rows, "pagination": {"max_page": 2}}

    monkeypatch.setattr(om, "openstates_request", request)
    sessions = om.fetch_sessions()
    assert pages == [1, 2]
    assert set(sessions) == {"GA", "OH"}


def test_sessions_read_failure_leaves_sessions_empty(monkeypatch):
    monkeypatch.setattr(om, "OPENSTATES_API_KEY", "test")
    monkeypatch.setattr(om, "BUDGET", om.RequestBudget(0))
    # No budget: the scan goes on without session dates.
    assert om.fetch_sessions() == {}
