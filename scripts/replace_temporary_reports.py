#!/usr/bin/env python3
"""Move each bill from its temporary user-report association to a team
report. Run once, against API v1 production, after API v1 lets a team report
name an API v1 report (legacy_report_id); then apply
scripts/sql/015_drop_app_report_owners.sql.

Before team reports, score_via_api.py --write saved each bill's App v3 report
as a user-report association under a random owner per bill: a
PolicyEngine-Unauthenticated-User UUID, kept only in app_report_owners
(scripts/sql/014_add_app_report_owners.sql), since it is the owner's only
credential. Now each bill's report is a team report, which API v1 holds for
the tracker's own server client. For each bill with an owner row this script:

1. lists the owner's user-report associations;
2. when the bill's link (research.app_report_id) is one of them, saves a team
   report naming the same API v1 report, with the same name, description and
   source note, and stores its ID and link on the bill. A bill whose link is
   already a team report (a --write run since) keeps it. A bill whose link
   names no API v1 report is left as it is;
3. deletes each of the owner's user-report associations, as the owner (one
   already gone is fine);
4. deletes the owner row.

A run that stops part-way can be run again: a bill whose link is already a
team report gets no second one, and a team report whose link couldn't be
stored is deleted at once. Without --apply it changes nothing and prints
what it would do. It never prints an owner: they are scrubbed from every
error, and a bill that fails is reported and left for the next run while the
others go on.

Usage:
    python scripts/replace_temporary_reports.py            # dry run
    python scripts/replace_temporary_reports.py --apply

Needs PUBLIC_API_CLIENT_ID and PUBLIC_API_CLIENT_SECRET (a server client
whose token carries internal_api:access, and team_reports:write as well
for --apply; scripts/public_api.py), SUPABASE_URL
and SUPABASE_KEY (the service key: app_report_owners is closed to every other
role). They can be set in .env.local or .env.

Exit status: 0 when every bill moved (or there was nothing to move), 1 when a
bill failed or was left as it is, 2 without the credential, against any API
but API v1 production, or with --apply while TRACKER_REPORT_API is paused
(score_via_api.py).
"""

from __future__ import annotations

import argparse
import os
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from public_api import PublicAPI, load_env  # noqa: E402
from score_via_api import (  # noqa: E402
    COUNTRY,
    REPORT_API_VARIABLE,
    delete_unlinked_report,
    report_api_setting,
    saved_report_id,
    store_report_link,
)

OWNERS_TABLE = "app_report_owners"


def _missing_table(err) -> bool:
    """A missing-table error (PostgREST PGRST205, Postgres 42P01)."""
    return any(code in str(err) for code in ("PGRST205", "42P01"))


def _plural(count: int, noun: str) -> str:
    return f"{count} {noun}{'' if count == 1 else 's'}"


def _without_owner(message: str, owner: str) -> str:
    """message with the owner, in any form it was stored or sent in,
    replaced by <owner>."""
    forms = {owner, owner.lower(), owner.upper()}
    try:
        forms.add(str(uuid.UUID(owner)))
    except ValueError:
        pass
    for form in forms:
        message = message.replace(form, "<owner>")
    return message


def replace_bill(api, supabase, reform_id: str, owner: str, apply: bool) -> bool:
    """Move one bill; False when it is left as it is. The owner is never
    printed."""
    associations = api.list_user_reports(COUNTRY, owner=owner)
    link = saved_report_id(supabase, reform_id)
    linked = next((item for item in associations if item["id"] == link), None)
    temporary = _plural(len(associations), "temporary user-report association")
    if linked is not None and linked.get("legacy_report_id") is None:
        print(
            f"{reform_id}: left as it is: its report {link} names no API v1 "
            "report, so no team report can name the same one"
        )
        return False
    if not apply:
        if linked is not None:
            print(
                f"{reform_id}: would save a team report for API v1 report "
                f"{linked['legacy_report_id']} and link it, then delete {temporary} "
                "and the owner row"
            )
        else:
            print(f"{reform_id}: would delete {temporary} and the owner row")
        return True
    if linked is not None:
        team_report = api.save_team_report(
            COUNTRY,
            linked["legacy_report_id"],
            name=linked.get("name"),
            description=linked.get("description"),
            source_note=linked.get("source_note"),
        )
        print(
            f"{reform_id}: team report {team_report} replaces the temporary "
            f"association {link} (API v1 report {linked['legacy_report_id']})"
        )
        try:
            store_report_link(
                supabase, reform_id, team_report, api.report_url(COUNTRY, team_report)
            )
        except BaseException:
            # Whatever stopped it (an interrupt included): a second run would
            # save another team report for the bill.
            delete_unlinked_report(
                api, supabase, reform_id, team_report, prefix=f"{reform_id}: "
            )
            raise
    deleted = sum(
        api.delete_user_report(COUNTRY, item["id"], owner=owner)
        for item in associations
    )
    supabase.table(OWNERS_TABLE).delete().eq("reform_id", reform_id).execute()
    print(
        f"{reform_id}: deleted {_plural(deleted, 'temporary user-report association')}"
        " and the owner row"
    )
    return True


def main(argv=None) -> int:
    load_env()
    parser = argparse.ArgumentParser(
        description="Move each bill from its temporary user-report association "
        "to a team report"
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Make the changes. Without it, print what would change",
    )
    args = parser.parse_args(argv)
    try:
        paused = report_api_setting(os.environ.get(REPORT_API_VARIABLE)) == "paused"
    except ValueError as error:
        parser.error(str(error))
    if paused and args.apply:
        parser.error(
            f"{REPORT_API_VARIABLE} is paused: bills' team reports and links "
            "are not changed while API v1 report outputs move to API v2; run "
            "without --apply to see what would change"
        )

    api = PublicAPI.from_env()
    if api is None:
        print("PUBLIC_API_CLIENT_ID and PUBLIC_API_CLIENT_SECRET aren't set")
        return 2
    if not api.production:
        parser.error(
            "the temporary user-report associations are in API v1 production, "
            "and so are the team reports App v3 at policyengine.org opens: "
            "run against API v1 production"
        )

    from supabase import create_client

    supabase = create_client(os.environ["SUPABASE_URL"], os.environ["SUPABASE_KEY"])
    try:
        rows = (
            supabase.table(OWNERS_TABLE).select("reform_id, owner_uuid").execute().data
        )
    except Exception as error:
        if not _missing_table(error):
            raise
        print(f"{OWNERS_TABLE} doesn't exist: nothing to replace")
        return 0
    if not rows:
        print(f"{OWNERS_TABLE} is empty: nothing to replace")
        return 0

    left = 0
    for row in rows:
        reform_id, owner = row["reform_id"], str(row["owner_uuid"])
        try:
            moved = replace_bill(api, supabase, reform_id, owner, args.apply)
        except Exception as error:
            print(f"{reform_id}: failed: {_without_owner(str(error), owner)}")
            moved = False
        left += not moved
    if not args.apply:
        print("Dry run: nothing changed. Run with --apply to make these changes.")
    if left:
        print(f"{_plural(left, 'bill')} still to move: see above")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
