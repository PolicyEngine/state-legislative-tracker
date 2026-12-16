"""Fixtures shared by the scripts' tests."""

import pytest

# A small part of policyengine-us's parameter tree, as YAML files laid out as
# the model lays out its own: Georgia's single-filer income tax scale, its
# flat rate, its standard deduction by filing status, and the alternative
# minimum tax's scale, which is itself called brackets, so the model names
# its first rate with the step "brackets" and the index 0 after "amt".
MODEL_PARAMETER_FILES = {
    "gov/states/ga/tax/income/main/single.yaml": (
        "description: Georgia single-filer income tax brackets.\n"
        "brackets:\n"
        "  - threshold: {values: {2020-01-01: 0}}\n"
        "    rate: {values: {2020-01-01: 0.01}}\n"
        "  - threshold: {values: {2020-01-01: 1000}}\n"
        "    rate: {values: {2020-01-01: 0.02}}\n"
    ),
    "gov/states/ga/tax/income/main/flat_rate.yaml": (
        "description: Georgia flat income tax rate.\n"
        "values: {2020-01-01: 0.0519}\n"
    ),
    "gov/states/ga/tax/income/deductions/standard.yaml": (
        "description: Georgia standard deduction.\n"
        "metadata: {breakdown: [filing_status]}\n"
        "JOINT: {2020-01-01: 24000}\n"
        "SINGLE: {2020-01-01: 12000}\n"
    ),
    "gov/irs/income/amt/brackets.yaml": (
        "description: Alternative minimum tax brackets.\n"
        "brackets:\n"
        "  - threshold: {values: {2020-01-01: 0}}\n"
        "    rate: {values: {2020-01-01: 0.26}}\n"
        "  - threshold: {values: {2020-01-01: 200000}}\n"
        "    rate: {values: {2020-01-01: 0.28}}\n"
    ),
}


@pytest.fixture
def model_parameters(tmp_path):
    """A policyengine-core parameter tree loaded from MODEL_PARAMETER_FILES,
    as policyengine-us loads its own. Needs policyengine-core installed."""
    from policyengine_core.parameters import ParameterNode

    root = tmp_path / "parameters"
    for relative_path, text in MODEL_PARAMETER_FILES.items():
        file_path = root / relative_path
        file_path.parent.mkdir(parents=True, exist_ok=True)
        file_path.write_text(text)
    return ParameterNode("", directory_path=str(root))
