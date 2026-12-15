#!/usr/bin/env python3
"""Pick the bills a headless /encode-bill run encodes today (p452), and
record what each run did.

A bill qualifies when triage v2 put it in the encode-automatically band
(triage_core.triage_band: modelability 80+), its session runs into
AUTO_ENCODE_MIN_SESSION_YEAR or later (2027: sessions that ended in 2026 are
not encoded automatically, while Virginia's 2026-2027 term and New Jersey's
2026-2027 session count, since they continue in 2027), it is a state bill
(federal bills are too large for the runner), its status isn't vetoed, dead
or failed, it has no research row and no open review PR, and its encoding
has not failed AUTO_ENCODE_MAX_ATTEMPTS times or within the last
AUTO_ENCODE_RETRY_DAYS.
Bills that qualify go highest priority first, up to the daily cap.

One exception to "no research row": a bill whose last run failed after it
wrote its research row, which stays in_review with no review PR. That bill
is orphaned, not encoded, so it goes through the retry rules like any failed
bill, and the retry overwrites the row. A row a person made by hand (the
bill's last run didn't fail) still counts as encoded.

Rows that share a research ID are copies of one bill, which LegiScan and
Open States each inserted ("A1185" in "2026-2027 Regular Session", "A 1185"
in "222"). The bill is encoded once: at most one copy is picked, and its
retries follow the copies' history taken together (shared_history), so a
copy can't be encoded after another copy's PR or retried more often than
one row would be.

A manual run on one named bill (--bill) skips the session, triage-version
and dead-or-vetoed checks, so it can encode a bill the queue would not.
--bill takes "ST NUMBER" ("GA HB 12"), "ST NUMBER YEAR" ("GA HB 12 2027",
YEAR one of the session's years) or a numeric bill_id. When more than one
session has the bill under different research IDs, it lists them and exits
2.

Usage:
    python scripts/select_for_encoding.py --cap 3 --github-output \\
        --records-dir encode-in                                    # the workflow
    python scripts/select_for_encoding.py --cap 3                  # print the picks
    python scripts/select_for_encoding.py --record --bill-id 123 \\
        --outcome-file encode-out/result.json --run-url URL        # after a run

--records-dir writes each picked bill's processed_bills row to
{dir}/{bill_id}.json, for the encode and publish jobs, and the bill's text to
{dir}/{bill_id}.txt for the model. The text is read from bill_text_url the
way triage reads it (triage_core.fetch_bill_text, every page of a PDF), so a
legislature's site that is slow, down or refusing the model's fetches when
the model runs doesn't leave it without the bill. When the text can't be
read, there is no .txt and the model fetches the bill itself.

The record step reads the result scripts/publish_encoding.py writes:
{"outcome": "pr_opened" | "structural" | "not_modelable" | "error" |
 "not_run", "pr_url": "...", ...}. not_run (the encode step never started,
so a setup failure) records nothing and uses up no attempt. Anything else
that isn't a final outcome, a missing file included, counts as failed.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import textwrap
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from bill_identity import (  # noqa: E402
    is_encoded,
    normalize_bill_number,
    research_id,
    research_id_key,
    session_end_year,
    session_years,
)
from refresh_bill_status import STAGE_LABELS  # noqa: E402
from triage_core import (  # noqa: E402
    AUTO_ENCODE_MIN_MODELABILITY,
    current_priority,
    fetch_bill_text,
    triage_band,
)

MIN_SESSION_YEAR = int(os.environ.get("AUTO_ENCODE_MIN_SESSION_YEAR", "2027"))
MAX_ATTEMPTS = int(os.environ.get("AUTO_ENCODE_MAX_ATTEMPTS", "2"))
RETRY_DAYS = int(os.environ.get("AUTO_ENCODE_RETRY_DAYS", "7"))
# Outcomes after which a bill is never picked again: a PR exists, or the
# encoding found it needs new code.
FINAL_OUTCOMES = {"pr_opened", "structural", "not_modelable"}
# Results that record nothing: the encode step never started, or a run that
# was told to write nothing.
UNRECORDED_OUTCOMES = {"not_run", "no_writes"}
# Statuses of a bill that can't pass: the status refresh's vetoed and dead
# labels, and the LegiScan rows' "Failed".
TERMINAL_STATUSES = {STAGE_LABELS["vetoed"].lower(), STAGE_LABELS["dead"].lower(), "failed"}
BASE_COLUMNS = "bill_id, state, bill_number, session_name, title, confidence_score"
COLUMNS = (
    BASE_COLUMNS + ", status, priority_score, priority_signals, triage_version, "
    "introduced_date, auto_encode_status, auto_encode_attempts, auto_encode_attempted_at"
)
PAGE = 1000
DEFAULT_OUTCOME_FILE = "encode-out/result.json"
TEXT_TRIES = 2
TEXT_RETRY_SECONDS = 10
# The saved text's line width. The text comes back as one line (pdf_to_text
# and html_to_text collapse whitespace), and Claude Code's Read pages a file
# by lines: it refuses a file over its token limit, so one long line could
# never be read in parts.
TEXT_LINE_WIDTH = 100


class MissingColumns(RuntimeError):
    pass


class AmbiguousBill(ValueError):
    """--bill names a bill that more than one session has."""

    def __init__(self, matches):
        self.matches = matches
        super().__init__(f"{len(matches)} bills match")


def is_missing_column(error) -> bool:
    """Whether a Supabase error says a column doesn't exist: PostgREST's
    PGRST204, Postgres's 42703, or the message itself."""
    text = str(error)
    return (
        "PGRST204" in text
        or "42703" in text
        or re.search(r"column \S+ does not exist", text) is not None
    )


def read_rows(supabase, allow_base_columns=False):
    """Every unskipped bill with modelability 80+, all pages. Before
    migrations 011 and 012 are applied it raises MissingColumns, unless
    allow_base_columns (a manual run on one named bill): then the bills come
    without priority or auto-encode history."""
    try:
        rows = _read(supabase, COLUMNS)
    except MissingColumns:
        if not allow_base_columns:
            raise
        print("Warning: migrations 011/012 not applied; reading v1 scores only")
        return _read(supabase, BASE_COLUMNS)
    # Priority as of today (the stored signals with the current stage and
    # any companion among these bills), as the state issues show it; it
    # orders the picks.
    by_state = defaultdict(list)
    for b in rows:
        by_state[b.get("state")].append(b)
    for b in rows:
        b["priority_score"] = current_priority(b, by_state[b.get("state")])
    return rows


def _read(supabase, columns):
    rows, offset = [], 0
    try:
        while True:
            data = (
                supabase.table("processed_bills")
                .select(columns)
                .gte("confidence_score", AUTO_ENCODE_MIN_MODELABILITY)
                .is_("skipped_reason", "null")
                .order("bill_id")
                .range(offset, offset + PAGE - 1)
                .execute()
                .data
            )
            rows.extend(data)
            if len(data) < PAGE:
                return rows
            offset += PAGE
    except Exception as e:
        if is_missing_column(e):
            raise MissingColumns(
                "processed_bills lacks the triage v2 or auto-encode columns: apply "
                "scripts/sql/011_add_triage_v2_fields.sql and 012_add_auto_encode_fields.sql"
            ) from e
        raise


def read_research(supabase):
    """The research rows for bills, as two maps to their status: by the
    bill_id a row names (legiscan_bill_id) and by research ID."""
    rows = (
        supabase.table("research")
        .select("id, legiscan_bill_id, status")
        .eq("type", "bill")
        .execute()
        .data
    )
    by_bill_id = {r["legiscan_bill_id"]: r.get("status") for r in rows if r.get("legiscan_bill_id")}
    by_rid = {r["id"]: r.get("status") for r in rows}
    return by_bill_id, by_rid


def open_review_branches(repo: str) -> set[str]:
    out = subprocess.run(
        [
            "gh", "pr", "list", "--repo", repo, "--state", "open", "--label",
            "bill-review", "--json", "headRefName", "--limit", "500",
        ],
        capture_output=True, text=True, check=True,
    )
    return {pr["headRefName"] for pr in json.loads(out.stdout)}


def _parse_time(value):
    if not value:
        return None
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def review_pr_open(rid, branches) -> bool:
    """Whether an open review PR's branch is bill/{rid}, compared without
    leading zeros in the bill number, as is_encoded compares research IDs."""
    key = research_id_key(rid)
    return any(
        b.startswith("bill/") and research_id_key(b[len("bill/"):]) == key for b in branches
    )


def research_status(bill, encoded_ids, encoded_rids):
    """Status of the research row that matches the bill, or None. A row
    that names the bill's ID wins; otherwise the row whose research ID
    matches, without leading zeros."""
    if bill.get("bill_id") in encoded_ids:
        return encoded_ids[bill["bill_id"]]
    key = research_id_key(research_id(bill["state"], bill["bill_number"], bill.get("session_name")))
    for rid, status in encoded_rids.items():
        if research_id_key(rid) == key:
            return status
    return None


def bill_key(bill) -> str:
    """The bill's research ID without leading zeros: rows that share it are
    copies of one bill."""
    return research_id_key(research_id(bill["state"], bill["bill_number"], bill.get("session_name")))


def shared_history(copies) -> dict:
    """The auto-encode history of a bill with several rows: a final outcome
    any copy recorded, otherwise failed when any copy failed; the copies'
    attempts added up; the latest attempt."""
    statuses = [c.get("auto_encode_status") for c in copies]
    final = next((s for s in statuses if s in FINAL_OUTCOMES), None)
    times = [t for t in (_parse_time(c.get("auto_encode_attempted_at")) for c in copies) if t]
    return {
        "auto_encode_status": final or ("failed" if "failed" in statuses else None),
        "auto_encode_attempts": sum(c.get("auto_encode_attempts") or 0 for c in copies),
        "auto_encode_attempted_at": max(times).isoformat() if times else None,
    }


def why_skipped(bill, encoded_ids, encoded_rids, branches, now, strict=True, history=None) -> str | None:
    """None when the bill should be encoded, else the reason it isn't.
    encoded_ids and encoded_rids map research rows to their status (see
    read_research). strict=False (a manual run on one named bill) skips the
    session, triage-version and dead-or-vetoed checks. history holds the
    auto-encode fields the retry rules read, when they aren't the bill's own
    (shared_history, for a bill with copies)."""
    if bill.get("state") == "US":
        return "federal"
    if strict:
        if (bill.get("status") or "").strip().lower() in TERMINAL_STATUSES:
            return "dead or vetoed"
        year = session_end_year(bill.get("session_name"), bill["state"])
        if year is None or year < MIN_SESSION_YEAR:
            return f"session ended before {MIN_SESSION_YEAR}"
        if not bill.get("triage_version"):
            return "not scored by triage v2"
    if triage_band(bill["confidence_score"], bill.get("priority_score")) != "auto_encode":
        return "below the band"
    rid = research_id(bill["state"], bill["bill_number"], bill.get("session_name"))
    pr_open = review_pr_open(rid, branches)
    history = history or bill
    status = history.get("auto_encode_status")
    orphaned = False
    if is_encoded(bill, encoded_ids, encoded_rids):
        # A failed run that wrote its research row and opened no PR left
        # the row in review: retry it rather than count it as encoded.
        orphaned = (
            status == "failed"
            and research_status(bill, encoded_ids, encoded_rids) == "in_review"
            and not pr_open
        )
        if not orphaned:
            return "already encoded"
    if pr_open:
        return "review PR open"
    if status in FINAL_OUTCOMES:
        return f"already {status}"
    if status == "failed":
        if (history.get("auto_encode_attempts") or 0) >= MAX_ATTEMPTS:
            return "orphaned in review, failed too often" if orphaned else "failed too often"
        last = _parse_time(history.get("auto_encode_attempted_at"))
        if last and now - last < timedelta(days=RETRY_DAYS):
            return "failed recently"
    return None


SAME_BILL = "another copy of the same bill"


def _pick_order(bill):
    return (
        -(bill.get("priority_score") or 0),
        -bill["confidence_score"],
        str(bill.get("introduced_date") or "9999"),
        bill["bill_id"],
    )


def queue(rows, encoded_ids, encoded_rids, branches, now, strict=True):
    """Each row with the reason it isn't encoded (None when it is), highest
    priority first. A bill with copies (bill_key) is judged by the copies'
    shared history, and only its first copy that qualifies is picked."""
    copies = defaultdict(list)
    for b in rows:
        copies[bill_key(b)].append(b)
    ranked, taken = [], set()
    for b in sorted(rows, key=_pick_order):
        key = bill_key(b)
        history = shared_history(copies[key]) if len(copies[key]) > 1 else None
        reason = why_skipped(b, encoded_ids, encoded_rids, branches, now, strict, history)
        if reason is None and key in taken:
            reason = SAME_BILL
        if reason is None:
            taken.add(key)
        ranked.append((b, reason))
    return ranked


def pick(rows, encoded_ids, encoded_rids, branches, now, cap, strict=True):
    ranked = queue(rows, encoded_ids, encoded_rids, branches, now, strict)
    return [b for b, reason in ranked if reason is None][:cap]


def parse_bill_arg(value):
    """(bill_id, state, number, year) from --bill: a numeric bill_id, or
    "ST NUMBER" with an optional session YEAR at the end. A last word of four
    digits is a year only when the rest of the number still has a digit, so
    "GA HB 2027" is bill HB 2027 and "GA HB 12 2027" is HB 12 in 2027."""
    value = (value or "").strip()
    if value.isdigit():
        return int(value), None, None, None
    words = value.split()
    if len(words) < 2:
        raise ValueError(f'--bill must be "ST NUMBER", "ST NUMBER YEAR" or a bill_id, not {value!r}')
    state, rest, year = words[0].upper(), words[1:], None
    if len(rest) > 1 and re.fullmatch(r"(19|20)\d{2}", rest[-1]) and re.search(r"\d", "".join(rest[:-1])):
        year = int(rest[-1])
        rest = rest[:-1]
    return None, state, "".join(rest), year


def match_bill(rows, value):
    """The rows --bill names. Raises AmbiguousBill when it matches bills
    from more than one session under different research IDs; copies of one
    bill are one bill, which pick takes once."""
    bill_id, state, number, year = parse_bill_arg(value)
    if bill_id is not None:
        return [b for b in rows if b["bill_id"] == bill_id]
    number = normalize_bill_number(number)
    matches = [
        b for b in rows
        if b["state"] == state and normalize_bill_number(b["bill_number"]) == number
    ]
    if year is not None:
        matches = [b for b in matches if year in session_years(b.get("session_name"), state)]
    if len({bill_key(b) for b in matches}) > 1:
        raise AmbiguousBill(matches)
    return matches


def matrix_entry(bill):
    return {
        "bill_id": bill["bill_id"],
        "state": bill["state"],
        "bill_number": bill["bill_number"],
        "session_name": bill.get("session_name"),
        "research_id": research_id(bill["state"], bill["bill_number"], bill.get("session_name")),
        "priority": bill.get("priority_score"),
        "modelability": bill["confidence_score"],
    }


def _read_whole_text(url):
    return fetch_bill_text(url, max_pdf_chars=None)


def write_bill_text(row, out: Path, now, fetch=None, tries=TEXT_TRIES, wait=TEXT_RETRY_SECONDS):
    """The bill's text from its bill_text_url, to {out}/{bill_id}.txt under
    a short header (where it came from, when, whether it is complete),
    wrapped at TEXT_LINE_WIDTH characters so the model can read it in parts.
    Returns the path, or None when there is no URL or no try read it."""
    url = row.get("bill_text_url")
    label = f"{row.get('state')} {row.get('bill_number')}"
    if not url:
        print(f"  {label}: no bill_text_url, so no bill text for the model")
        return None
    fetch = fetch or _read_whole_text
    text = None
    for attempt in range(tries):
        if attempt:
            time.sleep(wait)
        text = fetch(url)
        if text:
            break
    if not text:
        print(f"  {label}: couldn't read the bill text at {url}; the model will fetch it")
        return None
    complete = "yes" if text.get("complete") else (
        "no: the download or the PDF's pages stopped early, so this is an excerpt"
    )
    # A word longer than the width (a URL, say) keeps its own line, whole.
    body = "\n".join(
        textwrap.wrap(text["text"], TEXT_LINE_WIDTH, break_long_words=False, break_on_hyphens=False)
    )
    path = out / f"{int(row['bill_id'])}.txt"
    path.write_text(
        f"Source: {url}\n"
        f"Read: {now.isoformat(timespec='seconds')} by the auto-encode select job\n"
        f"Complete: {complete}\n\n{body}\n"
    )
    print(f"  {label}: saved {len(text['text'])} characters of bill text from {url}")
    return path


def write_records(supabase, bills, records_dir, now=None, fetch_text=None):
    """Each bill's full processed_bills row, to {records_dir}/{bill_id}.json:
    the encode job reads which session the bill is in, and the publish job
    copies its intake fields onto the research row. Also each bill's text,
    to {records_dir}/{bill_id}.txt when it can be read (write_bill_text)."""
    out = Path(records_dir)
    out.mkdir(parents=True, exist_ok=True)
    now = now or datetime.now(timezone.utc)
    paths = []
    for b in bills:
        rows = supabase.table("processed_bills").select("*").eq("bill_id", b["bill_id"]).execute().data
        if not rows:
            raise RuntimeError(f"processed_bills has no row for bill_id {b['bill_id']}")
        path = out / f"{int(b['bill_id'])}.json"
        path.write_text(json.dumps(rows[0], indent=2, default=str))
        paths.append(path)
        write_bill_text(rows[0], out, now, fetch=fetch_text)
    return paths


def record(supabase, bill_id, outcome_file, run_url, now):
    """Write what a run did. not_run and no_writes write nothing; a final
    outcome is recorded as itself; anything else (an error, "ready" from a
    publish that didn't finish, a missing or unreadable file) is failed."""
    try:
        outcome = json.loads(Path(outcome_file).read_text())
        status = outcome.get("outcome")
    except Exception:
        outcome, status = {}, None
    if status in UNRECORDED_OUTCOMES:
        return status
    if status not in FINAL_OUTCOMES:
        status = "failed"
    table = supabase.table("processed_bills")
    attempts = (
        table.select("auto_encode_attempts").eq("bill_id", bill_id).execute().data or [{}]
    )[0].get("auto_encode_attempts") or 0
    update = {
        "auto_encode_status": status,
        "auto_encode_attempts": attempts + 1,
        "auto_encode_attempted_at": now.isoformat(),
        "auto_encode_run_url": run_url,
    }
    if outcome.get("pr_url"):
        update["auto_encode_pr_url"] = outcome["pr_url"]
    supabase.table("processed_bills").update(update).eq("bill_id", bill_id).execute()
    return status


def main(argv=None, supabase=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--cap", type=int, default=int(os.environ.get("AUTO_ENCODE_DAILY_CAP", "3")))
    parser.add_argument(
        "--bill",
        help='One bill instead of the queue: "GA HB 12", "GA HB 12 2027" (a session year) or a bill_id',
    )
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", "PolicyEngine/state-legislative-tracker"))
    parser.add_argument("--github-output", action="store_true", help="Write matrix= and count= to $GITHUB_OUTPUT")
    parser.add_argument("--records-dir", help="Write each picked bill's processed_bills row here as {bill_id}.json")
    parser.add_argument("--record", action="store_true", help="Record one run's outcome")
    parser.add_argument("--bill-id", type=int)
    parser.add_argument("--outcome-file", default=DEFAULT_OUTCOME_FILE)
    parser.add_argument("--run-url", default="")
    args = parser.parse_args(argv)

    if supabase is None:
        from supabase import create_client

        supabase = create_client(os.environ["SUPABASE_URL"], os.environ["SUPABASE_KEY"])
    now = datetime.now(timezone.utc)

    if args.record:
        status = record(supabase, args.bill_id, args.outcome_file, args.run_url, now)
        if status in UNRECORDED_OUTCOMES:
            print(f"Bill {args.bill_id}: {status}, nothing recorded")
            return 0
        print(f"Recorded bill {args.bill_id}: {status}")
        return 0 if status != "failed" else 1

    rows = read_rows(supabase, allow_base_columns=bool(args.bill))
    encoded_ids, encoded_rids = read_research(supabase)
    branches = open_review_branches(args.repo)

    if args.bill:
        try:
            rows = match_bill(rows, args.bill)
        except AmbiguousBill as e:
            print(f"{args.bill!r} matches bills from more than one session; name one by year or bill_id:")
            for b in e.matches:
                print(f"  bill_id {b['bill_id']}: {b['state']} {b['bill_number']}, session {b.get('session_name')}")
            return 2
        except ValueError as e:
            print(f"Error: {e}")
            return 2
        if not rows:
            print(f"No bill at modelability {AUTO_ENCODE_MIN_MODELABILITY}+ matches {args.bill!r}")
    ranked = queue(rows, encoded_ids, encoded_rids, branches, now, strict=not args.bill)
    picked = [b for b, reason in ranked if reason is None][: args.cap]
    entries = [matrix_entry(b) for b in picked]

    reasons = {}
    for _, reason in ranked:
        if reason:
            reasons[reason] = reasons.get(reason, 0) + 1
    print(f"{len(rows)} bills at modelability {AUTO_ENCODE_MIN_MODELABILITY}+; picked {len(entries)} (cap {args.cap})")
    for reason, n in sorted(reasons.items()):
        print(f"  skipped, {reason}: {n}")
    for e in entries:
        print(f"  -> {e['state']} {e['bill_number']} ({e['research_id']}), priority {e['priority']}, modelability {e['modelability']}")

    if args.records_dir:
        write_records(supabase, picked, args.records_dir, now)
    if args.github_output:
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            f.write(f"matrix={json.dumps(entries)}\n")
            f.write(f"count={len(entries)}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
