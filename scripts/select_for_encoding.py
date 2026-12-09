#!/usr/bin/env python3
"""Pick the bills a headless /encode-bill run encodes today (p452), and
record what each run did.

A bill qualifies when triage v2 put it in the encode-automatically band
(triage_core.triage_band: modelability 80+), its session runs into
AUTO_ENCODE_MIN_SESSION_YEAR or later (2027: sessions that ended in 2026 are
not encoded automatically, while Virginia's 2026-2027 term and New Jersey's
2026-2027 session count, since they continue in 2027), it is a state bill (federal bills are too large
for the runner), it has no research row, no open review PR, and it has not
failed AUTO_ENCODE_MAX_ATTEMPTS times or within the last
AUTO_ENCODE_RETRY_DAYS. A manual run on one named bill (--bill) skips the
session and triage-version checks. Bills that qualify go highest priority first, up to
the daily cap.

Usage:
    python scripts/select_for_encoding.py --cap 3 --github-output   # the workflow's matrix
    python scripts/select_for_encoding.py --cap 3                   # print the picks
    python scripts/select_for_encoding.py --record --bill-id 123 \\
        --outcome-file /tmp/encode-bill-outcome.json --run-url URL  # after a run

The record step reads the outcome file /encode-bill --ci writes:
{"outcome": "pr_opened" | "structural" | "not_modelable" | "error",
 "research_id": "...", "pr_url": "..."}; no file means the run failed.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from bill_identity import is_encoded, research_id, session_end_year  # noqa: E402
from triage_core import AUTO_ENCODE_MIN_MODELABILITY, current_priority, triage_band  # noqa: E402

MIN_SESSION_YEAR = int(os.environ.get("AUTO_ENCODE_MIN_SESSION_YEAR", "2027"))
MAX_ATTEMPTS = int(os.environ.get("AUTO_ENCODE_MAX_ATTEMPTS", "2"))
RETRY_DAYS = int(os.environ.get("AUTO_ENCODE_RETRY_DAYS", "7"))
# Outcomes after which a bill is never picked again: a PR exists, or the
# encoding found it needs new code.
FINAL_OUTCOMES = {"pr_opened", "structural", "not_modelable"}
BASE_COLUMNS = "bill_id, state, bill_number, session_name, title, confidence_score"
COLUMNS = (
    BASE_COLUMNS + ", status, priority_score, priority_signals, triage_version, "
    "introduced_date, auto_encode_status, auto_encode_attempts, auto_encode_attempted_at"
)
PAGE = 1000


class MissingColumns(RuntimeError):
    pass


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
    # Priority as of today (the stored signals with the current stage), as
    # the state issues show it; it orders the picks.
    for b in rows:
        b["priority_score"] = current_priority(b)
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
        if "column" in str(e) or "PGRST" in str(e):
            raise MissingColumns(
                "processed_bills lacks the triage v2 or auto-encode columns: apply "
                "scripts/sql/011_add_triage_v2_fields.sql and 012_add_auto_encode_fields.sql"
            ) from e
        raise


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


def why_skipped(bill, encoded_ids, encoded_rids, branches, now, strict=True) -> str | None:
    """None when the bill should be encoded, else the reason it isn't.
    strict=False (a manual run on one named bill) skips the session and
    triage-version checks."""
    if bill.get("state") == "US":
        return "federal"
    if strict:
        year = session_end_year(bill.get("session_name"), bill["state"])
        if year is None or year < MIN_SESSION_YEAR:
            return f"session ended before {MIN_SESSION_YEAR}"
        if not bill.get("triage_version"):
            return "not scored by triage v2"
    if triage_band(bill["confidence_score"], bill.get("priority_score")) != "auto_encode":
        return "below the band"
    if is_encoded(bill, encoded_ids, encoded_rids):
        return "already encoded"
    rid = research_id(bill["state"], bill["bill_number"], bill.get("session_name"))
    if f"bill/{rid}" in branches:
        return "review PR open"
    status = bill.get("auto_encode_status")
    if status in FINAL_OUTCOMES:
        return f"already {status}"
    if status == "failed":
        if (bill.get("auto_encode_attempts") or 0) >= MAX_ATTEMPTS:
            return "failed too often"
        last = _parse_time(bill.get("auto_encode_attempted_at"))
        if last and now - last < timedelta(days=RETRY_DAYS):
            return "failed recently"
    return None


def pick(rows, encoded_ids, encoded_rids, branches, now, cap, strict=True):
    picked = [
        b
        for b in rows
        if why_skipped(b, encoded_ids, encoded_rids, branches, now, strict) is None
    ]
    picked.sort(
        key=lambda b: (
            -(b.get("priority_score") or 0),
            -b["confidence_score"],
            str(b.get("introduced_date") or "9999"),
            b["bill_id"],
        )
    )
    return picked[:cap]


def matrix_entry(bill):
    return {
        "bill_id": bill["bill_id"],
        "state": bill["state"],
        "bill_number": bill["bill_number"],
        "research_id": research_id(bill["state"], bill["bill_number"], bill.get("session_name")),
        "priority": bill.get("priority_score"),
        "modelability": bill["confidence_score"],
    }


def record(supabase, bill_id, outcome_file, run_url, now):
    """Write what a run did. Missing or unreadable outcome = failed."""
    try:
        outcome = json.loads(Path(outcome_file).read_text())
        status = outcome.get("outcome")
    except Exception:
        outcome, status = {}, None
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


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--cap", type=int, default=int(os.environ.get("AUTO_ENCODE_DAILY_CAP", "3")))
    parser.add_argument("--bill", help='One bill instead of the queue, e.g. "GA HB 12"')
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", "PolicyEngine/state-legislative-tracker"))
    parser.add_argument("--github-output", action="store_true", help="Write matrix= and count= to $GITHUB_OUTPUT")
    parser.add_argument("--record", action="store_true", help="Record one run's outcome")
    parser.add_argument("--bill-id", type=int)
    parser.add_argument("--outcome-file", default="/tmp/encode-bill-outcome.json")
    parser.add_argument("--run-url", default="")
    args = parser.parse_args()

    from supabase import create_client

    supabase = create_client(os.environ["SUPABASE_URL"], os.environ["SUPABASE_KEY"])
    now = datetime.now(timezone.utc)

    if args.record:
        status = record(supabase, args.bill_id, args.outcome_file, args.run_url, now)
        print(f"Recorded bill {args.bill_id}: {status}")
        return 0 if status != "failed" else 1

    rows = read_rows(supabase, allow_base_columns=bool(args.bill))
    research = supabase.table("research").select("id, legiscan_bill_id").eq("type", "bill").execute().data
    encoded_ids = {r["legiscan_bill_id"] for r in research if r.get("legiscan_bill_id")}
    encoded_rids = {r["id"] for r in research}
    branches = open_review_branches(args.repo)

    if args.bill:
        state, _, number = args.bill.partition(" ")
        rows = [
            b for b in rows
            if b["state"] == state.upper()
            and b["bill_number"].replace(" ", "").upper() == number.replace(" ", "").upper()
        ]
    strict = not args.bill
    picked = pick(rows, encoded_ids, encoded_rids, branches, now, args.cap, strict)
    entries = [matrix_entry(b) for b in picked]

    reasons = {}
    for b in rows:
        reason = why_skipped(b, encoded_ids, encoded_rids, branches, now, strict)
        if reason:
            reasons[reason] = reasons.get(reason, 0) + 1
    print(f"{len(rows)} bills at modelability {AUTO_ENCODE_MIN_MODELABILITY}+; picked {len(entries)} (cap {args.cap})")
    for reason, n in sorted(reasons.items()):
        print(f"  skipped, {reason}: {n}")
    for e in entries:
        print(f"  -> {e['state']} {e['bill_number']} ({e['research_id']}), priority {e['priority']}, modelability {e['modelability']}")

    if args.github_output:
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            f.write(f"matrix={json.dumps(entries)}\n")
            f.write(f"count={len(entries)}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
