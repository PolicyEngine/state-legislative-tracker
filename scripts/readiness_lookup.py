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

`--all-kinds` runs every bill kind in scripts/data/readiness_kinds.yaml for
a list of states and writes a gap list: each uncalibrated input, each target
that misses by more than 10%, each comparable claim outside 0.75 to 1.25,
with a proposed owner and an evidence link.

Usage:
    python scripts/readiness_lookup.py --state GA --kind retirement_exclusion
    python scripts/readiness_lookup.py --state KS --reform-json reform.json
    python scripts/readiness_lookup.py --all-kinds --states GA,CO,KS
    python scripts/readiness_lookup.py --all-kinds          # states of the published bills

`--all-kinds` without `--states` reads the states of the published bills
from Supabase (SUPABASE_URL and SUPABASE_KEY from the environment or the
gitignored .env; read only). Downloads are cached under
~/.cache/policyengine-tracker/readiness (TRACKER_DATASET_CACHE moves the
base, as in compute_impacts.py); `--refresh` fetches them again.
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
# report in App v3 runs on it.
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
DEPENDENCY_MAP_URL = (
    "https://raw.githubusercontent.com/PolicyEngine/policyengine-app-v2/main/"
    "app/src/data/flagship/parameterDependencies.json"
)
SCORECARD_URL = (
    "https://raw.githubusercontent.com/PolicyEngine/policyengine-scorecard/main/"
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
        targets.extend(page["targets"])
        if not page.get("has_next"):
            break
        offset += page["returned"]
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


def load_dependency_map(refresh: bool = False) -> dict:
    return fetch_json(DEPENDENCY_MAP_URL, "parameterDependencies.json", refresh=refresh)


def load_scorecard(refresh: bool = False) -> dict:
    return fetch_json(SCORECARD_URL, "scorecard-populations.json", refresh=refresh)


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


def walk(start: list[str], edges, max_depth: int) -> dict[str, int]:
    """Breadth-first walk; each variable at its shortest depth."""
    reached = {variable: 0 for variable in start}
    frontier = list(start)
    for depth in range(1, max_depth + 1):
        following = []
        for variable in frontier:
            for nxt in sorted(edges(variable)):
                if nxt not in reached:
                    reached[nxt] = depth
                    following.append(nxt)
        frontier = following
        if not frontier:
            break
    return reached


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


def resolve(
    state: str,
    deps: dict,
    kinds: dict,
    kind: str | None = None,
    reform: dict | None = None,
) -> dict:
    """The variables a kind of bill (or a reform dict) reaches in a state."""
    if (kind is None) == (reform is None):
        raise ValueError("pass a kind or a reform, not both")
    if kind is not None:
        if kind not in kinds:
            raise ValueError(f"unknown kind {kind!r}; known: {sorted(kinds)}")
        used = [kind]
        paths = kind_paths(kinds[kind], state, deps)
    else:
        paths = sorted(reform)
        used = kinds_for_paths(paths, state, kinds)
    readers = sorted({v for path in paths for v in readers_of_path(path, deps)})
    traced = bool(readers)
    if not traced:
        readers = sorted({v for name in used for v in kinds[name].get("fallback", [])})
    moved = walk(readers, lambda v: deps["consumers"].get(v, ()), DOWNSTREAM_DEPTH)
    index = _inputs_index(deps)
    inputs = walk(readers, lambda v: index.get(v, ()), UPSTREAM_DEPTH)
    key_inputs, outcomes = {}, {}
    for name in used:
        key_inputs.update(kinds[name].get("key_inputs", {}))
        outcomes.update(kinds[name].get("outcomes", {}))
    return {
        "state": state.upper(),
        "kinds": used,
        "paths": paths,
        "readers": readers,
        "traced": traced,
        "moved": moved,
        "inputs": inputs,
        "key_inputs": key_inputs,
        "outcomes": outcomes,
        "notes": [
            kinds[name]["recipients_note"]
            for name in used
            if kinds[name].get("recipients_note")
        ],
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


def _role(variable: str, resolved: dict) -> str:
    if variable in resolved["outcomes"]:
        return "outcome"
    if variable in resolved["key_inputs"]:
        return "key input"
    if variable in resolved["readers"]:
        return "reads the reform"

    def hops(n: int) -> str:
        return f"{n} hop" if n == 1 else f"{n} hops"

    if variable in resolved["moved"]:
        return f"moved ({hops(resolved['moved'][variable])})"
    return f"input ({hops(resolved['inputs'][variable])})"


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
    groups: dict[str, dict] = {}
    for target in in_state:
        hit = [v for v in target_variables(target) if v in relevant]
        if not hit:
            continue
        label = target.get("variable_label") or target.get("variable") or target["name"]
        group = groups.setdefault(
            label,
            {
                "label": label,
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
            role=_role(group["variables"][0], resolved),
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
    """The p304 gap rows for one state and kind."""
    state = result["state"]
    kinds = result["kinds"]
    calibration = result["calibration"]
    release = calibration["release"]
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
                    "state": state,
                    "kinds": kinds,
                    "detail": f"worst |error| {worst:.0%} across {group['n']} target(s)",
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
                "detail": note,
                "owner": OWNER_SNAP,
                "evidence": SNAP_PR_LINK,
            }
        )
    low, high = RATIO_BAND
    outcomes = set(result["resolved"].get("outcomes", []))
    if "state_income_tax" in outcomes:
        # Scorecard collections claims name the state's own tax variable.
        outcomes.add(f"{state.lower()}_income_tax")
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
                "detail": f"PolicyEngine / outside estimate = {ratio:.2f} ({claim['dataset']})",
                "value": ratio,
                "owner": OWNER_SNAP if snap else OWNER_DIAGNOSE,
                "evidence": claim.get("url") or "",
            }
        )
    return gaps


def aggregate_gaps(gaps: list[dict]) -> list[dict]:
    """One row per (type, subject, owner), listing the states and kinds."""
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
                "kinds": set(),
                "details": {},
                "evidence": gap["evidence"],
            },
        )
        row["states"].add(gap["state"])
        row["kinds"].update(gap["kinds"])
        row["details"].setdefault(gap["state"], gap["detail"])
        if gap.get("value") is not None and gap["type"] == "target misses":
            row.setdefault("values", {})[gap["state"]] = max(
                gap["value"], row.get("values", {}).get(gap["state"], 0)
            )
    out = []
    for row in merged.values():
        row["states"] = sorted(row["states"])
        row["kinds"] = sorted(row["kinds"])
        values = row.pop("values", None)
        if values:
            worst_state = max(values, key=values.get)
            low = min(values.values())
            row["summary"] = (
                f"worst |error| {values[worst_state]:.0%} in {worst_state}"
                + (
                    f"; {low:.0%} to {values[worst_state]:.0%} across {len(values)} states"
                    if len(values) > 1
                    else ""
                )
            )
        else:
            row["summary"] = next(iter(row["details"].values()))
        out.append(row)
    order = {
        "untargeted outcome": 0,
        "uncalibrated input": 1,
        "target misses": 2,
        "comparable claim off": 3,
    }
    out.sort(key=lambda r: (order.get(r["type"], 9), -len(r["states"]), r["subject"]))
    return out


# ============== Putting it together ==============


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
) -> dict:
    resolved = resolve(state, deps, kinds, kind=kind, reform=reform)
    result = {
        "state": resolved["state"],
        "kinds": resolved["kinds"],
        "kind_labels": [kinds[k]["label"] for k in resolved["kinds"]],
        "resolved": {
            "paths": resolved["paths"],
            "readers": resolved["readers"],
            "traced": resolved["traced"],
            "moved": len(resolved["moved"]),
            "inputs": len(resolved["inputs"]),
            "outcomes": sorted(resolved["outcomes"]),
            "notes": resolved["notes"],
        },
        "dependency_map": deps.get("model"),
        "calibration": calibration_view(resolved, release_data, national_data),
        "scorecard": scorecard_view(resolved, scorecard, kinds),
    }
    result["gaps"] = gaps_for(result)
    return result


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


def to_markdown(result: dict) -> str:
    cal, sc = result["calibration"], result["scorecard"]
    kinds = ", ".join(result["kind_labels"]) or "no matching kind"
    lines = [
        f"### Readiness: {result['state']}, {kinds}",
        "",
        f"Release `{cal['release']}`: {cal['state_targets']} state targets, {cal['held_out_targets']} held out. {cal['in_sample_note']}",
    ]
    if not result["resolved"]["traced"]:
        lines.append("")
        lines.append(
            "The traced dependency map recorded no parameter of this kind for the state, so the kind's fallback variables are used. The state may not have this program in the model."
        )
    lines += [
        "",
        "| Target | Role | Targets | Median abs. error | Worst abs. error |",
        "|---|---|---:|---:|---:|",
    ]
    for g in cal["targeted"]:
        lines.append(
            f"| {g['label']} | {g['role']} | {g['n']} | {_pct(g['median_abs_error'])} | {_pct(g['worst_abs_error'])} |"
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
                f"| {c['name']} | {c['state']} | {_value(c['external_value'], kind)} | {_value(c['pe_value'], kind)} | {ratio} | {c['dataset']} |"
            )
    return "\n".join(lines) + "\n"


def gaps_markdown(rows: list[dict], states: list[str]) -> str:
    lines = [
        f"## Baseline gaps across {len(states)} states",
        "",
        "| Gap | Subject | States | Kinds | Proposed owner | Evidence |",
        "|---|---|---|---|---|---|",
    ]
    for r in rows:
        states_text = (
            ", ".join(r["states"])
            if len(r["states"]) <= 6
            else f"{len(r['states'])} states"
        )
        sample = r["summary"]
        evidence = f"[link]({r['evidence']})" if r["evidence"] else ""
        lines.append(
            f"| {r['type']} | {r['subject']}: {sample} | {states_text} | {', '.join(r['kinds'])} | {r['owner']} | {evidence} |"
        )
    return "\n".join(lines) + "\n"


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
        headers={
            "apikey": key,
            "Authorization": f"Bearer {key}",
            "User-Agent": USER_AGENT,
        },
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
        "--refresh", action="store_true", help="fetch the cached downloads again"
    )
    parser.add_argument("--list-kinds", action="store_true")
    args = parser.parse_args(argv)

    kinds = load_kinds()
    if args.list_kinds:
        for name, kind in kinds.items():
            print(f"{name}: {kind['label']}")
        return 0
    release = None if args.release == "default" else args.release
    deps = load_dependency_map(args.refresh)
    release_data = load_targets(release, args.refresh)
    national_data = (
        None
        if args.no_national or release is None
        else load_targets(None, args.refresh)
    )
    scorecard = load_scorecard(args.refresh)
    common = dict(
        release=release,
        deps=deps,
        kinds=kinds,
        release_data=release_data,
        national_data=national_data,
        scorecard=scorecard,
    )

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
        markdown = gaps_markdown(rows, states)
        payload = {
            "states": states,
            "release": release_data["release_id"],
            "gaps": rows,
            "results": results,
        }
    else:
        if not args.state or args.state.upper() not in STATES:
            raise SystemExit("--state needs a two-letter state code")
        reform = (
            json.loads(Path(args.reform_json).read_text()) if args.reform_json else None
        )
        if not args.kind and reform is None:
            raise SystemExit("pass --kind, --reform-json or --all-kinds")
        payload = lookup(args.state.upper(), kind=args.kind, reform=reform, **common)
        markdown = to_markdown(payload)

    if args.json:
        Path(args.json).write_text(json.dumps(payload, indent=1, default=sorted))
    if args.markdown:
        Path(args.markdown).write_text(markdown)
    else:
        print(markdown)
    return 0


if __name__ == "__main__":
    sys.exit(main())
