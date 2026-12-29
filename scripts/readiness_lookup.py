#!/usr/bin/env python3
"""Is the data good enough to score this reform in this state?

A lookup that needs no microsimulation. It answers with two views:

1. Calibration. The reform's parameter paths reach model variables through
   the dependency map App v3 traces from the model (policyengine-app-v2
   app/src/data/flagship/parameterDependencies.json): the variables that
   read a path, the variables downstream of them (what the reform moves) and
   the variables upstream (the inputs that decide who it reaches). The
   lookup matches those variables to the state's calibration targets in the
   Microcosm release (the calibration dashboard's target-diagnostics API),
   reports how closely each one fits, and flags the inputs and totals that
   no target measures. Every target in a release is fitted, so a close fit
   is expected by construction: it shows the inputs are anchored, not that
   the reform's result is right.
2. Scorecard. Claims in the scorecard's published feed for the same state,
   and the nearest scored claims of the same kind anywhere, with the ratio
   of PolicyEngine's value to the outside estimate.

A reform dict whose paths the trace never recorded is "not resolved": the
output lists each such path and says whether no kind matched it or whether
the trace records other parameters of its kind in the state (then the path
is likely mistyped), instead of an empty report.

`--all-kinds` runs every bill kind in scripts/data/readiness_kinds.yaml for
a list of states and writes a gap list: each uncalibrated input, each target
that misses by more than 10%, each comparable claim outside 0.75 to 1.25,
with a proposed owner and an evidence link. A state counts toward a
calibration gap only when the trace records the kind's parameters there,
and toward an untargeted outcome only when the trace has a path from the
kind's readers to it (a homestead exemption that lowers property tax is
no income tax gap).

Usage:
    python scripts/readiness_lookup.py --state GA --kind retirement_exclusion
    python scripts/readiness_lookup.py --state KS --reform-json reform.json
    python scripts/readiness_lookup.py --all-kinds --states GA,CO,KS
    python scripts/readiness_lookup.py --all-kinds          # states of the published bills
    python scripts/readiness_lookup.py --save-fixtures scripts/test_data/readiness

`--all-kinds` without `--states` reads the states of the published bills
from Supabase (SUPABASE_URL and SUPABASE_KEY from the environment or the
gitignored .env; read only). Downloads are cached under
~/.cache/policyengine-tracker/readiness (TRACKER_DATASET_CACHE moves the
base, as in compute_impacts.py); `--refresh` fetches them again. The
dependency map and the scorecard feed come from `main` of their
repositories unless `--app-ref` or `--scorecard-ref` names a commit; the
output records each source's version (release ids, the map's generatedAt,
the feed's build date). `--save-fixtures` cuts the slices the tests run on
(see cut_fixtures).
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import math
import os
import re
import statistics
import sys
import time
import urllib.parse
import urllib.request
from collections import defaultdict
from pathlib import Path

import yaml

# ============== Sources ==============

# The release policyengine.py 6.20.x runs state regions on, so a state
# report in App v3 runs on it. It is the release new scores run on:
# scripts/compute_impacts.py STATE_DATASETS[DEFAULT_STATE_DATASET]
# (dataset_name/dataset_version); test_readiness_lookup.py checks that the
# two agree.
LOCAL_AREA_RELEASE = (
    "microcosm-us-2024-local/populace-us-2024-buildo-acs-local-766b7c7-20261017T030317Z"
)
DASHBOARD_API = (
    "https://calibration-diagnostics.vercel.app/calibration/dashboard/api/"
    "microcosm/target-diagnostics"
)
DASHBOARD_TARGETS_PAGE = (
    "https://calibration-diagnostics.vercel.app/calibration/dashboard/microcosm/targets"
)
# The two GitHub sources take a branch or a commit SHA ({ref}).
DEFAULT_REF = "main"
DEPENDENCY_MAP_URL = (
    "https://raw.githubusercontent.com/PolicyEngine/policyengine-app-v2/{ref}/"
    "app/src/data/flagship/parameterDependencies.json"
)
SCORECARD_URL = (
    "https://raw.githubusercontent.com/PolicyEngine/policyengine-scorecard/{ref}/"
    "data/populations.json"
)
KINDS_FILE = Path(__file__).parent / "data" / "readiness_kinds.yaml"
CACHE_DIR = (
    Path(
        os.environ.get("TRACKER_DATASET_CACHE")
        or Path.home() / ".cache" / "policyengine-tracker"
    )
    / "readiness"
)
USER_AGENT = "policyengine-tracker-readiness/1.0"

# How far to walk the traced graph: App v3 matches up to 6 hops downstream
# (DEFAULT_MAX_DEPTH in parameterDependencies.ts); 4 hops upstream reaches
# the raw inputs (pension income, age) without pulling in the whole model.
DOWNSTREAM_DEPTH = 6
UPSTREAM_DEPTH = 4

# Gap thresholds.
TARGET_MISS = 0.10  # a target that misses by more than 10%
RATIO_BAND = (0.75, 1.25)  # a comparable claim outside this band
NEAREST_CLAIMS = 8
NATIONAL_CLAIMS = 3

OWNER_CALIBRATION = "Microcosm (calibration)"
OWNER_DIAGNOSE = "Diagnose: policyengine-us (rules) or Microcosm (data)"
OWNER_SNAP = "SNAP PRs (microcosm #1714, #1835)"
SNAP_PR_LINK = "https://github.com/PolicyEngine/microcosm/pull/1714"

STATES = {
    "AL": ("Alabama", "01"),
    "AK": ("Alaska", "02"),
    "AZ": ("Arizona", "04"),
    "AR": ("Arkansas", "05"),
    "CA": ("California", "06"),
    "CO": ("Colorado", "08"),
    "CT": ("Connecticut", "09"),
    "DE": ("Delaware", "10"),
    "DC": ("District of Columbia", "11"),
    "FL": ("Florida", "12"),
    "GA": ("Georgia", "13"),
    "HI": ("Hawaii", "15"),
    "ID": ("Idaho", "16"),
    "IL": ("Illinois", "17"),
    "IN": ("Indiana", "18"),
    "IA": ("Iowa", "19"),
    "KS": ("Kansas", "20"),
    "KY": ("Kentucky", "21"),
    "LA": ("Louisiana", "22"),
    "ME": ("Maine", "23"),
    "MD": ("Maryland", "24"),
    "MA": ("Massachusetts", "25"),
    "MI": ("Michigan", "26"),
    "MN": ("Minnesota", "27"),
    "MS": ("Mississippi", "28"),
    "MO": ("Missouri", "29"),
    "MT": ("Montana", "30"),
    "NE": ("Nebraska", "31"),
    "NV": ("Nevada", "32"),
    "NH": ("New Hampshire", "33"),
    "NJ": ("New Jersey", "34"),
    "NM": ("New Mexico", "35"),
    "NY": ("New York", "36"),
    "NC": ("North Carolina", "37"),
    "ND": ("North Dakota", "38"),
    "OH": ("Ohio", "39"),
    "OK": ("Oklahoma", "40"),
    "OR": ("Oregon", "41"),
    "PA": ("Pennsylvania", "42"),
    "RI": ("Rhode Island", "44"),
    "SC": ("South Carolina", "45"),
    "SD": ("South Dakota", "46"),
    "TN": ("Tennessee", "47"),
    "TX": ("Texas", "48"),
    "UT": ("Utah", "49"),
    "VT": ("Vermont", "50"),
    "VA": ("Virginia", "51"),
    "WA": ("Washington", "53"),
    "WV": ("West Virginia", "54"),
    "WI": ("Wisconsin", "55"),
    "WY": ("Wyoming", "56"),
}


# ============== Fetching and caching ==============


def _slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", text).strip("_") or "default"


def fetch_json(
    url: str, cache_name: str, max_age_hours: float = 24, refresh: bool = False
):
    """GET a JSON document, cached under CACHE_DIR/cache_name."""
    path = CACHE_DIR / cache_name
    if (
        path.exists()
        and not refresh
        and time.time() - path.stat().st_mtime < max_age_hours * 3600
    ):
        return json.loads(path.read_text())
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    last = None
    for attempt in range(4):
        try:
            with urllib.request.urlopen(request, timeout=180) as response:
                body = response.read()
            break
        except Exception as exc:  # retried, then raised with the URL
            last = exc
            time.sleep(3 * (attempt + 1))
    else:
        raise RuntimeError(f"could not fetch {url}: {last}")
    data = json.loads(body)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".part")
    tmp.write_bytes(body)
    tmp.replace(path)
    return data


def load_targets(release: str | None, refresh: bool = False) -> dict:
    """Every calibration target of a release (None: the dashboard's default)."""
    cache_name = f"targets-{_slug(release or 'default')}.json"
    path = CACHE_DIR / cache_name
    if path.exists() and not refresh and time.time() - path.stat().st_mtime < 24 * 3600:
        return json.loads(path.read_text())
    targets, offset, page = [], 0, None
    while True:
        query = {"country": "us", "limit": 1000, "offset": offset}
        if release:
            query["release"] = release
        page = fetch_json(
            f"{DASHBOARD_API}?{urllib.parse.urlencode(query)}",
            f"page-{_slug(release or 'default')}-{offset}.json",
            max_age_hours=0,
            refresh=True,
        )
        batch = page.get("targets") or []
        targets.extend(batch)
        # Stop on an empty page too: has_next with nothing returned would
        # otherwise ask for the same offset forever.
        if not page.get("has_next") or not batch:
            break
        offset += len(batch)
    data = {
        "release_id": page["release_id"],
        "is_local_area": page.get("is_local_area", False),
        "targets": targets,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))
    for stale in CACHE_DIR.glob(f"page-{_slug(release or 'default')}-*.json"):
        stale.unlink()
    return data


def _is_commit(ref: str) -> bool:
    return re.fullmatch(r"[0-9a-f]{40}", ref) is not None


def _github_source(template: str, stem: str, ref: str, refresh: bool) -> dict:
    name = f"{stem}.json" if ref == DEFAULT_REF else f"{stem}-{_slug(ref)}.json"
    # A commit's file never changes, so its download never goes stale.
    max_age = math.inf if _is_commit(ref) else 24
    return fetch_json(
        template.format(ref=ref), name, max_age_hours=max_age, refresh=refresh
    )


def load_dependency_map(refresh: bool = False, ref: str = DEFAULT_REF) -> dict:
    return _github_source(DEPENDENCY_MAP_URL, "parameterDependencies", ref, refresh)


def load_scorecard(refresh: bool = False, ref: str = DEFAULT_REF) -> dict:
    return _github_source(SCORECARD_URL, "scorecard-populations", ref, refresh)


def load_kinds(path: Path = KINDS_FILE) -> dict:
    return yaml.safe_load(path.read_text())["kinds"]


# ============== The traced graph ==============


def normalize_path(path: str) -> str:
    """A bracket read is recorded at its scale node (parameterDependencies.ts)."""
    cut = path.find("[")
    return (path if cut == -1 else path[:cut]).rstrip(".")


def _is_prefix(prefix: str, path: str) -> bool:
    return path == prefix or path.startswith(prefix + ".")


def readers_of_path(path: str, deps: dict) -> list[str]:
    """Variables whose formula reads `path`: the most specific recorded
    ancestor's readers, else every recorded descendant's (as App v3 does)."""
    normalized = normalize_path(path)
    best, descendants = None, set()
    for recorded, readers in deps["readers"].items():
        if _is_prefix(recorded, normalized):
            if best is None or len(recorded) > len(best):
                best = recorded
        elif _is_prefix(normalized, recorded):
            descendants.update(readers)
    if best is not None:
        return sorted(deps["readers"][best])
    return sorted(descendants)


def _inputs_index(deps: dict) -> dict[str, set[str]]:
    index = deps.get("_inputs")
    if index is None:
        index = defaultdict(set)
        for variable, consumers in deps["consumers"].items():
            for consumer in consumers:
                index[consumer].add(variable)
        deps["_inputs"] = index
    return index


def walk(start: list[str], edges, max_depth: float) -> dict[str, int]:
    """Breadth-first walk; each variable at its shortest depth. A max_depth
    of math.inf walks to the end of the graph."""
    reached = {variable: 0 for variable in start}
    frontier = list(start)
    depth = 0
    while frontier and depth < max_depth:
        depth += 1
        following = []
        for variable in frontier:
            for nxt in sorted(edges(variable)):
                if nxt not in reached:
                    reached[nxt] = depth
                    following.append(nxt)
        frontier = following
    return reached


def outcome_variables(outcome: str, state: str) -> list[str]:
    """The variables that stand for a kind's outcome in a state.
    Collections are state_income_tax or the state's own <st>_income_tax:
    the trace links state_income_tax to the states' before-refundable and
    refundable aggregates, so a credit can reach ms_income_tax without
    reaching state_income_tax, and scorecard collections claims name the
    state's variable."""
    if outcome == "state_income_tax":
        return [outcome, f"{state.lower()}_income_tax"]
    return [outcome]


def map_variables(deps: dict) -> set[str]:
    """Every variable the dependency map names, as a reader or in an edge."""
    names = {v for readers in deps["readers"].values() for v in readers}
    for variable, consumers in deps["consumers"].items():
        names.add(variable)
        names.update(consumers)
    return names


def kind_paths(kind: dict, state: str, deps: dict) -> list[str]:
    patterns = [p.format(st=state.lower()) for p in kind["params"]]
    return sorted(
        p for p in deps["readers"] if any(fnmatch.fnmatch(p, pat) for pat in patterns)
    )


def kinds_for_paths(paths: list[str], state: str, kinds: dict) -> list[str]:
    found = []
    for name, kind in kinds.items():
        patterns = [p.format(st=state.lower()) for p in kind["params"]]
        if any(
            fnmatch.fnmatch(normalize_path(path), pat)
            for path in paths
            for pat in patterns
        ):
            found.append(name)
    return found


def path_report(path: str, state: str, deps: dict, kinds: dict) -> dict:
    """How one reform path resolves: the variables the trace records reading
    it and the kinds it matches. When the trace records no reader, the
    report also lists the parameters of those kinds the trace does record in
    the state: if there are some, the path itself is likely wrong."""
    readers = readers_of_path(path, deps)
    matched = kinds_for_paths([path], state, kinds)
    report = {
        "path": path,
        "readers": readers,
        "kinds": matched,
        "kind_labels": [kinds[name]["label"] for name in matched],
    }
    if not readers:
        report["kind_paths_in_state"] = sorted(
            {p for name in matched for p in kind_paths(kinds[name], state, deps)}
        )
    return report


def resolve(
    state: str,
    deps: dict,
    kinds: dict,
    kind: str | None = None,
    reform: dict | None = None,
) -> dict:
    """The variables a kind of bill (or a reform dict) reaches in a state.

    `status` says how: "traced" (the trace records readers of every path),
    "partly traced" (of some paths; the rest are listed in `unrecorded`),
    "fallback" (of none, and the trace records no parameter of the kind in
    the state, so the kind's fallback variables stand in) or "not resolved"
    (of none, and either no kind matched or the trace records other
    parameters of the kind in the state, so a fallback would hide a wrong
    path). A not-resolved reform reaches nothing and has no gaps.

    A kind's outcomes come from the kinds file, not from the state. When
    the trace records readers, an outcome stays only if the trace has a
    path from them to one of its outcome_variables, at any depth (an
    exclusion reaches state_income_tax 7 or 8 hops down, past the 6-hop
    walk); the rest move to `unreached_outcomes`, and `unreached_variables`
    lists, for each, the outcome variables the map has (Texas has no
    tx_income_tax). Texas's school district homestead exemption is traced
    but reaches no income tax variable, so collections are no gap there.
    Fallback variables are not the state's own, so a fallback kind keeps its
    outcomes (its gaps are untraced)."""
    if (kind is None) == (reform is None):
        raise ValueError("pass a kind or a reform, not both")
    unrecorded: list[dict] = []
    if kind is not None:
        if kind not in kinds:
            raise ValueError(f"unknown kind {kind!r}; known: {sorted(kinds)}")
        used = [kind]
        paths = kind_paths(kinds[kind], state, deps)
        readers = sorted({v for path in paths for v in readers_of_path(path, deps)})
        status = "traced" if readers else "fallback"
    else:
        reports = [path_report(path, state, deps, kinds) for path in sorted(reform)]
        paths = [r["path"] for r in reports]
        used = kinds_for_paths(paths, state, kinds)
        unrecorded = [r for r in reports if not r["readers"]]
        readers = sorted({v for r in reports for v in r["readers"]})
        if readers:
            status = "partly traced" if unrecorded else "traced"
            # The unrecorded paths add nothing, their kinds' inputs included.
            used = kinds_for_paths(
                [r["path"] for r in reports if r["readers"]], state, kinds
            )
        elif used and not any(r["kind_paths_in_state"] for r in unrecorded):
            status = "fallback"
        else:
            status = "not resolved"
    traced = bool(readers)
    if status == "fallback":
        readers = sorted({v for name in used for v in kinds[name].get("fallback", [])})
    key_inputs, outcomes, notes = {}, {}, []
    if status != "not resolved":
        for name in used:
            key_inputs.update(kinds[name].get("key_inputs", {}))
            outcomes.update(kinds[name].get("outcomes", {}))
            if kinds[name].get("recipients_note"):
                notes.append(kinds[name]["recipients_note"])
    unreached: list[str] = []
    unreached_variables: dict[str, list[str]] = {}
    if traced and outcomes:
        downstream = walk(readers, lambda v: deps["consumers"].get(v, ()), math.inf)
        known = map_variables(deps)
        for outcome in sorted(outcomes):
            variables = outcome_variables(outcome, state)
            if not any(v in downstream for v in variables):
                unreached.append(outcome)
                unreached_variables[outcome] = [v for v in variables if v in known]
                del outcomes[outcome]
    moved = walk(readers, lambda v: deps["consumers"].get(v, ()), DOWNSTREAM_DEPTH)
    index = _inputs_index(deps)
    inputs = walk(readers, lambda v: index.get(v, ()), UPSTREAM_DEPTH)
    return {
        "state": state.upper(),
        "kinds": used,
        "paths": paths,
        "readers": readers,
        "traced": traced,
        "status": status,
        "unrecorded": unrecorded,
        "moved": moved,
        "inputs": inputs,
        "key_inputs": key_inputs,
        "outcomes": outcomes,
        "unreached_outcomes": unreached,
        "unreached_variables": unreached_variables,
        "notes": notes,
    }


# ============== View 1: calibration ==============


def target_variables(target: dict) -> list[str]:
    """The model variables a target measures. The age-band population
    targets list none, but they calibrate age."""
    variables = list(target.get("policyengine_variables") or [])
    if (target.get("target_role") or "").startswith(
        "population_age"
    ) and "age" not in variables:
        variables.append("age")
    return variables


def is_state_target(target: dict, state: str) -> bool:
    if target.get("level") != "state":
        return False
    name, fips = STATES[state.upper()]
    geography = target.get("geography") or ""
    geoid = ((target.get("hierarchy") or {}).get("geography") or {}).get("id") or ""
    return (
        target.get("state") == state.upper()
        or geography in (name, state.upper())
        or geoid == f"0400000US{fips}"
    )


# A target's count is a number of these; "total" is a dollar amount.
COUNT_UNITS = {
    "tax_unit": "returns",
    "household": "households",
    "person": "people",
    "family": "families",
    "spm_unit": "SPM units",
}


def measure_label(target: dict) -> str | None:
    """What a target measures: "amount" for a total, the unit counted for a
    count ("returns" for tax units), None when the dashboard names no
    measure (the local release's population totals)."""
    measure = target.get("measure")
    if not measure:
        return None
    if measure == "total":
        return "amount"
    if measure == "count":
        entity = (target.get("chronicle") or {}).get("entity_name")
        return COUNT_UNITS.get(entity, "count")
    return measure


def _measured_label(base: str, measure: str | None) -> str:
    """The label with its measure: "Gross capital gains (returns)". A label
    that already names what it counts ("Individual income tax returns")
    stays as it is."""
    if not measure or base.lower().endswith(measure):
        return base
    return f"{base} ({measure})"


def _role_rank(variable: str, resolved: dict) -> tuple[int, int]:
    if variable in resolved["outcomes"]:
        return (0, 0)
    if variable in resolved["key_inputs"]:
        return (1, 0)
    if variable in resolved["readers"]:
        return (2, 0)
    if variable in resolved["moved"]:
        return (3, resolved["moved"][variable])
    return (4, resolved["inputs"].get(variable, UPSTREAM_DEPTH + 1))


def _role(variables: list[str], resolved: dict) -> str:
    """A target group's role: that of its most direct variable (an outcome,
    then a key input, a reader, a moved variable, an input; fewest hops
    first), not of the first variable by name."""
    rank, depth = min(_role_rank(v, resolved) for v in variables)
    hops = f"{depth} hop" if depth == 1 else f"{depth} hops"
    if rank == 3:
        return f"moved ({hops})"
    if rank == 4:
        return f"input ({hops})"
    return ("outcome", "key input", "reads the reform")[rank]


def dashboard_link(release: str | None, source: str | None = None) -> str:
    query = {"level": "state"}
    if release:
        query["release"] = release
    if source:
        query["source"] = source
    return f"{DASHBOARD_TARGETS_PAGE}?{urllib.parse.urlencode(query)}"


def calibration_view(
    resolved: dict, release_data: dict, national_data: dict | None = None
) -> dict:
    state = resolved["state"]
    relevant = (
        set(resolved["moved"])
        | set(resolved["inputs"])
        | set(resolved["key_inputs"])
        | set(resolved["outcomes"])
    )
    in_state = [t for t in release_data["targets"] if is_state_target(t, state)]
    # One group per variable and measure: a count of returns and a dollar
    # total of the same income fit differently and need different fixes.
    groups: dict[tuple, dict] = {}
    for target in in_state:
        hit = [v for v in target_variables(target) if v in relevant]
        if not hit:
            continue
        base = target.get("variable_label") or target.get("variable") or target["name"]
        measure = measure_label(target)
        group = groups.setdefault(
            (base, measure),
            {
                "label": _measured_label(base, measure),
                "variable_label": base,
                "measure": measure,
                "variables": sorted(set(hit)),
                "errors": [],
                "source": target.get("source"),
            },
        )
        group["variables"] = sorted(set(group["variables"]) | set(hit))
        if target.get("relative_error") is not None:
            group["errors"].append(abs(float(target["relative_error"])))
    targeted = []
    for group in sorted(groups.values(), key=lambda g: g["label"].lower()):
        errors = sorted(group.pop("errors"))
        group.update(
            n=len(errors),
            median_abs_error=statistics.median(errors) if errors else None,
            worst_abs_error=errors[-1] if errors else None,
            role=_role(group["variables"], resolved),
        )
        targeted.append(group)
    covered = {v for g in targeted for v in g["variables"]}
    national_cover = defaultdict(int)
    if national_data is not None:
        for target in national_data["targets"]:
            if is_state_target(target, state):
                for v in target_variables(target):
                    national_cover[v] += 1
    untargeted = []
    for variable, why in list(resolved["outcomes"].items()) + list(
        resolved["key_inputs"].items()
    ):
        if variable in covered or any(u["variable"] == variable for u in untargeted):
            continue
        untargeted.append(
            {
                "variable": variable,
                "why": why,
                "role": "outcome" if variable in resolved["outcomes"] else "key input",
                "national_release_targets": national_cover.get(variable, 0)
                if national_data
                else None,
            }
        )
    held_out = sum(
        1 for t in in_state if (t.get("calibration_status") or "included") != "included"
    )
    return {
        "release": release_data["release_id"],
        "is_local_area": release_data.get("is_local_area", False),
        "state_targets": len(in_state),
        "held_out_targets": held_out,
        "targeted": targeted,
        "untargeted": untargeted,
        "in_sample_note": (
            "Every target in this release was fitted, so a close fit is expected by "
            "construction: it shows these inputs are anchored, not that a reform's result is right."
            if held_out == 0
            else f"{held_out} of the state's targets are held out of the fit."
        ),
    }


# ============== View 2: scorecard ==============


def _keyword_hit(name: str, words: list[str]) -> bool:
    lowered = name.lower()
    return any(
        re.search(rf"(?<![a-z]){re.escape(w.lower())}(?![a-z])", lowered) for w in words
    )


def _ratio(row: dict) -> float | None:
    value = (row.get("latest") or {}).get("value")
    external = row.get("external_value")
    if value is None or not external:
        return None
    try:
        return float(value) / float(external)
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def _claim(row: dict) -> dict:
    latest = row.get("latest") or {}
    return {
        "name": row.get("name"),
        "state": row.get("geography"),
        "source": row.get("source"),
        "external_value": row.get("external_value"),
        "pe_value": latest.get("value"),
        "ratio": _ratio(row),
        "status": latest.get("status_effective"),
        "dataset": latest.get("dataset") or "national",
        "release": latest.get("release"),
        "calibration_relationship": row.get("calibration_relationship"),
        "value_kind": row.get("value_kind"),
        "variables": sorted(set((latest.get("policyengine_variables") or []))),
        # A scored bill (a reform with an outside estimate), not a baseline count.
        "is_bill": row.get("reform_framework") not in (None, "baseline"),
        "url": row.get("url"),
    }


def scorecard_view(resolved: dict, scorecard: dict, kinds: dict) -> dict:
    state = resolved["state"]
    words = [w for name in resolved["kinds"] for w in kinds[name].get("scorecard", [])]
    relevant = set(resolved["readers"]) | set(resolved["moved"])
    rows = [r for r in scorecard["rows"] if (r.get("country") or "US") == "US"]
    in_state = [
        _claim(r) for r in rows if r.get("geography") == state and r.get("results")
    ]
    nearest = []
    for row in rows:
        if not row.get("results") or _ratio(row) is None:
            continue
        if row.get("calibration_relationship") == "consumed_as_target":
            continue  # agreement with a target the release was fitted to is a tautology
        variables = set((row.get("latest") or {}).get("policyengine_variables") or [])
        kind_match = bool(words) and _keyword_hit(row.get("name") or "", words)
        variable_match = bool(variables & relevant)
        if kind_match or variable_match:
            claim = _claim(row)
            claim["match"] = "kind" if kind_match else "variables"
            nearest.append(claim)
    # Same state first, then state bills before national rows, then the
    # claims the fewest steps from agreement last (the misses lead).
    nearest.sort(
        key=lambda c: (
            c["state"] != state,
            c["state"] in (None, "US"),
            c["match"] != "kind",
            -abs(math.log(c["ratio"])) if c["ratio"] and c["ratio"] > 0 else 0,
        )
    )
    # State bills are the comparables for a state bill; keep at most a few
    # national rows, and only when they measure the same variables.
    states_first = [c for c in nearest if c["state"] not in (None, "US")]
    national = [
        c for c in nearest if c["state"] in (None, "US") and c["match"] == "variables"
    ][:NATIONAL_CLAIMS]
    return {
        "state_claims": in_state,
        "nearest": (states_first + national)[:NEAREST_CLAIMS],
    }


# ============== Gaps ==============


def gaps_for(result: dict) -> list[dict]:
    """The p304 gap rows for one state and kind.

    A calibration gap carries `traced`: false when the trace records no
    parameter of the kind in the state (the kind fell back to its listed
    variables), so aggregate_gaps can leave the state out of the count. A
    comparable claim gap is always counted: it is filed under the claim's
    own state, where a bill of the kind was scored."""
    state = result["state"]
    kinds = result["kinds"]
    calibration = result["calibration"]
    release = calibration["release"]
    traced = result["resolved"]["traced"]
    if result["resolved"].get("status") == "not resolved":
        return []
    gaps = []
    for item in calibration["untargeted"]:
        national = item.get("national_release_targets")
        detail = item["why"]
        if national:
            detail += f"; the national release has {national} state target(s) for it"
        gaps.append(
            {
                "type": "untargeted outcome"
                if item["role"] == "outcome"
                else "uncalibrated input",
                "subject": item["variable"],
                "state": state,
                "kinds": kinds,
                "traced": traced,
                "detail": detail,
                "owner": OWNER_CALIBRATION,
                "evidence": dashboard_link(release),
            }
        )
    for group in calibration["targeted"]:
        worst = group["worst_abs_error"]
        if worst is not None and worst > TARGET_MISS:
            gaps.append(
                {
                    "type": "target misses",
                    "subject": group["label"],
                    "measure": group.get("measure"),
                    "state": state,
                    "kinds": kinds,
                    "traced": traced,
                    "detail": f"worst abs. error {worst:.0%} across {group['n']} target(s)",
                    "value": worst,
                    "owner": OWNER_CALIBRATION,
                    "evidence": dashboard_link(release, group.get("source")),
                }
            )
    for note in result["resolved"].get("notes", []):
        gaps.append(
            {
                "type": "uncalibrated input",
                "subject": "SNAP recipients (people)",
                "state": state,
                "kinds": kinds,
                "traced": traced,
                "detail": note,
                "owner": OWNER_SNAP,
                "evidence": SNAP_PR_LINK,
            }
        )
    low, high = RATIO_BAND
    # Scorecard collections claims name the state's own tax variable.
    outcomes = {
        variable
        for outcome in result["resolved"].get("outcomes", [])
        for variable in outcome_variables(outcome, state)
    }
    for claim in result["scorecard"]["nearest"]:
        ratio = claim["ratio"]
        # A claim found only through shared variables is a gap when it
        # measures the kind's outcome (collections for a tax kind, SNAP for
        # SNAP); otherwise it is context.
        if (
            claim["match"] == "variables"
            and not set(claim.get("variables", [])) & outcomes
        ):
            continue
        if claim["state"] in (None, "US"):
            continue
        if claim["state"] != state and not (
            claim["match"] == "kind" and claim["is_bill"]
        ):
            continue
        if ratio is None or low <= ratio <= high:
            continue
        snap = "snap" in kinds and "snap" in (claim["name"] or "").lower()
        gaps.append(
            {
                "type": "comparable claim off",
                "subject": claim["name"],
                # Filed under the claim's own state: CO HB1062 is a Colorado gap
                # whichever state's lookup found it.
                "state": claim["state"],
                "kinds": kinds,
                "traced": True,
                "detail": f"PolicyEngine / outside estimate = {ratio:.2f} ({claim['dataset']})",
                "value": ratio,
                "owner": OWNER_SNAP if snap else OWNER_DIAGNOSE,
                "evidence": claim.get("url") or "",
            }
        )
    return gaps


def aggregate_gaps(gaps: list[dict]) -> list[dict]:
    """One row per (type, subject, owner), listing the states and kinds.

    `states` holds the states where at least one kind behind the gap is
    traced; `untraced_states` the states where every such kind fell back to
    its listed variables. Only `states` counts toward the reach, and when a
    row has such states, its kinds, summary and worst error come from the
    traced gaps alone."""
    merged: dict[tuple, dict] = {}
    for gap in gaps:
        key = (gap["type"], gap["subject"], gap["owner"])
        row = merged.setdefault(
            key,
            {
                "type": gap["type"],
                "subject": gap["subject"],
                "owner": gap["owner"],
                "states": set(),
                "untraced": set(),
                "kinds": set(),
                "traced_kinds": set(),
                "details": {},
                "traced_details": {},
                "evidence": gap["evidence"],
            },
        )
        row["kinds"].update(gap["kinds"])
        row["details"].setdefault(gap["state"], gap["detail"])
        if gap.get("traced", True):
            row["states"].add(gap["state"])
            row["traced_kinds"].update(gap["kinds"])
            row["traced_details"].setdefault(gap["state"], gap["detail"])
        else:
            row["untraced"].add(gap["state"])
        if gap.get("value") is not None and gap["type"] == "target misses":
            row.setdefault("values", {})[gap["state"]] = max(
                gap["value"], row.get("values", {}).get(gap["state"], 0)
            )
    out = []
    for row in merged.values():
        row["untraced_states"] = sorted(row.pop("untraced") - row["states"])
        row["states"] = sorted(row["states"])
        traced_kinds = row.pop("traced_kinds")
        traced_details = row.pop("traced_details")
        row["kinds"] = sorted(traced_kinds if row["states"] else row["kinds"])
        values = row.pop("values", None)
        if values and row["states"]:
            values = {s: v for s, v in values.items() if s in row["states"]}
        if values:
            worst_state = max(values, key=values.get)
            low = min(values.values())
            row["summary"] = (
                f"worst abs. error {values[worst_state]:.0%} in {worst_state}"
                + (
                    f"; {low:.0%} to {values[worst_state]:.0%} across {len(values)} states"
                    if len(values) > 1
                    else ""
                )
            )
        else:
            row["summary"] = next(iter((traced_details or row["details"]).values()))
        out.append(row)
    order = {
        "untargeted outcome": 0,
        "uncalibrated input": 1,
        "target misses": 2,
        "comparable claim off": 3,
    }
    out.sort(
        key=lambda r: (
            order.get(r["type"], 9),
            -len(r["states"]),
            -len(r["untraced_states"]),
            r["subject"],
        )
    )
    return out


# ============== Putting it together ==============


def source_versions(
    deps: dict,
    release_data: dict,
    national_data: dict | None,
    scorecard: dict,
    refs: dict | None = None,
) -> dict:
    """Which version of each source a result was built on, so a gap list
    from a later day can be told apart: the two release ids, the dependency
    map's ref and generatedAt (and the model it traced), and the scorecard
    feed's ref and build date."""
    refs = refs or {}
    return {
        "local_release": release_data.get("release_id"),
        "national_release": (national_data or {}).get("release_id"),
        "dependency_map": {
            "ref": refs.get("dependency_map", DEFAULT_REF),
            "generated_at": deps.get("generatedAt"),
            "model": deps.get("model"),
        },
        "scorecard": {
            "ref": refs.get("scorecard", DEFAULT_REF),
            "built": scorecard.get("built"),
        },
    }


def lookup(
    state: str,
    *,
    kind: str | None = None,
    reform: dict | None = None,
    release: str | None = LOCAL_AREA_RELEASE,
    deps: dict,
    kinds: dict,
    release_data: dict,
    national_data: dict | None,
    scorecard: dict,
    refs: dict | None = None,
) -> dict:
    resolved = resolve(state, deps, kinds, kind=kind, reform=reform)
    result = {
        "state": resolved["state"],
        "kinds": resolved["kinds"],
        "kind_labels": [kinds[k]["label"] for k in resolved["kinds"]],
        "resolved": {
            "status": resolved["status"],
            "paths": resolved["paths"],
            "unrecorded": resolved["unrecorded"],
            "readers": resolved["readers"],
            "traced": resolved["traced"],
            "moved": len(resolved["moved"]),
            "inputs": len(resolved["inputs"]),
            "outcomes": sorted(resolved["outcomes"]),
            "unreached_outcomes": resolved["unreached_outcomes"],
            "unreached_variables": resolved["unreached_variables"],
            "notes": resolved["notes"],
        },
        "sources": source_versions(deps, release_data, national_data, scorecard, refs),
        "dependency_map": deps.get("model"),
        "calibration": calibration_view(resolved, release_data, national_data),
        "scorecard": scorecard_view(resolved, scorecard, kinds),
    }
    result["gaps"] = gaps_for(result)
    return result


def _cell(text) -> str:
    """Text for a markdown table cell: a bare | would split the cell."""
    return str(text).replace("|", "\\|")


def _pct(value) -> str:
    return "—" if value is None else f"{value:.1%}" if value < 0.1 else f"{value:.0%}"


def _value(value, kind: str | None = "usd") -> str:
    if value is None:
        return "—"
    value = float(value)
    sign = "−" if value < 0 else ""
    if kind in ("share", "percent", "rate") or (kind is None and abs(value) < 2):
        return f"{value:.1%}" if kind != "percent" else f"{value:.1f}%"
    prefix = "$" if kind == "usd" else ""
    for div, unit in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if abs(value) >= div:
            return f"{sign}{prefix}{abs(value) / div:,.1f}{unit}"
    return f"{sign}{prefix}{abs(value):,.0f}"


def sources_line(sources: dict | None) -> str:
    """The markdown header line that records each source's version."""
    if not sources:
        return ""
    deps, scorecard = sources["dependency_map"], sources["scorecard"]
    model = deps.get("model") or {}
    traced_on = (
        f" on {model['package']} {model['version']}"
        if model.get("package") and model.get("version")
        else ""
    )
    if model.get("year"):
        traced_on += f", trace year {model['year']}"
    generated = (deps.get("generated_at") or "unknown")[:10]
    built = scorecard.get("built") or "unknown"
    national = sources.get("national_release")
    return (
        f"Sources: local release `{sources['local_release']}`; national release "
        + (f"`{national}`" if national else "not read")
        + f"; dependency map at policyengine-app-v2 `{deps['ref']}`, generated {generated}{traced_on};"
        f" scorecard feed at policyengine-scorecard `{scorecard['ref']}`, built {built}."
    )


def _paths_text(paths: list[str], limit: int = 3) -> str:
    shown = ", ".join(f"`{p}`" for p in paths[:limit])
    return shown + (f" and {len(paths) - limit} more" if len(paths) > limit else "")


def resolution_lines(result: dict) -> list[str]:
    """What the markdown says when the trace did not reach every path: the
    trace did not record a path, and either no kind matched it, or the
    trace records other parameters of its kind in the state (check the
    path), or none (the kind's fallback variables stand in)."""
    res, state = result["resolved"], result["state"]
    status = res.get("status", "traced" if res["traced"] else "fallback")
    unrecorded = res.get("unrecorded") or []
    if status == "traced":
        return []
    model = ((result.get("sources") or {}).get("dependency_map") or {}).get("model")
    households = (model or {}).get("households")
    sample = f"{households:,}-household sample" if households else "sample"
    lines = [""]
    if status == "fallback" and not unrecorded:
        lines.append(
            f"The trace records no parameter of this kind in {state}, so the kind's fallback variables ({', '.join(f'`{v}`' for v in res['readers'])}) stand in. Either the state does not have this program in the model, or the trace's {sample} never read it."
        )
        return lines
    if status == "not resolved":
        lines.append(
            "**Not resolved.** The trace reaches no model variable from this reform's paths, so the calibration view is empty and no gaps are listed. That is not a finding of no gaps."
        )
    elif status == "partly traced":
        lines.append(
            "Partly traced: the views below cover the paths the trace recorded. These paths add nothing to them:"
        )
    else:
        lines.append(
            f"The trace recorded none of these paths, and it records no parameter of their kind in {state}, so the kind's fallback variables ({', '.join(f'`{v}`' for v in res['readers'])}) stand in:"
        )
    lines.append("")
    for r in unrecorded:
        if not r["kinds"]:
            text = "the trace did not record this path, and no kind matched it."
            if r["path"].startswith("gov.contrib."):
                text += " Paths under `gov.contrib` switch on contributed reforms; the trace records one only when a baseline formula reads it."
        elif r.get("kind_paths_in_state"):
            siblings = r["kind_paths_in_state"]
            text = (
                f"the trace did not record this path, though it records {len(siblings)} parameter(s) of its kind ({', '.join(r['kind_labels'])}) in {state}: {_paths_text(siblings)}. "
                f"Check the path: it may be mistyped or not in the model. `--kind {r['kinds'][0]}` gives the kind's view."
            )
        else:
            text = f"the trace did not record this path, and it records no parameter of its kind ({', '.join(r['kind_labels'])}) in {state}."
        lines.append(f"- `{r['path']}`: {text}")
    if status == "not resolved" and any(not r["kinds"] for r in unrecorded):
        lines += [
            "",
            "Pass `--kind` (see `--list-kinds`) for the view of a kind of bill.",
        ]
    return lines


def trace_year(result: dict):
    """The year the dependency map traced (its model.year), or None."""
    deps = (result.get("sources") or {}).get("dependency_map") or {}
    model = deps.get("model") or result.get("dependency_map") or {}
    return model.get("year")


def not_moved_line(result: dict, outcome: str) -> str:
    """The markdown line for an outcome the reform's readers do not reach.
    It gives the trace year (a credit that joins the income tax in a later
    year shows as not moved) and names only the outcome variables the map
    has (unreached_variables; JSON from before that field names them all)."""
    state = result["state"]
    year = trace_year(result)
    where = f"{state} in the {year} trace" if year else state
    named = (result["resolved"].get("unreached_variables") or {}).get(
        outcome, outcome_variables(outcome, state)
    )
    if not named:
        return (
            f"Not moved in {where}: the trace has no variable for the kind's "
            f"outcome `{outcome}`, so it is not listed as a gap."
        )
    either = " or ".join(f"`{v}`" for v in named)
    return (
        f"Not moved in {where}: no path leads from this reform's readers to "
        f"{either}, so the kind's outcome `{outcome}` is not listed as a gap."
    )


def to_markdown(result: dict) -> str:
    cal, sc = result["calibration"], result["scorecard"]
    kinds = ", ".join(result["kind_labels"]) or "no matching kind"
    status = result["resolved"].get("status")
    lines = [
        f"### Readiness: {result['state']}, {kinds}"
        + (": not resolved" if status == "not resolved" else ""),
        "",
        f"Release `{cal['release']}`: {cal['state_targets']} state targets, {cal['held_out_targets']} held out. {cal['in_sample_note']}",
    ]
    if result.get("sources"):
        lines += ["", sources_line(result["sources"])]
    lines += resolution_lines(result)
    if cal["targeted"]:
        lines += [
            "",
            "| Target | Role | Targets | Median abs. error | Worst abs. error |",
            "|---|---|---:|---:|---:|",
        ]
    elif status != "not resolved":
        lines += [
            "",
            "No target in this release measures a variable this reaches.",
        ]
    for g in cal["targeted"]:
        lines.append(
            f"| {_cell(g['label'])} | {g['role']} | {g['n']} | {_pct(g['median_abs_error'])} | {_pct(g['worst_abs_error'])} |"
        )
    if cal["untargeted"]:
        lines += ["", "Not targeted in this release:", ""]
        for u in cal["untargeted"]:
            nat = u.get("national_release_targets")
            extra = (
                f" The national release has {nat} state target(s) for it."
                if nat
                else ""
            )
            lines.append(f"- `{u['variable']}` ({u['role']}): {u['why']}.{extra}")
    for note in result["resolved"]["notes"]:
        lines.append(f"- SNAP recipients: {note}.")
    for outcome in result["resolved"].get("unreached_outcomes") or []:
        lines += ["", not_moved_line(result, outcome)]
    if sc["nearest"]:
        lines += [
            "",
            "| Comparable claim | State | Outside | PolicyEngine | Ratio | Dataset |",
            "|---|---|---:|---:|---:|---|",
        ]
        for c in sc["nearest"]:
            ratio = "—" if c["ratio"] is None else f"{c['ratio']:.2f}"
            kind = c.get("value_kind")
            lines.append(
                f"| {_cell(c['name'])} | {c['state']} | {_value(c['external_value'], kind)} | {_value(c['pe_value'], kind)} | {ratio} | {c['dataset']} |"
            )
    return "\n".join(lines) + "\n"


def _states_text(states: list[str]) -> str:
    return ", ".join(states) if len(states) <= 6 else f"{len(states)} states"


def gaps_markdown(
    rows: list[dict], states: list[str], sources: dict | None = None
) -> str:
    lines = [f"## Baseline gaps across {len(states)} states", ""]
    if sources:
        lines += [sources_line(sources), ""]
    lines += [
        "A state counts toward a calibration gap only when the trace records the kind's parameters there, and toward an untargeted outcome only when the trace has a path from the kind's readers to it. \"+N untraced\" counts the states where every kind behind the gap fell back to its listed variables: the state may not have the program in the model.",
        "",
        "| Gap | Subject | States | Kinds | Proposed owner | Evidence |",
        "|---|---|---|---|---|---|",
    ]
    for r in rows:
        states_text = _states_text(r["states"]) if r["states"] else "none"
        if r.get("untraced_states"):
            states_text += f" (+{len(r['untraced_states'])} untraced)"
        sample = r["summary"]
        evidence = f"[link]({r['evidence']})" if r["evidence"] else ""
        lines.append(
            f"| {r['type']} | {_cell(r['subject'])}: {_cell(sample)} | {states_text} | {', '.join(r['kinds'])} | {r['owner']} | {evidence} |"
        )
    return "\n".join(lines) + "\n"


# ============== Test fixtures ==============

FIXTURE_STATE = "GA"
FIXTURE_KIND = "retirement_exclusion"
# A traced kind whose readers reach none of its outcome variables.
FIXTURE_UNREACHED = ("TX", "property_tax_homestead")
FIXTURE_DISTRACTORS = {"CO": 3}  # other states' state targets a GA lookup must skip
FIXTURE_DISTRICTS = 2  # GA district targets a GA lookup must skip
# A recorded path whose first segment under gov.states.<st>.tax.income names
# a rate or the main schedule: rate, rates, agi_rate, county_rates, main.
FIXTURE_RATE_PATH = re.compile(
    r"^gov\.states\.[a-z]{2}\.tax\.income\.(rates?|[a-z0-9_]*_rates?|main)(\.|$)"
)
TARGET_FIELDS = (
    "name",
    "level",
    "state",
    "geography",
    "variable",
    "variable_label",
    "measure",
    "policyengine_variables",
    "relative_error",
    "source",
    "target_role",
    "calibration_status",
)
CLAIM_FIELDS = (
    "claim_id",
    "source",
    "country",
    "name",
    "geography",
    "external_value",
    "value_kind",
    "url",
    "calibration_relationship",
    "reform_framework",
    "metric",
)
LATEST_FIELDS = ("value", "status_effective", "dataset", "release")


def _path_edges(start: list[str], goal: str, deps: dict) -> set[tuple[str, str]]:
    """The consumer edges of one shortest path from `start` to `goal` (none
    when the trace has no path): at each step back, the alphabetically
    first input one hop nearer the start."""
    depth = walk(start, lambda v: deps["consumers"].get(v, ()), math.inf)
    if goal not in depth:
        return set()
    index = _inputs_index(deps)
    edges, variable = set(), goal
    while depth[variable]:
        previous = min(
            v for v in index[variable] if depth.get(v) == depth[variable] - 1
        )
        edges.add((previous, variable))
        variable = previous
    return edges


def _slim_target(target: dict) -> dict:
    slim = {k: target.get(k) for k in TARGET_FIELDS}
    geography = (target.get("hierarchy") or {}).get("geography")
    if geography:
        slim["hierarchy"] = {"geography": geography}
    entity = (target.get("chronicle") or {}).get("entity_name")
    if entity:
        slim["chronicle"] = {"entity_name": entity}
    return slim


def _slim_claim(row: dict) -> dict:
    slim = {k: row.get(k) for k in CLAIM_FIELDS}
    latest = row.get("latest") or {}
    slim["latest"] = {k: latest[k] for k in LATEST_FIELDS if k in latest}
    slim["latest"]["policyengine_variables"] = (
        latest.get("policyengine_variables") or []
    )
    slim["results"] = [
        {"value": r.get("value")} for r in (row.get("results") or [])[:1]
    ]
    return slim


def cut_fixtures(
    deps: dict,
    kinds: dict,
    release_data: dict,
    national_data: dict,
    scorecard: dict,
) -> dict[str, dict]:
    """The slices of the live sources scripts/test_readiness_lookup.py runs
    on, by file name (`--save-fixtures DIR` writes them):

    - dependency_map.json: the readers of every recorded path the Georgia
      retirement-exclusion kind matches; of every recorded path whose first
      segment under gov.states.<st>.tax.income names a rate or the main
      schedule, in every state (FIXTURE_RATE_PATH: the income tax rate check
      runs on these); of every recorded gov.contrib.states path; and of
      every recorded path the Texas homestead kind matches
      (FIXTURE_UNREACHED). The consumer edges among the variables a Georgia
      retirement lookup reaches (both walks reach the same variables, at
      the same depths, as on the full map), the edges of one shortest path
      from its readers to each outcome variable they reach (the outcome
      check walks past the 6-hop limit), and every edge downstream of the
      Texas homestead readers (they reach no income tax variable). The
      map's generatedAt and model.
    - targets_local.json: every Georgia state target in the local release,
      the first 3 Colorado state targets and the first 2 Georgia district
      targets (in the API's order), which a Georgia lookup must skip.
    - targets_national.json: the Georgia state targets in the national
      release that measure a key input or an outcome of some kind.
    - populations.json: the scorecard's US rows for Georgia and the rows a
      Georgia retirement lookup lists as comparable, with the feed's build
      date.

    Targets and claims keep only the fields the lookup reads."""
    state = FIXTURE_STATE
    resolved = resolve(state, deps, kinds, kind=FIXTURE_KIND)
    reached = set(resolved["moved"]) | set(resolved["inputs"])
    edges = {
        (v, c) for v in reached for c in deps["consumers"].get(v, ()) if c in reached
    }
    for outcome in resolved["outcomes"]:
        for goal in outcome_variables(outcome, state):
            edges |= _path_edges(resolved["readers"], goal, deps)
    unreached = resolve(FIXTURE_UNREACHED[0], deps, kinds, kind=FIXTURE_UNREACHED[1])
    downstream = walk(
        unreached["readers"], lambda v: deps["consumers"].get(v, ()), math.inf
    )
    edges |= {(v, c) for v in downstream for c in deps["consumers"].get(v, ())}
    reader_paths = (
        set(resolved["paths"])
        | set(unreached["paths"])
        | {
            p
            for p in deps["readers"]
            if FIXTURE_RATE_PATH.match(p) or p.startswith("gov.contrib.states.")
        }
    )
    consumers = defaultdict(list)
    for variable, consumer in sorted(edges):
        consumers[variable].append(consumer)
    dependency_map = {
        "generatedAt": deps.get("generatedAt"),
        "model": deps.get("model"),
        "readers": {p: deps["readers"][p] for p in sorted(reader_paths)},
        "consumers": dict(consumers),
    }

    local = [t for t in release_data["targets"] if is_state_target(t, state)]
    for other, count in FIXTURE_DISTRACTORS.items():
        local += [t for t in release_data["targets"] if is_state_target(t, other)][
            :count
        ]
    local += [
        t
        for t in release_data["targets"]
        if t.get("level") == "congressional_district"
        and (t.get("geography") or "").startswith(f"{state} ")
    ][:FIXTURE_DISTRICTS]

    measured = set()
    for kind in kinds.values():
        measured |= set(kind.get("key_inputs", {})) | set(kind.get("outcomes", {}))
    national = [
        t
        for t in national_data["targets"]
        if is_state_target(t, state) and set(target_variables(t)) & measured
    ]

    nearest = {c["name"] for c in scorecard_view(resolved, scorecard, kinds)["nearest"]}
    rows = [
        r
        for r in scorecard["rows"]
        if (r.get("country") or "US") == "US"
        and (r.get("geography") == state or r.get("name") in nearest)
    ]
    return {
        "dependency_map.json": dependency_map,
        "targets_local.json": {
            "release_id": release_data["release_id"],
            "is_local_area": release_data.get("is_local_area", False),
            "targets": [_slim_target(t) for t in local],
        },
        "targets_national.json": {
            "release_id": national_data["release_id"],
            "is_local_area": national_data.get("is_local_area", False),
            "targets": [_slim_target(t) for t in national],
        },
        "populations.json": {
            "built": scorecard.get("built"),
            "rows": [_slim_claim(r) for r in rows],
        },
    }


def supabase_key_headers(key: str) -> dict[str, str]:
    """The headers that carry a Supabase key.

    Supabase takes a new key (``sb_secret_...``) in ``apikey`` only. An old key
    is a JWT and also goes in ``Authorization``.
    """
    headers = {"apikey": key}
    if not key.startswith("sb_"):
        headers["Authorization"] = f"Bearer {key}"
    return headers


def published_bill_states() -> list[str]:
    """States of the published bills, from Supabase (read only)."""
    env = dict(os.environ)
    dotenv = Path(__file__).resolve().parent.parent / ".env"
    if dotenv.exists():
        for line in dotenv.read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                key, _, value = line.partition("=")
                env.setdefault(key.strip(), value.strip().strip('"').strip("'"))
    url, key = env.get("SUPABASE_URL"), env.get("SUPABASE_KEY")
    if not url or not key:
        raise SystemExit(
            "--all-kinds without --states needs SUPABASE_URL and SUPABASE_KEY (environment or .env)"
        )
    query = urllib.parse.urlencode(
        {"select": "state", "type": "eq.bill", "status": "eq.published"}
    )
    request = urllib.request.Request(
        f"{url.rstrip('/')}/rest/v1/research?{query}",
        headers={**supabase_key_headers(key), "User-Agent": USER_AGENT},
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        rows = json.load(response)
    return sorted({(r.get("state") or "").upper() for r in rows} & set(STATES))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--state", help="two-letter state code")
    what = parser.add_mutually_exclusive_group()
    what.add_argument(
        "--kind", help="a kind of bill from scripts/data/readiness_kinds.yaml"
    )
    what.add_argument(
        "--reform-json", help="a reform dict: parameter path -> {period: value}"
    )
    what.add_argument(
        "--all-kinds",
        action="store_true",
        help="every kind for --states (default: states of the published bills)",
    )
    what.add_argument(
        "--save-fixtures",
        metavar="DIR",
        help="write the test slices of the live sources here (see cut_fixtures)",
    )
    parser.add_argument("--states", help="comma-separated state codes for --all-kinds")
    parser.add_argument(
        "--release",
        default=LOCAL_AREA_RELEASE,
        help="Microcosm release id ('default' = the dashboard's default)",
    )
    parser.add_argument(
        "--no-national",
        action="store_true",
        help="skip the national release's coverage notes",
    )
    parser.add_argument("--json", help="write the result as JSON here")
    parser.add_argument(
        "--markdown", help="write the markdown here (default: print it)"
    )
    parser.add_argument(
        "--app-ref",
        default=DEFAULT_REF,
        help="policyengine-app-v2 branch or commit SHA for the dependency map",
    )
    parser.add_argument(
        "--scorecard-ref",
        default=DEFAULT_REF,
        help="policyengine-scorecard branch or commit SHA for the scorecard feed",
    )
    parser.add_argument(
        "--refresh", action="store_true", help="fetch the cached downloads again"
    )
    parser.add_argument("--list-kinds", action="store_true")
    args = parser.parse_args(argv)
    if args.all_kinds and args.state:
        parser.error("--all-kinds takes --states, not --state")
    if args.states and not args.all_kinds:
        parser.error("--states goes with --all-kinds; a single lookup takes --state")
    reform = None
    if args.reform_json:
        # Checked before any download: an empty dict would otherwise give a
        # "not resolved" report that names no path.
        try:
            reform = json.loads(Path(args.reform_json).read_text())
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
            raise SystemExit(f"{args.reform_json}: {error}")
        if not isinstance(reform, dict):
            raise SystemExit(
                f"{args.reform_json}: a reform dict is a JSON object of parameter path -> {{period: value}}"
            )
        if not reform:
            raise SystemExit(
                f"{args.reform_json}: the reform dict has no parameter paths"
            )

    kinds = load_kinds()
    if args.list_kinds:
        for name, kind in kinds.items():
            print(f"{name}: {kind['label']}")
        return 0
    release = None if args.release == "default" else args.release
    refs = {"dependency_map": args.app_ref, "scorecard": args.scorecard_ref}
    deps = load_dependency_map(args.refresh, args.app_ref)
    release_data = load_targets(release, args.refresh)
    national_data = (
        None
        if args.no_national or release is None
        else load_targets(None, args.refresh)
    )
    scorecard = load_scorecard(args.refresh, args.scorecard_ref)
    if args.save_fixtures:
        if national_data is None:
            raise SystemExit("--save-fixtures needs the national release too")
        out = Path(args.save_fixtures)
        out.mkdir(parents=True, exist_ok=True)
        for name, data in cut_fixtures(
            deps, kinds, release_data, national_data, scorecard
        ).items():
            (out / name).write_text(json.dumps(data, indent=1) + "\n")
            print(f"wrote {out / name}")
        return 0
    common = dict(
        release=release,
        deps=deps,
        kinds=kinds,
        release_data=release_data,
        national_data=national_data,
        scorecard=scorecard,
        refs=refs,
    )
    status = 0

    if args.all_kinds:
        states = (
            [s.strip().upper() for s in args.states.split(",")]
            if args.states
            else published_bill_states()
        )
        unknown = sorted(set(states) - set(STATES))
        if unknown:
            raise SystemExit(f"unknown state codes {unknown}")
        results, gaps = [], []
        for state in states:
            for kind in kinds:
                result = lookup(state, kind=kind, **common)
                results.append(result)
                gaps.extend(result["gaps"])
        rows = aggregate_gaps(gaps)
        sources = source_versions(deps, release_data, national_data, scorecard, refs)
        markdown = gaps_markdown(rows, states, sources)
        payload = {
            "states": states,
            "release": release_data["release_id"],
            "sources": sources,
            "gaps": rows,
            "results": results,
        }
    else:
        if not args.state or args.state.upper() not in STATES:
            raise SystemExit("--state needs a two-letter state code")
        if not args.kind and reform is None:
            raise SystemExit("pass --kind, --reform-json or --all-kinds")
        payload = lookup(args.state.upper(), kind=args.kind, reform=reform, **common)
        markdown = to_markdown(payload)
        if payload["resolved"]["status"] == "not resolved":
            unrecorded = [r["path"] for r in payload["resolved"]["unrecorded"]]
            print(
                f"not resolved: the trace recorded no reader for {', '.join(unrecorded)}",
                file=sys.stderr,
            )
            status = 1

    if args.json:
        Path(args.json).write_text(json.dumps(payload, indent=1, default=sorted))
    if args.markdown:
        Path(args.markdown).write_text(markdown)
    else:
        print(markdown)
    return status


if __name__ == "__main__":
    sys.exit(main())
