#!/usr/bin/env python3
"""
Compute reform impacts locally using PolicyEngine Microsimulation.

This script runs everything locally (no API calls) for:
- Efficiency: single simulation pass for state + district results
- Consistency: uses same methodology as policyengine.py / policyengine-api

Methodology matches:
- policyengine.py/src/policyengine/outputs/ (poverty, decile, aggregate)
- policyengine-api/tests/unit/endpoints/economy/test_compare.py (winners/losers buckets)

Usage:
    python scripts/compute_impacts.py --reform-id sc-h4216
    python scripts/compute_impacts.py --list
    python scripts/compute_impacts.py --force --reform-id ut-sb60
"""

import argparse
import json
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import yaml

# Load environment variables from .env.local
from dotenv import load_dotenv
_script_dir = Path(__file__).parent
_env_path = _script_dir.parent / '.env.local'
if _env_path.exists():
    load_dotenv(_env_path)

# Import schema utilities for consistent data formatting
from db_schema import (
    format_budgetary_impact,
    format_poverty_impact,
    format_winners_losers,
    format_decile_impact,
    format_district_impact,
)

# =============================================================================
# CONFIGURATION
# =============================================================================

# State FIPS codes for district filtering
STATE_FIPS = {
    "AL": 1, "AK": 2, "AZ": 4, "AR": 5, "CA": 6, "CO": 8, "CT": 9, "DE": 10,
    "FL": 12, "GA": 13, "HI": 15, "ID": 16, "IL": 17, "IN": 18, "IA": 19,
    "KS": 20, "KY": 21, "LA": 22, "ME": 23, "MD": 24, "MA": 25, "MI": 26,
    "MN": 27, "MS": 28, "MO": 29, "MT": 30, "NE": 31, "NV": 32, "NH": 33,
    "NJ": 34, "NM": 35, "NY": 36, "NC": 37, "ND": 38, "OH": 39, "OK": 40,
    "OR": 41, "PA": 42, "RI": 44, "SC": 45, "SD": 46, "TN": 47, "TX": 48,
    "UT": 49, "VT": 50, "VA": 51, "WA": 53, "WV": 54, "WI": 55, "WY": 56,
    "DC": 11,
}

# Number of congressional districts per state (2023 apportionment)
STATE_DISTRICTS = {
    "AL": 7, "AK": 1, "AZ": 9, "AR": 4, "CA": 52, "CO": 8, "CT": 5, "DE": 1,
    "FL": 28, "GA": 14, "HI": 2, "ID": 2, "IL": 17, "IN": 9, "IA": 4,
    "KS": 4, "KY": 6, "LA": 6, "ME": 2, "MD": 8, "MA": 9, "MI": 13,
    "MN": 8, "MS": 4, "MO": 8, "MT": 2, "NE": 3, "NV": 4, "NH": 2,
    "NJ": 12, "NM": 3, "NY": 26, "NC": 14, "ND": 1, "OH": 15, "OK": 5,
    "OR": 6, "PA": 17, "RI": 2, "SC": 7, "SD": 1, "TN": 9, "TX": 38,
    "UT": 4, "VT": 1, "VA": 11, "WA": 10, "WV": 2, "WI": 8, "WY": 1,
    "DC": 0,
}

# Winners/losers thresholds for district-level classification
# (Statewide uses BOUNDS/LABELS matching API intra_decile_impact)
GAIN_LESS_5PCT_THRESHOLD = 0.001     # > 0.1% = winner
NO_CHANGE_THRESHOLD = -0.001         # <= -0.1% = loser


# =============================================================================
# SUPABASE CLIENT
# =============================================================================

def get_supabase_client():
    """Get Supabase client. Returns None if credentials not set."""
    try:
        from supabase import create_client
    except ImportError:
        print("Error: supabase package not installed")
        print("Run: pip install supabase")
        return None

    url = os.environ.get("SUPABASE_URL")
    key = os.environ.get("SUPABASE_KEY")

    if not url or not key:
        return None

    return create_client(url, key)


def load_reforms_from_db(supabase, reform_id=None):
    """Load reform configs from database."""
    query = supabase.table("research").select(
        "id, state, title, description, url, "
        "reform_impacts(reform_params, computed, dataset_name, dataset_version)"
    ).in_("type", ["bill", "blog"])

    if reform_id:
        query = query.eq("id", reform_id)

    result = query.execute()

    reforms = []
    for r in result.data:
        impact_data = r.get("reform_impacts")
        if not impact_data:
            continue

        if isinstance(impact_data, list):
            impact_data = impact_data[0] if impact_data else {}

        reform_params = impact_data.get("reform_params")
        if not reform_params:
            continue

        reforms.append({
            "id": r["id"],
            "state": r["state"].lower(),
            "label": r["title"],
            "reform": reform_params,
            "description": r.get("description", ""),
            "bill_url": r.get("url"),
            "computed": impact_data.get("computed", False),
            # Both, so a stored score on a pinned build (an ACS local-area
            # build) stays on that build after a later one becomes the
            # default (stored_state_dataset_source matches on the version).
            "dataset_name": impact_data.get("dataset_name"),
            "dataset_version": impact_data.get("dataset_version"),
        })

    return reforms


# =============================================================================
# MICROSIMULATION
# =============================================================================

# Per-state datasets with congressional-district geocoding. Each source says
# which Congress's districts it assigns households to; every analysis stores
# that as model_notes.district_congress so the map draws matching boundaries.
# Choose a source with --state-dataset or the TRACKER_STATE_DATASET variable.
STATE_DATASETS = {
    # The archived policyengine-us-data files, built from 119th Congress block
    # assignments (make_block_cd_distributions.py:
    # fetch_block_to_district_map(119)). Pinned to the Hugging Face repo's
    # head commit (2026-05-31), so every run reads the same files. (The pin
    # set on 2026-11-24, 21280dca, was not a commit of this repo, so every
    # download failed.)
    "us-data-cd119": {
        "dataset_name": "policyengine-us-data",
        "repo_id": "policyengine/policyengine-us-data",
        "filename": "states/{state}.h5",
        "revision": "6c57bd6043d7ead3ea3e9bcc51ac509732a67cfe",
        "district_congress": 119,
    },
    # The Microcosm ACS local-area release that policyengine.py 6.20.x runs
    # state regions on, so App v3's state reports and these scores share a
    # dataset. Its 119th Congress districts come from the 2020 PUMA ladder
    # (microcosm us_puma_ladder_2020 -> cd_119). The national file needs
    # about 100 GB of memory to load, so this reads the per-state slices
    # child-poverty-impact-dashboard cut from it
    # (scripts/build_populace_state_slices.py): each state's households and
    # everyone in them, weights unchanged. They live on a Modal Volume;
    # every fetched slice must match its SHA-256 in the pinned manifest.
    "acs-local-766b7c7": {
        "dataset_name": "microcosm-us-2024-local",
        "dataset_version": "populace-us-2024-buildo-acs-local-766b7c7-20261017T030317Z",
        "modal_volume": "cpid-populace-slices",
        "filename": "766b7c7/{state}.h5",
        "manifest": "acs_local_766b7c7_slices.json",
        # The Hugging Face commit of the national file the slices were cut
        # from (populace_us_2024_acs_local.h5, sha256 3ce781c4...838d6c),
        # the one policyengine.py 6.20.0 pins.
        "revision": "28f355b8931d14fd9705ebe818554f578f1719d6",
        "district_congress": 119,
        "format": "single_year",
    },
    # Add the 120th Congress source here once the microcosm release that
    # assigns households to 120th districts exists (microcosm #1526).
}
# New scores use the ACS local-area release; a stored score (the 2026
# analyses) keeps the dataset it was computed on.
#
# The tracker shares this dataset with App v3, but not the model version:
# publish-reform.yml installs the newest policyengine-us, while App v3 runs
# policyengine-us 2.2.2 through policyengine.py 6.20.0. The same reform can
# therefore give different numbers in the two.
DEFAULT_STATE_DATASET = "acs-local-766b7c7"
LEGACY_STATE_DATASET = "us-data-cd119"
DATASET_MANIFESTS = Path(__file__).parent / "data"
DATASET_CACHE = Path(
    os.environ.get("TRACKER_DATASET_CACHE")
    or Path.home() / ".cache" / "policyengine-tracker"
)


def state_dataset_source(name: str | None = None) -> dict:
    """The state dataset source to use: the argument, then
    TRACKER_STATE_DATASET, then the default."""
    name = name or os.environ.get("TRACKER_STATE_DATASET") or DEFAULT_STATE_DATASET
    if name not in STATE_DATASETS:
        raise ValueError(
            f"Unknown state dataset {name!r}; choose from {sorted(STATE_DATASETS)}"
        )
    return {"name": name, **STATE_DATASETS[name]}


def stored_state_dataset_source(name: str | None, version: str | None) -> tuple[dict, str]:
    """The source a stored score was computed on, from its dataset_name and
    dataset_version, and how it was matched.

    A pinned build (a source with a dataset_version, such as an ACS
    local-area build) matches on its version, so a score stays on its own
    build after a later build becomes the default. A source without a pinned
    version (the 2026 files, whose stored version is the installed
    policyengine-us-data package) matches on its name. A stored name no
    source carries, or none, is a score from before the tracker recorded
    its state files: those all ran on the 2026 files.
    """
    if version:
        for key, source in STATE_DATASETS.items():
            if source.get("dataset_version") == version:
                return state_dataset_source(key), "matched on its version"
    for key, source in STATE_DATASETS.items():
        if not source.get("dataset_version") and source["dataset_name"] == name:
            return state_dataset_source(key), "matched on its name"
    family = [k for k, s in STATE_DATASETS.items() if s["dataset_name"] == name]
    if family:
        if version:
            raise ValueError(
                f"The stored score is on {name} {version}, which STATE_DATASETS no "
                f"longer lists. Add that build back to rescore on it, or choose "
                f"another source with --state-dataset."
            )
        key = DEFAULT_STATE_DATASET if DEFAULT_STATE_DATASET in family else family[0]
        return state_dataset_source(key), "no stored version; matched on its name"
    return (
        state_dataset_source(LEGACY_STATE_DATASET),
        "scored before the tracker recorded its state files",
    )


def choose_state_dataset(reform: dict, name: str | None = None) -> tuple[dict, str]:
    """The state dataset a reform scores on, and why.

    An explicit choice (``--state-dataset``, else TRACKER_STATE_DATASET)
    wins. Otherwise a stored score keeps the source it was computed on (a
    recompute or another year of a 2026 analysis stays on the 2026 files,
    and an ACS local-area score on its own build), and a new score uses the
    ACS local-area release.
    """
    chosen = name or os.environ.get("TRACKER_STATE_DATASET")
    if chosen:
        return state_dataset_source(chosen), "chosen explicitly"
    stored_name = reform.get("dataset_name")
    stored_version = reform.get("dataset_version")
    if not stored_name and not reform.get("computed"):
        return state_dataset_source(DEFAULT_STATE_DATASET), "new score"
    source, how = stored_state_dataset_source(stored_name, stored_version)
    stored = " ".join(str(v) for v in (stored_name, stored_version) if v) or "no dataset"
    return source, f"keeps its stored score's source, {source['name']} (stored: {stored}; {how})"


def slice_manifest(source: dict) -> dict:
    """The pinned SHA-256 (and size) of each state's slice of a sliced source."""
    return json.loads((DATASET_MANIFESTS / source["manifest"]).read_text())["slices"]


def _sha256(path: Path) -> str:
    import hashlib

    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 24), b""):
            digest.update(block)
    return digest.hexdigest()


def fetch_modal_slice(state: str, source: dict) -> str:
    """Download a state's slice from its Modal Volume, once, and check it.

    Needs the modal package and Modal credentials (MODAL_TOKEN_ID and
    MODAL_TOKEN_SECRET, or a local `modal token` profile). Raises unless
    the file matches the manifest's SHA-256.
    """
    state_upper = state.upper()
    expected = slice_manifest(source)[state_upper]["sha256"]
    path = DATASET_CACHE / source["name"] / f"{state_upper}.h5"
    if path.exists() and _sha256(path) == expected:
        print(f"    Using cached {state_upper} slice ({source['name']})")
        return str(path)
    import modal

    print(f"    Downloading {state_upper} slice ({source['name']}) from Modal...")
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_suffix(".part")
    volume = modal.Volume.from_name(source["modal_volume"])
    with open(partial, "wb") as f:
        f.writelines(volume.read_file(source["filename"].format(state=state_upper)))
    actual = _sha256(partial)
    if actual != expected:
        partial.unlink()
        raise ValueError(
            f"{state_upper} slice from {source['modal_volume']} has SHA-256 {actual}, "
            f"not the pinned {expected}"
        )
    partial.replace(path)
    print(f"    Dataset ready: {path}")
    return str(path)


def open_state_dataset(path: str, source: dict):
    """What a Microsimulation takes as its dataset: the file's path, or, for
    a single-year slice, the loaded dataset with its missing parent IDs set.

    The ASEC/PUF records of the ACS local-area release leave parent_1_id and
    parent_2_id missing (the ACS records store 0, "unknown"); current
    policyengine-us refuses missing inputs, so they become 0 too. The fill
    is needed only because the tracker runs the newest policyengine-us:
    App v3's 2.2.2 reads the slices as they are.
    """
    if source.get("format") != "single_year":
        return path
    from policyengine_us.data import USSingleYearDataset

    dataset = USSingleYearDataset(file_path=path)
    fill_missing_parent_ids(dataset.person)
    return dataset


def fill_missing_parent_ids(person) -> None:
    for column in ("parent_1_id", "parent_2_id"):
        if column in person.columns:
            person[column] = person[column].fillna(0).astype("int64")


def state_dataset_version(source: dict) -> str:
    """Version string stored with the analysis. Sources without a pinned
    version keep the old behavior: the installed policyengine-us-data."""
    return source.get("dataset_version") or get_installed_version("policyengine-us-data")


def get_state_dataset(state: str, source: dict | None = None) -> str:
    """Download a state's dataset: a sliced source's file from its Modal
    Volume, any other from Hugging Face."""
    source = source or state_dataset_source()
    if source.get("modal_volume"):
        return fetch_modal_slice(state, source)
    try:
        from huggingface_hub import hf_hub_download
    except ImportError:
        raise ImportError(
            "huggingface_hub not installed. Run: pip install huggingface_hub"
        )

    state_upper = state.upper()
    filename = source["filename"].format(state=state_upper)

    print(f"    Downloading {state_upper} dataset ({source['name']}) from Hugging Face...")
    dataset_path = hf_hub_download(
        repo_id=source["repo_id"],
        filename=filename,
        repo_type="model",
        revision=source.get("revision"),
    )
    print(f"    Dataset ready: {dataset_path}")
    return dataset_path


def get_national_dataset():
    """National dataset for federal reforms: the current policyengine-us
    default (populace-us). Returning None lets Microsimulation use its
    default, so this tracks the model's dataset version automatically.
    """
    from policyengine_us import Microsimulation

    default = getattr(Microsimulation, "default_dataset", None)
    print(f"    Using national default dataset: {default}")
    return None


def get_builtin_reform(reform_name: str):
    """Get a built-in reform class from policyengine-us by name."""
    # Map of supported built-in reforms
    builtin_reforms = {
        "ut_hb210_s2": "policyengine_us.reforms.states.ut.ut_hb210_s2",
        "ut_hb210": "policyengine_us.reforms.states.ut.ut_hb210",
        "va_hb979": "policyengine_us.reforms.states.va.hb979.va_hb979_reform",
        "ny_s04487_newborn_credit": "policyengine_us.reforms.states.ny.s04487.ny_s04487_newborn_credit",
        "sc_h4216": "policyengine_us.reforms.states.sc.h4216.sc_h4216",
    }

    if reform_name not in builtin_reforms:
        raise ValueError(f"Unknown built-in reform: {reform_name}")

    module_path = builtin_reforms[reform_name]
    import importlib
    module = importlib.import_module(module_path)

    # Get the reform class (usually named same as the reform or with _reform suffix)
    if hasattr(module, reform_name):
        return getattr(module, reform_name)
    elif hasattr(module, f"create_{reform_name}"):
        # Some reforms use a factory function
        return getattr(module, f"create_{reform_name}")()
    else:
        raise ValueError(f"Could not find reform class in {module_path}")


def _resolve_parameter(params, param_path: str):
    """Walk a parameter path, including array indices like "brackets[0]"."""
    import re

    param = params
    for part in param_path.split("."):
        match = re.match(r"(\w+)\[(\d+)\]", part)
        if match:
            param = getattr(param, match.group(1))[int(match.group(2))]
        else:
            param = getattr(param, part)
    return param


def _period_start(period: str) -> str:
    """The start date of a reform_params period key."""
    if "." in period and len(period) > 10:
        return period.split(".")[0]
    return period if "-" in period else f"{period}-01-01"


def _plain(value):
    """A parameter value as JSON can hold it (numpy scalars and arrays included)."""
    if hasattr(value, "tolist"):
        return value.tolist()
    if hasattr(value, "item"):
        return value.item()
    return value


def baseline_parameter_values(baseline, reform_params: dict) -> dict:
    """Each reform parameter's value under the baseline the run used.

    Same shape as reform_params, {path: {period: value}}, read at the start of
    each period the reform sets. For a bill still in the legislature that is
    current law; for an enacted bill scored with baseline_json it is the
    prior-law counterfactual — the only record of what the bill changed once
    policyengine-us includes it. Stored as reform_impacts.baseline_params.
    """
    params = baseline.tax_benefit_system.parameters
    values = {}
    for param_path, periods in reform_params.items():
        if param_path.startswith("_"):
            continue
        try:
            param = _resolve_parameter(params, param_path)
        except (AttributeError, IndexError):
            print(f"    Baseline value skipped (no such parameter): {param_path}")
            continue
        if not callable(param) or not hasattr(param, "values_list"):
            print(f"    Baseline value skipped (not a single parameter): {param_path}")
            continue
        keys = periods.keys() if isinstance(periods, dict) else ["2026-01-01.2100-12-31"]
        values[param_path] = {key: _plain(param(_period_start(key))) for key in keys}
    return values


def create_reform_class(reform_params: dict):
    """Create a PolicyEngine Reform class from parameter dict.

    Special keys:
    - _use_reform: Name of a built-in policyengine-us reform to apply
    - _skip_params: List of parameter prefixes to skip (handled by built-in reform)
    """
    import re
    from policyengine_core.reforms import Reform
    from policyengine_core.periods import instant

    # Check for built-in reform (use .get() to avoid mutating the input dict,
    # which gets written back to Supabase later)
    builtin_reform_name = reform_params.get("_use_reform")
    skip_prefixes = reform_params.get("_skip_params", [])

    # Filter out internal keys and parameters that the built-in reform handles
    filtered_params = {}
    for param_path, values in reform_params.items():
        if param_path.startswith("_"):
            continue
        should_skip = False
        for prefix in skip_prefixes:
            if param_path.startswith(prefix):
                should_skip = True
                break
        if not should_skip:
            filtered_params[param_path] = values

    def modify_params(params):
        for param_path, values in filtered_params.items():
            param = params
            # Split path and handle array indices like "brackets[0]"
            parts = param_path.split(".")
            for part in parts:
                # Check for array index notation: "brackets[0]"
                match = re.match(r"(\w+)\[(\d+)\]", part)
                if match:
                    attr_name = match.group(1)
                    index = int(match.group(2))
                    # Get the list attribute and index into it
                    param = getattr(param, attr_name)[index]
                else:
                    param = getattr(param, part)
            for period, value in values.items():
                if "." in period and len(period) > 10:
                    start_str, stop_str = period.split(".")
                else:
                    start_str = period if "-" in period else f"{period}-01-01"
                    stop_str = "2100-12-31"
                param.update(
                    start=instant(start_str),
                    stop=instant(stop_str),
                    value=value
                )
        return params

    # If using a built-in reform, combine it with parameter modifications
    if builtin_reform_name:
        builtin_reform = get_builtin_reform(builtin_reform_name)

        class CombinedReform(Reform):
            def apply(self):
                # Apply the built-in reform first
                # Note: policyengine-us may have already applied this via structural
                # reforms if in_effect=true was set in parameters. We catch the
                # VariableNameConflictError to handle this gracefully.
                try:
                    builtin_reform.apply(self)
                except Exception as e:
                    if "already defined" in str(e):
                        # Variable already exists from structural reform - that's fine
                        pass
                    else:
                        raise
                # Then apply any additional parameter modifications
                if filtered_params:
                    self.modify_parameters(modify_params)

        return CombinedReform

    # Standard parameter-only reform
    class DynamicReform(Reform):
        def apply(self):
            self.modify_parameters(modify_params)

    return DynamicReform


def run_simulations(
    state: str,
    reform_params: dict,
    year: int = 2026,
    baseline_params: dict | None = None,
    state_dataset: dict | None = None,
):
    """
    Run baseline and reform microsimulations.

    ``baseline_params`` overrides the baseline with a custom parameter set —
    needed when scoring an ENACTED bill that is already current law in the
    installed policyengine-us release. There the counterfactual (prior law)
    is the baseline and the bill's parameters are the reform, so impacts come
    out with the bill's true effect and correct signs.

    Returns tuple of (baseline, reformed) Microsimulation objects.
    """
    from policyengine_us import Microsimulation

    # Federal reforms (state == "us") run nationally on the current default
    # dataset (populace-us); state reforms use the geocoded state dataset for
    # district impacts. get_national_dataset() returns None so Microsimulation
    # uses its default.
    if state == "us":
        path = get_national_dataset()
        source = {}
    else:
        source = state_dataset or state_dataset_source()
        path = get_state_dataset(state, source)

    def dataset():
        # A loaded dataset each, so neither simulation sees the other's inputs.
        return open_state_dataset(path, source) if path else None

    ReformClass = create_reform_class(reform_params)

    print("    Running baseline simulation...")
    if baseline_params:
        BaselineClass = create_reform_class(baseline_params)
        baseline = (
            Microsimulation(reform=BaselineClass, dataset=dataset())
            if path
            else Microsimulation(reform=BaselineClass)
        )
    else:
        baseline = Microsimulation(dataset=dataset()) if path else Microsimulation()

    print("    Running reform simulation...")
    reformed = (
        Microsimulation(reform=ReformClass, dataset=dataset())
        if path
        else Microsimulation(reform=ReformClass)
    )

    return baseline, reformed


# =============================================================================
# IMPACT CALCULATIONS (matching policyengine.py methodology)
# =============================================================================

def compute_budgetary_impact(baseline, reformed, state: str, year: int = 2026) -> dict:
    """
    Compute state revenue impact.

    Matches policyengine.py ProgramStatistics approach:
    - calculate() returns weighted MicroSeries, so .sum() is already weighted
    - sum(household_weight raw values) for household count
    """
    # calculate() returns MicroSeries with tax_unit_weight — .sum() is weighted.
    # Federal reforms score against federal income tax; states against theirs.
    revenue_var = "income_tax" if state == "us" else "state_income_tax"
    baseline_revenue = baseline.calculate(revenue_var, year).sum()
    reform_revenue = reformed.calculate(revenue_var, year).sum()
    revenue_change = float(reform_revenue - baseline_revenue)

    # Household count: sum of raw weight values (not weighted sum)
    total_households = int(baseline.calculate("household_weight", year).values.sum())

    return format_budgetary_impact(
        state_revenue_impact=revenue_change,
        households=total_households,
    )


def compute_poverty_impact(baseline, reformed, state: str, year: int = 2026, child_only: bool = False) -> dict:
    """
    Compute poverty rate change.

    Matches policyengine.py poverty_impact() exactly:
    - calculate() returns weighted MicroSeries (person_weight)
    - .mean() gives weighted poverty rate
    - Child filter: age < 18
    """
    # calculate() returns MicroSeries with person_weight already attached
    baseline_poverty = baseline.calculate("person_in_poverty", year)
    reform_poverty = reformed.calculate("person_in_poverty", year)

    if child_only:
        age = baseline.calculate("age", year)
        baseline_rate = float(baseline_poverty[age < 18].mean())
        reform_rate = float(reform_poverty[age < 18].mean())
    else:
        baseline_rate = float(baseline_poverty.mean())
        reform_rate = float(reform_poverty.mean())

    return format_poverty_impact(
        baseline_rate=baseline_rate,
        reform_rate=reform_rate,
    )


def compute_winners_losers(baseline, reformed, state: str, year: int = 2026) -> dict:
    """
    Compute winners/losers breakdown.

    Matches policyengine.py intra_decile_impact() exactly:
    - BOUNDS/LABELS loop with (income_change > lower) & (income_change <= upper)
    - people[in_both].sum() / people[in_decile].sum() proportions
    - "all" = arithmetic mean of 10 decile proportions
    """
    # calculate() returns weighted MicroSeries (household_weight)
    baseline_income = baseline.calculate("household_net_income", year)
    reform_income = reformed.calculate("household_net_income", year)
    people = baseline.calculate("household_count_people", year)
    decile = baseline.calculate("household_income_decile", year).values

    # Relative change formula (matching API fix in policyengine-api#3283)
    absolute_change = (reform_income - baseline_income).values
    capped_baseline_income = np.maximum(baseline_income.values, 1)
    income_change = absolute_change / capped_baseline_income

    # BOUNDS/LABELS approach matching API intra_decile_impact()
    outcome_groups = {}
    all_outcomes = {}
    BOUNDS = [-np.inf, -0.05, -1e-3, 1e-3, 0.05, np.inf]
    LABELS = [
        "Lose more than 5%",
        "Lose less than 5%",
        "No change",
        "Gain less than 5%",
        "Gain more than 5%",
    ]
    for lower, upper, label in zip(BOUNDS[:-1], BOUNDS[1:], LABELS):
        outcome_groups[label] = []
        for i in range(1, 11):
            in_decile = decile == i
            in_group = (income_change > lower) & (income_change <= upper)
            in_both = in_decile & in_group

            people_in_both = people[in_both].sum()
            people_in_decile = people[in_decile].sum()

            if people_in_decile == 0 and people_in_both == 0:
                people_in_proportion = 0.0
            else:
                people_in_proportion = float(people_in_both / people_in_decile)

            outcome_groups[label].append(people_in_proportion)

        all_outcomes[label] = sum(outcome_groups[label]) / 10

    # Map API labels to our frontend camelCase format
    return format_winners_losers(
        gain_more_5pct=all_outcomes["Gain more than 5%"],
        gain_less_5pct=all_outcomes["Gain less than 5%"],
        no_change=all_outcomes["No change"],
        lose_less_5pct=all_outcomes["Lose less than 5%"],
        lose_more_5pct=all_outcomes["Lose more than 5%"],
        decile_breakdown={
            "gain_more_5pct": outcome_groups["Gain more than 5%"],
            "gain_less_5pct": outcome_groups["Gain less than 5%"],
            "no_change": outcome_groups["No change"],
            "lose_less_5pct": outcome_groups["Lose less than 5%"],
            "lose_more_5pct": outcome_groups["Lose more than 5%"],
        },
    )


def compute_decile_impact(baseline, reformed, state: str, year: int = 2026) -> dict:
    """
    Compute average income change by decile.

    Matches policyengine.py decile_impact() exactly:
    - calculate() returns weighted MicroSeries (household_weight)
    - groupby decile for relative and average breakdowns
    - Filter out negative decile values (decile >= 0)
    """
    # calculate() returns weighted MicroSeries (household_weight)
    baseline_income = baseline.calculate("household_net_income", year)
    reform_income = reformed.calculate("household_net_income", year)

    # Filter out negative decile values (matching API)
    decile = baseline.calculate("household_income_decile", year)
    baseline_income_filtered = baseline_income[decile >= 0]
    reform_income_filtered = reform_income[decile >= 0]

    income_change = reform_income_filtered - baseline_income_filtered

    # Relative: weighted sum of change / weighted sum of baseline income
    rel_income_change_by_decile = (
        income_change.groupby(decile).sum()
        / baseline_income_filtered.groupby(decile).sum()
    )

    # Average: weighted sum of change / weighted count (sum of weights)
    avg_income_change_by_decile = (
        income_change.groupby(decile).sum()
        / baseline_income_filtered.groupby(decile).count()
    )

    rel_decile_dict = rel_income_change_by_decile.to_dict()
    avg_decile_dict = avg_income_change_by_decile.to_dict()

    return format_decile_impact(
        relative={int(k): v for k, v in rel_decile_dict.items()},
        average={int(k): v for k, v in avg_decile_dict.items()},
    )


def at_large_district_geoids(geoids, state_fips: int, num_districts: int):
    """Read an at-large state's district 00 as district 1.

    Microcosm numbers the one district of an at-large state 00 (Alaska 200,
    Delaware 1000); the 2026 files and the map use 01 (201, 1001). Other
    states pass through unchanged.
    """
    if num_districts != 1:
        return geoids
    return np.where(geoids == state_fips * 100, state_fips * 100 + 1, geoids)


def compute_district_impacts(baseline, reformed, state: str, year: int = 2026) -> dict:
    """
    Compute impacts by congressional district.

    Uses raw .values arrays for per-district slicing, then MicroSeries
    for weighted aggregation within each district.
    """
    from microdf import MicroSeries

    state_upper = state.upper()

    if state_upper not in STATE_FIPS:
        print(f"  Skipping district impacts: state {state_upper} not in STATE_FIPS")
        return {}

    num_districts = STATE_DISTRICTS.get(state_upper, 0)
    if num_districts == 0:
        print(f"  Skipping district impacts: {state_upper} has no districts")
        return {}

    state_fips = STATE_FIPS[state_upper]

    # Extract raw arrays for per-district slicing (can't use MicroSeries here
    # because we need to create sub-arrays for each district)
    baseline_income = baseline.calculate("household_net_income", year).values
    reform_income = reformed.calculate("household_net_income", year).values
    household_weight = baseline.calculate("household_weight", year).values
    household_count_people = baseline.calculate("household_count_people", year).values
    household_income_decile = baseline.calculate("household_income_decile", year).values
    cd_geoid = at_large_district_geoids(
        baseline.calculate("congressional_district_geoid", year).values,
        state_fips,
        num_districts,
    )

    # Person-level raw arrays for per-district poverty
    baseline_poverty_person = baseline.calculate("person_in_poverty", year).values.astype(float)
    reform_poverty_person = reformed.calculate("person_in_poverty", year).values.astype(float)
    person_weight = baseline.calculate("person_weight", year).values
    person_age = baseline.calculate("age", year).values
    person_cd_geoid = at_large_district_geoids(
        baseline.calculate("congressional_district_geoid", year, map_to="person").values,
        state_fips,
        num_districts,
    )

    # Check if congressional district data is available
    unique_geoids = np.unique(cd_geoid)
    if len(unique_geoids) == 1 and unique_geoids[0] == 0:
        print("    Warning: Congressional district data not available")
        return {}

    # Every household should sit in one of the state's districts
    # (state_fips * 100 + 1..n). Anything else means the dataset uses a
    # different encoding or district plan than this script expects.
    expected_geoids = {state_fips * 100 + n for n in range(1, num_districts + 1)}
    found_geoids = {int(g) for g in unique_geoids}
    unexpected = sorted(found_geoids - expected_geoids)
    missing = sorted(expected_geoids - found_geoids)
    if unexpected or missing:
        print(
            f"    Warning: district GEOIDs don't match {state_upper}'s {num_districts} "
            f"districts (unexpected {unexpected[:10]}, missing {missing[:10]})"
        )

    # Compute relative change for winners calculation (matching API fix in policyengine-api#3283)
    absolute_change = reform_income - baseline_income
    capped_baseline = np.maximum(baseline_income, 1)
    relative_change = absolute_change / capped_baseline

    district_impacts = {}

    for district_num in range(1, num_districts + 1):
        district_geoid = state_fips * 100 + district_num
        in_district = cd_geoid == district_geoid

        if not np.any(in_district):
            continue

        # Average benefit using MicroSeries (matching API district approach)
        baseline_district_income = MicroSeries(
            baseline_income[in_district], weights=household_weight[in_district],
        )
        reform_district_income = MicroSeries(
            reform_income[in_district], weights=household_weight[in_district],
        )
        # API: (reform.sum() - baseline.sum()) / baseline.count()
        total_benefit = float(reform_district_income.sum() - baseline_district_income.sum())
        total_households = float(baseline_district_income.count())
        avg_benefit = total_benefit / total_households if total_households > 0 else 0

        # Winners/losers using same pattern as intra_decile_impact
        district_people = MicroSeries(
            household_count_people[in_district],
            weights=household_weight[in_district],
        )
        district_decile = household_income_decile[in_district]
        district_relative = relative_change[in_district]
        is_winner = district_relative > GAIN_LESS_5PCT_THRESHOLD
        is_loser = district_relative <= NO_CHANGE_THRESHOLD

        winner_proportions = []
        loser_proportions = []
        for decile in range(1, 11):
            in_decile = district_decile == decile
            if not np.any(in_decile):
                winner_proportions.append(0.0)
                loser_proportions.append(0.0)
                continue
            people_in_decile = district_people[in_decile].sum()
            winners_in_decile = district_people[in_decile & is_winner].sum()
            losers_in_decile = district_people[in_decile & is_loser].sum()
            if people_in_decile == 0 and winners_in_decile == 0:
                winner_proportions.append(0.0)
            else:
                winner_proportions.append(float(winners_in_decile / people_in_decile))
            if people_in_decile == 0 and losers_in_decile == 0:
                loser_proportions.append(0.0)
            else:
                loser_proportions.append(float(losers_in_decile / people_in_decile))

        winners_share = sum(winner_proportions) / 10
        losers_share = sum(loser_proportions) / 10

        # Poverty using person_in_poverty and age < 18 (matching API poverty_impact)
        in_district_person = person_cd_geoid == district_geoid
        district_person_weight = person_weight[in_district_person]
        district_baseline_poverty = baseline_poverty_person[in_district_person]
        district_reform_poverty = reform_poverty_person[in_district_person]

        if np.sum(district_person_weight) > 0:
            bp = MicroSeries(district_baseline_poverty, weights=district_person_weight)
            rp = MicroSeries(district_reform_poverty, weights=district_person_weight)
            poverty_baseline = float(bp.mean())
            poverty_reform = float(rp.mean())
            poverty_pct_change = ((poverty_reform - poverty_baseline) / poverty_baseline * 100) if poverty_baseline > 0 else 0

            # Child poverty: age < 18 (matching API)
            district_age = person_age[in_district_person]
            child_mask = district_age < 18
            if np.any(child_mask):
                bp_child = MicroSeries(district_baseline_poverty[child_mask], weights=district_person_weight[child_mask])
                rp_child = MicroSeries(district_reform_poverty[child_mask], weights=district_person_weight[child_mask])
                child_poverty_baseline = float(bp_child.mean())
                child_poverty_reform = float(rp_child.mean())
                child_poverty_pct_change = ((child_poverty_reform - child_poverty_baseline) / child_poverty_baseline * 100) if child_poverty_baseline > 0 else 0
            else:
                child_poverty_pct_change = 0
        else:
            poverty_pct_change = 0
            child_poverty_pct_change = 0

        district_id = f"{state_upper}-{district_num}"
        district_impacts[district_id] = format_district_impact(
            district_id=district_id,
            district_name=f"Congressional District {district_num}",
            avg_benefit=avg_benefit,
            households_affected=int(total_households),
            total_benefit=total_benefit,
            winners_share=winners_share,
            losers_share=losers_share,
            poverty_pct_change=poverty_pct_change,
            child_poverty_pct_change=child_poverty_pct_change,
        )

        print(f"    District {district_num}: ${avg_benefit:.0f} avg, {winners_share:.1%} winners, {losers_share:.1%} losers")

    return district_impacts


# =============================================================================
# DATABASE WRITE
# =============================================================================

def get_installed_version(package_name: str) -> str:
    """Get version of an installed Python package."""
    try:
        from importlib.metadata import version
        return version(package_name)
    except Exception:
        return "unknown"


def get_effective_year_from_params(reform_params: dict) -> int:
    """Extract the earliest effective year from reform params."""
    earliest_year = 2100
    for param_path, values in reform_params.items():
        if param_path.startswith("_"):
            continue
        if not isinstance(values, dict):
            continue
        for period_str in values.keys():
            # Parse period string like "2027-01-01.2100-12-31" or "2027-01-01"
            if "." in period_str and len(period_str) > 10:
                start_str = period_str.split(".")[0]
            else:
                start_str = period_str if "-" in period_str else f"{period_str}-01-01"
            try:
                year = int(start_str.split("-")[0])
                if year < earliest_year:
                    earliest_year = year
            except (ValueError, IndexError):
                continue
    return earliest_year if earliest_year < 2100 else 2026


def _resolve_pe_us_version(supabase, reform_id: str, reform_params: dict) -> str:
    """Determine the policyengine-us version to store.

    On re-runs (--force) where reform_params haven't changed, preserve the
    existing version to avoid spuriously bumping it. The stored version acts
    as "minimum API version needed", not "version last computed with".
    """
    current_version = get_installed_version("policyengine-us")

    existing = supabase.table("reform_impacts").select(
        "policyengine_us_version, reform_params"
    ).eq("id", reform_id).execute()

    if existing.data and len(existing.data) > 0:
        old_version = existing.data[0].get("policyengine_us_version")
        old_params = existing.data[0].get("reform_params")
        # If params unchanged and we already have a version, keep the older one
        if old_version and old_params == reform_params:
            return old_version

    return current_version


def district_congress_notes(impacts: dict) -> dict:
    """model_notes fields that say which Congress's districts the district
    results use, and the Hugging Face revision of the state file they came
    from. Empty when there are no district results."""
    congress = impacts.get("districtCongress")
    if not impacts.get("districtImpacts") or congress is None:
        return {}
    notes = {"district_congress": congress}
    if impacts.get("districtDatasetRevision"):
        notes["district_dataset_revision"] = impacts["districtDatasetRevision"]
    return notes


def write_to_supabase(supabase, reform_id: str, impacts: dict, reform_params: dict, analysis_year: int, multi_year: bool = False, baseline_params: dict | None = None, dataset: dict | None = None):
    """Write impacts to Supabase reform_impacts table.

    If multi_year=True, stores impacts in model_notes.impacts_by_year[year] instead of
    overwriting the main impact fields. This allows storing multiple years of impacts.
    """
    pe_us_version = _resolve_pe_us_version(supabase, reform_id, reform_params)
    dataset = dataset or {
        "name": "policyengine-us-data",
        "version": get_installed_version("policyengine-us-data"),
    }

    if multi_year:
        import json
        # Fetch existing record to preserve other years' data
        existing = (
            supabase.table("reform_impacts")
            .select("model_notes,dataset_name,dataset_version")
            .eq("id", reform_id)
            .execute()
        )
        existing_notes = {}
        existing_dataset = {}
        if existing.data and len(existing.data) > 0:
            existing_dataset = {
                "datasetName": existing.data[0].get("dataset_name"),
                "datasetVersion": existing.data[0].get("dataset_version"),
            }
            notes = existing.data[0].get("model_notes")
            if isinstance(notes, dict):
                existing_notes = notes
            elif isinstance(notes, str):
                # Parse if stored as string
                try:
                    existing_notes = json.loads(notes)
                except json.JSONDecodeError:
                    existing_notes = {}
            elif notes is None:
                existing_notes = {}

        # Preserve existing impacts_by_year. Years written before each year
        # recorded its dataset take the stored row's dataset, which every
        # earlier write of the analysis used unless one chose another. A row
        # with no stored version (or no name) gets the name of the source the
        # loader rule maps it to, with no version: the 2026 files for a row
        # from before the tracker recorded its state files.
        impacts_by_year = existing_notes.get("impacts_by_year", {})
        if existing and existing.data:
            if not existing_dataset.get("datasetVersion"):
                source, _ = stored_state_dataset_source(
                    existing_dataset.get("datasetName"), None
                )
                existing_dataset = {
                    "datasetName": source["dataset_name"],
                    "datasetVersion": None,
                }
            for entry in impacts_by_year.values():
                if isinstance(entry, dict) and not entry.get("datasetName"):
                    entry.update(existing_dataset)

        # Add this year's impacts
        year_str = str(analysis_year)
        impacts_by_year[year_str] = {
            "budgetaryImpact": impacts["budgetaryImpact"],
            "povertyImpact": impacts["povertyImpact"],
            "childPovertyImpact": impacts["childPovertyImpact"],
            "winnersLosers": impacts["winnersLosers"],
            "decileImpact": impacts["decileImpact"],
            "districtImpacts": impacts.get("districtImpacts"),
            "computedAt": impacts["computedAt"],
            # Each year names its own dataset: an explicit --state-dataset
            # can put two years of one analysis on different datasets.
            "datasetName": dataset["name"],
            "datasetVersion": dataset["version"],
        }
        congress_notes = district_congress_notes(impacts)
        if congress_notes:
            impacts_by_year[year_str]["districtCongress"] = congress_notes["district_congress"]
            if "district_dataset_revision" in congress_notes:
                impacts_by_year[year_str]["districtDatasetRevision"] = congress_notes["district_dataset_revision"]

        # Merge model_notes
        model_notes = {
            **existing_notes,
            "analysis_year": analysis_year,  # Most recent year computed
            "impacts_by_year": impacts_by_year,
        }
        # The root district results are this write's, so the root tag must be too
        model_notes.pop("district_congress", None)
        model_notes.pop("district_dataset_revision", None)
        model_notes.update(district_congress_notes(impacts))

        record = {
            "id": reform_id,
            "computed": True,
            "computed_at": impacts["computedAt"],
            # Use the latest year's impacts as the default display
            "budgetary_impact": impacts["budgetaryImpact"],
            "poverty_impact": impacts["povertyImpact"],
            "child_poverty_impact": impacts["childPovertyImpact"],
            "winners_losers": impacts["winnersLosers"],
            "decile_impact": impacts["decileImpact"],
            "district_impacts": impacts.get("districtImpacts"),
            "reform_params": reform_params,
            "baseline_params": baseline_params,
            "model_notes": model_notes,
            "policyengine_us_version": pe_us_version,
            "dataset_name": dataset["name"],
            "dataset_version": dataset["version"],
        }
    else:
        model_notes = {
            "analysis_year": analysis_year,
            **district_congress_notes(impacts),
        }

        record = {
            "id": reform_id,
            "computed": True,
            "computed_at": impacts["computedAt"],
            "budgetary_impact": impacts["budgetaryImpact"],
            "poverty_impact": impacts["povertyImpact"],
            "child_poverty_impact": impacts["childPovertyImpact"],
            "winners_losers": impacts["winnersLosers"],
            "decile_impact": impacts["decileImpact"],
            "district_impacts": impacts.get("districtImpacts"),
            "reform_params": reform_params,
            "baseline_params": baseline_params,
            "model_notes": model_notes,
            "policyengine_us_version": pe_us_version,
            "dataset_name": dataset["name"],
            "dataset_version": dataset["version"],
        }

    result = supabase.table("reform_impacts").upsert(record).execute()
    return result


# =============================================================================
# STATUS UPDATE
# =============================================================================

def update_research_status(supabase, reform_id: str, status: str):
    """Update the research table status for a reform.

    Only 'in_review' is allowed here. The 'published' status must ONLY
    be set by the publish-bill GitHub Action on PR merge.
    """
    ALLOWED_STATUSES = {"in_review", "not_modelable"}
    if status not in ALLOWED_STATUSES:
        raise ValueError(
            f"Cannot set status to '{status}' from script. "
            f"Allowed: {ALLOWED_STATUSES}. "
            f"'published' can only be set by the publish-bill GitHub Action on PR merge."
        )
    result = supabase.table("research").update({"status": status}).eq("id", reform_id).execute()
    return result


# =============================================================================
# MAIN
# =============================================================================

# Set by the auto-encode workflow's encode job (p452). The model there may run
# this script, so its reform file and its output must stay inside that
# directory: a file it could write elsewhere might shadow a module the next
# run imports.
FILES_DIR_ENV = "ENCODE_FILES_DIR"


def _inside(path, root) -> bool:
    """Whether path is root or under it, after resolving .. and links."""
    base = Path(root).resolve()
    target = Path(path).resolve()
    return target == base or base in target.parents


def files_dir_error(args, files_dir=None) -> str | None:
    """Why this run can't go ahead in an auto-encode run, or None. Outside
    one (ENCODE_FILES_DIR unset) any run can."""
    files_dir = files_dir if files_dir is not None else os.environ.get(FILES_DIR_ENV)
    if not files_dir:
        return None
    if not args.reform_json:
        return f"{FILES_DIR_ENV} is set: only --reform-json runs, which read no database, can go ahead"
    for flag, value in (("--reform-json", args.reform_json), ("--output", args.output)):
        if value and not _inside(value, files_dir):
            return f"{flag} must be inside {files_dir}/ when {FILES_DIR_ENV} is set"
    return None


def main():
    parser = argparse.ArgumentParser(
        description="Compute reform impacts locally using PolicyEngine Microsimulation",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
    # List all reforms
    python scripts/compute_impacts.py --list

    # Compute impacts for a specific reform
    python scripts/compute_impacts.py --reform-id sc-h4216

    # Force recomputation
    python scripts/compute_impacts.py --force --reform-id ut-sb60
        """
    )
    parser.add_argument(
        "--reform-id",
        type=str,
        help="Only process a specific reform ID (e.g., 'sc-h4216')"
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Force recomputation even if already computed"
    )
    parser.add_argument(
        "--list",
        action="store_true",
        help="List available reforms and exit"
    )
    parser.add_argument(
        "--year",
        type=int,
        default=None,
        help="Simulation year (auto-detects from reform params if not specified)"
    )
    parser.add_argument(
        "--multi-year",
        action="store_true",
        help="Store impacts in impacts_by_year structure (for multi-year analysis)"
    )
    parser.add_argument(
        "--reform-json",
        type=str,
        help="Load a single reform config from a JSON file ({id, state, label, reform}) "
             "instead of the database. Requires --output; no Supabase needed."
    )
    parser.add_argument(
        "--state-dataset",
        type=str,
        choices=sorted(STATE_DATASETS),
        default=None,
        help="State dataset source for every reform in the run (default: "
             "TRACKER_STATE_DATASET, else per reform: the stored score's dataset "
             f"when there is one, else {DEFAULT_STATE_DATASET}). Sets which "
             "Congress's districts the district results use."
    )
    parser.add_argument(
        "--output",
        type=str,
        help="Write the computed reform_impacts record to this JSON file instead of "
             "Supabase (publish later with scripts/publish_analysis.py)"
    )
    args = parser.parse_args()

    refused = files_dir_error(args)
    if refused:
        print(f"Error: {refused}")
        return 1

    offline = bool(args.reform_json)
    if offline and not args.output:
        print("Error: --reform-json requires --output")
        return 1

    supabase = None
    if not offline:
        # Require Supabase
        supabase = get_supabase_client()
        if not supabase:
            print("Error: SUPABASE_URL and SUPABASE_KEY environment variables required")
            print("Run: source .env")
            return 1

    print("=" * 60)
    print("PolicyEngine Impact Calculator (Local)")
    print("=" * 60)

    # Load reforms from a local file (offline) or the database
    if offline:
        with open(args.reform_json) as f:
            config = json.load(f)
        reforms = [{
            "id": config["id"],
            "state": config["state"].lower(),
            "label": config.get("label", config["id"]),
            "reform": config["reform"],
            "baseline": config.get("baseline"),
            "computed": False,
        }]
    else:
        reforms = load_reforms_from_db(supabase, args.reform_id)

    if not reforms:
        if args.reform_id:
            print(f"\nError: Reform '{args.reform_id}' not found or has no reform_params")
        else:
            print("\nNo reforms found with type='bill' and reform_params set")
        return 1

    # List mode
    if args.list:
        print(f"\nFound {len(reforms)} reform(s):\n")
        for r in reforms:
            status = "computed" if r["computed"] else "pending"
            print(f"  {r['id']:30} [{r['state'].upper()}] ({status})")
        return 0

    print(f"\nProcessing {len(reforms)} reform(s)...")

    results = {}

    for reform in reforms:
        reform_id = reform["id"]
        state = reform["state"]

        print(f"\n{'-' * 60}")
        print(f"Reform: {reform['label']}")
        print(f"ID: {reform_id} | State: {state.upper()}")
        print(f"{'-' * 60}")

        # Skip if already computed (unless forced)
        if not args.force and reform["computed"]:
            print("  Already computed (use --force to recompute)")
            results[reform_id] = "skipped"
            continue

        try:
            # New scores use the ACS local-area release; a stored score keeps
            # the dataset it was computed on.
            state_dataset, why = choose_state_dataset(reform, args.state_dataset)
            if state != "us":
                print(
                    f"  State dataset: {state_dataset['name']} ({why}; "
                    f"{state_dataset['district_congress']}th Congress districts)"
                )

            # Determine simulation year: use --year if provided, otherwise detect from reform params
            if args.year:
                sim_year = args.year
            else:
                sim_year = get_effective_year_from_params(reform["reform"])
            print(f"  Analysis year: {sim_year}")

            # Run simulations
            print("  [1/6] Running microsimulations...")
            baseline, reformed = run_simulations(
                state, reform["reform"], sim_year, baseline_params=reform.get("baseline"),
                state_dataset=state_dataset,
            )
            # What the bill changes each parameter FROM, under the baseline used.
            baseline_params = baseline_parameter_values(baseline, reform["reform"])

            # Compute all impacts
            print("  [2/6] Computing budgetary impact...")
            budgetary_impact = compute_budgetary_impact(baseline, reformed, state, sim_year)
            print(f"        Revenue change: ${budgetary_impact['stateRevenueImpact']:,.0f}")

            print("  [3/6] Computing poverty impact...")
            poverty_impact = compute_poverty_impact(baseline, reformed, state, sim_year)
            print(f"        Baseline: {poverty_impact['baselineRate']:.2%} -> Reform: {poverty_impact['reformRate']:.2%}")

            print("  [4/6] Computing child poverty impact...")
            child_poverty_impact = compute_poverty_impact(baseline, reformed, state, sim_year, child_only=True)

            print("  [5/6] Computing winners/losers...")
            winners_losers = compute_winners_losers(baseline, reformed, state, sim_year)
            gain_total = winners_losers['gainMore5Pct'] + winners_losers['gainLess5Pct']
            lose_total = winners_losers['loseLess5Pct'] + winners_losers['loseMore5Pct']
            print(f"        Winners: {gain_total:.1%} | No change: {winners_losers['noChange']:.1%} | Losers: {lose_total:.1%}")

            print("  [6/6] Computing decile and district impacts...")
            decile_impact = compute_decile_impact(baseline, reformed, state, sim_year)
            if state == "us":
                # National dataset has no congressional-district geocoding;
                # federal analyses skip the district breakdown.
                print("        Federal reform — skipping district impacts")
                district_impacts = None
            else:
                district_impacts = compute_district_impacts(baseline, reformed, state, sim_year)

            # Assemble results
            impacts = {
                "computed": True,
                "computedAt": datetime.now(timezone.utc).isoformat(),
                "budgetaryImpact": budgetary_impact,
                "povertyImpact": poverty_impact,
                "childPovertyImpact": child_poverty_impact,
                "winnersLosers": winners_losers,
                "decileImpact": decile_impact,
            }
            if district_impacts:
                impacts["districtImpacts"] = district_impacts
                impacts["districtCongress"] = state_dataset["district_congress"]
                if state_dataset.get("revision"):
                    impacts["districtDatasetRevision"] = state_dataset["revision"]

            # Federal runs on the national default (populace-us); state runs
            # on the chosen geocoded state dataset.
            if state == "us":
                dataset = {
                    "name": "populace-us",
                    "version": get_installed_version("policyengine-us-data"),
                }
            else:
                dataset = {
                    "name": state_dataset["dataset_name"],
                    "version": state_dataset_version(state_dataset),
                }

            if offline:
                # Build the same record write_to_supabase would upsert, but save
                # it to disk; scripts/publish_analysis.py uploads it in CI where
                # the Supabase service key lives.
                record = {
                    "id": reform_id,
                    "computed": True,
                    "computed_at": impacts["computedAt"],
                    "budgetary_impact": impacts["budgetaryImpact"],
                    "poverty_impact": impacts["povertyImpact"],
                    "child_poverty_impact": impacts["childPovertyImpact"],
                    "winners_losers": impacts["winnersLosers"],
                    "decile_impact": impacts["decileImpact"],
                    "district_impacts": impacts.get("districtImpacts"),
                    "reform_params": reform["reform"],
                    "baseline_params": baseline_params,
                    "model_notes": {
                        "analysis_year": sim_year,
                        **district_congress_notes(impacts),
                    },
                    "policyengine_us_version": get_installed_version("policyengine-us"),
                    "dataset_name": dataset["name"],
                    "dataset_version": dataset["version"],
                }
                print(f"  Writing record to {args.output}...")
                with open(args.output, "w") as f:
                    json.dump({"reform_impacts": record}, f, indent=2)
            else:
                # Write to database
                print("  Writing to Supabase...")
                write_to_supabase(
                    supabase, reform_id, impacts, reform["reform"], sim_year, args.multi_year,
                    baseline_params=baseline_params, dataset=dataset,
                )

                # Set status to in_review (skip if already published to avoid taking bills offline)
                current_status = supabase.table("research").select("status").eq("id", reform_id).execute().data
                if current_status and current_status[0].get("status") == "published":
                    print("  Status already 'published' — preserving (not resetting to in_review)")
                else:
                    print("  Setting status to in_review...")
                    update_research_status(supabase, reform_id, "in_review")

            print(f"\n  [OK] Complete!")
            results[reform_id] = "computed"

        except Exception as e:
            print(f"  [ERROR] {e}")
            import traceback
            traceback.print_exc()
            results[reform_id] = f"error: {e}"

    # Summary
    print(f"\n{'=' * 60}")
    print("Summary")
    print(f"{'=' * 60}")
    for reform_id, status in results.items():
        print(f"  {reform_id}: {status}")

    if any("error" in str(s) for s in results.values()):
        return 1
    return 0


if __name__ == "__main__":
    exit(main())
