"""Tests for the stored-dataset check in publish_analysis.py. No network or
Supabase. Run with:

    uv run --with pytest pytest scripts/test_publish_analysis.py
"""

import json
import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import publish_analysis as pa  # noqa: E402

ACS = "microcosm-us-2024-local"
ACS_766B7C7 = "populace-us-2024-buildo-acs-local-766b7c7-20261017T030317Z"


def _row(name, version, computed=True):
    return {"computed": computed, "dataset_name": name, "dataset_version": version}


def test_no_stored_score_is_no_change():
    assert pa.dataset_change(None, _row(ACS, ACS_766B7C7)) is None
    assert pa.dataset_change(_row(None, None, computed=False), _row(ACS, ACS_766B7C7)) is None


def test_moving_a_2026_score_to_the_acs_release_is_a_change():
    change = pa.dataset_change(_row("policyengine-us-data", "1.67.0"), _row(ACS, ACS_766B7C7))
    assert change == (
        "its stored score is on policyengine-us-data 1.67.0, "
        f"and this artifact is on {ACS} {ACS_766B7C7}"
    )


def test_another_build_of_the_same_release_line_is_a_change():
    assert pa.dataset_change(_row(ACS, ACS_766B7C7), _row(ACS, "populace-us-2024-later"))


def test_the_same_build_is_no_change():
    assert pa.dataset_change(_row(ACS, ACS_766B7C7), _row(ACS, ACS_766B7C7)) is None


def test_an_unpinned_dataset_compares_by_name():
    # The stored version of these records only the installed data package.
    assert pa.dataset_change(
        _row("policyengine-us-data", "1.48.0"), _row("policyengine-us-data", "1.115.6")
    ) is None
    assert pa.dataset_change(_row("populace-us", "1.17.0"), _row("populace-us", "1.20.0")) is None


class _Query:
    def __init__(self, table, op, payload=None):
        self.table, self.op, self.payload = table, op, payload

    def eq(self, column, value):
        return self

    def execute(self):
        if self.op == "upsert":
            self.table.client.upserts.append((self.table.name, self.payload))
            return types.SimpleNamespace(data=[self.payload])
        rows = [self.table.client.stored] if self.table.client.stored else []
        return types.SimpleNamespace(data=rows)


class _Table:
    def __init__(self, client, name):
        self.client, self.name = client, name

    def select(self, columns):
        return _Query(self, "select")

    def upsert(self, record):
        return _Query(self, "upsert", record)


class _Client:
    def __init__(self, stored):
        self.stored, self.upserts = stored, []

    def table(self, name):
        return _Table(self, name)


@pytest.fixture
def upload(monkeypatch, tmp_path):
    def run(stored, *flags):
        client = _Client(stored)
        module = types.ModuleType("supabase")
        module.create_client = lambda url, key: client
        monkeypatch.setitem(sys.modules, "supabase", module)
        monkeypatch.setenv("SUPABASE_URL", "https://example.invalid")
        monkeypatch.setenv("SUPABASE_KEY", "test")
        artifact = tmp_path / "ks-hb2620.json"
        artifact.write_text(json.dumps({
            "research": {"id": "ks-hb2620", "status": "in_review"},
            "reform_impacts": {"id": "ks-hb2620", **_row(ACS, ACS_766B7C7)},
        }))
        monkeypatch.setattr(sys, "argv", ["publish_analysis.py", str(artifact), *flags])
        return pa.main(), client.upserts

    return run


def test_upload_refuses_to_move_a_stored_score(upload, capsys):
    code, upserts = upload(_row("policyengine-us-data", "1.67.0"))
    assert code == 1
    assert upserts == []
    assert "state_dataset" in capsys.readouterr().out


def test_upload_moves_a_stored_score_when_asked(upload):
    code, upserts = upload(_row("policyengine-us-data", "1.67.0"), "--allow-dataset-change")
    assert code == 0
    assert [table for table, _ in upserts] == ["research", "reform_impacts"]


def test_upload_of_a_new_score_needs_no_flag(upload):
    code, upserts = upload(None)
    assert code == 0
    assert len(upserts) == 2
