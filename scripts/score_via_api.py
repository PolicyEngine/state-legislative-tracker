#!/usr/bin/env python3
"""Score a bill through the Public API App v3 uses (p451), not a local run.

The numbers are then App v3's numbers: the same dataset (the ACS local-area
release for a state) and model version, from the same cache. A --write run
also saves an App v3 report anyone can open, as a team report, and the bill's
review PR links it. A run without --write or --save-report saves no team
report, so App v3 lists nothing new: through API v1 it saves no report at
all; through API v2, scoring itself creates an API v2 economy report for
each year, which no team report names.

It scores through API v1 or API v2, as the TRACKER_REPORT_API setting says
(--report-api overrides it for one run, but can't lift paused for a run that
saves or writes):

- unset or v1: API v1. An API v1 policy, then API v1's economy route for
  each year; --write and --save-report then save an API v1 report holding
  the latest year's result, which the team report names (legacy_report_id).
- v2: API v2. An API v2 policy (POST /v2/policies, each parameter named by
  its model-catalog ID), then an API v2 economy report for each year (POST
  /v2/reports), read until its run ends. --write and --save-report point
  the team report at the latest year's API v2 report and its run
  (report_id, current_run_id). reform_impacts.policy_id is null, since the
  column holds API v1 policy numbers; model_notes keeps the API v2 policy,
  report and run IDs.
- paused: --write, --save-report and --delete-report are refused, while API
  v1 report outputs move to API v2; a run that only scores scores through
  API v1.

The result is written in the shapes scripts/compute_impacts.py writes
(scripts/db_schema.py), so the tracker and App v3 read it unchanged. Two
differences, because the API reports them differently:

- district rows carry each district's population (people) and relative
  change; householdsAffected, totalBenefit and the district poverty changes
  stay null, since the API result has no district household counts or
  poverty;
- policyengine_us_version and the dataset come from the result's
  policyengine_bundle, the versions the API ran (through API v2: the run's
  country package version and data revision, named as
  compute_impacts.STATE_DATASETS names that revision; dataset_from_report).

Usage:
    python scripts/score_via_api.py --reform-id ga-hb12-2027 --output /tmp/ga-hb12.json
    python scripts/score_via_api.py --reform-id ga-hb12-2027 --write
    python scripts/score_via_api.py --reform-json /tmp/reform-config.json --output out.json
    python scripts/score_via_api.py --reform-id ok-sb2156 --year 2026 --multi-year --through 2028 --write
    python scripts/score_via_api.py --reform-json /tmp/reform-config.json --save-report
    python scripts/score_via_api.py --reform-id ga-hb12-2027 --delete-report
    python scripts/score_via_api.py --reform-id ga-hb12-2027 --report-api v2 --output /tmp/ga-hb12.json

--through needs --multi-year and a year no earlier than --year (or the
reform's first year). The saved report shows the latest year scored, the
year the record's root fields hold.

Each bill's report is a team report: a user-report association with no user,
which API v1 holds for the tracker's own server client (save_report). A bill
that already has one from an earlier --write run keeps it: it is pointed at
the new numbers, so its link stays the same.

- --write saves or repoints the bill's team report, upserts reform_impacts
  and stores the link on the bill (research.app_report_id and
  app_report_url).
- --save-report saves a new team report and writes nothing to Supabase: a
  run against API v1 staging, or a look at a report before --write. On any
  API but API v1 production it prints the team report's ID only, since App
  v3 at policyengine.org opens API v1 production's reports alone.
- --delete-report deletes the bill's team report and clears its link,
  scoring nothing.

--write and --delete-report change the link App v3 at policyengine.org
follows, so they run against API v1 production only.

Needs PUBLIC_API_CLIENT_ID and PUBLIC_API_CLIENT_SECRET (scripts/public_api.py):
a server client whose token carries the internal_api:access permission,
which every run needs, and the team_reports:write permission, which
--write, --save-report and --delete-report need as well. --reform-id,
--write and --delete-report also need SUPABASE_URL and SUPABASE_KEY. They
can be set in .env.local or .env. A reform that names a built-in
policyengine-us reform (_use_reform) has no Public API form and is
refused: score it with compute_impacts.py.
Scoring through API v2 also needs numpy, pyyaml and python-dotenv, since it
reads compute_impacts.py's list of state datasets. A reform that names a
bracket (a "brackets[N]" step) needs policyengine-us installed, through
either API, to read the bracket's name in the model (model_parameter_name),
and compute_impacts.py's own needs (numpy, pyyaml, python-dotenv).
"""

from __future__ import annotations

import argparse
import functools
import json
import os
import re
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from public_api import PublicAPI, PublicAPIError, load_env  # noqa: E402

COUNTRY = "us"
SOURCE_NOTE = "Scored by the state legislative tracker through the Public API"
# Which Congress's districts a dataset assigns households to, for the map.
DISTRICT_CONGRESS = {"microcosm-us-2024-local": 119, "policyengine-us-data": 119}
# API v2 names a dataset by the model catalog's name for its file; API v1's
# economy route and compute_impacts.STATE_DATASETS name it by its release
# family. Each catalog name the tracker knows, by its family.
CATALOG_DATASET_FAMILIES = {"populace_us_2024_acs_local": "microcosm-us-2024-local"}
INTRA_LABELS = {
    "Gain more than 5%": "gainMore5Pct",
    "Gain less than 5%": "gainLess5Pct",
    "No change": "noChange",
    "Lose less than 5%": "loseLess5Pct",
    "Lose more than 5%": "loseMore5Pct",
}
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# A step into a scale's list of brackets, as compute_impacts walks a
# stored name (schedule.brackets[0].rate).
_BRACKET_STEP = re.compile(r"(?:^|\.)brackets\[\d+\]")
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


@functools.cache
def _model_parameters():
    """The installed policyengine-us's parameter tree, built once; None when
    policyengine-us isn't installed."""
    try:
        from policyengine_us import CountryTaxBenefitSystem
    except ImportError:
        return None
    return CountryTaxBenefitSystem().parameters


def model_parameter_name(path: str) -> str:
    """The model's own name for a stored parameter name, the name API v2's
    model catalog and API v1's policy check take.

    Stored reforms name a parameter as compute_impacts walks it, where
    "brackets[N]" can step into a scale's list of brackets:
    gov.states.ga.tax.income.main.single.brackets[0].rate is the model's
    gov.states.ga.tax.income.main.single[0].rate. But a scale may itself be
    called brackets (gov.irs.income.amt.brackets), whose first rate the
    model names gov.irs.income.amt.brackets[0].rate, so the text can't say
    which a name means. The installed policyengine-us resolves it, walking
    the name as compute_impacts does; a name with no such step is the
    model's already. Raises ValueError when policyengine-us isn't installed
    or has no such parameter."""
    if not _BRACKET_STEP.search(path):
        return path
    parameters = _model_parameters()
    if parameters is None:
        raise ValueError(
            f"{path} names a bracket; install policyengine-us so its name in "
            "the model can be read"
        )
    from compute_impacts import _resolve_parameter

    try:
        return _resolve_parameter(parameters, path).name
    except (AttributeError, IndexError, KeyError, TypeError):
        raise ValueError(f"policyengine-us has no parameter {path}") from None


def policy_data(reform_params: dict) -> dict:
    """reform_params as API v1's and API v2's policy data: internal keys
    out, each parameter under the model's own name (model_parameter_name),
    and every period a full start.stop key. _skip_params matches the stored
    names. Two stored names for one parameter are refused, since
    compute_impacts applies both and one would replace the other here."""
    if reform_params.get("_use_reform"):
        raise ValueError(
            f"the reform uses the built-in reform {reform_params['_use_reform']!r}, which "
            "the Public API can't take as policy data; score it with compute_impacts.py"
        )
    skip = tuple(reform_params.get("_skip_params") or ())
    data, stored_names = {}, {}
    for path, values in reform_params.items():
        if path.startswith("_") or (skip and path.startswith(skip)):
            continue
        name = model_parameter_name(path)
        if name in stored_names:
            raise ValueError(
                f"{stored_names[name]} and {path} both name the parameter {name}"
            )
        stored_names[name] = path
        if not isinstance(values, dict):
            values = {"2026-01-01.2100-12-31": values}
        data[name] = {_period_key(k): v for k, v in values.items()}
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


def dataset_from_report(item: dict) -> dict:
    """dataset_from_bundle's dict for an API v2 report read at a succeeded
    run: the data revision the run used (the result's data_version; for a
    state run, the Hugging Face commit of the file it loaded) and the
    country package version it ran (run.country_package_version).

    The dataset is named as API v1's economy route names the same file, so
    compute_impacts, the app's dataset label and the map read an API v2
    score as they read an API v1 one:

    - a revision compute_impacts.STATE_DATASETS lists gets that source's
      name and release, so compute_impacts reruns the bill on that file;
    - any other revision of a file whose catalog name (the report's
      dataset_name) is in CATALOG_DATASET_FAMILIES gets that release
      family's name, with the revision as its version: compute_impacts then
      stops on it ("Add that build back"), as it does for an API v1 score of
      a build it doesn't list, rather than rerun it on the 2026 files;
    - any other file keeps the catalog's name.

    API v2 reports neither the dataset's file nor its SHA-256, nor its
    release's name."""
    from compute_impacts import STATE_DATASETS

    run = item.get("run") or {}
    result = item.get("result") or {}
    revision = result.get("data_version") or None
    catalog_name = item.get("dataset_name")
    name = CATALOG_DATASET_FAMILIES.get(catalog_name, catalog_name)
    version = revision
    for source in STATE_DATASETS.values():
        if revision and source.get("revision") == revision:
            name = source["dataset_name"]
            version = source.get("dataset_version") or revision
            break
    return {
        "name": name,
        "version": version,
        "revision": revision,
        "sha256": None,
        "model_version": run.get("country_package_version")
        or result.get("model_version"),
        "uri": None,
    }


def map_result(result: dict, state: str, dataset: dict | None = None) -> dict:
    """An API economy result as compute_impacts' impacts dict.

    For a state, stateRevenueImpact is the API's state_tax_revenue_impact:
    the change in the state tax total the API counts for each household.
    compute_impacts sums the change in state_income_tax over tax units, so
    the two measures are close but not the same variable, and a bill scored
    both ways need not match to the dollar.

    dataset tags the district results (dataset_from_report for an API v2
    result); by default it is read from the policyengine_bundle API v1 adds
    to its results."""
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
    if dataset is None:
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


def district_congress_notes(impacts: dict) -> dict:
    """compute_impacts.district_congress_notes: which Congress's districts
    the district results use, and the dataset revision they came from. Empty
    without district results."""
    congress = impacts.get("districtCongress")
    if not impacts.get("districtImpacts") or congress is None:
        return {}
    notes = {"district_congress": congress}
    if impacts.get("districtDatasetRevision"):
        notes["district_dataset_revision"] = impacts["districtDatasetRevision"]
    return notes


# ============== Scoring ==============


def analysis_years(year: int, through: int | None, multi_year: bool) -> list[int]:
    """The years to score: year alone, or with multi_year every year from
    year through `through`. --through without --multi-year, or before the
    first year, is refused (ValueError) rather than ignored."""
    if through is None:
        return [year]
    if not multi_year:
        raise ValueError(
            "--through needs --multi-year; without it only one year is scored"
        )
    if through < year:
        raise ValueError(f"--through {through} is before the first year, {year}")
    return list(range(year, through + 1))


def score(
    api, reform: dict, years: list[int], *, report_api: str = "v1", log=print
) -> dict:
    """Run the reform for each year, through API v1 (report_api "v1", the
    default) or API v2 ("v2": score_through_api_v2). Nothing is saved in
    App v3 here: save_report does that, on --write and --save-report runs only.

    reform: {"id", "state", "label", "reform", "baseline"?} (publish-reform's
    config shape). The dataset is the latest year's, as the record's root
    fields are."""
    if report_api == "v2":
        return score_through_api_v2(api, reform, years, log=log)
    if report_api != "v1":
        raise ValueError(f"report_api must be v1 or v2, not {report_api!r}")
    years = sorted(set(years))
    if not years:
        raise ValueError("no years to score")
    state = reform["state"].lower()
    region = "us" if state == "us" else f"state/{state}"
    label = reform.get("label") or reform["id"]
    # Both policies' data first, so a name the model lacks stops the run
    # before either policy is made.
    reform_data = policy_data(reform["reform"])
    baseline_data = policy_data(reform["baseline"]) if reform.get("baseline") else None
    policy_id = api.create_policy(COUNTRY, reform_data, label)
    baseline_id = 0
    if baseline_data is not None:
        baseline_id = api.create_policy(COUNTRY, baseline_data, f"{label} (baseline)")
    log(
        f"  policy {policy_id} over {'current law' if baseline_id == 0 else f'policy {baseline_id}'}, {region}"
    )

    by_year, results, datasets = {}, {}, {}
    for year in years:
        log(f"  economy {year}...")
        results[year] = api.economy(COUNTRY, policy_id, baseline_id, region, year)
        by_year[year] = map_result(results[year], state)
        datasets[year] = dataset_from_bundle(results[year])
    return {
        "policy_id": policy_id,
        "baseline_policy_id": baseline_id,
        "region": region,
        "label": label,
        # Set by save_report on a --write or --save-report run.
        "report_id": None,
        "app_report_id": None,
        "app_report_url": None,
        "dataset": datasets[years[-1]],
        "datasets_by_year": datasets,
        "impacts_by_year": by_year,
        "results": results,
        "years": years,
    }


def save_report(api, scored: dict, *, existing: str | None = None, log=print) -> dict:
    """Save the App v3 report: the team report readers open, which API v1
    holds for this server client, naming the latest year's report (the year
    record_for puts at the root). Through API v1 that report is made here,
    from two simulations and the year's result. Through API v2 scoring made
    it already, so the team report names it and the run it shows
    (scored["report_id"], scored["run_id"]). Returns {report_id,
    app_report_id, app_report_url}; app_report_url is None unless the client
    talks to the production API (api.production), whose reports alone App v3
    at policyengine.org opens.

    existing is the bill's team report from an earlier --write run
    (saved_report_id). It is pointed at the new report, keeping its UUID and
    link, so reruns leave no old team report behind. When API v1 has no team
    report of this client with that ID (404: it is gone, another client
    created it, or it is a user-report association saved before team
    reports), a new team report is saved and the old one is left as it is.
    Any other refusal stops the run (an API v2 report named on a team report
    the move of API v1 report outputs hasn't reached gets 400)."""
    year = scored["years"][-1]
    fields = {"name": scored["label"], "source_note": SOURCE_NOTE}
    if scored.get("report_api") == "v2":
        report_id = scored["report_id"]
        legacy_report = ()
        fields.update(report_id=report_id, current_run_id=scored["run_id"])
    else:
        region = scored["region"]
        # The economy route reads policy 0 as current law; a simulation needs
        # the stored current-law policy itself.
        baseline_sim = api.create_simulation(
            COUNTRY, region, scored["baseline_policy_id"] or current_law_id()
        )
        reform_sim = api.create_simulation(COUNTRY, region, scored["policy_id"])
        report_id = api.create_report(COUNTRY, baseline_sim, reform_sim, year)
        api.complete_report(COUNTRY, report_id, scored["results"][year])
        legacy_report = (report_id,)  # the team report's legacy_report_id
    report_uuid = None
    if existing:
        try:
            report_uuid = api.repoint_team_report(
                COUNTRY, existing, *legacy_report, **fields
            )
            log(
                f"  pointed the bill's team report {report_uuid} at report "
                f"{report_id} ({year})"
            )
        except PublicAPIError as error:
            if error.status != 404:
                raise
            log(
                f"  the bill's report {existing} isn't a team report of this client "
                "(404); saving a new team report and leaving that one as it is"
            )
    if report_uuid is None:
        report_uuid = api.save_team_report(COUNTRY, *legacy_report, **fields)
        log(f"  saved team report {report_uuid} for report {report_id} ({year})")
    return {
        "report_id": report_id,
        "app_report_id": report_uuid,
        "app_report_url": (
            api.report_url(COUNTRY, report_uuid) if api.production else None
        ),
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
    # The tree policy_data reads bracket names from, built once. One that
    # fails to build stops the run; only a missing policyengine-us is passed.
    params = _model_parameters()
    if params is None:
        print("  Warning: policyengine-us isn't installed; baseline_params left empty")
        return None
    from compute_impacts import _period_start, _plain, _resolve_parameter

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


# ============== API v2 ==============

# The setting that chooses the API a run scores and saves bills' reports
# through: unset or "v1" for API v1, "v2" for API v2, or "paused", which
# refuses every run that saves or changes a team report or writes to
# Supabase (a run that only scores still scores, through API v1).
# --report-api overrides it for one run, except that it can't lift paused
# for a run that saves or writes.
REPORT_API_VARIABLE = "TRACKER_REPORT_API"
REPORT_APIS = ("v1", "v2", "paused")


def report_api_setting(value: str | None) -> str:
    """A TRACKER_REPORT_API value as v1, v2 or paused; unset or empty is v1.
    Any other value is refused (ValueError), so a mistyped setting can't
    fall back to API v1 unnoticed."""
    if not value:
        return "v1"
    if value not in REPORT_APIS:
        raise ValueError(
            f"{REPORT_API_VARIABLE} must be v1, v2 or paused (unset means v1), "
            f"not {value!r}"
        )
    return value


def score_through_api_v2(api, reform: dict, years: list[int], *, log=print) -> dict:
    """score() through API v2: an API v2 policy for the reform (and one for
    its baseline policy, if it has one; otherwise current law), then an API
    v2 economy report for each year, read once its run has ended. A failed
    run stops the run (PublicAPIError) before anything is saved.

    The reports exist once scored, so report_id and run_id are already the
    latest year's (the year record_for puts at the root), which the bill's
    team report names; reports_by_year has every year's."""
    years = sorted(set(years))
    if not years:
        raise ValueError("no years to score")
    state = reform["state"].lower()
    region = "us" if state == "us" else f"state/{state}"
    label = reform.get("label") or reform["id"]
    # Both policies' data first, so a name the model lacks stops the run
    # before either policy is made.
    reform_data = policy_data(reform["reform"])
    baseline_data = policy_data(reform["baseline"]) if reform.get("baseline") else None
    policy_id = api.create_v2_policy(COUNTRY, reform_data)
    baseline_id = None
    if baseline_data is not None:
        baseline_id = api.create_v2_policy(COUNTRY, baseline_data)
    over = "current law" if baseline_id is None else f"policy {baseline_id}"
    log(f"  API v2 policy {policy_id} over {over}, {region}")

    by_year, results, datasets, reports = {}, {}, {}, {}
    for year in years:
        report_id, run_id = api.create_economy_report(
            COUNTRY,
            year=year,
            region=region,
            reform_policy_id=policy_id,
            baseline_policy_id=baseline_id,
        )
        log(f"  economy report {report_id} ({year}), run {run_id}...")
        item = api.economy_report(COUNTRY, report_id, run_id)
        if not item.get("result"):
            raise PublicAPIError(
                f"the API v2 report {report_id}'s run {run_id} succeeded with no result"
            )
        results[year] = item["result"]
        datasets[year] = dataset_from_report(item)
        by_year[year] = map_result(results[year], state, datasets[year])
        reports[year] = {"report_id": report_id, "run_id": run_id}
    latest = reports[years[-1]]
    return {
        "report_api": "v2",
        "policy_id": policy_id,
        "baseline_policy_id": baseline_id,
        "region": region,
        "label": label,
        "report_id": latest["report_id"],
        "run_id": latest["run_id"],
        "reports_by_year": reports,
        # Set by save_report on a --write or --save-report run.
        "app_report_id": None,
        "app_report_url": None,
        "dataset": datasets[years[-1]],
        "datasets_by_year": datasets,
        "impacts_by_year": by_year,
        "results": results,
        "years": years,
    }


def _notes_dict(notes) -> dict:
    """Stored model_notes as a dict (older rows may hold a JSON string)."""
    if isinstance(notes, str):
        try:
            notes = json.loads(notes)
        except json.JSONDecodeError:
            return {}
    return dict(notes) if isinstance(notes, dict) else {}


def record_for(
    reform: dict,
    scored: dict,
    baseline_params: dict | None,
    multi_year: bool,
    existing_notes: dict | None = None,
) -> dict:
    """The reform_impacts row, as compute_impacts.write_to_supabase writes it.

    The root fields, analysis_year and the dataset come from the latest year
    scored. With multi_year, each year goes into model_notes.impacts_by_year
    with its own dataset and district tags, and the other years and notes
    already stored are kept. Without it, model_notes is replaced, as
    compute_impacts' single-year write replaces it, so no impacts_by_year
    from an earlier run is left beside the new numbers.

    An API v2 score (score_through_api_v2) keeps its policy UUIDs, report
    and run in model_notes, and leaves the policy_id column empty: that
    column holds API v1 policy numbers (an integer)."""
    api_v2 = scored.get("report_api") == "v2"
    latest = scored["years"][-1]
    root = scored["impacts_by_year"][latest]
    dataset = scored["dataset"]
    datasets = scored.get("datasets_by_year") or {}
    notes = {}
    if multi_year:
        notes = _notes_dict(existing_notes)
        by_year = dict(notes.get("impacts_by_year") or {})
        for year in scored["years"]:
            impacts = scored["impacts_by_year"][year]
            year_dataset = datasets.get(year) or dataset
            entry = {
                "budgetaryImpact": impacts["budgetaryImpact"],
                "povertyImpact": impacts["povertyImpact"],
                "childPovertyImpact": impacts["childPovertyImpact"],
                "winnersLosers": impacts["winnersLosers"],
                "decileImpact": impacts["decileImpact"],
                "districtImpacts": impacts.get("districtImpacts"),
                "computedAt": impacts["computedAt"],
                "datasetName": year_dataset["name"],
                "datasetVersion": year_dataset["version"],
            }
            district = district_congress_notes(impacts)
            if district:
                entry["districtCongress"] = district["district_congress"]
                if "district_dataset_revision" in district:
                    entry["districtDatasetRevision"] = district[
                        "district_dataset_revision"
                    ]
            by_year[str(year)] = entry
        notes["impacts_by_year"] = by_year
        # The root district results are this write's, so the root tag is too.
        notes.pop("district_congress", None)
        notes.pop("district_dataset_revision", None)
    notes.update(
        {
            "analysis_year": latest,
            "scored_via": "api_v2" if api_v2 else "public_api",
            "policy_id": scored["policy_id"],
            "baseline_policy_id": scored["baseline_policy_id"],
            "report_id": scored.get("report_id"),
            "dataset_uri": dataset["uri"],
            "dataset_sha256": dataset["sha256"],
            **district_congress_notes(root),
        }
    )
    if api_v2:
        notes["run_id"] = scored.get("run_id")
    else:
        notes.pop("run_id", None)
    return {
        "id": reform["id"],
        "computed": True,
        "computed_at": root["computedAt"],
        "policy_id": None if api_v2 else scored["policy_id"],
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


REPORT_COLUMNS = ("app_report_id", "app_report_url")


def _missing_column(err, columns=REPORT_COLUMNS) -> bool:
    """A missing-column error (PostgREST PGRST204, Postgres 42703) that
    names one of columns. Any other error, such as a not-null violation, is
    not one, so it is raised rather than read as a missing migration."""
    text = str(err)
    return any(code in text for code in ("PGRST204", "42703")) and any(
        column in text for column in columns
    )


def saved_report_id(supabase, reform_id: str) -> str | None:
    """The bill's App v3 report from an earlier --write run, or None:
    research.app_report_id, or before migration 010 the link
    store_report_link keeps in reform_impacts.model_notes."""
    value = None
    try:
        rows = (
            supabase.table("research")
            .select("app_report_id")
            .eq("id", reform_id)
            .execute()
            .data
        )
        value = rows[0].get("app_report_id") if rows else None
    except Exception as e:
        if not _missing_column(e):
            raise
    if not value:
        rows = (
            supabase.table("reform_impacts")
            .select("model_notes")
            .eq("id", reform_id)
            .execute()
            .data
        )
        url = _notes_dict(rows[0].get("model_notes") if rows else None).get(
            "app_report_url"
        )
        value = str(url).rstrip("/").rsplit("/", 1)[-1] if url else None
    try:
        return str(uuid.UUID(str(value))) if value else None
    except ValueError:
        return None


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


def _link_in_notes(supabase, reform_id: str, report_url, notes) -> None:
    """Keep the report link in reform_impacts.model_notes, or drop it when
    report_url is None: where the link lives before migration 010."""
    if notes is None:
        rows = (
            supabase.table("reform_impacts")
            .select("model_notes")
            .eq("id", reform_id)
            .execute()
            .data
        )
        notes = rows[0].get("model_notes") if rows else None
    notes = _notes_dict(notes)
    if report_url:
        notes["app_report_url"] = report_url
    elif "app_report_url" in notes:
        del notes["app_report_url"]
    else:
        return
    supabase.table("reform_impacts").update({"model_notes": notes}).eq(
        "id", reform_id
    ).execute()


def store_report_link(
    supabase, reform_id: str, report_uuid, report_url, notes=None
) -> None:
    """Set the bill's report link (research.app_report_id and
    app_report_url), or clear it when report_uuid is None. Before migration
    010 the link lives in reform_impacts.model_notes instead. notes is the
    model_notes just written, when the caller has it; otherwise they are
    read."""
    research = {"app_report_id": report_uuid, "app_report_url": report_url}
    try:
        supabase.table("research").update(research).eq("id", reform_id).execute()
    except Exception as error:
        if not _missing_column(error):
            raise
        if "research" not in _MISSING_WARNED:
            _MISSING_WARNED.add("research")
            print(
                "  Warning: research has no app_report_id/app_report_url yet (apply "
                "scripts/sql/010_add_app_v3_bill_fields.sql); the report link is in "
                "reform_impacts.model_notes only"
            )
        _link_in_notes(supabase, reform_id, report_url, notes)
        return
    if report_uuid is None:
        # A link kept before migration 010 would otherwise be read back as
        # the bill's report (saved_report_id).
        _link_in_notes(supabase, reform_id, None, notes)


def write(supabase, record: dict, scored: dict) -> None:
    supabase.table("reform_impacts").upsert(record).execute()
    store_report_link(
        supabase,
        record["id"],
        scored["app_report_id"],
        scored["app_report_url"],
        notes=record["model_notes"],
    )


def delete_unlinked_report(
    api, supabase, reform_id: str, report_uuid: str, prefix: str = "  "
) -> None:
    """Delete a team report just saved for a bill whose link to it may not
    have been stored. API v1 lists no client's team reports, so one the bill
    doesn't link to could never be found again.

    A link update can commit and still raise in the client (a connection
    dropped while the answer is read), so the bill's link is read again
    first. The team report stays when the bill links to it, or when the link
    can't be read: a team report no bill links to is only clutter, but a link
    to a deleted one opens nothing. Nothing here raises, so the caller's own
    error stays the one reported."""
    try:
        linked = saved_report_id(supabase, reform_id)
    except Exception as error:
        print(
            f"{prefix}kept team report {report_uuid}: couldn't read whether the "
            f"bill links to it ({error})"
        )
        return
    if linked == report_uuid:
        print(f"{prefix}kept team report {report_uuid}: the bill links to it")
        return
    try:
        deleted = api.delete_team_report(COUNTRY, report_uuid)
    except Exception as error:
        print(
            f"{prefix}couldn't delete team report {report_uuid}, which the bill "
            f"doesn't link to: {error}"
        )
        return
    if deleted:
        print(
            f"{prefix}deleted team report {report_uuid}: the bill's link wasn't stored"
        )
    else:
        print(
            f"{prefix}team report {report_uuid}, which the bill doesn't link to, "
            "is already gone"
        )


def delete_report(api, supabase, reform_id: str) -> None:
    """Delete the bill's team report and clear its link. A link API v1 no
    longer holds as this client's team report is cleared too."""
    existing = saved_report_id(supabase, reform_id)
    if existing is None:
        print(f"{reform_id} has no report to delete")
        return
    deleted = api.delete_team_report(COUNTRY, existing)
    store_report_link(supabase, reform_id, None, None)
    if deleted:
        print(f"{reform_id}: deleted team report {existing} and cleared its link")
    else:
        print(
            f"{reform_id}: API v1 has no team report of this client with ID "
            f"{existing} (it is gone, or not this client's); cleared the link"
        )


def _amount(value) -> str:
    return "n/a" if value is None else f"{value:,.0f}"


def main(argv=None) -> int:
    load_env()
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
        help="Write the reform_impacts row (and, with --write or --save-report, "
        "the report's ID and link) here",
    )
    report = parser.add_mutually_exclusive_group()
    report.add_argument(
        "--write",
        action="store_true",
        help="Save or repoint the bill's team report, upsert reform_impacts and "
        "set the research report link (API v1 production only). Without it, "
        "nothing is written to Supabase",
    )
    report.add_argument(
        "--save-report",
        action="store_true",
        help="Save a new team report and print its ID, writing nothing to "
        "Supabase; on API v1 production, print its link too",
    )
    report.add_argument(
        "--delete-report",
        action="store_true",
        help="Delete the bill's team report and clear its link, scoring nothing "
        "(API v1 production only; needs --reform-id)",
    )
    parser.add_argument(
        "--report-api",
        choices=REPORT_APIS,
        help=f"Score through API v1 or API v2, or pause saving (default: the "
        f"{REPORT_API_VARIABLE} setting, else v1). Paused refuses --write, "
        "--save-report and --delete-report and scores through API v1; a paused "
        "setting holds those runs whatever this option says",
    )
    args = parser.parse_args(argv)
    try:
        setting = report_api_setting(os.environ.get(REPORT_API_VARIABLE))
    except ValueError as error:
        parser.error(str(error))
    report_api = args.report_api or setting
    # A paused setting holds every run that saves or writes: --report-api
    # can't lift it, only choose the API of a run that only scores.
    if "paused" in (setting, report_api) and (
        args.write or args.save_report or args.delete_report
    ):
        source = "" if setting == "paused" else " (--report-api paused)"
        parser.error(
            f"{REPORT_API_VARIABLE} is paused{source}: bills' team reports and "
            "reform_impacts rows are not changed while API v1 report outputs "
            "move to API v2, whatever --report-api says; run without --write, "
            "--save-report and --delete-report to score only"
        )
    # Paused scores through API v1, saving nothing (refused above).
    scoring_api = "v2" if report_api == "v2" else "v1"
    if args.delete_report:
        if not args.reform_id:
            parser.error("--delete-report needs --reform-id, a bill stored in Supabase")
        if args.year or args.multi_year or args.through or args.output:
            parser.error(
                "--delete-report scores nothing: drop --year, --multi-year, "
                "--through and --output"
            )
    if args.through is not None and not args.multi_year:
        parser.error("--through needs --multi-year; without it only one year is scored")

    api = PublicAPI.from_env()
    if api is None:
        print(
            "PUBLIC_API_CLIENT_ID and PUBLIC_API_CLIENT_SECRET aren't set; score with compute_impacts.py"
        )
        return 2
    if (args.write or args.delete_report) and not api.production:
        parser.error(
            "--write and --delete-report change the report link App v3 at "
            "policyengine.org follows, so they need API v1 production; against "
            "another API, use --save-report"
        )

    supabase = None
    if args.reform_id or args.write:
        from supabase import create_client

        supabase = create_client(os.environ["SUPABASE_URL"], os.environ["SUPABASE_KEY"])
    if args.delete_report:
        delete_report(api, supabase, args.reform_id)
        return 0
    if args.reform_id:
        reform = load_reform(supabase, args.reform_id)
    else:
        reform = json.loads(Path(args.reform_json).read_text())
    try:
        years = analysis_years(
            args.year or effective_year(reform["reform"]),
            args.through,
            args.multi_year,
        )
    except ValueError as e:
        parser.error(str(e))

    # Before any compute, so a database error stops the run early.
    existing = saved_report_id(supabase, reform["id"]) if args.write else None
    if existing and scoring_api == "v1":
        # API v1 refuses (400) to point a team report that names an API v2
        # report (one an API v2 --write saved, or one API v1's move of saved
        # records reached) back at an API v1 report. Stop before scoring, so
        # no API v1 report is left behind.
        linked = api.team_report(COUNTRY, existing)
        if linked and linked.get("report_id"):
            parser.error(
                f"{reform['id']}'s team report {existing} names an API v2 report, "
                "and API v1 won't point it back at an API v1 report: score it "
                f"through API v2 ({REPORT_API_VARIABLE}=v2 or --report-api v2)"
            )
    print(
        f"Scoring {reform['id']} ({reform['state'].upper()}) through API "
        f"{scoring_api}, {years[0]}-{years[-1]}"
    )
    scored = score(api, reform, years, report_api=scoring_api)
    # Before the team report is saved, since it may read current law from
    # policyengine-us: the team report has no link until write() stores it.
    baseline_params = reform.get("_stored_baseline_params") or baseline_values(reform)
    # A team report this --write run saved, until the bill links to it.
    unlinked = None
    if args.write or args.save_report:
        scored.update(save_report(api, scored, existing=existing))
        if args.write and scored["app_report_id"] != existing:
            unlinked = scored["app_report_id"]
        if not scored["app_report_url"]:
            print(
                "  not API v1 production: App v3 at policyengine.org can't open "
                "this team report, so it has no link there"
            )
    else:
        print(
            "  no App v3 report saved: without --write or --save-report the run "
            "only scores"
        )
    try:
        record = record_for(
            reform,
            scored,
            baseline_params,
            args.multi_year,
            reform.get("_stored_notes"),
        )
        revenue = record["budgetary_impact"]["stateRevenueImpact"]
        report = (
            f"; report {scored['app_report_url']}" if scored["app_report_url"] else ""
        )
        print(f"  revenue change {_amount(revenue)} ({years[-1]}){report}")
        if args.write:
            write(supabase, record, scored)
            unlinked = None
    except BaseException:
        # Whatever stopped the run (an interrupt included), a team report the
        # bill doesn't link to could never be found again.
        if unlinked:
            delete_unlinked_report(api, supabase, reform["id"], unlinked)
        raise
    if args.write:
        print("  saved to reform_impacts")

    # After the bill's link is stored, so a bad path can't leave a team
    # report unlinked.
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
    return 0


if __name__ == "__main__":
    sys.exit(main())
