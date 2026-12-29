"""Tests for scripts/readiness_lookup.py, on saved slices of the live sources.

The fixtures under scripts/test_data/readiness/ are what

    python scripts/readiness_lookup.py --save-fixtures scripts/test_data/readiness

cut from the calibration dashboard (ACS local-area release and the national
default), App v3's traced dependency map and the scorecard feed on
2026-12-03. readiness_lookup.cut_fixtures says what each slice keeps:
Georgia's targets and claims, the Georgia retirement-exclusion part of the
map (with the path on to state_income_tax), the Texas homestead readers,
and every state's recorded income tax rate paths.
test_the_fixtures_are_what_cut_fixtures_makes checks that they still are. No
test touches the network. Run with:

    uv run --with pytest --with pyyaml pytest scripts/test_readiness_lookup.py
"""

import ast
import io
import json
import math
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import readiness_lookup as rl  # noqa: E402

FIXTURES = Path(__file__).parent / "test_data" / "readiness"
# The states with no tax on wages: no income tax at all, or (WA) a tax on
# capital gains only. Every other state and DC has one.
NO_WAGE_TAX = {"AK", "FL", "NV", "NH", "SD", "TN", "TX", "WA", "WY"}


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


def test_the_fixtures_are_what_cut_fixtures_makes(sources):
    cut = rl.cut_fixtures(
        sources["deps"],
        sources["kinds"],
        sources["release_data"],
        sources["national_data"],
        sources["scorecard"],
    )
    assert sorted(cut) == sorted(p.name for p in FIXTURES.glob("*.json"))
    for name, data in cut.items():
        assert data == _load(name), name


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
    assert resolved["traced"] and resolved["status"] == "traced"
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
    assert resolved["status"] == "traced" and resolved["unrecorded"] == []


def test_a_kind_the_trace_never_read_falls_back(sources):
    resolved = rl.resolve(
        "GA", sources["deps"], sources["kinds"], kind="renters_credit"
    )
    assert not resolved["traced"]
    assert resolved["status"] == "fallback"
    assert resolved["readers"] == ["rent"]


def test_a_contributed_reform_the_trace_never_read_is_not_resolved(sources):
    # The tracker scores CT bills on this path. The trace records
    # gov.contrib.states paths for CO and MI, not this one, and no kind
    # matches gov.contrib.
    reform = {
        "gov.contrib.states.ct.refundable_ctc.in_effect": {
            "2027-01-01.2100-12-31": True
        }
    }
    result = rl.lookup("CT", reform=reform, **sources)
    resolved = result["resolved"]
    assert resolved["status"] == "not resolved"
    assert result["kinds"] == [] and resolved["readers"] == []
    assert [r["path"] for r in resolved["unrecorded"]] == list(reform)
    assert resolved["unrecorded"][0]["kinds"] == []
    assert result["calibration"]["targeted"] == []
    assert result["calibration"]["untargeted"] == []
    assert result["gaps"] == []
    text = rl.to_markdown(result)
    assert "### Readiness: CT, no matching kind: not resolved" in text
    assert "**Not resolved.**" in text and "not a finding of no gaps" in text
    assert (
        "`gov.contrib.states.ct.refundable_ctc.in_effect`: the trace did not record this path, and no kind matched it."
        in text
    )
    assert "| Target |" not in text


def test_a_mistyped_path_is_not_resolved_and_names_the_recorded_ones(sources):
    # Kansas's rates are rates.joint and rates.other; there is no rates.single.
    reform = {
        "gov.states.ks.tax.income.rates.single[0].rate": {"2027-01-01.2100-12-31": 0.05}
    }
    result = rl.lookup("KS", reform=reform, **sources)
    resolved = result["resolved"]
    assert resolved["status"] == "not resolved"
    assert result["kinds"] == ["income_tax_rate", "brackets"]
    (report,) = resolved["unrecorded"]
    assert report["kinds"] == ["income_tax_rate", "brackets"]
    assert "gov.states.ks.tax.income.rates.other" in report["kind_paths_in_state"]
    # No fallback variables, no untargeted inputs, no gaps.
    assert resolved["readers"] == [] and resolved["outcomes"] == []
    assert result["gaps"] == []
    text = rl.to_markdown(result)
    assert "though it records 4 parameter(s) of its kind" in text
    assert "`gov.states.ks.tax.income.rates.other`" in text
    assert "Check the path" in text and "`--kind income_tax_rate`" in text
    # The two causes read differently.
    assert "no kind matched it" not in text
    assert "may not have this program" not in text


def test_a_reform_with_one_recorded_path_is_partly_traced(sources):
    reform = {
        "gov.states.ga.tax.income.agi.exclusions.retirement.cap.older": {"2027": 1},
        "gov.states.ga.tax.income.agi.exclusions.retirement.cap.oldr": {"2027": 1},
    }
    result = rl.lookup("GA", reform=reform, **sources)
    assert result["resolved"]["status"] == "partly traced"
    assert [r["path"] for r in result["resolved"]["unrecorded"]] == [
        "gov.states.ga.tax.income.agi.exclusions.retirement.cap.oldr"
    ]
    assert result["calibration"]["targeted"]
    assert "Partly traced" in rl.to_markdown(result)


def test_a_reform_of_a_kind_the_state_lacks_falls_back_and_says_so(sources):
    reform = {"gov.states.ga.tax.income.credits.renters.amount": {"2027": 500}}
    result = rl.lookup("GA", reform=reform, **sources)
    assert result["resolved"]["status"] == "fallback"
    assert result["resolved"]["readers"] == ["rent"]
    text = rl.to_markdown(result)
    assert "records no parameter of their kind in GA" in text
    assert "it records no parameter of its kind (Renter's credit) in GA" in text


def test_every_state_with_a_wage_income_tax_has_a_traced_rate(sources):
    # Indiana's rate is gov.states.in.tax.income.agi_rate.
    untraced = [
        state
        for state in sorted(set(rl.STATES) - NO_WAGE_TAX)
        if not rl.resolve(
            state, sources["deps"], sources["kinds"], kind="income_tax_rate"
        )["traced"]
    ]
    assert untraced == []
    assert len(set(rl.STATES) - NO_WAGE_TAX) == 42  # 41 states and DC
    indiana = rl.resolve(
        "IN", sources["deps"], sources["kinds"], kind="income_tax_rate"
    )
    assert indiana["paths"] == ["gov.states.in.tax.income.agi_rate"]
    for state in sorted(NO_WAGE_TAX):
        resolved = rl.resolve(
            state, sources["deps"], sources["kinds"], kind="income_tax_rate"
        )
        assert resolved["status"] == "fallback", state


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


def test_measure_labels_name_the_unit_counted_or_the_amount():
    def target(measure, entity=None):
        return {"measure": measure, "chronicle": {"entity_name": entity}}

    assert rl.measure_label(target("count", "tax_unit")) == "returns"
    assert rl.measure_label(target("count", "household")) == "households"
    assert rl.measure_label(target("count", "person")) == "people"
    assert rl.measure_label(target("count")) == "count"
    assert rl.measure_label(target("total", "tax_unit")) == "amount"
    assert rl.measure_label({"measure": None}) is None


def test_georgia_retirement_inputs_fit_closely_but_capital_gains_returns_miss(
    ga_retirement,
):
    cal = ga_retirement["calibration"]
    assert cal["state_targets"] == 85
    assert cal["held_out_targets"] == 0
    assert "by construction" in cal["in_sample_note"]
    for label in (
        "Taxable pension income",
        "IRA distributions",
        "Taxable Social Security",
    ):
        for measure in ("returns", "amount"):
            group = _group(ga_retirement, f"{label} ({measure})")
            assert group["worst_abs_error"] <= 0.003
            assert group["role"] == "key input"


def test_capital_gains_returns_and_amount_are_separate_rows(ga_retirement):
    returns = _group(ga_retirement, "Gross capital gains (returns)")
    amount = _group(ga_retirement, "Gross capital gains (amount)")
    assert (returns["measure"], returns["n"]) == ("returns", 1)
    assert (amount["measure"], amount["n"]) == ("amount", 1)
    assert returns["worst_abs_error"] == pytest.approx(0.268, abs=0.005)
    assert amount["worst_abs_error"] == pytest.approx(0.0017, abs=0.0005)
    labels = [g["label"] for g in ga_retirement["calibration"]["targeted"]]
    assert "Gross capital gains" not in labels
    misses = {
        g["subject"]: g for g in ga_retirement["gaps"] if g["type"] == "target misses"
    }
    assert misses["Gross capital gains (returns)"]["measure"] == "returns"
    assert "Gross capital gains (amount)" not in misses
    text = rl.to_markdown(ga_retirement)
    assert "| Gross capital gains (returns) | input (3 hops) | 1 | 27% | 27% |" in text
    assert "| Gross capital gains (amount) | input (3 hops) | 1 | 0.2% | 0.2% |" in text


def test_a_group_takes_the_role_of_its_most_direct_variable():
    resolved = {
        "outcomes": {"state_income_tax": "why"},
        "key_inputs": {"taxable_pension_income": "why"},
        "readers": ["ga_retirement_exclusion_person"],
        "moved": {"ga_retirement_exclusion_person": 0, "ga_agi": 2},
        "inputs": {"ga_retirement_exclusion_person": 0, "age": 1, "capital_gains": 3},
    }
    # By name, "ga_agi" or "capital_gains" would come first.
    assert rl._role(["capital_gains", "taxable_pension_income"], resolved) == (
        "key input"
    )
    assert rl._role(["ga_agi", "state_income_tax"], resolved) == "outcome"
    assert rl._role(["capital_gains", "ga_agi"], resolved) == "moved (2 hops)"
    assert rl._role(["capital_gains", "age"], resolved) == "input (1 hop)"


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
    assert (
        gaps[("target misses", "Gross capital gains (returns)")]["value"]
        > rl.TARGET_MISS
    )
    co = gaps[
        ("comparable claim off", "CO HB1062 — retirement income deduction expansion")
    ]
    assert co["state"] == "CO"
    assert co["evidence"].startswith("https://")
    for gap in ga_retirement["gaps"]:
        assert gap["owner"] and gap["evidence"]
        assert gap["traced"] is True


def test_snap_lookup_records_the_recipient_count_gap(sources):
    result = rl.lookup("GA", kind="snap", **sources)
    recipients = [
        g for g in result["gaps"] if g["subject"] == "SNAP recipients (people)"
    ]
    assert recipients and recipients[0]["owner"] == rl.OWNER_SNAP


def test_gaps_of_an_untraced_kind_are_marked_and_left_out_of_the_count(
    sources, ga_retirement
):
    renters = rl.lookup("GA", kind="renters_credit", **sources)
    assert renters["resolved"]["status"] == "fallback"
    rent = next(g for g in renters["gaps"] if g["subject"] == "rent")
    assert rent["traced"] is False
    rows = {
        r["subject"]: r
        for r in rl.aggregate_gaps(renters["gaps"] + ga_retirement["gaps"])
    }
    # Rent is a gap only for the renter's credit, which GA does not have.
    assert rows["rent"]["states"] == [] and rows["rent"]["untraced_states"] == ["GA"]
    # Collections are a gap for the retirement exclusion, which GA has.
    assert rows["state_income_tax"]["states"] == ["GA"]
    assert rows["state_income_tax"]["untraced_states"] == []
    text = rl.gaps_markdown(list(rows.values()), ["GA"])
    assert (
        "| uncalibrated input | rent: the credit depends on rent paid | none (+1 untraced) |"
        in text
    )


def test_a_traced_kind_whose_readers_reach_no_income_tax_adds_no_outcome_gap(
    sources, ga_retirement
):
    # Texas has no income tax. Its school district homestead exemption is
    # traced, but its readers reach no income tax variable, so collections
    # are not a gap there.
    tx = rl.lookup("TX", kind="property_tax_homestead", **sources)
    resolved = tx["resolved"]
    assert resolved["status"] == "traced" and resolved["traced"]
    assert resolved["readers"] == [
        "tx_over_65_or_disabled_school_district_homestead_exemption_eligible"
    ]
    assert resolved["moved"] == 2
    assert resolved["outcomes"] == []
    assert resolved["unreached_outcomes"] == ["state_income_tax"]
    assert not any(g["type"] == "untargeted outcome" for g in tx["gaps"])
    assert "state_income_tax" not in {
        u["variable"] for u in tx["calibration"]["untargeted"]
    }
    # Its key inputs are still flagged.
    assert {g["subject"] for g in tx["gaps"]} >= {"real_estate_taxes", "age", "rent"}
    # The map has no tx_income_tax, so the line names state_income_tax
    # only, and it gives the year the map traced.
    assert resolved["unreached_variables"] == {"state_income_tax": ["state_income_tax"]}
    text = rl.to_markdown(tx)
    assert (
        "Not moved in TX in the 2026 trace: no path leads from this reform's "
        "readers to `state_income_tax`, so the kind's outcome `state_income_tax` "
        "is not listed as a gap."
    ) in text
    assert "tx_income_tax" not in text
    # In a gap list, Texas falls to "untraced" through the income tax kinds it
    # does not have, and Georgia's traced exclusion keeps its count.
    rate = rl.lookup("TX", kind="income_tax_rate", **sources)
    assert rate["resolved"]["status"] == "fallback"
    rows = {
        (r["type"], r["subject"]): r
        for r in rl.aggregate_gaps(tx["gaps"] + rate["gaps"] + ga_retirement["gaps"])
    }
    collections = rows[("untargeted outcome", "state_income_tax")]
    assert collections["states"] == ["GA"]
    assert collections["untraced_states"] == ["TX"]
    assert "property_tax_homestead" not in collections["kinds"]


def test_an_outcome_past_the_six_hop_walk_still_counts(ga_retirement, sources):
    # Georgia's exclusion reaches state_income_tax 8 hops down, past the
    # 6-hop walk that lists what a reform moves.
    resolved = rl.resolve(
        "GA", sources["deps"], sources["kinds"], kind="retirement_exclusion"
    )
    assert "state_income_tax" not in resolved["moved"]
    assert resolved["outcomes"] == {
        "state_income_tax": "collections, the total an exclusion lowers"
    }
    assert resolved["unreached_outcomes"] == []
    assert ga_retirement["resolved"]["unreached_outcomes"] == []
    assert ga_retirement["resolved"]["unreached_variables"] == {}
    assert "Not moved in GA" not in rl.to_markdown(ga_retirement)


def test_reaching_the_states_own_income_tax_counts_as_collections():
    # Mississippi's credits reach ms_income_tax, which the trace does not
    # link to state_income_tax; collections still count. A reader that
    # reaches neither does not.
    kinds = {
        "cdcc": {
            "label": "Child and dependent care credit",
            "params": ["gov.states.{st}.tax.income.credits.cdcc*"],
            "key_inputs": {},
            "outcomes": {"state_income_tax": "why"},
        }
    }
    deps = {
        "readers": {
            "gov.states.ms.tax.income.credits.cdcc.match": ["ms_cdcc_potential"],
            "gov.states.tx.tax.income.credits.cdcc.match": ["tx_cdcc"],
        },
        "consumers": {
            "ms_cdcc_potential": ["ms_cdcc"],
            "ms_cdcc": ["ms_non_refundable_credits"],
            "ms_non_refundable_credits": ["ms_income_tax"],
            "tx_cdcc": ["taxsim_state_cdcc"],
        },
    }
    assert rl.outcome_variables("state_income_tax", "MS") == [
        "state_income_tax",
        "ms_income_tax",
    ]
    assert rl.outcome_variables("snap", "MS") == ["snap"]
    ms = rl.resolve("MS", deps, kinds, kind="cdcc")
    assert list(ms["outcomes"]) == ["state_income_tax"]
    assert ms["unreached_outcomes"] == []
    tx = rl.resolve("TX", deps, kinds, kind="cdcc")
    assert tx["outcomes"] == {} and tx["unreached_outcomes"] == ["state_income_tax"]
    # Neither outcome variable is in this map.
    assert tx["unreached_variables"] == {"state_income_tax": []}


def test_the_not_moved_line_names_the_year_and_the_variables_the_map_has():
    def line(resolved, sources=None):
        result = {"state": "RI", "resolved": resolved, "sources": sources}
        return rl.not_moved_line(result, "state_income_tax")

    year = {"dependency_map": {"model": {"year": 2026}}}
    assert line(
        {"unreached_variables": {"state_income_tax": ["ri_income_tax"]}}, year
    ) == (
        "Not moved in RI in the 2026 trace: no path leads from this reform's "
        "readers to `ri_income_tax`, so the kind's outcome `state_income_tax` "
        "is not listed as a gap."
    )
    # A map with neither variable, and a map with no year.
    assert line({"unreached_variables": {"state_income_tax": []}}) == (
        "Not moved in RI: the trace has no variable for the kind's outcome "
        "`state_income_tax`, so it is not listed as a gap."
    )
    # JSON saved before unreached_variables names both variables.
    assert "`state_income_tax` or `ri_income_tax`" in line({}, year)


def test_a_reform_dict_checks_the_outcome_on_the_readers_of_all_its_paths(sources):
    period = {"2027-01-01.2100-12-31": 60}
    # Texas's homestead exemption as a reform dict: traced, and its reader
    # reaches no income tax variable, as with --kind.
    tx_homestead = (
        "gov.states.tx.tax.property.school_district_homestead_exemption.age_threshold"
    )
    tx = rl.lookup("TX", reform={tx_homestead: period}, **sources)
    assert tx["kinds"] == ["property_tax_homestead"]
    assert tx["resolved"]["status"] == "traced"
    assert tx["resolved"]["outcomes"] == []
    assert tx["resolved"]["unreached_outcomes"] == ["state_income_tax"]
    assert not any(g["type"] == "untargeted outcome" for g in tx["gaps"])
    assert "Not moved in TX in the 2026 trace" in rl.to_markdown(tx)

    # The trace records no Georgia homestead parameter, so a copy of the map
    # gets one (made up) whose reader reaches nothing. Alone it drops the
    # outcome; with the flat rate, the readers of both paths are checked
    # together and the rate's path reaches state_income_tax, so it stays.
    ga_homestead = "gov.states.ga.tax.property.homestead_exemption.amount"
    deps = dict(sources["deps"])
    deps["readers"] = {**deps["readers"], ga_homestead: ["ga_homestead_exemption"]}
    ga_sources = {**sources, "deps": deps}
    alone = rl.lookup("GA", reform={ga_homestead: period}, **ga_sources)
    assert alone["resolved"]["status"] == "traced"
    assert alone["resolved"]["unreached_outcomes"] == ["state_income_tax"]
    flat_rate = "gov.states.ga.tax.income.main.flat_rate"
    mixed = rl.lookup(
        "GA",
        reform={ga_homestead: period, flat_rate: {"2027-01-01.2100-12-31": 0.04}},
        **ga_sources,
    )
    assert mixed["resolved"]["status"] == "traced"
    assert "property_tax_homestead" in mixed["kinds"]
    assert "income_tax_rate" in mixed["kinds"]
    assert mixed["resolved"]["outcomes"] == ["state_income_tax"]
    assert mixed["resolved"]["unreached_outcomes"] == []
    assert "Not moved" not in rl.to_markdown(mixed)


def test_an_empty_reform_dict_is_rejected_before_any_download(monkeypatch, tmp_path):
    def no_download(*args, **kwargs):
        raise AssertionError("downloaded a source for an empty reform dict")

    for loader in ("load_dependency_map", "load_targets", "load_scorecard"):
        monkeypatch.setattr(rl, loader, no_download)
    empty = tmp_path / "reform.json"
    empty.write_text("{}")
    with pytest.raises(SystemExit) as exit_info:
        rl.main(["--state", "KS", "--reform-json", str(empty)])
    # A message for the exit code means status 1 and the message on stderr.
    assert exit_info.value.code == f"{empty}: the reform dict has no parameter paths"
    listed = tmp_path / "list.json"
    listed.write_text('["gov.states.ks.tax.income.rates.other"]')
    with pytest.raises(SystemExit) as exit_info:
        rl.main(["--state", "KS", "--reform-json", str(listed)])
    assert "a reform dict is a JSON object" in exit_info.value.code


@pytest.mark.parametrize(
    "content, error",
    [
        ("{bad json", "Expecting property name enclosed in double quotes"),
        ("", "Expecting value: line 1 column 1"),
        (None, "No such file or directory"),
    ],
)
def test_a_reform_file_that_cannot_be_read_exits_with_a_message(
    monkeypatch, tmp_path, content, error
):
    def no_download(*args, **kwargs):
        raise AssertionError("downloaded a source for an unreadable reform file")

    for loader in ("load_dependency_map", "load_targets", "load_scorecard"):
        monkeypatch.setattr(rl, loader, no_download)
    path = tmp_path / "reform.json"
    if content is not None:
        path.write_text(content)
    with pytest.raises(SystemExit) as exit_info:
        rl.main(["--state", "KS", "--reform-json", str(path)])
    # A message, not a traceback: exit status 1 with the path and the error.
    assert isinstance(exit_info.value.code, str)
    assert exit_info.value.code.startswith(f"{path}: ")
    assert error in exit_info.value.code


def test_aggregation_merges_states_and_reports_the_worst():
    gaps = [
        {
            "type": "target misses",
            "subject": "Gross capital gains (returns)",
            "owner": "M",
            "state": "GA",
            "kinds": ["a"],
            "detail": "x",
            "evidence": "e",
            "value": 0.27,
        },
        {
            "type": "target misses",
            "subject": "Gross capital gains (returns)",
            "owner": "M",
            "state": "NE",
            "kinds": ["b"],
            "detail": "y",
            "evidence": "e",
            "value": 0.36,
        },
        {
            "type": "target misses",
            "subject": "Gross capital gains (returns)",
            "owner": "M",
            "state": "TX",
            "kinds": ["c"],
            "traced": False,
            "detail": "z",
            "evidence": "e",
            "value": 0.50,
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
    assert misses["untraced_states"] == ["TX"]
    # The untraced state's kind and miss set neither the kinds nor the worst.
    assert misses["kinds"] == ["a", "b"]
    assert misses["summary"] == (
        "worst abs. error 36% in NE; 27% to 36% across 2 states"
    )


def test_results_record_the_version_of_each_source(ga_retirement):
    sources = ga_retirement["sources"]
    assert sources["local_release"] == rl.LOCAL_AREA_RELEASE
    assert sources["national_release"] == (
        "microcosm-us-2024-national/populace-us-2024-spm-20260915"
    )
    assert sources["dependency_map"]["ref"] == "main"
    assert sources["dependency_map"]["generated_at"] == "2026-10-15T19:02:32+00:00"
    assert sources["dependency_map"]["model"]["version"] == "2.2.1"
    assert sources["scorecard"] == {"ref": "main", "built": "2026-11-26"}
    line = rl.sources_line(sources)
    assert (
        "national release `microcosm-us-2024-national/populace-us-2024-spm-20260915`"
        in line
    )
    assert "generated 2026-10-15 on policyengine-us 2.2.1, trace year 2026;" in line
    assert "built 2026-11-26" in line
    assert line in rl.to_markdown(ga_retirement)
    assert line in rl.gaps_markdown([], ["GA"], sources)


def test_a_commit_ref_is_fetched_from_that_commit(monkeypatch):
    calls = []

    def fake_fetch(url, cache_name, max_age_hours=24, refresh=False):
        calls.append((url, cache_name, max_age_hours))
        return {}

    monkeypatch.setattr(rl, "fetch_json", fake_fetch)
    sha = "0123456789abcdef0123456789abcdef01234567"
    rl.load_dependency_map(ref=sha)
    rl.load_scorecard()
    assert f"/policyengine-app-v2/{sha}/app/" in calls[0][0]
    assert calls[0][1] == f"parameterDependencies-{sha}.json"
    assert calls[0][2] == math.inf  # a commit's file never changes
    assert "/policyengine-scorecard/main/data/" in calls[1][0]
    assert calls[1][1:] == ("scorecard-populations.json", 24)


def test_the_local_release_is_the_one_new_scores_run_on():
    # compute_impacts.py imports numpy and the Supabase helpers, so read its
    # two constants from the source instead of importing it.
    tree = ast.parse((Path(__file__).parent / "compute_impacts.py").read_text())
    constants = {
        node.targets[0].id: ast.literal_eval(node.value)
        for node in tree.body
        if isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Name)
        and node.targets[0].id in ("STATE_DATASETS", "DEFAULT_STATE_DATASET")
    }
    source = constants["STATE_DATASETS"][constants["DEFAULT_STATE_DATASET"]]
    assert rl.LOCAL_AREA_RELEASE == (
        f"{source['dataset_name']}/{source['dataset_version']}"
    )


def test_paging_stops_on_an_empty_page(monkeypatch, tmp_path):
    monkeypatch.setattr(rl, "CACHE_DIR", tmp_path)
    pages = []

    def fake_fetch(url, cache_name, max_age_hours=24, refresh=False):
        pages.append(url)
        if len(pages) > 3:
            raise AssertionError("kept paging past an empty page")
        first = len(pages) == 1
        return {
            "release_id": "r",
            "targets": [{"name": "t"}] if first else [],
            "returned": 1 if first else 0,
            "has_next": True,
        }

    monkeypatch.setattr(rl, "fetch_json", fake_fetch)
    data = rl.load_targets("r", refresh=True)
    assert data["targets"] == [{"name": "t"}]
    assert len(pages) == 2
    assert "offset=1" in pages[1]


@pytest.mark.parametrize(
    "argv",
    [["--all-kinds", "--state", "GA"], ["--state", "GA", "--states", "GA,CO"]],
)
def test_state_and_states_go_with_their_own_mode(argv, capsys):
    with pytest.raises(SystemExit) as exit_info:
        rl.main(argv)
    assert exit_info.value.code == 2
    assert "--state" in capsys.readouterr().err


def test_markdown_renders_both_views(ga_retirement):
    text = rl.to_markdown(ga_retirement)
    assert "| Target | Role |" in text
    assert "`age` (key input)" in text
    assert "| Comparable claim |" in text
    assert "1.32" in text
    gaps = rl.gaps_markdown(rl.aggregate_gaps(ga_retirement["gaps"]), ["GA"])
    assert gaps.startswith("## Baseline gaps across 1 states")


def test_table_cells_escape_pipes_and_labels_do_not_repeat_the_unit():
    assert rl._cell("a | b") == "a \\| b"
    assert rl._measured_label("Individual income tax returns", "returns") == (
        "Individual income tax returns"
    )
    assert rl._measured_label("Gross capital gains", "returns") == (
        "Gross capital gains (returns)"
    )
    assert rl._measured_label("Resident population", None) == "Resident population"


def test_values_format_by_kind():
    assert rl._value(-530_000_000, "usd") == "−$530.0M"
    assert rl._value(1_534_743, "count") == "1.5M"
    assert rl._value(0.9217, "share") == "92.2%"
    assert rl._value(None) == "—"
    assert math.isclose(rl._ratio({"latest": {"value": 2}, "external_value": 4}), 0.5)


@pytest.mark.parametrize(
    ("key", "authorization"),
    [("sb_secret_x", None), ("old.jwt.key", "Bearer old.jwt.key")],
)
def test_only_an_old_supabase_key_goes_in_authorization(monkeypatch, key, authorization):
    monkeypatch.setenv("SUPABASE_URL", "https://db.example.test")
    monkeypatch.setenv("SUPABASE_KEY", key)
    sent = []

    def fake_urlopen(request, timeout):
        sent.append(request)
        return io.BytesIO(b'[{"state": "ga"}]')

    monkeypatch.setattr(rl.urllib.request, "urlopen", fake_urlopen)

    assert rl.published_bill_states() == ["GA"]
    assert sent[0].get_header("Apikey") == key
    assert sent[0].get_header("Authorization") == authorization
