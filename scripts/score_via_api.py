#!/usr/bin/env python3
"""Score a bill through the Public API App v3 uses (p451), not a local run.

The numbers are then App v3's numbers: the same dataset (the ACS local-area
release for a state) and model version, from the same cache. The run also
saves an App v3 report anyone can open, and the bill's review PR links it.

The result is written in the shapes scripts/compute_impacts.py writes
(scripts/db_schema.py), so the tracker and App v3 read it unchanged. Two
differences, because the API reports them differently:

- district rows carry each district's population (people) and relative
  change; householdsAffected, totalBenefit and the district poverty changes
  stay null, since the API result has no district household counts or
  poverty;
- policyengine_us_version and the dataset come from the result's
  policyengine_bundle, the versions the API ran.

Usage:
    python scripts/score_via_api.py --reform-id ga-hb12-2027 --output /tmp/ga-hb12.json
    python scripts/score_via_api.py --reform-id ga-hb12-2027 --write
    python scripts/score_via_api.py --reform-json /tmp/reform-config.json --output out.json
    python scripts/score_via_api.py --reform-id ok-sb2156 --year 2026 --multi-year --through 2028 --write

Needs PUBLIC_API_CLIENT_ID and PUBLIC_API_CLIENT_SECRET (scripts/public_api.py);
--reform-id and --write also need SUPABASE_URL and SUPABASE_KEY, and --write
needs migration 014 (the private table that holds each bill's saved-report
owner; see report_owner). A reform
that names a built-in policyengine-us reform (_use_reform) has no Public API
form and is refused: score it with compute_impacts.py.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from public_api import PublicAPI  # noqa: E402

COUNTRY = "us"
# Each bill's saved-report owner: private, closed to the app's anon role.
OWNERS_TABLE = "app_report_owners"
OWNERS_MIGRATION = "scripts/sql/014_add_app_report_owners.sql"
# Which Congress's districts a dataset assigns households to, for the map.
DISTRICT_CONGRESS = {"microcosm-us-2024-local": 119, "policyengine-us-data": 119}
INTRA_LABELS = {
    "Gain more than 5%": "gainMore5Pct",
    "Gain less than 5%": "gainLess5Pct",
    "No change": "noChange",
    "Lose less than 5%": "loseLess5Pct",
    "Lose more than 5%": "loseMore5Pct",
}
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_RELEASE_PATH = re.compile(r"releases/([^/@]+)/([^/@]+)/")


# ============== Policy data ==============


def _period_key(period: str) -> str:
    """ "2026" or "2026-01-01" -> "2026-01-01.2100-12-31"; full keys pass."""
    period = str(period)
    if "." in period and len(period) > 10:
        return period
    start = period if "-" in period else f"{period}-01-01"
    if not _DATE.match(start):
        raise ValueError(f"cannot read the period {period!r}")
    return f"{start}.2100-12-31"


def policy_data(reform_params: dict) -> dict:
    """reform_params as the Public API's policy data: internal keys out,
    every period a full start.stop key."""
    if reform_params.get("_use_reform"):
        raise ValueError(
            f"the reform uses the built-in reform {reform_params['_use_reform']!r}, which "
            "the Public API can't take as policy data; score it with compute_impacts.py"
        )
    skip = tuple(reform_params.get("_skip_params") or ())
    data = {}
    for path, values in reform_params.items():
        if path.startswith("_") or (skip and path.startswith(skip)):
            continue
        if not isinstance(values, dict):
            values = {"2026-01-01.2100-12-31": values}
        data[path] = {_period_key(k): v for k, v in values.items()}
    if not data:
        raise ValueError("the reform sets no parameters")
    return data


def effective_year(reform_params: dict) -> int:
    years = []
    for path, values in reform_params.items():
        if path.startswith("_") or not isinstance(values, dict):
            continue
        for key in values:
            try:
                years.append(int(_period_key(key)[:4]))
            except ValueError:
                continue
    return min(years) if years else 2026


# ============== Result mapping ==============


def _pair(node: dict | None) -> tuple[float, float] | None:
    if (
        not isinstance(node, dict)
        or node.get("baseline") is None
        or node.get("reform") is None
    ):
        return None
    return float(node["baseline"]), float(node["reform"])


def _poverty(pair) -> dict | None:
    if pair is None:
        return None
    baseline, reform = pair
    return {
        "baselineRate": baseline,
        "reformRate": reform,
        "change": reform - baseline,
        "percentChange": ((reform - baseline) / baseline * 100) if baseline > 0 else 0,
    }


def winners_losers(intra: dict) -> dict | None:
    if not isinstance(intra, dict) or "all" not in intra:
        return None
    out = {
        INTRA_LABELS[label]: float(value)
        for label, value in intra["all"].items()
        if label in INTRA_LABELS
    }
    deciles = intra.get("deciles") or {}
    if deciles:
        rows = {}
        for i in range(10):
            rows[str(i + 1)] = {
                INTRA_LABELS[label]: float(values[i])
                for label, values in deciles.items()
                if label in INTRA_LABELS and len(values) > i
            }
        out["intraDecile"] = {"all": dict(out), "deciles": rows}
    return out


def decile_impact(decile: dict) -> dict | None:
    if not isinstance(decile, dict):
        return None
    return {
        "relative": {str(k): v for k, v in (decile.get("relative") or {}).items()},
        "average": {str(k): v for k, v in (decile.get("average") or {}).items()},
    }


def district_impacts(result: dict, state: str) -> dict | None:
    """The state's districts, keyed as compute_impacts keys them ("GA-5")."""
    districts = (
        (result.get("congressional_district_impact") or {}).get("districts")
    ) or []
    out = {}
    for row in districts:
        code = str(row.get("district") or "")
        st, _, number = code.partition("-")
        if st.upper() != state.upper() or not number.isdigit():
            continue
        n = int(number) or 1  # an at-large district 00 is district 1 on the map
        district_id = f"{state.upper()}-{n}"
        out[district_id] = {
            "districtName": f"Congressional District {n}",
            "avgBenefit": round(
                float(row.get("average_household_income_change") or 0), 0
            ),
            "relativeChange": row.get("relative_household_income_change"),
            "householdsAffected": None,
            "population": row.get("population"),
            "totalBenefit": None,
            "winnersShare": round(float(row.get("winner_percentage") or 0), 2),
            "losersShare": round(float(row.get("loser_percentage") or 0), 2),
            "povertyPctChange": None,
            "childPovertyPctChange": None,
        }
    return out or None


def dataset_from_bundle(result: dict) -> dict:
    """{name, version, revision, sha256, model_version} from policyengine_bundle."""
    bundle = result.get("policyengine_bundle") or {}
    uri = str(bundle.get("dataset") or "")
    match = _RELEASE_PATH.search(uri)
    if match:
        name, version = match.group(1), match.group(2)
    else:
        name, version = (uri.split("@")[0] or None), bundle.get("data_version")
    return {
        "name": name,
        "version": version,
        "revision": bundle.get("data_version"),
        "sha256": bundle.get("dataset_sha256"),
        "model_version": bundle.get("model_version") or result.get("model_version"),
        "uri": uri or None,
    }


def map_result(result: dict, state: str) -> dict:
    """An API economy result as compute_impacts' impacts dict."""
    budget = result.get("budget") or {}
    revenue = budget.get(
        "tax_revenue_impact" if state == "us" else "state_tax_revenue_impact"
    )
    poverty = (result.get("poverty") or {}).get("poverty") or {}
    impacts = {
        "computed": True,
        "computedAt": datetime.now(timezone.utc).isoformat(),
        "budgetaryImpact": {
            "stateRevenueImpact": revenue,
            "netCost": revenue,
            "households": int(budget["households"])
            if budget.get("households") is not None
            else None,
        },
        "povertyImpact": _poverty(_pair(poverty.get("all"))),
        "childPovertyImpact": _poverty(_pair(poverty.get("child"))),
        "winnersLosers": winners_losers(result.get("intra_decile")),
        "decileImpact": decile_impact(result.get("decile")),
    }
    dataset = dataset_from_bundle(result)
    districts = district_impacts(result, state) if state != "us" else None
    if districts:
        impacts["districtImpacts"] = districts
        congress = DISTRICT_CONGRESS.get(dataset["name"] or "")
        if congress:
            impacts["districtCongress"] = congress
        if dataset["revision"]:
            impacts["districtDatasetRevision"] = dataset["revision"]
    return impacts


# ============== Scoring ==============


def score(
    api, reform: dict, years: list[int], *, owner: str | None = None, log=print
) -> dict:
    """Run the reform for each year; save the App v3 report for the first.

    reform: {"id", "state", "label", "reform", "baseline"?} (publish-reform's
    config shape). owner: the bill's private saved-report owner
    (report_owner); None saves the report under a random owner nobody keeps."""
    state = reform["state"].lower()
    region = "us" if state == "us" else f"state/{state}"
    label = reform.get("label") or reform["id"]
    policy_id = api.create_policy(COUNTRY, policy_data(reform["reform"]), label)
    baseline_id = 0
    if reform.get("baseline"):
        baseline_id = api.create_policy(
            COUNTRY, policy_data(reform["baseline"]), f"{label} (baseline)"
        )
    log(
        f"  policy {policy_id} over {'current law' if baseline_id == 0 else f'policy {baseline_id}'}, {region}"
    )

    by_year, results = {}, {}
    for year in years:
        log(f"  economy {year}...")
        results[year] = api.economy(COUNTRY, policy_id, baseline_id, region, year)
        by_year[year] = map_result(results[year], state)

    first = years[0]
    # The economy route reads policy 0 as current law; a simulation needs the
    # stored current-law policy itself.
    baseline_sim = api.create_simulation(
        COUNTRY, region, baseline_id or current_law_id()
    )
    reform_sim = api.create_simulation(COUNTRY, region, policy_id)
    report_id = api.create_report(COUNTRY, baseline_sim, reform_sim, first)
    api.complete_report(COUNTRY, report_id, results[first])
    report_uuid = api.save_user_report(
        COUNTRY,
        report_id,
        name=label,
        source_note="Scored by the state legislative tracker through the Public API",
        owner=owner,
    )
    return {
        "policy_id": policy_id,
        "baseline_policy_id": baseline_id,
        "report_id": report_id,
        "app_report_id": report_uuid,
        "app_report_url": api.report_url(COUNTRY, report_uuid),
        "dataset": dataset_from_bundle(results[first]),
        "impacts_by_year": by_year,
        "years": years,
    }


def current_law_id() -> int:
    """The stored current-law policy (policyengine-api
    utils/get_current_law.py: 2 for the US). PUBLIC_API_CURRENT_LAW_ID
    overrides it."""
    return int(os.environ.get("PUBLIC_API_CURRENT_LAW_ID", "2"))


def baseline_values(reform: dict) -> dict | None:
    """What each reform parameter is changed FROM. With a baseline policy,
    its values for the same paths; otherwise current law from the installed
    policyengine-us (None when it isn't installed)."""
    if reform.get("baseline"):
        return {k: v for k, v in reform["baseline"].items() if k in reform["reform"]}
    try:
        from policyengine_us import CountryTaxBenefitSystem

        from compute_impacts import _period_start, _plain, _resolve_parameter
    except Exception:
        print("  Warning: policyengine-us isn't installed; baseline_params left empty")
        return None
    params = CountryTaxBenefitSystem().parameters
    values = {}
    for path, periods in reform["reform"].items():
        if path.startswith("_"):
            continue
        try:
            param = _resolve_parameter(params, path)
            keys = (
                periods.keys()
                if isinstance(periods, dict)
                else ["2026-01-01.2100-12-31"]
            )
            values[path] = {k: _plain(param(_period_start(k))) for k in keys}
        except Exception:
            continue
    return values


def record_for(
    reform: dict,
    scored: dict,
    baseline_params: dict | None,
    multi_year: bool,
    existing_notes: dict | None = None,
) -> dict:
    """The reform_impacts row, as compute_impacts writes it."""
    first = scored["years"][0]
    root = scored["impacts_by_year"][first]
    dataset = scored["dataset"]
    notes = dict(existing_notes or {})
    notes.update(
        {
            "analysis_year": first,
            "scored_via": "public_api",
            "policy_id": scored["policy_id"],
            "baseline_policy_id": scored["baseline_policy_id"],
            "report_id": scored["report_id"],
            "dataset_uri": dataset["uri"],
            "dataset_sha256": dataset["sha256"],
        }
    )
    if root.get("districtImpacts") and root.get("districtCongress"):
        notes["district_congress"] = root["districtCongress"]
        if root.get("districtDatasetRevision"):
            notes["district_dataset_revision"] = root["districtDatasetRevision"]
    if multi_year:
        by_year = dict(notes.get("impacts_by_year") or {})
        for year, impacts in scored["impacts_by_year"].items():
            by_year[str(year)] = {
                "budgetaryImpact": impacts["budgetaryImpact"],
                "povertyImpact": impacts["povertyImpact"],
                "childPovertyImpact": impacts["childPovertyImpact"],
                "winnersLosers": impacts["winnersLosers"],
                "decileImpact": impacts["decileImpact"],
                "districtImpacts": impacts.get("districtImpacts"),
                "computedAt": impacts["computedAt"],
                "datasetName": dataset["name"],
                "datasetVersion": dataset["version"],
            }
        notes["impacts_by_year"] = by_year
    return {
        "id": reform["id"],
        "computed": True,
        "computed_at": root["computedAt"],
        "policy_id": scored["policy_id"],
        "budgetary_impact": root["budgetaryImpact"],
        "poverty_impact": root["povertyImpact"],
        "child_poverty_impact": root["childPovertyImpact"],
        "winners_losers": root["winnersLosers"],
        "decile_impact": root["decileImpact"],
        "district_impacts": root.get("districtImpacts"),
        "reform_params": reform["reform"],
        "baseline_params": baseline_params,
        "model_notes": notes,
        "policyengine_us_version": dataset["model_version"],
        "dataset_name": dataset["name"],
        "dataset_version": dataset["version"],
    }


# ============== Supabase ==============

_MISSING_WARNED = set()


def _missing_column(err) -> bool:
    return "PGRST204" in str(err) or "column" in str(err)


def _missing_table(err) -> bool:
    return any(code in str(err) for code in ("PGRST205", "42P01"))


def _owner_rows(supabase, reform_id: str) -> list:
    return (
        supabase.table(OWNERS_TABLE)
        .select("owner_uuid")
        .eq("reform_id", reform_id)
        .execute()
        .data
    )


def report_owner(supabase, reform_id: str) -> str:
    """The owner of the bill's saved App v3 report: a random UUID, made on
    the bill's first --write run and reused after, so its saved reports stay
    together and can be deleted when ownerless saved reports arrive.

    API v1 takes the PolicyEngine-Unauthenticated-User UUID as a signed-out
    owner's only credential: anyone who has it can rename, repoint or delete
    the bill's saved report, or sign in and keep it. So it is never derived
    from the reform ID or anything else public, and it lives only in
    app_report_owners (014), which the app's anon key can't read. Never print
    it, or write it to a public table, a file, a PR or a log."""
    candidate = str(uuid.uuid4())
    try:
        rows = _owner_rows(supabase, reform_id)
        if not rows:
            # Two runs for one bill at once: the first insert wins and both
            # read it back.
            supabase.table(OWNERS_TABLE).upsert(
                {"reform_id": reform_id, "owner_uuid": candidate},
                on_conflict="reform_id",
                ignore_duplicates=True,
            ).execute()
            rows = _owner_rows(supabase, reform_id)
    except Exception as e:
        if _missing_table(e):
            raise SystemExit(
                f"{OWNERS_TABLE} doesn't exist yet: apply {OWNERS_MIGRATION} before "
                "saving a report with --write (or score without --write)"
            ) from None
        # A database error can echo the row it refused; keep the owner out.
        raise RuntimeError(
            f"couldn't read or store the report owner: "
            f"{str(e).replace(candidate, '<owner>')}"
        ) from None
    if not rows:
        raise SystemExit(f"{reform_id}: no report owner stored in {OWNERS_TABLE}")
    return str(uuid.UUID(str(rows[0]["owner_uuid"])))


def load_reform(supabase, reform_id: str) -> dict:
    research = (
        supabase.table("research")
        .select("id, state, title")
        .eq("id", reform_id)
        .execute()
        .data
    )
    impacts = (
        supabase.table("reform_impacts")
        .select("reform_params, baseline_params, model_notes")
        .eq("id", reform_id)
        .execute()
        .data
    )
    if not research or not impacts or not impacts[0].get("reform_params"):
        raise SystemExit(
            f"{reform_id}: no research row or no reform_params in reform_impacts"
        )
    return {
        "id": reform_id,
        "state": research[0]["state"],
        "label": research[0].get("title") or reform_id,
        "reform": impacts[0]["reform_params"],
        "baseline": None,
        "_stored_baseline_params": impacts[0].get("baseline_params"),
        "_stored_notes": impacts[0].get("model_notes") or {},
    }


def write(supabase, record: dict, scored: dict) -> None:
    supabase.table("reform_impacts").upsert(record).execute()
    research = {
        "app_report_id": scored["app_report_id"],
        "app_report_url": scored["app_report_url"],
    }
    try:
        supabase.table("research").update(research).eq("id", record["id"]).execute()
    except Exception as e:
        if not _missing_column(e):
            raise
        if "research" not in _MISSING_WARNED:
            _MISSING_WARNED.add("research")
            print(
                "  Warning: research has no app_report_id/app_report_url yet (apply "
                "scripts/sql/010_add_app_v3_bill_fields.sql); the report link is in "
                "reform_impacts.model_notes only"
            )
        record["model_notes"]["app_report_url"] = scored["app_report_url"]
        supabase.table("reform_impacts").update(
            {"model_notes": record["model_notes"]}
        ).eq("id", record["id"]).execute()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--reform-id", help="Read reform_params from Supabase")
    source.add_argument(
        "--reform-json",
        help="A publish-reform config file: id, state, label, reform, baseline",
    )
    parser.add_argument(
        "--year", type=int, help="Analysis year (default: the reform's first year)"
    )
    parser.add_argument(
        "--multi-year",
        action="store_true",
        help="Store each year in model_notes.impacts_by_year",
    )
    parser.add_argument(
        "--through",
        type=int,
        help="With --multi-year: run every year from --year through this one",
    )
    parser.add_argument(
        "--output",
        help="Write the reform_impacts row and report link here; nothing to Supabase",
    )
    parser.add_argument(
        "--write",
        action="store_true",
        help="Upsert reform_impacts and set the research report link",
    )
    args = parser.parse_args(argv)

    api = PublicAPI.from_env()
    if api is None:
        print(
            "PUBLIC_API_CLIENT_ID and PUBLIC_API_CLIENT_SECRET aren't set; score with compute_impacts.py"
        )
        return 2

    supabase = None
    if args.reform_id or args.write:
        from supabase import create_client

        supabase = create_client(os.environ["SUPABASE_URL"], os.environ["SUPABASE_KEY"])
    if args.reform_id:
        reform = load_reform(supabase, args.reform_id)
    else:
        reform = json.loads(Path(args.reform_json).read_text())
    year = args.year or effective_year(reform["reform"])
    years = list(range(year, (args.through or year) + 1)) if args.multi_year else [year]

    # Before any compute, so a missing 014 stops the run early. The owner is
    # never printed.
    owner = report_owner(supabase, reform["id"]) if args.write else None
    print(
        f"Scoring {reform['id']} ({reform['state'].upper()}) through the Public API, {years[0]}-{years[-1]}"
    )
    if owner is None:
        print("  without --write, the saved report gets a random owner that isn't kept")
    scored = score(api, reform, years, owner=owner)
    baseline_params = reform.get("_stored_baseline_params") or baseline_values(reform)
    record = record_for(
        reform, scored, baseline_params, args.multi_year, reform.get("_stored_notes")
    )
    revenue = record["budgetary_impact"]["stateRevenueImpact"]
    print(f"  revenue change {revenue:,.0f}; report {scored['app_report_url']}")

    if args.output:
        Path(args.output).write_text(
            json.dumps(
                {
                    "record": record,
                    "app_report_id": scored["app_report_id"],
                    "app_report_url": scored["app_report_url"],
                },
                indent=1,
                default=str,
            )
        )
        print(f"  wrote {args.output}")
    if args.write:
        write(supabase, record, scored)
        print("  saved to reform_impacts")
    return 0


if __name__ == "__main__":
    sys.exit(main())
