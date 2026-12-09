#!/usr/bin/env python3
"""
Auto-triage unscored bills using Claude API (triage v2, scripts/triage_core.py).

Scores each bill's modelability (0-100) and priority (0-100) from its text and
the state's policyengine-us parameter list, then updates the per-state GitHub
issues. /triage-bills runs the same scoring with --propose and --apply, so a
person approves the scores before they are saved.

Usage:
    pip install supabase "anthropic>=1.9"
    export ANTHROPIC_API_KEY=...
    export SUPABASE_URL=...
    export SUPABASE_KEY=...
    export GITHUB_TOKEN=...

    python scripts/auto_triage.py
    python scripts/auto_triage.py --limit 10
    python scripts/auto_triage.py --dry-run
    python scripts/auto_triage.py --state GA --propose proposals.json   # score, save nothing
    python scripts/auto_triage.py --apply proposals.json                # save approved scores
    python scripts/auto_triage.py --retriage-changed --limit 30          # rescore new text versions
    python scripts/auto_triage.py --rescore-v1 --limit 50                # v2 scores for 2027 bills scored by v1
    python scripts/auto_triage.py --state GA --propose p.json --via claude-code  # score with your Claude Code login

policyengine-us must be installed for the parameter list
(`pip install --no-deps policyengine-us` is enough), and pyyaml and pypdf
for the list and PDF bill texts.

--retriage-changed rescores bills whose bill_text_url changed since they
were scored: the status refresh (refresh_bill_status.py) moves the link to
the latest OpenStates version, so a committee substitute or an engrossed
version is found. A text that changes at the same link is not. The link is
compared before any text is fetched, and one run fetches at most --limit
texts (default RETRIAGE_MAX_FETCHES). A text that cannot be read (a PDF over
the size cap, a page with no bill text, a site that refuses the request) is
tried on RETRIAGE_FETCH_TRIES runs, then once every RETRIAGE_RETRY_DAYS days
until it is read or its link changes, so it does not hold a slot on every
run but a site that was down for a few days is read in the end. Each run
prints how many bills wait on such a retry.

--rescore-v1 scores with triage v2 the bills triage v1 scored (no
triage_version) whose sessions run into AUTO_ENCODE_MIN_SESSION_YEAR (2027)
or later: the 2027 pre-files triaged before v2 merged on 4 December 2026.
The auto-encode queue (select_for_encoding.py) only takes v2 scores, so
until this runs those bills can't be picked. State bills only, highest v1
score first; bills v1 skipped and bills already analyzed are left alone.
"""

import os
import sys
import json
import argparse
import subprocess
from datetime import date, datetime, timedelta, timezone
from anthropic import Anthropic
from supabase import create_client

from bill_identity import is_encoded, session_end_year
from triage_core import (
    AUTO_ENCODE_MIN_MODELABILITY,
    REVIEW_MIN_MODELABILITY,
    REVIEW_MIN_PRIORITY,
    ClaudeCodeClient,
    current_priority,
    stored_signals,
    triage_band,
    fetch_bill_text,
    parameter_index,
    save_triage,
    triage_bill,
)

BASE_COLUMNS = (
    "bill_id, state, bill_number, session_name, title, description, status, "
    "last_action, last_action_date, legiscan_url, matched_query"
)
# Migration 009 (the import): sponsors and the bill text link.
COLUMNS_009 = ", sponsors, bill_text_url"
# Migration 011 (triage v2): what each score was based on.
COLUMNS_011 = ", bill_text_sha256, priority_signals, priority_score"
# What a run loses when a migration is missing, printed once by name.
MISSING_MIGRATION_EFFECTS = {
    "011": (
        "processed_bills has no triage v2 columns (migration 011): "
        "--retriage-changed finds nothing, and saves keep the v1 fields only"
    ),
    "009": (
        "processed_bills has no sponsors or bill_text_url (migration 009): "
        "triage reads titles and summaries only and sees no sponsors"
    ),
}
_warned = set()

# Bill texts one --retriage-changed run fetches at most (--limit overrides).
RETRIAGE_MAX_FETCHES = 30
# Runs that try a new link whose text cannot be read before it is skipped
# (priority_signals.text_fetch_failed); a later link is tried again.
RETRIAGE_FETCH_TRIES = 2
# Days a skipped link waits after its last failed try before one more try
# (the daily run would otherwise skip it for good after a two-day outage).
# A try that fails again starts the wait over.
RETRIAGE_RETRY_DAYS = 7

PAGE = 1000  # Supabase returns at most 1,000 rows per request


def _missing_column(err) -> bool:
    return "column" in str(err) or "PGRST" in str(err)


def _warn_missing(migration):
    if migration not in _warned:
        _warned.add(migration)
        print(f"Warning: {MISSING_MIGRATION_EFFECTS[migration]}")


def every_page(build, cols):
    """Every page of a processed_bills query (it must order by bill_id so
    pages don't overlap)."""
    rows, offset = [], 0
    while True:
        data = build(cols).range(offset, offset + PAGE - 1).execute().data
        rows.extend(data)
        if len(data) < PAGE:
            return rows
        offset += PAGE


def select_bills(supabase, build):
    """Run a processed_bills query, every page of it, with the 009 and 011
    columns. When 011 is missing it keeps the 009 columns (sponsors and the
    text link); when 009 is missing too, the base columns. Each fallback
    prints what the run loses."""
    attempts = [
        (COLUMNS_009 + COLUMNS_011, ()),
        (COLUMNS_009, ("011",)),
        ("", ("011", "009")),
    ]
    for i, (extra, missing) in enumerate(attempts):
        try:
            rows = every_page(build, BASE_COLUMNS + extra)
        except Exception as e:
            if i == len(attempts) - 1 or not _missing_column(e):
                raise
            continue
        for migration in missing:
            _warn_missing(migration)
        return rows


POOL_COLUMNS = "bill_id, state, bill_number, session_name, title"


def state_bills(supabase, state):
    """Number, session and title of every processed bill in a state, scored
    or not: the pool the companion check searches, so a companion imported
    in an earlier run counts."""
    return every_page(
        lambda cols: supabase.table("processed_bills")
        .select(cols)
        .eq("state", state)
        .order("bill_id"),
        POOL_COLUMNS,
    )


def fetch_unscored_bills(supabase, limit=None, state=None):
    """Fetch bills that need scoring."""
    # Already-encoded bills
    encoded = supabase.table("research").select("id, legiscan_bill_id").eq("type", "bill").execute()
    encoded_ids = {r["legiscan_bill_id"] for r in encoded.data if r.get("legiscan_bill_id")}
    encoded_rids = {r["id"] for r in encoded.data}

    rows = select_bills(
        supabase,
        lambda cols: supabase.table("processed_bills")
        .select(cols)
        .eq("confidence_score", 0)
        .is_("skipped_reason", "null")
        .order("bill_id"),
    )

    bills = [b for b in rows if not is_encoded(b, encoded_ids, encoded_rids)]
    if state:
        bills = [b for b in bills if b["state"] == state]
    if limit:
        bills = bills[:limit]
    return bills


# Sessions --rescore-v1 covers: the auto-encode queue's (select_for_encoding.py).
RESCORE_MIN_SESSION_YEAR = int(os.environ.get("AUTO_ENCODE_MIN_SESSION_YEAR", "2027"))


def fetch_v1_scored_bills(supabase, limit=None, state=None, min_year=None):
    """Unanalyzed state bills triage v1 scored (no triage_version, not
    skipped) whose sessions run into min_year or later, highest v1 score
    first."""
    min_year = min_year or RESCORE_MIN_SESSION_YEAR
    encoded = (
        supabase.table("research")
        .select("id, legiscan_bill_id")
        .eq("type", "bill")
        .execute()
    )
    encoded_ids = {
        r["legiscan_bill_id"] for r in encoded.data if r.get("legiscan_bill_id")
    }
    encoded_rids = {r["id"] for r in encoded.data}

    rows = select_bills(
        supabase,
        lambda cols: supabase.table("processed_bills")
        .select(cols)
        .gt("confidence_score", 0)
        .is_("triage_version", "null")
        .is_("skipped_reason", "null")
        .order("bill_id"),
    )

    def qualifies(b):
        if b["state"] == "US" or (state and b["state"] != state):
            return False
        end = session_end_year(b.get("session_name"), b["state"])
        if end is None or end < min_year:
            return False
        return not is_encoded(b, encoded_ids, encoded_rids)

    bills = sorted(
        (b for b in rows if qualifies(b)),
        key=lambda b: (-(b.get("confidence_score") or 0), b["bill_id"]),
    )
    return bills[:limit] if limit else bills


def retriage_candidates(rows, encoded_ids, encoded_rids, state=None, today=None):
    """(candidates, waiting). candidates: scored, unencoded bills whose
    bill_text_url differs from the link they were scored on
    (priority_signals.text_url), highest priority first. Bills scored before
    the link was recorded (v1 scores) have no text_url and are left alone.
    waiting: how many bills are left out because the text at their link
    could not be read on RETRIAGE_FETCH_TRIES runs and the last try was less
    than RETRIAGE_RETRY_DAYS days ago (waiting_on_failed_read)."""
    today = today or today_utc()
    out, waiting = [], 0
    for bill in rows:
        if state and bill["state"] != state:
            continue
        signals = stored_signals(bill)
        url = bill.get("bill_text_url")
        if "text_url" not in signals or not url or url == signals["text_url"]:
            continue
        if is_encoded(bill, encoded_ids, encoded_rids):
            continue
        if waiting_on_failed_read(signals, url, today):
            waiting += 1
            continue
        out.append(bill)
    ordered = sorted(
        out, key=lambda b: (-(b.get("priority_score") or 0), -(b.get("confidence_score") or 0))
    )
    return ordered, waiting


def today_utc() -> date:
    return datetime.now(timezone.utc).date()


def fetch_tries(signals: dict, url: str) -> int:
    """Runs that failed to read the text at url (0 for a link not yet tried)."""
    failed = signals.get("text_fetch_failed")
    if isinstance(failed, dict) and failed.get("url") == url:
        return int(failed.get("tries") or 0)
    return 0


def last_failed_try(signals: dict) -> date | None:
    """The date of the last failed read (text_fetch_failed.last_try), or
    None when there is none or it is not a date."""
    failed = signals.get("text_fetch_failed")
    if not isinstance(failed, dict):
        return None
    try:
        return date.fromisoformat(str(failed.get("last_try"))[:10])
    except ValueError:
        return None


def waiting_on_failed_read(signals: dict, url: str, today: date) -> bool:
    """True while the text at url, unread on RETRIAGE_FETCH_TRIES runs or
    more, waits RETRIAGE_RETRY_DAYS days from its last failed try. A record
    with no date, written before the date was stored, does not wait: the
    link is tried once more, and a failure then records the date."""
    if fetch_tries(signals, url) < RETRIAGE_FETCH_TRIES:
        return False
    last = last_failed_try(signals)
    return last is not None and today < last + timedelta(days=RETRIAGE_RETRY_DAYS)


def fetch_changed_bills(supabase, max_fetches=RETRIAGE_MAX_FETCHES, state=None, session=None):
    """Bills with a new text version since triage: (changed, moved, failed).
    changed is [(bill, text)] whose text differs from the text they were
    scored on; moved is the bills whose new link holds the same text; failed
    is the bills whose new text could not be read (record_fetch_failure).
    Links are compared first, and at most max_fetches texts are fetched."""
    rows = select_bills(
        supabase,
        lambda cols: supabase.table("processed_bills")
        .select(cols)
        .gt("confidence_score", 0)
        .is_("skipped_reason", "null")
        .order("bill_id"),
    )
    encoded = supabase.table("research").select("id, legiscan_bill_id").eq("type", "bill").execute()
    encoded_ids = {r["legiscan_bill_id"] for r in encoded.data if r.get("legiscan_bill_id")}
    encoded_rids = {r["id"] for r in encoded.data}
    candidates, waiting = retriage_candidates(rows, encoded_ids, encoded_rids, state)
    if waiting:
        print(
            f"{waiting} bills with a new text link are skipped: the text could not be "
            f"read on {RETRIAGE_FETCH_TRIES} runs, and each is tried again "
            f"{RETRIAGE_RETRY_DAYS} days after its last try"
        )
    if len(candidates) > max_fetches:
        print(f"{len(candidates)} bills have a new text link; reading the first {max_fetches}")
    changed, moved, failed = [], [], []
    for bill in candidates[:max_fetches]:
        text = fetch_bill_text(bill["bill_text_url"], session=session)
        if text is None:
            failed.append(bill)
            continue
        if text["sha256"] == bill.get("bill_text_sha256"):
            moved.append(bill)
        else:
            changed.append((bill, text))
    return changed, moved, failed


def _save_signals(supabase, bill, signals):
    supabase.table("processed_bills").update({"priority_signals": signals}).eq(
        "bill_id", bill["bill_id"]
    ).execute()


def record_text_url(supabase, bill):
    """Point a bill's priority_signals.text_url at its current link without
    rescoring it (the new link holds the text it was scored on)."""
    signals = {**stored_signals(bill), "text_url": bill["bill_text_url"]}
    signals.pop("text_fetch_failed", None)
    _save_signals(supabase, bill, signals)


def record_fetch_failure(supabase, bill, today=None):
    """Count a failed read of the bill's current link, with its date, in
    priority_signals.text_fetch_failed. text_url still names the link the
    score was made on; after RETRIAGE_FETCH_TRIES failures the bill leaves
    the re-triage list until its link changes or RETRIAGE_RETRY_DAYS days
    pass, and each failed retry starts the wait over."""
    signals = stored_signals(bill)
    url = bill["bill_text_url"]
    failed = {
        "url": url,
        "tries": fetch_tries(signals, url) + 1,
        "last_try": (today or today_utc()).isoformat(),
    }
    _save_signals(supabase, bill, {**signals, "text_fetch_failed": failed})


def score_bills(
    client, bills, *, read_text=True, texts=None, session=None, log=print, workers=1, pool=None
):
    """Triage each bill; returns [(bill, result)] in state order and an error
    count. Bills are grouped by state so each state's cached parameter list
    is reused; workers > 1 scores that many at once (for the CLI client,
    whose calls don't share a cache). pool maps a state to its processed
    bills (state_bills) for the companion check; without it the check sees
    only this batch."""
    from concurrent.futures import ThreadPoolExecutor

    texts = texts or {}
    ordered = sorted(bills, key=lambda b: (b["state"], b["bill_number"]))
    indexes = {state: parameter_index(state) for state in dict.fromkeys(b["state"] for b in ordered)}

    def one(item):
        i, bill = item
        try:
            text = texts.get(bill["bill_id"])
            if text is None and read_text:
                text = fetch_bill_text(bill.get("bill_text_url"), session=session)
            others = (pool or {}).get(bill["state"], []) + list(bills)
            result = triage_bill(client, bill, indexes[bill["state"]], text, others=others)
            log(
                f"[{i+1}/{len(ordered)}] {bill['state']} {bill['bill_number']}: "
                f"{result['confidence_score']} ({result['reform_type']}), "
                f"priority {result['priority_score']}, read {result['triage_text_source']}"
            )
            return bill, result
        except Exception as e:
            log(f"[{i+1}/{len(ordered)}] {bill['state']} {bill['bill_number']}: ERROR: {e}")
            return bill, None

    if workers > 1:
        with ThreadPoolExecutor(max_workers=workers) as executor:
            outcomes = list(executor.map(one, enumerate(ordered)))
    else:
        outcomes = [one(item) for item in enumerate(ordered)]
    scored = [(b, r) for b, r in outcomes if r is not None]
    return scored, len(outcomes) - len(scored)


def build_issue_body(supabase, state):
    """Build the full triage issue body for a state."""
    issue_columns = (
        "bill_id, state, bill_number, session_name, title, status, last_action, "
        "last_action_date, legiscan_url, confidence_score, reform_type, scoring_reasoning"
    )

    def issue_query(cols):
        return (
            supabase.table("processed_bills")
            .select(cols)
            .eq("state", state)
            .gt("confidence_score", 0)
            .is_("skipped_reason", "null")
            .order("confidence_score", desc=True)
        )

    # Newest columns first; each migration not yet applied drops a set.
    for extra in (
        ", priority_score, priority_signals, auto_encode_status, auto_encode_pr_url",
        ", priority_score, priority_signals",
        "",
    ):
        try:
            rows = issue_query(issue_columns + extra).execute().data
            break
        except Exception as e:
            if not extra or not _missing_column(e):
                raise

    # Priority as of today: the stored signals with each bill's current
    # stage and any companion among the state's bills, so a bill that
    # passed a chamber since triage moves up, and an earlier bill gets its
    # companion points when the later one arrives.
    pool = state_bills(supabase, state)
    for b in rows:
        b["priority_score"] = current_priority(b, pool)

    encoded = supabase.table("research") \
        .select("id, status, legiscan_bill_id") \
        .eq("state", state) \
        .eq("type", "bill") \
        .execute()
    encoded_ids = {r["legiscan_bill_id"] for r in encoded.data if r.get("legiscan_bill_id")}
    encoded_rids = {r["id"] for r in encoded.data}

    # Within each band, the higher-priority bills come first.
    bills = sorted(
        rows,
        key=lambda b: (-(b["confidence_score"] // 10), -(b.get("priority_score") or 0)),
    )
    today = datetime.now().strftime("%Y-%m-%d")

    checklist_lines = []
    for b in bills:
        check = "x" if is_encoded(b, encoded_ids, encoded_rids) else " "
        title_short = b["title"][:60]
        checklist_lines.append(f"- [{check}] {b['bill_number']} — {title_short} (`/encode-bill {state} {b['bill_number']}`)")

    def band(b):
        # A bill encoding found to need new code goes to a person, whatever
        # its triage score.
        if b.get("auto_encode_status") in ("structural", "not_modelable"):
            return "review"
        return triage_band(b["confidence_score"], b.get("priority_score"))

    def auto_note(b):
        status = b.get("auto_encode_status")
        if status == "pr_opened" and b.get("auto_encode_pr_url"):
            return f"[PR]({b['auto_encode_pr_url']})"
        return {
            "structural": "needs new code",
            "not_modelable": "out of scope",
            "failed": "run failed",
            "queued": "queued",
        }.get(status, "—")

    def by_priority(rows):
        return sorted(rows, key=lambda b: (-(b.get("priority_score") or 0), -b["confidence_score"]))

    high = by_priority([b for b in bills if band(b) == "auto_encode"])
    med = by_priority([b for b in bills if band(b) == "review"])
    low = by_priority([b for b in bills if band(b) == "hold"])

    def row(b):
        title_short = b["title"][:80]
        action = f"{(b.get('last_action') or '')[:40]} {b.get('last_action_date') or ''}"
        priority = b.get("priority_score")
        priority = "—" if priority is None else priority
        return f"| {b['bill_number']} | {b['confidence_score']} | {priority} | {b['reform_type'] or '?'} | {auto_note(b)} | {title_short} | {action.strip()} | [View]({b['legiscan_url']}) |"

    body = f"""## {state} Bill Triage

Tracked bills for {state}, scored for PolicyEngine modelability (Score) and how much an analysis would matter (Priority, 0-100).
Last updated: {today}

### Encoding progress
{chr(10).join(checklist_lines) if checklist_lines else '_No scored bills yet._'}

### Encode automatically (score {AUTO_ENCODE_MIN_MODELABILITY}+, highest priority first)

| Bill | Score | Priority | Type | Auto-encode | Title | Last Action | Link |
|------|-------|----------|------|-------------|-------|-------------|------|
{chr(10).join(row(b) for b in high) if high else '_None_'}

### Needs a person (score {REVIEW_MIN_MODELABILITY}-{AUTO_ENCODE_MIN_MODELABILITY - 1}, priority {REVIEW_MIN_PRIORITY}+)

| Bill | Score | Priority | Type | Auto-encode | Title | Last Action | Link |
|------|-------|----------|------|-------------|-------|-------------|------|
{chr(10).join(row(b) for b in med) if med else '_None_'}

### Hold (everything else from 20 up)

| Bill | Score | Priority | Type | Auto-encode | Title | Last Action | Link |
|------|-------|----------|------|-------------|-------|-------------|------|
{chr(10).join(row(b) for b in low) if low else '_None_'}

---
*Auto-generated by `auto_triage.py`. Run `/encode-bill {state} {{BILL}}` to compute impacts.*
*Last updated: {today}*
"""
    return body, len(high), len(med), len(low)


def upsert_issue(repo, state, body):
    """Create or update the per-state triage issue."""
    title = f"[{state}] Bill Triage"

    # Find existing issue
    result = subprocess.run(
        ["gh", "issue", "list", "--repo", repo, "--label", "bill-triage",
         "--search", title, "--state", "open", "--json", "number,title", "--limit", "5"],
        capture_output=True, text=True, check=True,
    )
    issues = json.loads(result.stdout)
    match = next((i for i in issues if i["title"] == title), None)

    if match:
        subprocess.run(
            ["gh", "issue", "edit", str(match["number"]), "--repo", repo, "--body-file", "-"],
            input=body, text=True, check=True,
        )
        return match["number"], "updated"
    else:
        result = subprocess.run(
            ["gh", "issue", "create", "--repo", repo, "--title", title,
             "--label", "bill-triage", "--body-file", "-"],
            input=body, text=True, capture_output=True, check=True,
        )
        url = result.stdout.strip()
        num = int(url.rstrip("/").split("/")[-1])
        return num, "created"


def write_scores(supabase, scored, dry_run):
    now = datetime.now(timezone.utc).isoformat()
    states = set()
    for bill, result in scored:
        if not dry_run:
            save_triage(supabase, bill["bill_id"], result, now)
            states.add(bill["state"])
    return states


def update_issues(supabase, repo, states):
    print(f"\nUpdating GitHub issues for {len(states)} states...")
    for state in sorted(states):
        try:
            body, high, med, low = build_issue_body(supabase, state)
            num, action = upsert_issue(repo, state, body)
            print(f"  [{state}] {action} #{num} (high: {high}, med: {med}, low: {low})")
        except Exception as e:
            print(f"  [{state}] ERROR: {e}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, help="Max bills to score")
    parser.add_argument("--state", help="Only this state's bills (two-letter code)")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--repo", default="PolicyEngine/state-legislative-tracker")
    parser.add_argument("--skip-issues", action="store_true", help="Only score, skip GitHub issue updates")
    parser.add_argument("--no-text", action="store_true", help="Score from title and summary only")
    parser.add_argument("--propose", metavar="FILE", help="Score and write proposals to FILE; save nothing")
    parser.add_argument("--apply", metavar="FILE", help="Save the (approved, possibly edited) proposals in FILE")
    parser.add_argument(
        "--via",
        choices=["api", "claude-code"],
        default="api",
        help="api (ANTHROPIC_API_KEY) or claude-code (the local Claude Code login, e.g. Claude Max)",
    )
    parser.add_argument(
        "--rescore-v1",
        action="store_true",
        help=(
            "Score with triage v2 the bills v1 scored whose sessions run into "
            f"{RESCORE_MIN_SESSION_YEAR} or later; --limit caps how many"
        ),
    )
    parser.add_argument(
        "--retriage-changed",
        action="store_true",
        help=(
            "Rescore scored bills whose text link changed since they were triaged "
            f"(a new version); --limit caps the texts fetched (default {RETRIAGE_MAX_FETCHES})"
        ),
    )
    args = parser.parse_args()

    needs_key = not args.apply and args.via == "api"
    needed = ["SUPABASE_URL", "SUPABASE_KEY"] + (["ANTHROPIC_API_KEY"] if needs_key else [])
    for var in needed:
        if not os.environ.get(var):
            print(f"Error: {var} not set")
            return 1

    supabase = create_client(os.environ["SUPABASE_URL"], os.environ["SUPABASE_KEY"])
    state = args.state.upper() if args.state else None

    if args.apply:
        proposals = json.loads(open(args.apply).read())
        scored = [(p["bill"], p["result"]) for p in proposals if not p.get("skip")]
        states = write_scores(supabase, scored, dry_run=False)
        print(f"Saved {len(scored)} approved scores")
        if not args.skip_issues and states:
            update_issues(supabase, args.repo, states)
        return 0

    client = (
        ClaudeCodeClient()
        if args.via == "claude-code"
        else Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])
    )
    texts = {}
    if args.retriage_changed:
        changed, moved, failed = fetch_changed_bills(
            supabase, max_fetches=args.limit or RETRIAGE_MAX_FETCHES, state=state
        )
        bills = [bill for bill, _ in changed]
        texts = {bill["bill_id"]: text for bill, text in changed}
        print(f"Found {len(bills)} bills with a new text version since triage")
        if moved:
            print(f"{len(moved)} bills have a new link to the same text; recording the link")
            if not (args.dry_run or args.propose):
                for bill in moved:
                    record_text_url(supabase, bill)
        if failed:
            print(
                f"{len(failed)} new texts could not be read; each link is tried on "
                f"{RETRIAGE_FETCH_TRIES} runs, then every {RETRIAGE_RETRY_DAYS} days "
                "until it is read or changes"
            )
            if not (args.dry_run or args.propose):
                for bill in failed:
                    record_fetch_failure(supabase, bill)
    elif args.rescore_v1:
        bills = fetch_v1_scored_bills(supabase, limit=args.limit, state=state)
        print(
            f"Found {len(bills)} bills scored by triage v1 in sessions running into "
            f"{RESCORE_MIN_SESSION_YEAR} or later"
        )
    else:
        bills = fetch_unscored_bills(supabase, limit=args.limit, state=state)
        print(f"Found {len(bills)} unscored bills")

    if not bills:
        print("Nothing to triage.")
        return 0

    # Every processed bill in these states, for the companion check.
    pool = {s: state_bills(supabase, s) for s in sorted({b["state"] for b in bills})}
    scored, errors = score_bills(
        client, bills, read_text=not args.no_text, texts=texts, pool=pool
    )
    print(f"\nScored: {len(scored)}, Errors: {errors}")

    if args.propose:
        with open(args.propose, "w") as f:
            json.dump([{"bill": b, "result": r} for b, r in scored], f, indent=1, default=str)
        print(f"Wrote {len(scored)} proposals to {args.propose}; nothing saved")
        return 0

    states = write_scores(supabase, scored, args.dry_run)
    if args.dry_run or args.skip_issues or not states:
        return 0
    update_issues(supabase, args.repo, states)
    return 0


if __name__ == "__main__":
    sys.exit(main())
