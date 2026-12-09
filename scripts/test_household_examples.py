"""Tests for household examples (household_examples.py and the PublicAPI
household calls). Everything is mocked: no network, no credential.

    uv run --with pytest --with requests pytest scripts/test_household_examples.py
"""

import copy
import json
import math
import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
sys.modules.setdefault("supabase", types.SimpleNamespace(create_client=None))

import household_examples as he  # noqa: E402
import public_api as pa  # noqa: E402
from test_score_via_api import FakeSession, Response, api_with  # noqa: E402

YEAR = 2027
Y = str(YEAR)


def meta(label, unit="currency-USD", period="year", value_type="float", **extra):
    return {
        "label": label,
        "unit": unit,
        "definitionPeriod": period,
        "valueType": value_type,
        "isInputVariable": False,
        "adds": None,
        "subtracts": None,
        **extra,
    }


VARIABLES = {
    "household_net_income": meta("net income"),
    "household_benefits": meta("benefits"),
    "state_income_tax": meta("state income tax"),
    "income_tax": meta("Federal income tax"),
    "ga_ctc": meta("Georgia child tax credit"),
    "ga_income_tax": meta("Georgia income tax"),
    "ga_refundable_credits": meta("Georgia refundable credits", adds=["ga_ctc"]),
    "ga_dependent_exemption": meta("Georgia dependent exemption"),
    "ga_small_line": meta("Georgia small line"),
    "ga_effective_rate": meta("Georgia rate", unit="/1"),
    "household_tax": meta("total tax"),
    "equiv_household_net_income": meta("equivalised net income"),
    "spm_unit_net_income": meta("Net income"),
    "snap": meta("SNAP", period="month"),
    "filing_status": meta("Filing status", unit=None, value_type="Enum"),
}
METADATA = {"version": "1.900.0", "current_law_id": 2, "variables": VARIABLES}

# What the API computes for the household, by group and entity, under each
# policy (a Georgia credit of $450 for children).
BASELINE_VALUES = {
    "households": {
        "your household": {
            "household_net_income": 41234.4,
            "household_benefits": 5200.0,
            "household_tax": 1000.0,
            "equiv_household_net_income": 23806.9,
        }
    },
    "tax_units": {
        "your tax unit": {
            "state_income_tax": 812.0,
            "income_tax": -4100.0,
            "ga_income_tax": 812.0,
            "ga_ctc": 0.0,
            "ga_refundable_credits": 0.0,
            "ga_small_line": 10.0,
            "ga_effective_rate": 0.02,
            "filing_status": "HEAD_OF_HOUSEHOLD",
        }
    },
    "spm_units": {"your household": {"spm_unit_net_income": 41234.4, "snap": 100.0}},
    "people": {
        "you": {"ga_dependent_exemption": 0.0},
        "your first dependent": {"ga_dependent_exemption": 0.0},
        "your second dependent": {"ga_dependent_exemption": 0.0},
    },
}
REFORM_VALUES = {
    "households": {
        "your household": {
            "household_net_income": 41684.5,
            "household_benefits": 5200.0,
            "household_tax": 550.0,
            "equiv_household_net_income": 24066.7,
        }
    },
    "tax_units": {
        "your tax unit": {
            "state_income_tax": 361.6,
            "income_tax": -4100.0,
            "ga_income_tax": 361.6,
            "ga_ctc": 450.2,
            "ga_refundable_credits": 450.2,
            "ga_small_line": 10.6,
            "ga_effective_rate": 0.01,
            "filing_status": "HEAD_OF_HOUSEHOLD",
        }
    },
    "spm_units": {"your household": {"spm_unit_net_income": 41684.5, "snap": 50.0}},
    "people": {
        "you": {"ga_dependent_exemption": 0.0},
        "your first dependent": {"ga_dependent_exemption": 3000.0},
        "your second dependent": {"ga_dependent_exemption": 3000.0},
    },
}

SPEC = {
    "id": "single-parent-two-children",
    "label": "Single parent with two children, earning $35,000",
    "reason": "The bill's new credit goes to families with children under 6 and incomes under $50,000.",
    "household": {"adults": [{"age": 32, "earnings": 35000}], "children": [3, 7]},
}
COUPLE = {
    "id": "married-two-children",
    "label": "Married couple with two children, earning $80,000",
    "reason": "A typical Georgia family near the state's median household income.",
    "household": {
        "adults": [{"age": 40, "earnings": 60000}, {"age": 38, "earnings": 20000}],
        "children": [4, 9],
    },
}
SINGLE = {
    "id": "single-high-earner",
    "label": "Single adult earning $150,000",
    "reason": "The credit does not reach a household without children.",
    "household": {"adults": [{"age": 45, "earnings": 150000}]},
}
REFORM = {
    "id": "ga-hb12-2027",
    "state": "GA",
    "label": "GA HB 12",
    "reform": {"gov.states.ga.tax.income.credits.ctc.amount": {"2027": 450}},
}


def computed(situation, values):
    """The API's answer: the situation with computed values filled in."""
    out = copy.deepcopy(situation)
    for group, entities in values.items():
        for entity, variables in entities.items():
            if entity not in out.get(group, {}):
                continue
            for name, value in variables.items():
                out[group][entity][name] = {Y: value}
    return out


# ============== spec -> situation ==============


def test_a_single_adult():
    situation = he.build_situation(SINGLE["household"], "ga", YEAR)
    assert situation["people"] == {
        "you": {"age": {Y: 45}, "employment_income": {Y: 150000}}
    }
    assert situation["tax_units"] == {"your tax unit": {"members": ["you"]}}
    assert situation["marital_units"] == {"your marital unit": {"members": ["you"]}}
    assert situation["households"] == {
        "your household": {"members": ["you"], "state_name": {Y: "GA"}}
    }
    assert situation["spm_units"] == {"your household": {"members": ["you"]}}
    assert situation["families"] == {"your family": {"members": ["you"]}}
    assert he.summarize(SINGLE["household"], "ga") == {
        "adults": 1,
        "children": 0,
        "children_ages": [],
        "earnings": 150000,
        "filing_status": "SINGLE",
        "state": "GA",
    }


def test_a_married_couple_with_children():
    situation = he.build_situation(COUPLE["household"], "GA", YEAR)
    everyone = ["you", "your partner", "your first dependent", "your second dependent"]
    assert list(situation["people"]) == everyone
    assert situation["people"]["your partner"] == {
        "age": {Y: 38},
        "employment_income": {Y: 20000},
    }
    assert situation["people"]["your second dependent"] == {
        "age": {Y: 9},
        "is_tax_unit_dependent": {Y: True},
    }
    # One tax unit filing jointly; each child in a marital unit of their own,
    # as App v3's household builder makes them.
    assert situation["tax_units"] == {"your tax unit": {"members": everyone}}
    assert situation["marital_units"] == {
        "your marital unit": {"members": ["you", "your partner"]},
        "your first dependent's marital unit": {"members": ["your first dependent"]},
        "your second dependent's marital unit": {"members": ["your second dependent"]},
    }
    assert situation["households"]["your household"]["members"] == everyone
    summary = he.summarize(COUPLE["household"], "GA")
    assert summary["filing_status"] == "JOINT" and summary["earnings"] == 80000
    assert summary["children_ages"] == [4, 9]


def test_a_head_of_household_with_extra_inputs():
    household = {
        "adults": [
            {"age": 66, "earnings": 0, "inputs": {"taxable_pension_income": 30000}}
        ],
        "children": [16],
        "state": "ga",
    }
    situation = he.build_situation(household, "GA", YEAR)
    assert situation["people"]["you"] == {
        "age": {Y: 66},
        "employment_income": {Y: 0},
        "taxable_pension_income": {Y: 30000},
    }
    assert situation["people"]["your first dependent"]["is_tax_unit_dependent"] == {
        Y: True
    }
    assert he.summarize(household, "GA")["filing_status"] == "HEAD_OF_HOUSEHOLD"
    # The model's filing status wins over the derived one.
    assert he.summarize(household, "GA", "SINGLE")["filing_status"] == "SINGLE"


def test_a_sixth_dependent_is_named_as_app_v3_names_it():
    assert he.dependent_name(0) == "your first dependent"
    assert he.dependent_name(4) == "your fifth dependent"
    assert he.dependent_name(5) == "your 6th dependent"


@pytest.mark.parametrize(
    "household, message",
    [
        ({"adults": []}, "one or two adults"),
        ({"adults": [{"age": 30, "earnings": 1}] * 3}, "one or two adults"),
        ({"adults": [{"age": 30, "earnings": 1}], "married": True}, "two adults"),
        (
            {"adults": [{"age": 30, "earnings": 1}] * 2, "married": False},
            "two tax units",
        ),
        ({"adults": [{"age": 17, "earnings": 1}]}, "18 to 120"),
        ({"adults": [{"age": True, "earnings": 1}]}, "18 to 120"),
        ({"adults": [{"age": 30, "earnings": -5}]}, "0 or more"),
        ({"adults": [{"age": 30, "earnings": math.nan}]}, "0 or more"),
        ({"adults": [{"age": 30, "earnings": 1}], "children": [30]}, "0 to 23"),
        ({"adults": [{"age": 30, "earnings": 1}], "kids": [3]}, "unknown keys"),
        ({"adults": [{"age": 30, "earnings": 1, "wage": 2}]}, "unknown keys"),
        (
            {"adults": [{"age": 30, "earnings": 1, "inputs": {"rent": "a lot"}}]},
            "finite number",
        ),
        (
            {"adults": [{"age": 30, "earnings": 1, "inputs": {"age": 31}}]},
            "not an extra input",
        ),
        ({"adults": [{"age": 30, "earnings": 1}], "state": "AL"}, "bill's state"),
    ],
)
def test_a_household_the_builder_cannot_make_is_refused(household, message):
    with pytest.raises(ValueError, match=message):
        he.build_situation(household, "GA", YEAR)


def test_check_specs_names_every_problem():
    bad = [
        {**SPEC, "id": "Single Parent"},
        {**SPEC, "reason": "Two lines.\nNot one."},
        {**SPEC, "id": "single-parent-two-children", "extra": 1},
        {**SPEC, "id": "single-parent-two-children"},
    ]
    with pytest.raises(ValueError, match="1 to 3"):
        he.check_specs(bad, "GA", YEAR)
    with pytest.raises(ValueError) as e:
        he.check_specs(bad[:3], "GA", YEAR)
    text = str(e.value)
    assert "kebab-case" in text and "one sentence" in text and "unknown keys" in text
    with pytest.raises(ValueError, match="used twice"):
        he.check_specs([SPEC, SPEC], "GA", YEAR)
    he.check_specs([SPEC, COUPLE, SINGLE], "GA", YEAR)


# ============== result -> example ==============


def _example(spec=SPEC, baseline=BASELINE_VALUES, reform=REFORM_VALUES):
    situation = he.build_situation(spec["household"], "GA", YEAR)
    return he.to_example(
        spec,
        situation,
        computed(situation, baseline),
        computed(situation, reform),
        VARIABLES,
        YEAR,
        "GA",
    )


def test_a_result_maps_to_an_example():
    ex = _example()
    assert ex["id"] == SPEC["id"] and ex["household"]["people"]["you"]["age"] == {Y: 32}
    # The stored household is the inputs sent, not the computed output.
    assert "household_net_income" not in ex["household"]["households"]["your household"]
    # Rounded to whole dollars, halves up.
    assert ex["baseline"] == {
        "household_net_income": 41234,
        "state_income_tax": 812,
        "federal_income_tax": -4100,
        "household_benefits": 5200,
    }
    assert ex["reform"]["household_net_income"] == 41685
    assert ex["reform"]["state_income_tax"] == 362
    # A gain is positive, from the rounded amounts so they add up.
    assert ex["net_income_change"] == 451
    assert ex["summary"]["filing_status"] == "HEAD_OF_HOUSEHOLD"
    assert ex["summary"]["children_ages"] == [3, 7]
    # Person-level lines are summed over the household. Left out: the
    # headline amounts, ga_income_tax (it restates state income tax), sums
    # (ga_refundable_credits), restated totals (household_tax,
    # spm_unit_net_income, equiv_*), non-dollar and monthly variables, and
    # a line that moved 60 cents.
    assert ex["changes"] == [
        {
            "variable": "ga_dependent_exemption",
            "label": "Georgia dependent exemption",
            "baseline": 0,
            "reform": 6000,
        },
        {
            "variable": "ga_ctc",
            "label": "Georgia child tax credit",
            "baseline": 0,
            "reform": 450,
        },
    ]


def test_a_loss_is_negative():
    ex = _example(baseline=REFORM_VALUES, reform=BASELINE_VALUES)
    assert ex["net_income_change"] == -451
    assert ex["changes"][1] == {
        "variable": "ga_ctc",
        "label": "Georgia child tax credit",
        "baseline": 450,
        "reform": 0,
    }


def test_an_unchanged_household_has_no_changes():
    ex = _example(spec=SINGLE, reform=BASELINE_VALUES)
    assert ex["net_income_change"] == 0 and ex["changes"] == []


def test_changes_filter_sort_and_cap():
    variables = {f"v{i}": meta(f"line {i}") for i in range(10)}
    variables["ga_tied"] = meta("Georgia tied line")
    variables["also_tied"] = meta("Another tied line")
    variables["v1_before_credits"] = meta("v1 before credits")
    baseline = {name: 1000.0 for name in variables}
    reform = dict(baseline)
    for i, delta in enumerate([5, -900, 40, 0.99, 250, -2, 1.0, 70, 8, 0.4]):
        reform[f"v{i}"] = 1000.0 + delta
    reform["ga_tied"], reform["also_tied"] = 700.0, 1300.0
    reform["v1_before_credits"] = reform["v1"]
    rows = he.changes(baseline, reform, variables, "GA", restated={(1000, 1070)})
    # $1 and over only; largest first; a tie puts the state's own line
    # first; a line restating a headline pair (v7), or an intermediate
    # stage with a listed line's values (v1_before_credits), is skipped; at
    # most five.
    assert [r["variable"] for r in rows] == ["v1", "ga_tied", "also_tied", "v4", "v2"]
    assert len(rows) == he.MAX_CHANGES
    assert rows[0] == {
        "variable": "v1",
        "label": "Line 1",
        "baseline": 1000,
        "reform": 100,
    }
    everything = he.changes(baseline, reform, variables, "GA")
    assert len(everything) == he.MAX_CHANGES
    small = {"v3": 1000.0, "v6": 1000.0}, {"v3": 1000.99, "v6": 1001.0}
    assert [r["variable"] for r in he.changes(*small, variables, "GA")] == [
        "v6"
    ]  # exactly $1 counts; 99 cents does not


def test_two_lines_with_the_same_change_are_both_listed():
    variables = {
        "ga_ctc": meta("Georgia child tax credit"),
        "ga_eitc": meta("Georgia EITC"),
        "ga_income_tax_before_refundable_credits": meta("GA tax before refundable"),
    }
    baseline = {"ga_ctc": 0.0, "ga_eitc": 0.0}
    reform = {"ga_ctc": 450.0, "ga_eitc": 450.0}
    baseline["ga_income_tax_before_refundable_credits"] = 900.0
    reform["ga_income_tax_before_refundable_credits"] = 450.0
    rows = he.changes(baseline, reform, variables, "GA")
    # Two credits of $450 are two changes; the tax line differs, so it stays.
    assert [r["variable"] for r in rows] == [
        "ga_ctc",
        "ga_eitc",
        "ga_income_tax_before_refundable_credits",
    ]


def test_a_result_missing_a_headline_amount_is_an_error():
    baseline = copy.deepcopy(BASELINE_VALUES)
    del baseline["tax_units"]["your tax unit"]["income_tax"]
    with pytest.raises(ValueError, match="no income_tax"):
        _example(baseline=baseline)


# ============== validation ==============


class FakeHouseholdAPI:
    def __init__(self, baseline=BASELINE_VALUES, reform=REFORM_VALUES):
        self.calls, self.households, self.labels = [], {}, {}
        # The household without children gets nothing from the bill.
        self.unchanged = {SINGLE["label"]}
        self.values = {"baseline": baseline, "reform": reform}
        self.policy_ids = iter([98765, 98766])
        self.reform_policy = None

    def create_policy(self, country, data, label):
        policy_id = next(self.policy_ids)
        self.reform_policy = self.reform_policy or policy_id
        self.calls.append(("policy", policy_id, label))
        return policy_id

    def metadata(self, country):
        self.calls.append(("metadata", country))
        return METADATA

    def create_household(self, country, situation, label):
        household_id = 77 + len(self.households)
        self.households[household_id] = situation
        self.labels[household_id] = label
        self.calls.append(("household", household_id, label))
        return household_id

    def household_under_policy(self, country, household_id, policy_id):
        self.calls.append(("calc", household_id, policy_id))
        side = (
            "reform"
            if policy_id == self.reform_policy
            and self.labels[household_id] not in self.unchanged
            else "baseline"
        )
        return computed(self.households[household_id], self.values[side])


def valid():
    return he.compute(
        FakeHouseholdAPI(), REFORM, [SPEC, COUPLE, SINGLE], YEAR, log=lambda *a: None
    )


def test_compute_runs_each_household_under_current_law_and_the_bill():
    api = FakeHouseholdAPI()
    obj = he.compute(api, REFORM, [SPEC, COUPLE, SINGLE], YEAR, log=lambda *a: None)
    assert obj["year"] == YEAR and obj["via"] == "public_api"
    assert obj["model_version"] == "policyengine-us 1.900.0"
    assert obj["computed_at"].endswith("Z")
    assert [e["id"] for e in obj["examples"]] == [
        "single-parent-two-children",
        "married-two-children",
        "single-high-earner",
    ]
    # Current law is the stored current-law policy (2).
    assert ("calc", 77, 2) in api.calls and ("calc", 77, 98765) in api.calls
    assert ("calc", 79, 2) in api.calls and ("calc", 79, 98765) in api.calls
    assert ("household", 78, COUPLE["label"]) in api.calls
    assert he.problems(obj, "GA") == []


def test_an_enacted_bill_runs_over_its_baseline_policy():
    api = FakeHouseholdAPI()
    reform = {**REFORM, "baseline": {"gov.states.ga.tax.income.main.rate": 0.0519}}
    he.compute(api, reform, [SPEC], YEAR, log=lambda *a: None)
    assert ("policy", 98766, "GA HB 12 (baseline)") in api.calls
    assert ("calc", 77, 98766) in api.calls


@pytest.mark.parametrize(
    "mutate, message",
    [
        (lambda o: o.update(examples=[]), "1 to 3"),
        (lambda o: o["examples"].append(copy.deepcopy(o["examples"][0])), "1 to 3"),
        (lambda o: o["examples"][1].update(id=o["examples"][0]["id"]), "used twice"),
        (lambda o: o["examples"][0].update(id="Single_Parent"), "kebab-case"),
        (lambda o: o["examples"][0].update(reason=""), "one sentence"),
        (lambda o: o["examples"][0].update(label="Line one\nline two"), "one sentence"),
        (
            lambda o: o["examples"][0]["summary"].pop("filing_status"),
            "summary.filing_status",
        ),
        (
            lambda o: o["examples"][0]["baseline"].update(state_income_tax=math.nan),
            "whole dollars",
        ),
        (
            lambda o: o["examples"][0]["reform"].update(household_benefits=math.inf),
            "whole dollars",
        ),
        (
            lambda o: o["examples"][0]["reform"].update(household_benefits=True),
            "whole dollars",
        ),
        (
            lambda o: o["examples"][0]["reform"].update(household_benefits=10.5),
            "whole dollars",
        ),
        (
            lambda o: o["examples"][0].update(net_income_change=450),
            "reform minus baseline",
        ),
        (
            lambda o: o["examples"][0].update(
                changes=[
                    {"variable": f"v{i}", "label": "x", "baseline": 0, "reform": 10 - i}
                    for i in range(6)
                ]
            ),
            "at most 5",
        ),
        (
            lambda o: o["examples"][0]["changes"].append(
                {"variable": "v", "label": "x", "baseline": 3, "reform": 3}
            ),
            "less than \\$1",
        ),
        (lambda o: o["examples"][0]["changes"].reverse(), "largest change down"),
        (lambda o: o["examples"][0]["changes"][0].pop("label"), "label is missing"),
        (lambda o: o.update(via="local"), "via must be"),
        (lambda o: o.update(model_version=""), "model_version"),
        (lambda o: o.update(computed_at="yesterday"), "ISO 8601"),
        (lambda o: o.update(year="2027"), "calendar year"),
        (lambda o: o["examples"][0]["summary"].update(state="AL"), "not GA"),
        (
            lambda o: o["examples"][0]["household"]["households"][
                "your household"
            ].update(state_name={Y: "AL"}),
            "household is in AL",
        ),
        (lambda o: o["examples"][0]["household"].pop("tax_units"), "no tax_units"),
    ],
)
def test_the_validator_catches(mutate, message):
    obj = valid()
    mutate(obj)
    found = he.problems(obj, "GA")
    assert found, "expected a problem"
    with pytest.raises(ValueError, match=message):
        he.validate(obj, "GA")


def test_markdown_table_for_the_review_pr():
    table = he.markdown(valid())
    assert "Household examples for 2027" in table and "policyengine-us 1.900.0" in table
    row = next(
        line for line in table.splitlines() if line.startswith("| Single parent")
    )
    assert "+$451" in row and "$812 → $362" in row
    assert (
        "Georgia dependent exemption: $0 → $6,000; Georgia child tax credit: $0 → $450"
        in row
    )
    unchanged = next(line for line in table.splitlines() if "earning $150,000" in line)
    assert "No line changes by $1 or more" in unchanged and "| $0 |" in unchanged
    assert he._signed(-120) == "−$120" and he._signed(0) == "$0"


# ============== PublicAPI household calls ==============


class RecordingSession(FakeSession):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.timeouts = []

    def request(self, method, url, params, json, headers, timeout):
        self.timeouts.append(timeout)
        return super().request(method, url, params, json, headers, timeout)


def test_household_calls_send_the_bearer_and_the_situation():
    situation = he.build_situation(SPEC["household"], "GA", YEAR)
    answer = computed(situation, BASELINE_VALUES)
    session = RecordingSession(
        {
            ("POST", "/us/household"): [
                Response(
                    201,
                    {"status": "ok", "message": None, "result": {"household_id": 77}},
                )
            ],
            ("GET", "/us/household/77/policy/2"): [
                Response(200, {"status": "ok", "message": None, "result": answer})
            ],
            ("GET", "/us/metadata"): [
                Response(200, {"status": "ok", "message": None, "result": METADATA})
            ],
        }
    )
    api, _ = api_with(session)
    assert api.create_household("us", situation, SPEC["label"]) == 77
    assert api.household_under_policy("us", 77, 2) == answer
    assert api.metadata("us") == METADATA
    created, calc, metadata = session.calls
    assert created["json"] == {"data": situation, "label": SPEC["label"]}
    assert created["headers"]["Authorization"] == "Bearer tok-1"
    assert calc["method"] == "GET" and calc["json"] is None
    assert calc["headers"]["Authorization"] == "Bearer tok-1"
    assert metadata["path"] == "/us/metadata"
    # A cold household calculation can take minutes.
    assert session.timeouts == [
        120,
        pa.HOUSEHOLD_TIMEOUT_SECONDS,
        pa.HOUSEHOLD_TIMEOUT_SECONDS,
    ]


def test_a_failed_household_calculation_raises_with_the_api_message():
    session = FakeSession(
        {
            ("GET", "/us/household/77/policy/5"): [
                Response(404, {"status": "error", "message": "Policy #5 not found."})
            ]
        }
    )
    api, _ = api_with(session)
    with pytest.raises(pa.PublicAPIError, match="Policy #5 not found") as e:
        api.household_under_policy("us", 77, 5)
    assert e.value.status == 404


@pytest.mark.parametrize(
    "call",
    [
        lambda api: api.household_under_policy("us", "77/../1", 2),
        lambda api: api.household_under_policy("us", 77, "2?x=1"),
        lambda api: api.household_under_policy("us", -1, 2),
        lambda api: api.household_under_policy("us", True, 2),
        lambda api: api.household_under_policy("../uk", 77, 2),
        lambda api: api.create_household("uk", {}),
        lambda api: api.create_household("us", "not a situation"),
        lambda api: api.metadata("us/../v2"),
    ],
)
def test_household_ids_and_country_never_reach_a_path_unchecked(call):
    session = FakeSession()
    api, _ = api_with(session)
    with pytest.raises(ValueError):
        call(api)
    assert session.calls == []


# ============== CLI ==============


class Query:
    def __init__(self, db, op, data=None):
        self.db, self.op, self.data = db, op, data

    def eq(self, column, value):
        self.db.filters.append((self.op, column, value))
        return self

    def execute(self):
        self.db.log.append((self.op, self.data))
        error = self.db.errors.get(self.op)
        if error:
            raise Exception(error)
        rows = self.db.rows if self.op in ("select", "update") else []
        return types.SimpleNamespace(data=rows)


class FakeDB:
    def __init__(self, rows=None, errors=None):
        self.rows = (
            [{"id": "ga-hb12-2027", "household_examples": None}]
            if rows is None
            else rows
        )
        self.errors, self.log, self.filters = errors or {}, [], []

    def table(self, name):
        assert name == "reform_impacts"
        return self

    def select(self, columns):
        return Query(self, "select", columns)

    def update(self, data):
        return Query(self, "update", data)


@pytest.fixture
def files(tmp_path):
    reform = tmp_path / "reform.json"
    reform.write_text(json.dumps(REFORM))
    spec = tmp_path / "spec.json"
    spec.write_text(json.dumps([SPEC, COUPLE, SINGLE]))
    return tmp_path, reform, spec


@pytest.fixture(autouse=True)
def no_env_files(monkeypatch):
    """main() reads .env.local and .env; the tests use only what they set."""
    monkeypatch.setattr(he, "load_env", lambda: None)


def _cli(monkeypatch, api, db):
    monkeypatch.setattr(he, "PublicAPI", types.SimpleNamespace(from_env=lambda: api))
    monkeypatch.setitem(
        sys.modules,
        "supabase",
        types.SimpleNamespace(create_client=lambda url, key: db),
    )
    monkeypatch.setenv("SUPABASE_URL", "https://example.invalid")
    monkeypatch.setenv("SUPABASE_KEY", "not-a-key")


def test_without_the_credential_the_cli_says_so_and_stops(monkeypatch, capsys, files):
    _, reform, spec = files
    monkeypatch.delenv("PUBLIC_API_CLIENT_ID", raising=False)
    monkeypatch.delenv("PUBLIC_API_CLIENT_SECRET", raising=False)
    assert he.main(["--reform-json", str(reform), "--spec", str(spec)]) == 2
    err = capsys.readouterr().err
    assert "PUBLIC_API_CLIENT_ID and PUBLIC_API_CLIENT_SECRET aren't set" in err
    assert "no local fallback" in err


@pytest.mark.parametrize(
    "error",
    [
        "{'code': '42703', 'message': 'column reform_impacts.household_examples does not exist'}",
        "{'code': 'PGRST204', 'message': \"Could not find the 'household_examples' column\"}",
    ],
)
def test_write_before_the_migration_says_so_and_computes_nothing(
    monkeypatch, capsys, files, error
):
    _, reform, spec = files
    api, db = FakeHouseholdAPI(), FakeDB(errors={"select": error})
    _cli(monkeypatch, api, db)
    args = ["--reform-json", str(reform), "--spec", str(spec), "--write"]
    assert he.main(args) == 3
    err = capsys.readouterr().err
    assert "no household_examples column" in err
    assert "scripts/sql/013_add_household_examples.sql" in err
    assert api.calls == [] and [op for op, _ in db.log] == ["select"]


def test_write_fails_clearly_if_the_column_vanishes_before_the_update():
    db = FakeDB(
        errors={
            "update": "{'code': 'PGRST204', 'message': 'household_examples column'}"
        }
    )
    with pytest.raises(he.MissingColumn, match="013_add_household_examples.sql"):
        he.write(db, "ga-hb12-2027", {"examples": []})


def test_write_updates_only_the_bills_existing_row():
    with pytest.raises(LookupError, match="no row for ga-hb12-2027"):
        he.write(FakeDB(rows=[]), "ga-hb12-2027", {"examples": []})
    db = FakeDB()
    he.write(db, "ga-hb12-2027", {"examples": []})
    assert db.log == [("update", {"household_examples": {"examples": []}})]
    assert db.filters == [("update", "id", "ga-hb12-2027")]


def test_write_needs_the_bills_row(monkeypatch, capsys, files):
    _, reform, spec = files
    api, db = FakeHouseholdAPI(), FakeDB(rows=[])
    _cli(monkeypatch, api, db)
    args = ["--reform-json", str(reform), "--spec", str(spec), "--write"]
    assert he.main(args) == 1
    assert "no row for ga-hb12-2027" in capsys.readouterr().err
    assert api.calls == []


def test_a_bad_spec_stops_before_any_call(monkeypatch, capsys, files):
    tmp, reform, _ = files
    spec = tmp / "bad.json"
    spec.write_text(json.dumps([{**SPEC, "household": {"adults": []}}]))
    api = FakeHouseholdAPI()
    _cli(monkeypatch, api, FakeDB())
    assert he.main(["--reform-json", str(reform), "--spec", str(spec)]) == 1
    assert "one or two adults" in capsys.readouterr().err
    assert api.calls == []


def test_a_state_that_is_not_the_bills_is_refused(monkeypatch, capsys, files):
    _, reform, spec = files
    _cli(monkeypatch, FakeHouseholdAPI(), FakeDB())
    args = ["--reform-json", str(reform), "--spec", str(spec), "--state", "al"]
    assert he.main(args) == 1
    assert "doesn't match the reform's state GA" in capsys.readouterr().err


def test_state_comes_from_the_flag_when_the_reform_has_none(monkeypatch, capsys, files):
    tmp, _, spec = files
    reform = tmp / "no-state.json"
    reform.write_text(json.dumps({k: v for k, v in REFORM.items() if k != "state"}))
    api = FakeHouseholdAPI()
    _cli(monkeypatch, api, FakeDB())
    assert he.main(["--reform-json", str(reform), "--spec", str(spec)]) == 1
    assert "names no state" in capsys.readouterr().err
    args = ["--reform-json", str(reform), "--spec", str(spec), "--state", "ga"]
    assert he.main(args) == 0
    assert "single-parent-two-children: household 77" in capsys.readouterr().out


def test_the_cli_computes_writes_and_saves_the_table(monkeypatch, capsys, files):
    tmp, reform, spec = files
    api, db = FakeHouseholdAPI(), FakeDB()
    _cli(monkeypatch, api, db)
    out, table = tmp / "out.json", tmp / "table.md"
    args = [
        "--reform-json", str(reform), "--spec", str(spec), "--year", "2027",
        "--output", str(out), "--markdown", str(table), "--write",
    ]  # fmt: skip
    assert he.main(args) == 0
    stored = json.loads(out.read_text())
    assert he.problems(stored, "GA") == [] and len(stored["examples"]) == 3
    assert table.read_text() == he.markdown(stored)
    op, data = db.log[-1]
    assert op == "update" and data == {"household_examples": stored}
    assert db.filters[-1] == ("update", "id", "ga-hb12-2027")
    assert "saved to reform_impacts.household_examples" in capsys.readouterr().out
