"""Tests for how compute_impacts.py finds each parameter a reform names, in
create_reform_class and baseline_parameter_values. They use a small
policyengine-core parameter tree (model_parameters in scripts/conftest.py),
not the whole model: no network, Supabase or microsimulation. Run one test at
a time with:

    uv run --with numpy --with pyyaml --with python-dotenv --with pytest \
        --with policyengine-core pytest "scripts/test_compute_impacts_parameters.py::<test name>"
"""

import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import compute_impacts as ci  # noqa: E402

SINGLE_SCHEDULE = "gov.states.ga.tax.income.main.single"
FLAT_RATE = "gov.states.ga.tax.income.main.flat_rate"
JOINT_STANDARD_DEDUCTION = "gov.states.ga.tax.income.deductions.standard.JOINT"
AMT_SCHEDULE = "gov.irs.income.amt.brackets"
# A name the model lacks: "single" misspelled.
MISSPELLED = "gov.states.ga.tax.income.main.singel[0].rate"


@pytest.fixture
def model(model_parameters):
    """A tax-benefit system holding the small parameter tree, for a reform to
    apply to as it applies to policyengine-us's."""
    from policyengine_core.entities import build_entity
    from policyengine_core.taxbenefitsystems import TaxBenefitSystem

    person = build_entity(key="person", plural="people", label="Person", is_person=True)
    system = TaxBenefitSystem([person])
    system.parameters = model_parameters
    return system


def test_scoring_finds_each_parameter_by_the_models_own_name(model):
    reform_params = {
        f"{SINGLE_SCHEDULE}[1].rate": {"2027": 0.03},
        f"{AMT_SCHEDULE}[0].rate": {"2027-01-01.2027-12-31": 0.3},
        FLAT_RATE: {"2027-01-01": 0.0449},
        JOINT_STANDARD_DEDUCTION: {"2027": 30_000},
    }
    reformed = ci.create_reform_class(reform_params)(model)
    assert ci.baseline_parameter_values(model.parameters, reform_params) == {
        f"{SINGLE_SCHEDULE}[1].rate": {"2027": 0.02},
        f"{AMT_SCHEDULE}[0].rate": {"2027-01-01.2027-12-31": 0.26},
        FLAT_RATE: {"2027-01-01": 0.0519},
        JOINT_STANDARD_DEDUCTION: {"2027": 24_000},
    }
    assert ci.baseline_parameter_values(reformed.parameters, reform_params) == reform_params


def test_a_reform_name_the_model_lacks_stops_scoring_and_names_it(model):
    reform = ci.create_reform_class({MISSPELLED: {"2027": 0.01}})
    with pytest.raises(Exception, match=re.escape(MISSPELLED)) as stopped:
        reform(model)
    # policyengine-core's own error.
    assert stopped.type is ValueError
    assert "Could not find the parameter" in str(stopped.value)


def test_a_reform_name_that_is_not_one_parameter_stops_scoring_and_names_it(model):
    # A scale has no single value to set.
    reform = ci.create_reform_class({SINGLE_SCHEDULE: {"2027": 0.01}})
    with pytest.raises(Exception, match=re.escape(SINGLE_SCHEDULE)) as stopped:
        reform(model)
    assert stopped.type is ValueError
    assert "not a single parameter" in str(stopped.value)


def test_a_baseline_value_for_a_name_the_model_lacks_stops_and_names_it(model_parameters):
    with pytest.raises(Exception, match=re.escape(MISSPELLED)) as stopped:
        ci.baseline_parameter_values(model_parameters, {MISSPELLED: {"2027": 0.01}})
    assert stopped.type is ValueError
    assert "Could not find the parameter" in str(stopped.value)


def test_a_baseline_value_for_a_name_that_is_not_one_parameter_stops_and_names_it(
    model_parameters,
):
    # A scale has no single value to read.
    with pytest.raises(Exception, match=re.escape(SINGLE_SCHEDULE)) as stopped:
        ci.baseline_parameter_values(model_parameters, {SINGLE_SCHEDULE: {"2027": 0.01}})
    assert stopped.type is ValueError
    assert "not a single parameter" in str(stopped.value)
