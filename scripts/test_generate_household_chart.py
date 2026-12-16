"""Tests for how scripts/generate_household_chart.py chooses the household
its chart shows. No network, Supabase or microsimulation. Run one test at a
time with:

    uv run --with numpy --with pyyaml --with python-dotenv --with pytest \
        pytest "scripts/test_generate_household_chart.py::<test name>"
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import generate_household_chart as chart  # noqa: E402


def test_a_bill_that_moves_a_bracket_gets_the_income_tax_household():
    # Stored names give a bracket as the model does, with no word "bracket".
    config = chart.classify_reform(
        {"gov.states.ga.tax.income.main.single[2].threshold": {"2027": 20_000}}
    )
    assert config["adults"] == [40] and config["children"] == []
    assert config["earnings_max"] == 500_000
    assert config["thresholds"] == [20_000.0]
