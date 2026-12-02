"""Tests for scripts/readiness_lookup.py, on saved slices of the live sources.

The fixtures under scripts/test_data/readiness/ were cut from the
calibration dashboard (ACS local-area release and the national default),
App v3's traced dependency map and the scorecard feed on 2026-12-02. No
test touches the network.
"""

import json
import math
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import readiness_lookup as rl  # noqa: E402

FIXTURES = Path(__file__).parent / "test_data" / "readiness"


def _load(name):
    return json.loads((FIXTURES / name).read_text())


@pytest.fixture(scope="module")
def sources():
    return {
        "deps": _load("dependency_map.json"),
        "kinds": rl.load_kinds(),
        "release_data": _load("targets_local.json"),
        "national_data": _load("targets_national.json"),
        "scorecard": _load("populations.json"),
    }


@pytest.fixture(scope="module")
def ga_retirement(sources):
    return rl.lookup("GA", kind="retirement_exclusion", **sources)


def _group(result, label):
    return next(g for g in result["calibration"]["targeted"] if g["label"] == label)


def test_kinds_file_is_complete():
    kinds = rl.load_kinds()
    assert len(kinds) == 10
    for name, kind in kinds.items():
        for field in (
            "label",
            "params",
            "key_inputs",
            "outcomes",
            "scorecard",
            "fallback",
        ):
            assert kind.get(field), f"{name} has no {field}"
        assert all(isinstance(why, str) and why for why in kind["key_inputs"].values())


def test_bracket_reads_resolve_to_the_recorded_scale_node():
    deps = {
        "readers": {"gov.irs.credits.ctc.amount.base": ["ctc_maximum"]},
        "consumers": {},
    }
    assert rl.readers_of_path("gov.irs.credits.ctc.amount.base[0].amount", deps) == [
        "ctc_maximum"
    ]
    # A folder reaches every recorded descendant.
    assert rl.readers_of_path("gov.irs.credits.ctc", deps) == ["ctc_maximum"]


def test_the_trace_reaches_the_inputs_a_retirement_exclusion_depends_on(sources):
    resolved = rl.resolve(
        "GA", sources["deps"], sources["kinds"], kind="retirement_exclusion"
    )
    assert resolved["traced"]
    assert "ga_retirement_exclusion_person" in resolved["readers"]
    assert resolved["inputs"]["age"] <= 1
    for variable in (
        "taxable_pension_income",
        "taxable_ira_distributions",
        "capital_gains",
    ):
        assert variable in resolved["inputs"]
    assert "ga_taxable_income" in resolved["moved"]


def test_a_reform_dict_finds_its_kind(sources):
    reform = {
        "gov.states.ga.tax.income.agi.exclusions.retirement.cap.older": {
            "2027-01-01.2100-12-31": 100000
        }
    }
    resolved = rl.resolve("GA", sources["deps"], sources["kinds"], reform=reform)
    assert resolved["kinds"] == ["retirement_exclusion"]
    assert resolved["readers"] == ["ga_retirement_exclusion_person"]


def test_a_kind_the_trace_never_read_falls_back(sources):
    resolved = rl.resolve(
        "GA", sources["deps"], sources["kinds"], kind="renters_credit"
    )
    assert not resolved["traced"]
    assert resolved["readers"] == ["rent"]


def test_state_targets_match_by_name_code_or_geoid():
    assert rl.is_state_target({"level": "state", "geography": "Georgia"}, "GA")
    assert rl.is_state_target({"level": "state", "geography": "GA"}, "GA")
    assert rl.is_state_target(
        {"level": "state", "hierarchy": {"geography": {"id": "0400000US13"}}}, "GA"
    )
    assert not rl.is_state_target(
        {"level": "congressional_district", "geography": "Georgia"}, "GA"
    )
    assert not rl.is_state_target({"level": "state", "geography": "Colorado"}, "GA")


def test_georgia_retirement_inputs_fit_closely_but_capital_gains_miss(ga_retirement):
    cal = ga_retirement["calibration"]
    assert cal["state_targets"] == 85
    assert cal["held_out_targets"] == 0
    assert "by construction" in cal["in_sample_note"]
    for label in (
        "Taxable pension income",
        "IRA distributions",
        "Taxable Social Security",
    ):
        assert _group(ga_retirement, label)["worst_abs_error"] <= 0.003
    assert _group(ga_retirement, "Gross capital gains")[
        "worst_abs_error"
    ] == pytest.approx(0.268, abs=0.005)


def test_age_and_collections_are_flagged_with_the_national_release_coverage(
    ga_retirement,
):
    untargeted = {u["variable"]: u for u in ga_retirement["calibration"]["untargeted"]}
    assert untargeted["age"]["role"] == "key input"
    assert (
        untargeted["age"]["national_release_targets"] == 18
    )  # the age-band population targets
    assert untargeted["state_income_tax"]["role"] == "outcome"
    assert untargeted["state_income_tax"]["national_release_targets"] == 1
    assert "social_security" in untargeted


def test_the_nearest_comparable_is_colorados_retirement_bill(ga_retirement):
    nearest = ga_retirement["scorecard"]["nearest"]
    assert nearest[0]["name"].startswith("CO HB1062")
    assert nearest[0]["ratio"] == pytest.approx(1.324, abs=0.01)
    assert nearest[0]["dataset"] == "acs_local"
    assert all(c["calibration_relationship"] != "consumed_as_target" for c in nearest)


def test_gaps_name_an_owner_and_file_a_comparable_under_its_own_state(ga_retirement):
    gaps = {(g["type"], g["subject"]): g for g in ga_retirement["gaps"]}
    assert gaps[("uncalibrated input", "age")]["owner"] == rl.OWNER_CALIBRATION
    assert gaps[("untargeted outcome", "state_income_tax")]["state"] == "GA"
    assert gaps[("target misses", "Gross capital gains")]["value"] > rl.TARGET_MISS
    co = gaps[
        ("comparable claim off", "CO HB1062 — retirement income deduction expansion")
    ]
    assert co["state"] == "CO"
    assert co["evidence"].startswith("https://")
    for gap in ga_retirement["gaps"]:
        assert gap["owner"] and gap["evidence"]


def test_snap_lookup_records_the_recipient_count_gap(sources):
    result = rl.lookup("GA", kind="snap", **sources)
    recipients = [
        g for g in result["gaps"] if g["subject"] == "SNAP recipients (people)"
    ]
    assert recipients and recipients[0]["owner"] == rl.OWNER_SNAP


def test_aggregation_merges_states_and_reports_the_worst():
    gaps = [
        {
            "type": "target misses",
            "subject": "Gross capital gains",
            "owner": "M",
            "state": "GA",
            "kinds": ["a"],
            "detail": "x",
            "evidence": "e",
            "value": 0.27,
        },
        {
            "type": "target misses",
            "subject": "Gross capital gains",
            "owner": "M",
            "state": "NE",
            "kinds": ["b"],
            "detail": "y",
            "evidence": "e",
            "value": 0.36,
        },
        {
            "type": "uncalibrated input",
            "subject": "age",
            "owner": "M",
            "state": "GA",
            "kinds": ["a"],
            "detail": "why",
            "evidence": "e",
        },
    ]
    rows = rl.aggregate_gaps(gaps)
    assert [r["type"] for r in rows] == ["uncalibrated input", "target misses"]
    misses = rows[1]
    assert misses["states"] == ["GA", "NE"]
    assert misses["kinds"] == ["a", "b"]
    assert misses["summary"] == "worst |error| 36% in NE; 27% to 36% across 2 states"


def test_markdown_renders_both_views(ga_retirement):
    text = rl.to_markdown(ga_retirement)
    assert "| Target | Role |" in text
    assert "`age` (key input)" in text
    assert "| Comparable claim |" in text
    assert "1.32" in text
    gaps = rl.gaps_markdown(rl.aggregate_gaps(ga_retirement["gaps"]), ["GA"])
    assert gaps.startswith("## Baseline gaps across 1 states")


def test_values_format_by_kind():
    assert rl._value(-530_000_000, "usd") == "−$530.0M"
    assert rl._value(1_534_743, "count") == "1.5M"
    assert rl._value(0.9217, "share") == "92.2%"
    assert rl._value(None) == "—"
    assert math.isclose(rl._ratio({"latest": {"value": 2}, "external_value": 4}), 0.5)
