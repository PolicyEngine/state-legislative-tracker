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
    python scripts/auto_triage.py --retriage-changed --limit 50          # rescore changed texts
    python scripts/auto_triage.py --state GA --propose p.json --via claude-code  # score with your Claude Code login

policyengine-us must be installed for the parameter list
(`pip install --no-deps policyengine-us` is enough), and pyyaml and pypdf
for the list and PDF bill texts.
"""

import os
import sys
import json
import argparse
import subprocess
from datetime import datetime, timezone
from anthropic import Anthropic
from supabase import create_client

from bill_identity import is_encoded
from triage_core import (
    AUTO_ENCODE_MIN_MODELABILITY,
    REVIEW_MIN_MODELABILITY,
    REVIEW_MIN_PRIORITY,
    ClaudeCodeClient,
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
# From migrations 009 (import) and 011 (triage v2); read when present.
EXTRA_COLUMNS = ", sponsors, bill_text_url, bill_text_sha256"


PAGE = 1000  # Supabase returns at most 1,000 rows per request


def select_bills(supabase, build):
    """Run a processed_bills query, every page of it (the query must order
    by bill_id so pages don't overlap), with the 009/011 columns, falling
    back to the base columns when those migrations aren't applied yet."""
    def every_page(cols):
        rows, offset = [], 0
        while True:
            data = build(cols).range(offset, offset + PAGE - 1).execute().data
            rows.extend(data)
            if len(data) < PAGE:
                return rows
            offset += PAGE

    try:
        return every_page(BASE_COLUMNS + EXTRA_COLUMNS)
    except Exception as e:
        if "column" not in str(e) and "PGRST" not in str(e):
            raise
        return every_page(BASE_COLUMNS)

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


def fetch_changed_bills(supabase, limit=None, state=None, session=None):
    """Scored, unencoded bills whose current text differs from the text they
    were triaged on (a new version or a committee substitute)."""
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
    changed = []
    for bill in rows:
        if state and bill["state"] != state:
            continue
        if not bill.get("bill_text_url") or is_encoded(bill, encoded_ids, encoded_rids):
            continue
        text = fetch_bill_text(bill["bill_text_url"], session=session)
        if text and text["sha256"] != bill.get("bill_text_sha256"):
            changed.append((bill, text))
        if limit and len(changed) >= limit:
            break
    return changed


def score_bills(client, bills, *, read_text=True, texts=None, session=None, log=print, workers=1):
    """Triage each bill; returns [(bill, result)] in state order and an error
    count. Bills are grouped by state so each state's cached parameter list
    is reused; workers > 1 scores that many at once (for the CLI client,
    whose calls don't share a cache)."""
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
            result = triage_bill(client, bill, indexes[bill["state"]], text, others=bills)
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
        with ThreadPoolExecutor(max_workers=workers) as pool:
            outcomes = list(pool.map(one, enumerate(ordered)))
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
        ", priority_score, auto_encode_status, auto_encode_pr_url",
        ", priority_score",
        "",
    ):
        try:
            rows = issue_query(issue_columns + extra).execute().data
            break
        except Exception as e:
            if "column" not in str(e) and "PGRST" not in str(e):
                raise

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
        "--retriage-changed",
        action="store_true",
        help="Rescore scored bills whose bill text changed since they were triaged",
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
        changed = fetch_changed_bills(supabase, limit=args.limit, state=state)
        bills = [bill for bill, _ in changed]
        texts = {bill["bill_id"]: text for bill, text in changed}
        print(f"Found {len(bills)} bills whose text changed since triage")
    else:
        bills = fetch_unscored_bills(supabase, limit=args.limit, state=state)
        print(f"Found {len(bills)} unscored bills")

    if not bills:
        print("Nothing to triage.")
        return 0

    scored, errors = score_bills(client, bills, read_text=not args.no_text, texts=texts)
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
