#!/usr/bin/env python3
"""Record an approved bill report in the CRM (Teamverse p454).

publish-bill.yml runs this after it marks a bill published. It reads the
bill's research row and posts the record to the CRM's
POST /api/publications/record with a service token. The CRM keys the
record by research id, so a re-run updates the same row.

This step never fails the publish. With CRM_PUBLICATIONS_URL or
CRM_PUBLICATIONS_TOKEN unset it prints a notice and stops; any error is a
warning. It always exits 0.

Environment:
    SUPABASE_URL, SUPABASE_KEY      the tracker database
    REFORM_ID                       the research id, e.g. ga-hb12-2027
    PR_URL, MERGED_AT               the merged review PR
    CRM_PUBLICATIONS_URL            the CRM backend's base URL
    CRM_PUBLICATIONS_TOKEN          the CRM's PUBLICATIONS_SERVICE_TOKEN
    CRM_PUBLICATIONS_PROJECT_ID     the Teamverse project (default p301)
    APP_BASE_URL                    App v3 (default https://policyengine.org)

Usage:
    python scripts/record_publication.py              # from publish-bill.yml
    python scripts/record_publication.py --dry-run    # print the record, send nothing
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request

RECORD_PATH = "/api/publications/record"
DEFAULT_PROJECT_ID = "p301"
DEFAULT_APP_BASE = "https://policyengine.org"
TIMEOUT_SECONDS = 20


def bill_number_from_id(research_id: str) -> str | None:
    """'ga-hb12-2027' -> 'HB 12'; None when the id has no bill part."""
    parts = (research_id or "").split("-")
    if len(parts) < 2:
        return None
    match = re.fullmatch(r"([a-z]+)(\d+[a-z]?)", parts[1])
    if not match:
        return None
    return f"{match.group(1).upper()} {match.group(2).upper()}"


def build_payload(
    research: dict,
    bill: dict | None = None,
    *,
    pr_url: str | None = None,
    merged_at: str | None = None,
    project_id: str | None = DEFAULT_PROJECT_ID,
    app_base: str = DEFAULT_APP_BASE,
) -> dict:
    """The CRM record for one approved bill. Fields with no value are left
    out, so they never blank what the CRM already stored."""
    bill = bill or {}
    rid = research["id"]
    state = (research.get("state") or "").strip().upper()
    approved = research.get("approved_at") or merged_at
    payload = {
        "kind": "state_bill",
        "research_id": rid,
        "title": research.get("title") or rid,
        "state": state if re.fullmatch(r"[A-Z]{2}", state) else None,
        "bill_number": bill.get("bill_number") or bill_number_from_id(rid),
        "session_name": research.get("session_name") or bill.get("session_name"),
        "session_year": research.get("session_year"),
        "bill_page_url": f"{app_base.rstrip('/')}/us/report/bill/{rid}",
        "app_report_url": research.get("app_report_url"),
        "app_report_id": research.get("app_report_id"),
        "review_pr_url": research.get("review_pr_url") or pr_url,
        "filed_date": research.get("introduced_date") or bill.get("introduced_date"),
        "approved_at": approved,
        # Merging lists the bill in App v3 at once.
        "published_at": merged_at or approved,
        "project_id": project_id or None,
    }
    return {key: value for key, value in payload.items() if value not in (None, "")}


def record_url(base: str) -> str:
    base = base.strip().rstrip("/")
    return base if base.endswith(RECORD_PATH) else base + RECORD_PATH


def post(url: str, token: str, payload: dict) -> tuple[int, dict]:
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        method="POST",
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            body = json.loads(e.read() or b"{}")
        except ValueError:
            body = {}
        return e.code, body


def read_bill(supabase, reform_id: str) -> tuple[dict | None, dict | None]:
    rows = supabase.table("research").select("*").eq("id", reform_id).execute().data
    if not rows:
        return None, None
    research = rows[0]
    bill = None
    if research.get("legiscan_bill_id"):
        bills = (
            supabase.table("processed_bills")
            .select("bill_number, session_name")
            .eq("bill_id", research["legiscan_bill_id"])
            .execute()
            .data
        )
        bill = bills[0] if bills else None
    return research, bill


def warn(message: str) -> None:
    print(f"::warning::CRM record: {message}")


def main(argv: list[str] | None = None, *, connect=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", help="Print the record and send nothing")
    args = parser.parse_args(argv)

    url = os.environ.get("CRM_PUBLICATIONS_URL", "").strip()
    token = os.environ.get("CRM_PUBLICATIONS_TOKEN", "").strip()
    if not args.dry_run and (not url or not token):
        print("::notice::CRM_PUBLICATIONS_URL or CRM_PUBLICATIONS_TOKEN is not set; not recording in the CRM")
        return 0

    reform_id = os.environ.get("REFORM_ID", "")
    try:
        if connect is None:
            from supabase import create_client

            def connect():
                return create_client(os.environ["SUPABASE_URL"], os.environ["SUPABASE_KEY"])

        research, bill = read_bill(connect(), reform_id)
        if research is None:
            warn(f"no research row for {reform_id}")
            return 0
        payload = build_payload(
            research,
            bill,
            pr_url=os.environ.get("PR_URL"),
            merged_at=os.environ.get("MERGED_AT"),
            project_id=os.environ.get("CRM_PUBLICATIONS_PROJECT_ID") or DEFAULT_PROJECT_ID,
            app_base=os.environ.get("APP_BASE_URL") or DEFAULT_APP_BASE,
        )
        if args.dry_run:
            print(json.dumps(payload, indent=2))
            return 0
        status, body = post(record_url(url), token, payload)
    except Exception as e:  # never fail the publish
        warn(f"{type(e).__name__}: {e}")
        return 0

    if 200 <= status < 300:
        data = body.get("data") or {}
        verb = "Created" if data.get("created") else "Updated"
        days = data.get("days_from_filing")
        print(f"{verb} CRM record for {reform_id}" + (f" ({days} days from filing)" if days is not None else ""))
        for note in data.get("warnings") or []:
            warn(note)
    else:
        warn(f"the CRM answered {status}: {body.get('message') or body.get('error') or 'no message'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
