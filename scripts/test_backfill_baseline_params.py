"""Tests for scripts/backfill_baseline_params.py. A fake database stands in
for Supabase, and a small policyengine-core parameter tree (model_parameters
in scripts/conftest.py) for policyengine-us. Run one test at a time with:

    uv run --with numpy --with pyyaml --with python-dotenv --with pytest \
        --with policyengine-core pytest "scripts/test_backfill_baseline_params.py::<test name>"
"""

import re
import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import backfill_baseline_params as backfill  # noqa: E402

FLAT_RATE = "gov.states.ga.tax.income.main.flat_rate"
# A name the model lacks: "single" misspelled.
MISSPELLED = "gov.states.ga.tax.income.main.singel[0].rate"


class _Result:
    def __init__(self, data):
        self.data = data


class _Select:
    def __init__(self, rows):
        self.rows = rows

    def eq(self, column, value):
        self.rows = [row for row in self.rows if row[column] == value]
        return self

    def execute(self):
        return _Result(self.rows)


class _Update:
    def __init__(self, database, values):
        self.database = database
        self.values = values
        self.row_id = None

    def eq(self, column, value):
        assert column == "id"
        self.row_id = value
        return self

    def execute(self):
        self.database.updates.append((self.row_id, self.values))
        return _Result([])


class FakeDatabase:
    """The reform_impacts table: reads give its rows, and each update the
    script sends is recorded as (row id, values)."""

    def __init__(self, rows):
        self.rows = rows
        self.updates = []

    def table(self, name):
        assert name == "reform_impacts"
        return self

    def select(self, columns):
        return _Select(list(self.rows))

    def update(self, values):
        return _Update(self, values)


def _row(row_id, reform_params):
    return {
        "id": row_id,
        "reform_params": reform_params,
        "baseline_params": None,
        "policyengine_us_version": "1.500.0",
    }


def test_a_name_the_model_lacks_stops_the_backfill_and_names_it(monkeypatch, model_parameters):
    database = FakeDatabase(
        [
            _row("ga-hb1", {FLAT_RATE: {"2027": 0.0449}}),
            _row("ga-hb2", {MISSPELLED: {"2027": 0.01}}),
        ]
    )
    monkeypatch.setattr(backfill, "get_supabase_client", lambda: database)
    monkeypatch.setattr(backfill, "get_installed_version", lambda package: "1.500.0")
    # policyengine-us, holding the small parameter tree.
    monkeypatch.setitem(
        sys.modules,
        "policyengine_us",
        types.SimpleNamespace(
            CountryTaxBenefitSystem=lambda: types.SimpleNamespace(parameters=model_parameters)
        ),
    )
    monkeypatch.setattr(sys, "argv", ["backfill_baseline_params.py", "--write"])
    with pytest.raises(Exception, match=re.escape(MISSPELLED)) as stopped:
        backfill.main()
    assert stopped.type is ValueError
    # The row before it keeps what was written; the row that stopped the run
    # gets no update.
    assert database.updates == [("ga-hb1", {"baseline_params": {FLAT_RATE: {"2027": 0.0519}}})]
