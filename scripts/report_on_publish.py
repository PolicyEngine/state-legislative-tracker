#!/usr/bin/env python3
"""Make a published bill's App v3 report (publish-bill.yml's report job).

Merging a bill-review PR publishes the bill (publish-bill.yml). A bill
encoded with the Public API credential already has its App v3 report:
/encode-bill's `score_via_api.py --write` made it before review, so the PR
linked it and reviewers checked its numbers. A bill encoded without the
credential has none: an auto-encode run (whose model job holds no
credential, and whose publish job writes compute_impacts.py's numbers), or
a local run without PUBLIC_API_CLIENT_ID. This script makes that report
once the bill is published.

- A bill that already has a report (research.app_report_id) keeps it, and
  nothing is scored: a report /encode-bill made holds the numbers reviewers
  checked, and one made here on an earlier run needs nothing more.
- Otherwise it runs `score_via_api.py --write` for the years the stored row
  holds: from the first year under model_notes.impacts_by_year through the
  last (--multi-year), or model_notes.analysis_year alone, or, for a row
  with neither, score_via_api.py's default, the reform's first year. --write
  saves the bill's team report, replaces the row's numbers with the API's
  (App v3's numbers) and stores the link on the bill.
- --summary writes Markdown for the job summary and the review PR: the
  report's link and, for each year, the revenue change reviewers saw beside
  the report's, since the API may run another model version or dataset.

Nothing is scored for a bill that isn't published, or while
TRACKER_REPORT_API is paused. It exits 0 when the bill has its report
(made now or before) and 1 otherwise; score_via_api.py prints why a run
stopped.

Needs what `score_via_api.py --write` needs: PUBLIC_API_CLIENT_ID and
PUBLIC_API_CLIENT_SECRET (API v1 production; the token must carry
internal_api:access and team_reports:write), SUPABASE_URL and SUPABASE_KEY.

Usage:
    python scripts/report_on_publish.py --reform-id ga-hb12-2027 --summary /tmp/report.md
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import score_via_api  # noqa: E402
from public_api import load_env  # noqa: E402

RERUN = (
    "To make it, run publish-bill.yml again for the review PR "
    "(`gh workflow run publish-bill.yml -f pr={pr}`): publishing again changes "
    "nothing, and its report job then makes the report. Or run the `Score via "
    "API v1 or API v2` workflow with reform_id `{reform_id}`, save_report on "
    "and the years below."
)


def _notes(value) -> dict:
    return score_via_api._notes_dict(value)


def year_args(model_notes) -> list[str]:
    """score_via_api.py's year options for the years the stored row holds.

    impacts_by_year: every year from its first through its last, with
    --multi-year, so --write keeps the row's shape (and scores a year the
    row skipped, rather than leave one out). analysis_year alone: that year.
    Neither: no option, so score_via_api.py scores the reform's first year.
    """
    notes = _notes(model_notes)
    years = []
    for key in (notes.get("impacts_by_year") or {}):
        try:
            years.append(int(key))
        except (TypeError, ValueError):
            continue
    if years:
        first, last = min(years), max(years)
        args = ["--year", str(first), "--multi-year"]
        if last != first:
            args += ["--through", str(last)]
        return args
    try:
        year = int(notes.get("analysis_year"))
    except (TypeError, ValueError):
        return []
    return ["--year", str(year)]


def _revenue(impacts) -> float | None:
    if not isinstance(impacts, dict):
        return None
    value = impacts.get("stateRevenueImpact")
    return float(value) if isinstance(value, (int, float)) else None


def revenue_by_year(row: dict) -> dict[int, float | None]:
    """Each year's state revenue change in a reform_impacts row: from
    model_notes.impacts_by_year, or the root for a single-year row."""
    notes = _notes(row.get("model_notes"))
    by_year = notes.get("impacts_by_year") or {}
    out = {}
    for key, entry in by_year.items():
        try:
            year = int(key)
        except (TypeError, ValueError):
            continue
        out[year] = _revenue((entry or {}).get("budgetaryImpact"))
    if not out:
        try:
            year = int(notes.get("analysis_year"))
        except (TypeError, ValueError):
            return {}
        out[year] = _revenue(row.get("budgetary_impact"))
    return out


def _money(value: float | None) -> str:
    if value is None:
        return "n/a"
    sign = "-" if value < 0 else ""
    value = abs(value)
    if value >= 1e9:
        return f"{sign}${value / 1e9:,.2f}B"
    if value >= 1e6:
        return f"{sign}${value / 1e6:,.1f}M"
    return f"{sign}${value:,.0f}"


def _change(before: float | None, after: float | None) -> str:
    if before is None or after is None:
        return "n/a"
    if before == 0:
        return "n/a" if after != 0 else "0%"
    return f"{(after - before) / abs(before) * 100:+.1f}%"


def comparison(before: dict, after: dict) -> str:
    """A Markdown table of each year's revenue change: the stored row
    reviewers saw, and the row --write stored with the report."""
    reviewed = revenue_by_year(before)
    reported = revenue_by_year(after)
    lines = [
        "| Year | Reviewed | App v3 report | Difference |",
        "| --- | --- | --- | --- |",
    ]
    for year in sorted(set(reviewed) | set(reported)):
        lines.append(
            f"| {year} | {_money(reviewed.get(year))} | "
            f"{_money(reported.get(year))} | "
            f"{_change(reviewed.get(year), reported.get(year))} |"
        )
    lines += [
        "",
        f"Reviewed: policyengine-us {before.get('policyengine_us_version') or 'n/a'}, "
        f"{before.get('dataset_name') or 'n/a'} {before.get('dataset_version') or ''}".rstrip()
        + ".",
        f"App v3 report: policyengine-us {after.get('policyengine_us_version') or 'n/a'}, "
        f"{after.get('dataset_name') or 'n/a'} {after.get('dataset_version') or ''}".rstrip()
        + ".",
    ]
    return "\n".join(lines)


def _one(supabase, table: str, columns: str, reform_id: str) -> dict | None:
    rows = supabase.table(table).select(columns).eq("id", reform_id).execute().data
    return rows[0] if rows else None


def make_report(supabase, reform_id: str, *, pr: str = "N", score=None) -> tuple[int, str]:
    """Make the bill's report if it has none. Returns the exit code and the
    Markdown summary."""
    score = score or score_via_api.main
    heading = f"### App v3 report for `{reform_id}`\n\n"
    rerun = RERUN.format(pr=pr, reform_id=reform_id)

    research = _one(supabase, "research", "id, status, app_report_id, app_report_url", reform_id)
    if not research:
        return 1, heading + f"Not made: no research row `{reform_id}`."
    if research.get("status") != "published":
        return 1, heading + (
            f"Not made: the bill is `{research.get('status')}`, not published, "
            "so it gets no report here."
        )
    if research.get("app_report_id"):
        return 0, heading + (
            "The bill already has its App v3 report, so nothing was scored: "
            f"{research.get('app_report_url') or research['app_report_id']}\n\n"
            "A report /encode-bill made before review holds the numbers "
            "reviewers checked. To score the bill again, run the `Score via API "
            "v1 or API v2` workflow with save_report on, which points the same "
            "report at the new numbers."
        )
    try:
        setting = score_via_api.report_api_setting(
            os.environ.get(score_via_api.REPORT_API_VARIABLE)
        )
    except ValueError as error:
        return 1, heading + f"Not made: {error}.\n\n{rerun}"
    if setting == "paused":
        return 1, heading + (
            f"Not made: {score_via_api.REPORT_API_VARIABLE} is paused while API "
            "v1 report outputs move to API v2, and a paused setting refuses "
            f"--write.\n\n{rerun}"
        )
    before = _one(
        supabase,
        "reform_impacts",
        "id, model_notes, budgetary_impact, policyengine_us_version, "
        "dataset_name, dataset_version",
        reform_id,
    )
    if not before:
        return 1, heading + f"Not made: `{reform_id}` has no reform_impacts row."

    years = year_args(before.get("model_notes"))
    with tempfile.TemporaryDirectory() as tmp:
        output = Path(tmp) / "scored.json"
        argv = ["--reform-id", reform_id, "--write", *years, "--output", str(output)]
        print(f"score_via_api.py {' '.join(argv[:-2])}", flush=True)
        try:
            code = score(argv)
        except SystemExit as stop:
            # parser.error and load_reform stop with SystemExit; the message
            # is already printed.
            code = stop.code if isinstance(stop.code, int) else 1
        if code or not output.is_file():
            options = " ".join(years) or "(the reform's first year)"
            return 1, heading + (
                f"Not made: `score_via_api.py --write` stopped (exit {code}); "
                f"the job log says why. Years: {options}.\n\n{rerun}"
            )
        scored = json.loads(output.read_text())

    url = scored.get("app_report_url") or scored.get("app_report_id")
    return 0, heading + (
        f"Made: {url}\n\n"
        "The bill's numbers are now the report's, App v3's numbers. Each "
        "year's revenue change:\n\n" + comparison(before, scored.get("record") or {})
    )


def main(argv=None, *, connect=None, score=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--reform-id", required=True, help="research.id of the published bill")
    parser.add_argument("--pr", default="N", help="The review PR's number, for the rerun command")
    parser.add_argument("--summary", help="Write the Markdown summary here")
    args = parser.parse_args(argv)
    load_env()
    if connect is None:
        from supabase import create_client

        def connect():
            return create_client(os.environ["SUPABASE_URL"], os.environ["SUPABASE_KEY"])

    code, summary = make_report(connect(), args.reform_id, pr=args.pr, score=score)
    print(summary)
    if args.summary:
        Path(args.summary).write_text(summary + "\n")
    return code


if __name__ == "__main__":
    sys.exit(main())
