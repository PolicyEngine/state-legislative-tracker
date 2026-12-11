#!/usr/bin/env python3
"""Household examples for a bill's App v3 report: (normally) three households
computed under current law and under the bill, through the Public API App v3
uses (docs/APP_V3_BILL_CONTRACT.md section 5).

Each household is computed the way App v3's household builder computes one:
POST /us/household with the situation, then GET
/us/household/{id}/policy/{policy_id} under the stored current-law policy (or
an enacted bill's baseline policy) and under the bill's policy. The numbers
are then the ones "Open in the household builder" recomputes, from the model
version score_via_api.py scores the bill with. The policies are made from
score_via_api.policy_data, so a bill that changes tax brackets needs
policyengine-us installed, as scoring does, to read each bracket's name in
the model.

Spec file: a JSON list of 1-3 households, chosen for the bill in /encode-bill:

    [
      {
        "id": "single-parent-two-children",
        "label": "Single parent with two children, earning $35,000",
        "reason": "The bill's new credit goes to families with children under 6 and incomes under $50,000.",
        "household": {
          "adults": [{"age": 32, "earnings": 35000}],
          "children": [3, 7],
          "married": false,
          "state": "GA"
        }
      }
    ]

- adults: one or two, each with an age and earnings (employment income, a
  year). "inputs" adds other person-level annual amounts by model variable
  name, e.g. {"taxable_pension_income": 30000} for a retiree.
- children: their ages; each is the tax unit's dependent.
- married: two adults are a married couple filing jointly, the default for
  two. Two unmarried adults would need two tax units, which App v3's builder
  does not make, so they are refused.
- state: optional, and if given it must be the bill's state.
The model computes the filing status from that: JOINT for a couple,
HEAD_OF_HOUSEHOLD for one adult with a dependent, SINGLE otherwise.

The situation uses App v3's names ("you", "your partner", "your first
dependent", "your tax unit", "your household", ...), as
generate_household_chart.py's build_situation maps people onto entities.
The API reads the household's year from the age of "you".

Usage:
    python scripts/household_examples.py --reform-id ga-hb12-2027 --spec /tmp/ga-hb12-2027-households.json \\
        --output /tmp/ga-hb12-2027-households-out.json --markdown /tmp/ga-hb12-2027-households.md
    python scripts/household_examples.py --reform-id ga-hb12-2027 --spec /tmp/ga-hb12-2027-households.json --write
    python scripts/household_examples.py --reform-json /tmp/reform-config.json --spec households.json --output out.json

Needs PUBLIC_API_CLIENT_ID and PUBLIC_API_CLIENT_SECRET (scripts/public_api.py).
There is no local fallback: the numbers must be App v3's. --reform-id and
--write also need SUPABASE_URL and SUPABASE_KEY (any of these can be set in
.env.local or .env), and --write needs
scripts/sql/013_add_household_examples.sql applied.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import score_via_api as sv  # noqa: E402
from public_api import PublicAPI, load_env  # noqa: E402

COUNTRY = "us"
VIA = "public_api"
MAX_EXAMPLES = 3
MAX_CHANGES = 5
MIN_CHANGE = 1  # dollars
MAX_TEXT = 300  # characters in a label or reason: one sentence
CURRENCY = "currency-USD"
MIGRATION = "scripts/sql/013_add_household_examples.sql"

# The contract's headline amounts, and the model variable behind each.
HEADLINE = {
    "household_net_income": "household_net_income",
    "state_income_tax": "state_income_tax",
    "federal_income_tax": "income_tax",
    "household_benefits": "household_benefits",
}
# Totals and measures that restate the headline amounts. A variable the
# model defines as a sum (adds or subtracts) is left out anyway: its parts
# show the change.
RESTATED_TOTALS = frozenset(
    {
        "deep_poverty_gap",
        "cliff_gap",
        "household_net_income_including_health_benefits",
        "household_refundable_state_tax_credits",
        "household_refundable_tax_credits",
        "household_state_income_tax",
        "household_state_tax_before_refundable_credits",
        "household_tax",
        "household_tax_before_refundable_credits",
        "poverty_gap",
        "spm_unit_benefits",
        "spm_unit_net_income",
        "spm_unit_net_income_reported",
        "spm_unit_oecd_equiv_net_income",
        "spm_unit_taxes",
    }
)
RESTATED_PREFIXES = ("equiv_", "cbo_")

# App v3's household builder names (app-v2 models/Household.ts).
PRIMARY = "you"
PARTNER = "your partner"
DEPENDENT_ORDINALS = ["first", "second", "third", "fourth", "fifth"]
TAX_UNIT = "your tax unit"
FAMILY = "your family"
HOUSEHOLD = "your household"  # the household and the SPM unit
MARITAL_UNIT = "your marital unit"
GROUPS = (
    "people",
    "tax_units",
    "families",
    "spm_units",
    "marital_units",
    "households",
)

STATES = frozenset(
    "AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS "
    "MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI "
    "WY".split()
)
KEBAB = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
VARIABLE_NAME = re.compile(r"^[a-z][a-z0-9_]*$")
HOUSEHOLD_KEYS = {"adults", "children", "married", "state"}
ADULT_KEYS = {"age", "earnings", "inputs"}
SPEC_KEYS = {"id", "label", "reason", "household"}
SUMMARY_KEYS = (
    "adults",
    "children",
    "children_ages",
    "earnings",
    "filing_status",
    "state",
)


class MissingColumn(RuntimeError):
    """reform_impacts has no household_examples column yet."""


# ============== Numbers ==============


def _number(value) -> float | None:
    """A finite int or float (not a bool), else None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value if math.isfinite(value) else None


def dollars(value: float) -> int:
    """Whole dollars, halves away from zero."""
    return int(Decimal(str(value)).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def _whole(value) -> bool:
    number = _number(value)
    return number is not None and float(number).is_integer()


def _one_line(text) -> bool:
    return (
        isinstance(text, str)
        and bool(text.strip())
        and "\n" not in text
        and len(text) <= MAX_TEXT
    )


# ============== Spec -> situation ==============


def dependent_name(index: int) -> str:
    """App v3's name for the index-th dependent ("your first dependent")."""
    if index < len(DEPENDENT_ORDINALS):
        return f"your {DEPENDENT_ORDINALS[index]} dependent"
    return f"your {index + 1}th dependent"


def _state(household: dict, state: str) -> str:
    bill_state = str(state or "").upper()
    if bill_state not in STATES:
        raise ValueError(f"{state!r} is not a US state code")
    given = household.get("state")
    if given is not None and str(given).upper() != bill_state:
        raise ValueError(
            f"the household is in {given}, but the bill is {bill_state}'s; every "
            "example lives in the bill's state"
        )
    return bill_state


def _adult(adult, where: str, year: str) -> dict:
    if not isinstance(adult, dict):
        raise ValueError(f"{where} must be an object with age and earnings")
    unknown = set(adult) - ADULT_KEYS
    if unknown:
        raise ValueError(f"{where} has unknown keys {sorted(unknown)}")
    age = adult.get("age")
    if isinstance(age, bool) or not isinstance(age, int) or not 18 <= age <= 120:
        raise ValueError(f"{where}.age must be a whole number from 18 to 120")
    earnings = _number(adult.get("earnings"))
    if earnings is None or earnings < 0:
        raise ValueError(f"{where}.earnings must be a number, 0 or more")
    person = {"age": {year: age}, "employment_income": {year: earnings}}
    inputs = adult.get("inputs") or {}
    if not isinstance(inputs, dict):
        raise ValueError(f"{where}.inputs must map variable names to amounts")
    for name, value in inputs.items():
        if not VARIABLE_NAME.match(str(name)) or name in person:
            raise ValueError(f"{where}.inputs: {name!r} is not an extra input")
        if _number(value) is None:
            raise ValueError(f"{where}.inputs.{name} must be a finite number")
        person[name] = {year: value}
    return person


def build_situation(household: dict, state: str, year: int) -> dict:
    """The PolicyEngine situation for a compact household, inputs only, in
    the shape App v3's household builder sends."""
    if not isinstance(household, dict):
        raise ValueError("household must be an object")
    unknown = set(household) - HOUSEHOLD_KEYS
    if unknown:
        raise ValueError(f"household has unknown keys {sorted(unknown)}")
    st = _state(household, state)
    y = str(int(year))
    adults = household.get("adults")
    if not isinstance(adults, list) or not 1 <= len(adults) <= 2:
        raise ValueError("household.adults must list one or two adults")
    children = household.get("children") or []
    if not isinstance(children, list) or len(children) > 10:
        raise ValueError("household.children must list at most 10 ages")
    for age in children:
        if isinstance(age, bool) or not isinstance(age, int) or not 0 <= age <= 23:
            raise ValueError(f"household.children: {age!r} is not an age from 0 to 23")
    married = household.get("married", len(adults) == 2)
    if not isinstance(married, bool):
        raise ValueError("household.married must be true or false")
    if married and len(adults) != 2:
        raise ValueError("a married household needs two adults")
    if len(adults) == 2 and not married:
        raise ValueError(
            "two unmarried adults need two tax units, which App v3's household "
            "builder does not make; describe one adult alone"
        )

    adult_names = [PRIMARY, PARTNER][: len(adults)]
    people = {
        name: _adult(adult, f"household.adults[{i}]", y)
        for i, (name, adult) in enumerate(zip(adult_names, adults))
    }
    child_names = [dependent_name(i) for i in range(len(children))]
    for name, age in zip(child_names, children):
        people[name] = {"age": {y: age}, "is_tax_unit_dependent": {y: True}}
    members = list(people)
    marital_units = {MARITAL_UNIT: {"members": list(adult_names)}}
    for name in child_names:
        marital_units[f"{name}'s marital unit"] = {"members": [name]}
    return {
        "people": people,
        "tax_units": {TAX_UNIT: {"members": list(members)}},
        "families": {FAMILY: {"members": list(members)}},
        "spm_units": {HOUSEHOLD: {"members": list(members)}},
        "marital_units": marital_units,
        "households": {HOUSEHOLD: {"members": list(members), "state_name": {y: st}}},
    }


def derived_filing_status(household: dict) -> str:
    if len(household["adults"]) == 2:
        return "JOINT"
    return "HEAD_OF_HOUSEHOLD" if household.get("children") else "SINGLE"


def summarize(household: dict, state: str, filing_status: str | None = None) -> dict:
    children = list(household.get("children") or [])
    return {
        "adults": len(household["adults"]),
        "children": len(children),
        "children_ages": children,
        "earnings": dollars(sum(a["earnings"] for a in household["adults"])),
        "filing_status": filing_status or derived_filing_status(household),
        "state": str(state).upper(),
    }


def check_specs(specs, state: str, year: int) -> None:
    """Raise ValueError naming every problem in a spec list."""
    if not isinstance(specs, list) or not 1 <= len(specs) <= MAX_EXAMPLES:
        raise ValueError(f"the spec must be a list of 1 to {MAX_EXAMPLES} households")
    problems, ids = [], set()
    for i, spec in enumerate(specs):
        where = f"[{i}]"
        if not isinstance(spec, dict):
            problems.append(f"{where} must be an object")
            continue
        where = f"[{i}] {spec.get('id', '')}".rstrip()
        missing = SPEC_KEYS - set(spec)
        if missing:
            problems.append(f"{where} is missing {sorted(missing)}")
        unknown = set(spec) - SPEC_KEYS
        if unknown:
            problems.append(f"{where} has unknown keys {sorted(unknown)}")
        sid = spec.get("id")
        if not isinstance(sid, str) or not KEBAB.match(sid):
            problems.append(f"{where}: id must be kebab-case")
        elif sid in ids:
            problems.append(f"{where}: id {sid!r} is used twice")
        else:
            ids.add(sid)
        for key in ("label", "reason"):
            if key in spec and not _one_line(spec[key]):
                problems.append(
                    f"{where}: {key} must be one sentence on one line "
                    f"(at most {MAX_TEXT} characters)"
                )
        if "household" in spec:
            try:
                build_situation(spec["household"], state, year)
            except ValueError as e:
                problems.append(f"{where}: {e}")
    if problems:
        raise ValueError("; ".join(problems))


# ============== API result -> example ==============


def totals(result: dict, year: int) -> dict[str, float]:
    """Each numeric variable's value for the year, summed over every entity
    that carries it (so a person-level amount is the household's total)."""
    keys = (str(year), int(year))
    out: dict[str, float] = {}
    for group in GROUPS:
        for entity in (result.get(group) or {}).values():
            if not isinstance(entity, dict):
                continue
            for name, periods in entity.items():
                if name == "members" or not isinstance(periods, dict):
                    continue
                value = next((periods[k] for k in keys if k in periods), None)
                number = _number(value)
                if number is not None:
                    out[name] = out.get(name, 0.0) + number
    return out


def filing_status_of(result: dict, year: int) -> str | None:
    for unit in (result.get("tax_units") or {}).values():
        value = (unit.get("filing_status") or {}).get(str(year))
        if isinstance(value, str):
            return value
    return None


def headline(values: dict[str, float], which: str) -> dict:
    out = {}
    for key, variable in HEADLINE.items():
        if variable not in values:
            raise ValueError(f"the {which} result has no {variable}")
        out[key] = dollars(values[variable])
    return out


def _label(name: str, meta: dict) -> str:
    text = str(meta.get("label") or name.replace("_", " ")).strip()
    return text[:1].upper() + text[1:]


def _is_line(name: str, meta: dict | None) -> bool:
    """A yearly dollar amount that is a program line, not a restated total."""
    return bool(
        meta
        and meta.get("unit") == CURRENCY
        and meta.get("definitionPeriod") == "year"
        and meta.get("valueType") in ("float", "int")
        and not meta.get("adds")
        and not meta.get("subtracts")
        and name not in HEADLINE.values()
        and name not in RESTATED_TOTALS
        and not name.startswith(RESTATED_PREFIXES)
    )


def changes(
    baseline: dict[str, float],
    reform: dict[str, float],
    variables: dict,
    state: str,
    restated: set | None = None,
) -> list[dict]:
    """The lines that changed by at least $1, largest change first, at most
    MAX_CHANGES. A line with the same rounded values as a headline amount
    restates it and is skipped (restated holds the headline pairs). So is an
    intermediate stage of a computed amount (a name with "_before_", such as
    ga_income_tax_before_refundable_credits) with the same values as a line
    already listed. Two other lines with the same values are both listed:
    two credits of $450 each are two changes, not one."""
    prefix = f"{state.lower()}_"
    rows = []
    for name in sorted(set(baseline) & set(reform)):
        meta = variables.get(name)
        if not _is_line(name, meta):
            continue
        if abs(reform[name] - baseline[name]) < MIN_CHANGE:
            continue
        rows.append(
            {
                "variable": name,
                "label": _label(name, meta),
                "baseline": dollars(baseline[name]),
                "reform": dollars(reform[name]),
            }
        )
    rows.sort(
        key=lambda r: (
            -abs(r["reform"] - r["baseline"]),
            not r["variable"].startswith(prefix),
            r["variable"],
        )
    )
    headline_pairs = set(restated or ())
    listed = set()
    kept = []
    for row in rows:
        pair = (row["baseline"], row["reform"])
        if pair in headline_pairs or (
            "_before_" in row["variable"] and pair in listed
        ):
            continue
        listed.add(pair)
        kept.append(row)
        if len(kept) == MAX_CHANGES:
            break
    return kept


def to_example(
    spec: dict,
    situation: dict,
    baseline_result: dict,
    reform_result: dict,
    variables: dict,
    year: int,
    state: str,
) -> dict:
    """One example in the contract's shape."""
    base_values = totals(baseline_result, year)
    reform_values = totals(reform_result, year)
    base = headline(base_values, "current-law")
    ref = headline(reform_values, "reform")
    restated = {(base[k], ref[k]) for k in HEADLINE}
    return {
        "id": spec["id"],
        "label": spec["label"],
        "reason": spec["reason"],
        "household": situation,
        "summary": summarize(
            spec["household"], state, filing_status_of(baseline_result, year)
        ),
        "baseline": base,
        "reform": ref,
        # From the rounded amounts, so the stored numbers add up.
        "net_income_change": ref["household_net_income"] - base["household_net_income"],
        "changes": changes(base_values, reform_values, variables, state, restated),
    }


# ============== Validation ==============


def problems(obj, state: str | None = None) -> list[str]:
    """What is wrong with a household_examples object, per the contract."""
    if not isinstance(obj, dict):
        return ["household_examples must be an object"]
    out = []
    year = obj.get("year")
    if isinstance(year, bool) or not isinstance(year, int) or not 2000 <= year <= 2100:
        out.append("year must be a calendar year")
    try:
        datetime.fromisoformat(str(obj.get("computed_at")).replace("Z", "+00:00"))
    except ValueError:
        out.append("computed_at must be an ISO 8601 time")
    if not isinstance(obj.get("model_version"), str) or not obj["model_version"]:
        out.append("model_version is missing")
    if obj.get("via") != VIA:
        out.append(f"via must be {VIA!r}")
    examples = obj.get("examples")
    if not isinstance(examples, list) or not 1 <= len(examples) <= MAX_EXAMPLES:
        out.append(f"examples must list 1 to {MAX_EXAMPLES} households")
        return out
    ids = set()
    for i, ex in enumerate(examples):
        if not isinstance(ex, dict):
            out.append(f"examples[{i}] must be an object")
            continue
        where = f"examples[{i}]"
        eid = ex.get("id")
        if not isinstance(eid, str) or not KEBAB.match(eid):
            out.append(f"{where}: id must be kebab-case")
        elif eid in ids:
            out.append(f"{where}: id {eid!r} is used twice")
        else:
            ids.add(eid)
        for key in ("label", "reason"):
            if not _one_line(ex.get(key)):
                out.append(f"{where}: {key} must be one sentence on one line")
        out += _household_problems(where, ex.get("household"), year, state)
        out += _summary_problems(where, ex.get("summary"), state)
        for side in ("baseline", "reform"):
            amounts = ex.get(side)
            if not isinstance(amounts, dict):
                out.append(f"{where}: {side} is missing")
                continue
            for key in HEADLINE:
                if not _whole(amounts.get(key)):
                    out.append(f"{where}: {side}.{key} must be whole dollars")
        change = ex.get("net_income_change")
        if not _whole(change):
            out.append(f"{where}: net_income_change must be whole dollars")
        else:
            try:
                expected = (
                    ex["reform"]["household_net_income"]
                    - ex["baseline"]["household_net_income"]
                )
            except (KeyError, TypeError):
                expected = None
            if _whole(expected) and change != expected:
                out.append(
                    f"{where}: net_income_change is {change}, but reform minus "
                    f"baseline net income is {expected}"
                )
        out += _changes_problems(where, ex.get("changes"))
    return out


def _household_problems(where, household, year, state) -> list[str]:
    if not isinstance(household, dict) or not isinstance(household.get("people"), dict):
        return [f"{where}: household must be a situation with people"]
    out = [
        f"{where}: household has no {group}"
        for group in GROUPS
        if not isinstance(household.get(group), dict) or not household[group]
    ]
    if state and isinstance(household.get("households"), dict):
        for unit in household["households"].values():
            value = (unit.get("state_name") or {}).get(str(year))
            if str(value).upper() != state.upper():
                out.append(f"{where}: household is in {value}, not {state.upper()}")
    return out


def _summary_problems(where, summary, state) -> list[str]:
    if not isinstance(summary, dict):
        return [f"{where}: summary is missing"]
    out = [f"{where}: summary.{k} is missing" for k in SUMMARY_KEYS if k not in summary]
    for key in ("adults", "children", "earnings"):
        if key in summary and not _whole(summary[key]):
            out.append(f"{where}: summary.{key} must be a whole number")
    ages = summary.get("children_ages")
    if "children_ages" in summary and (
        not isinstance(ages, list) or not all(_whole(a) for a in ages)
    ):
        out.append(f"{where}: summary.children_ages must list whole numbers")
    if state and summary.get("state") and summary["state"] != state.upper():
        out.append(f"{where}: summary.state is {summary['state']}, not {state.upper()}")
    return out


def _changes_problems(where, rows) -> list[str]:
    if not isinstance(rows, list):
        return [f"{where}: changes must be a list"]
    out = []
    if len(rows) > MAX_CHANGES:
        out.append(f"{where}: changes lists {len(rows)} lines; at most {MAX_CHANGES}")
    sizes = []
    for j, row in enumerate(rows):
        at = f"{where}.changes[{j}]"
        if not isinstance(row, dict):
            out.append(f"{at} must be an object")
            continue
        if not isinstance(row.get("variable"), str) or not row["variable"]:
            out.append(f"{at}: variable is missing")
        if not isinstance(row.get("label"), str) or not row["label"].strip():
            out.append(f"{at}: label is missing")
        if not (_whole(row.get("baseline")) and _whole(row.get("reform"))):
            out.append(f"{at}: baseline and reform must be whole dollars")
            continue
        size = abs(row["reform"] - row["baseline"])
        if size < MIN_CHANGE:
            out.append(f"{at}: changes by less than ${MIN_CHANGE}")
        sizes.append(size)
    if sizes != sorted(sizes, reverse=True):
        out.append(f"{where}: changes must run from the largest change down")
    return out


def validate(obj, state: str | None = None) -> None:
    found = problems(obj, state)
    if found:
        raise ValueError("household_examples: " + "; ".join(found))


# ============== Computing ==============


def compute(api, reform: dict, specs: list[dict], year: int, *, log=print) -> dict:
    """Compute every household under the baseline and the bill.

    reform: {"id", "state", "label", "reform", "baseline"?}, as
    score_via_api.py reads it."""
    state = reform["state"].upper()
    check_specs(specs, state, year)
    label = reform.get("label") or reform["id"]
    policy_id = api.create_policy(COUNTRY, sv.policy_data(reform["reform"]), label)
    if reform.get("baseline"):
        baseline_id = api.create_policy(
            COUNTRY, sv.policy_data(reform["baseline"]), f"{label} (baseline)"
        )
    else:
        baseline_id = sv.current_law_id()
    metadata = api.metadata(COUNTRY)
    version = metadata.get("version")
    if not version:
        raise ValueError("the API metadata names no policyengine-us version")
    variables = metadata.get("variables") or {}
    log(f"  policy {policy_id} over policy {baseline_id}; policyengine-us {version}")

    examples = []
    for spec in specs:
        situation = build_situation(spec["household"], state, year)
        household_id = api.create_household(COUNTRY, situation, spec["label"])
        log(f"  {spec['id']}: household {household_id}")
        baseline_result = api.household_under_policy(COUNTRY, household_id, baseline_id)
        reform_result = api.household_under_policy(COUNTRY, household_id, policy_id)
        examples.append(
            to_example(
                spec, situation, baseline_result, reform_result, variables, year, state
            )
        )
    obj = {
        "year": int(year),
        "computed_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "model_version": f"policyengine-us {version}",
        "via": VIA,
        "examples": examples,
    }
    validate(obj, state)
    return obj


# ============== Review PR table ==============


def _money(value: int) -> str:
    return f"{'−' if value < 0 else ''}${abs(value):,.0f}"


def _signed(value: int) -> str:
    return "$0" if value == 0 else ("+" if value > 0 else "") + _money(value)


def _cell(text: str) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def markdown(obj: dict, lines_shown: int = 3) -> str:
    rows = [
        f"Household examples for {obj['year']}, computed through the Public API "
        f"({obj['model_version']}). Annual amounts, rounded to whole dollars.",
        "",
        "| Household | Why this household | Net income change | State income tax | Main changes |",
        "|---|---|---:|---|---|",
    ]
    for ex in obj["examples"]:
        main = "; ".join(
            f"{c['label']}: {_money(c['baseline'])} → {_money(c['reform'])}"
            for c in ex["changes"][:lines_shown]
        )
        tax = (
            f"{_money(ex['baseline']['state_income_tax'])} → "
            f"{_money(ex['reform']['state_income_tax'])}"
        )
        rows.append(
            f"| {_cell(ex['label'])} | {_cell(ex['reason'])} | "
            f"{_signed(ex['net_income_change'])} | {tax} | "
            f"{_cell(main or 'No line changes by $1 or more')} |"
        )
    return "\n".join(rows) + "\n"


# ============== Supabase ==============


def _missing_column(err) -> bool:
    text = str(err)
    return (
        "PGRST204" in text
        or "42703" in text
        or ("household_examples" in text and "column" in text)
    )


MISSING_COLUMN_MESSAGE = (
    "reform_impacts has no household_examples column yet: apply "
    f"{MIGRATION} first. Nothing was written."
)


def check_writable(supabase, reform_id: str) -> None:
    """Before computing: the column exists and the bill has a row to write
    to. Raises MissingColumn or LookupError."""
    try:
        rows = (
            supabase.table("reform_impacts")
            .select("id, household_examples")
            .eq("id", reform_id)
            .execute()
            .data
        )
    except Exception as e:
        if _missing_column(e):
            raise MissingColumn(MISSING_COLUMN_MESSAGE) from e
        raise
    if not rows:
        raise LookupError(
            f"reform_impacts has no row for {reform_id}; write and score the bill first"
        )


def write(supabase, reform_id: str, obj: dict) -> None:
    """Set household_examples on the bill's existing row (check_writable
    found it). An update, not an upsert, so it never makes a row with
    nothing else in it; LookupError if the row has gone."""
    try:
        result = (
            supabase.table("reform_impacts")
            .update({"household_examples": obj})
            .eq("id", reform_id)
            .execute()
        )
    except Exception as e:
        if _missing_column(e):
            raise MissingColumn(MISSING_COLUMN_MESSAGE) from e
        raise
    if not result.data:
        raise LookupError(f"reform_impacts has no row for {reform_id}; nothing written")


# ============== CLI ==============


def main(argv=None) -> int:
    load_env()
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--reform-id", help="Read reform_params from Supabase")
    source.add_argument(
        "--reform-json",
        help="A publish-reform config file: id, state, label, reform, baseline",
    )
    parser.add_argument(
        "--year", type=int, help="Analysis year (default: the reform's first year)"
    )
    parser.add_argument("--state", help="The bill's state (checked against the reform)")
    parser.add_argument(
        "--spec", required=True, help="JSON list of 1-3 household specs"
    )
    parser.add_argument("--output", help="Write the household_examples JSON here")
    parser.add_argument("--markdown", help="Write the review PR table here")
    parser.add_argument(
        "--write",
        action="store_true",
        help="Store it in reform_impacts.household_examples (needs migration 013)",
    )
    args = parser.parse_args(argv)

    api = PublicAPI.from_env()
    if api is None:
        print(
            "PUBLIC_API_CLIENT_ID and PUBLIC_API_CLIENT_SECRET aren't set. Household "
            "examples are computed only through the Public API, so they match App "
            "v3's model; there is no local fallback.",
            file=sys.stderr,
        )
        return 2

    specs = json.loads(Path(args.spec).read_text())
    supabase = None
    if args.reform_id or args.write:
        from supabase import create_client

        supabase = create_client(os.environ["SUPABASE_URL"], os.environ["SUPABASE_KEY"])
    if args.reform_id:
        reform = sv.load_reform(supabase, args.reform_id)
    else:
        reform = json.loads(Path(args.reform_json).read_text())
    state = str(reform.get("state") or args.state or "").upper()
    if args.state and args.state.upper() != state:
        print(
            f"--state {args.state.upper()} doesn't match the reform's state {state}",
            file=sys.stderr,
        )
        return 1
    if not state:
        print("The reform names no state; pass --state", file=sys.stderr)
        return 1
    reform = {**reform, "state": state}
    year = args.year or sv.effective_year(reform["reform"])
    try:
        check_specs(specs, state, year)
    except ValueError as e:
        print(f"{args.spec}: {e}", file=sys.stderr)
        return 1
    if args.write:
        try:
            check_writable(supabase, reform["id"])
        except MissingColumn as e:
            print(e, file=sys.stderr)
            return 3
        except LookupError as e:
            print(e, file=sys.stderr)
            return 1

    print(
        f"Household examples for {reform['id']} ({state}, {year}) through the Public API"
    )
    obj = compute(api, reform, specs, year)
    table = markdown(obj)
    print(table)
    if args.output:
        Path(args.output).write_text(json.dumps(obj, indent=1) + "\n")
        print(f"  wrote {args.output}")
    if args.markdown:
        Path(args.markdown).write_text(table)
        print(f"  wrote {args.markdown}")
    if args.write:
        try:
            write(supabase, reform["id"], obj)
        except MissingColumn as e:
            print(e, file=sys.stderr)
            return 3
        except LookupError as e:
            print(e, file=sys.stderr)
            return 1
        print("  saved to reform_impacts.household_examples")
    return 0


if __name__ == "__main__":
    sys.exit(main())
