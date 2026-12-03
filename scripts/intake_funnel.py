#!/usr/bin/env python3
"""The bill intake funnel by session: imported -> triaged (by band) ->
auto-encoded (by outcome) -> analyzed -> published, and the days from a
bill's introduction to its approval. Read only.

Columns from migrations 009-012 count when present; before then the
funnel shows what the older columns allow.

Usage:
    python scripts/intake_funnel.py                 # markdown to stdout
    python scripts/intake_funnel.py --since 2027    # sessions starting 2027 or later
"""

from __future__ import annotations

import argparse
import os
import statistics
import sys
from collections import Counter, defaultdict
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from bill_identity import is_encoded, research_id, session_start_year  # noqa: E402
from triage_core import current_priority, triage_band  # noqa: E402

PAGE = 1000
BILL_COLUMN_SETS = (
    "bill_id, state, bill_number, session_name, title, status, confidence_score, "
    "skipped_reason, priority_score, priority_signals, introduced_date, auto_encode_status",
    "bill_id, state, bill_number, session_name, confidence_score, skipped_reason, "
    "priority_score, introduced_date, auto_encode_status",
    "bill_id, state, bill_number, session_name, confidence_score, skipped_reason, "
    "introduced_date",
    "bill_id, state, bill_number, session_name, confidence_score, skipped_reason",
)
RESEARCH_COLUMN_SETS = (
    "id, state, status, legiscan_bill_id, approved_at",
    "id, state, status, legiscan_bill_id",
)


def read_all(supabase, table, column_sets, filters=None):
    """Every row, all pages, with the newest column set the table has."""
    for columns in column_sets:
        try:
            rows, offset = [], 0
            while True:
                query = supabase.table(table).select(columns)
                for key, value in (filters or {}).items():
                    query = query.eq(key, value)
                data = query.order("id" if table == "research" else "bill_id").range(
                    offset, offset + PAGE - 1
                ).execute().data
                rows.extend(data)
                if len(data) < PAGE:
                    return rows
                offset += PAGE
        except Exception as e:
            if "column" not in str(e) and "PGRST" not in str(e):
                raise
    raise RuntimeError(f"could not read {table}")


def _day(value):
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def funnel(bills, research, since=None):
    """Counts by session start year."""
    by_rid = {r["id"]: r for r in research}
    by_bill_id = {r["legiscan_bill_id"]: r for r in research if r.get("legiscan_bill_id")}
    encoded_ids, encoded_rids = set(by_bill_id), set(by_rid)
    out = defaultdict(lambda: {"bands": Counter(), "auto": Counter(), "days": []})
    for b in bills:
        year = session_start_year(b.get("session_name"), b["state"])
        if since and (year is None or year < since):
            continue
        row = out[year]
        row["imported"] = row.get("imported", 0) + 1
        score = b.get("confidence_score") or 0
        if score > 0 or b.get("skipped_reason"):
            row["triaged"] = row.get("triaged", 0) + 1
            row["bands"][triage_band(score, b.get("priority_score"))] += 1
        if b.get("auto_encode_status"):
            row["auto"][b["auto_encode_status"]] += 1
        if is_encoded(b, encoded_ids, encoded_rids):
            row["analyzed"] = row.get("analyzed", 0) + 1
            r = by_bill_id.get(b["bill_id"]) or by_rid.get(
                research_id(b["state"], b["bill_number"], b.get("session_name"))
            )
            if r and r.get("status") == "published":
                row["published"] = row.get("published", 0) + 1
                start, end = _day(b.get("introduced_date")), _day(r.get("approved_at"))
                if start and end and end >= start:
                    row["days"].append((end - start).days)
    return out


def markdown(counts) -> str:
    lines = [
        "| Session | Imported | Triaged | Encode auto | Needs a person | Hold | Not modelable | Auto: PR | Auto: structural | Auto: failed | Analyzed | Published | Median days filed→approved |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for year in sorted(counts, key=lambda y: (y is None, y or 0), reverse=True):
        r = counts[year]
        days = statistics.median(r["days"]) if r["days"] else None
        lines.append(
            f"| {year or 'unknown'} | {r.get('imported', 0)} | {r.get('triaged', 0)} | "
            f"{r['bands']['auto_encode']} | {r['bands']['review']} | {r['bands']['hold']} | "
            f"{r['bands']['not_modelable']} | {r['auto']['pr_opened']} | "
            f"{r['auto']['structural'] + r['auto']['not_modelable']} | {r['auto']['failed']} | "
            f"{r.get('analyzed', 0)} | {r.get('published', 0)} | "
            f"{'—' if days is None else f'{days:g}'} |"
        )
    return "\n".join(lines) + "\n"


def with_current_priority(bills):
    """Priority as of today, as the state issues compute it: the stored
    signals with each bill's current stage and any companion among the
    state's bills. Bills without stored signals keep their stored score."""
    by_state = defaultdict(list)
    for b in bills:
        by_state[b.get("state")].append(b)
    for b in bills:
        b["priority_score"] = current_priority(b, by_state[b.get("state")])
    return bills


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--since", type=int, help="Only sessions starting in this year or later")
    args = parser.parse_args()

    from supabase import create_client

    supabase = create_client(os.environ["SUPABASE_URL"], os.environ["SUPABASE_KEY"])
    bills = read_all(supabase, "processed_bills", BILL_COLUMN_SETS)
    with_current_priority(bills)
    research = read_all(supabase, "research", RESEARCH_COLUMN_SETS, {"type": "bill"})
    print(f"## Bill intake funnel ({datetime.now().date()})\n")
    print(markdown(funnel(bills, research, since=args.since)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
