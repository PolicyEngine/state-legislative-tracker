"""Tests for the state dataset sources and the district Congress tag in
compute_impacts.py. No network, Supabase or microsimulation. Run with:

    uv run --with numpy --with pandas --with pyyaml --with python-dotenv --with pytest \
        pytest scripts/test_compute_impacts_datasets.py
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import compute_impacts as ci  # noqa: E402


class _Result:
    def __init__(self, data):
        self.data = data


class _Query:
    def __init__(self, table, op, payload=None):
        self.table, self.op, self.payload = table, op, payload

    def eq(self, column, value):
        return self

    def execute(self):
        if self.op == "upsert":
            self.table.upserts.append(self.payload)
            return _Result([self.payload])
        return _Result([self.table.existing] if self.table.existing else [])


class _Table:
    def __init__(self, existing):
        self.existing = existing
        self.upserts = []

    def select(self, columns):
        return _Query(self, "select")

    def upsert(self, record):
        return _Query(self, "upsert", record)


class FakeSupabase:
    def __init__(self, existing=None):
        self.reform_impacts = _Table(existing)

    def table(self, name):
        assert name == "reform_impacts"
        return self.reform_impacts


def _impacts(congress=120, districts=True):
    impacts = {
        "computedAt": "2026-11-12T00:00:00+00:00",
        "budgetaryImpact": {},
        "povertyImpact": {},
        "childPovertyImpact": {},
        "winnersLosers": {},
        "decileImpact": {},
    }
    if districts:
        impacts["districtImpacts"] = {"TX-1": {"avgBenefit": 10}}
        impacts["districtCongress"] = congress
    return impacts


@pytest.fixture(autouse=True)
def _no_env(monkeypatch):
    monkeypatch.delenv("TRACKER_STATE_DATASET", raising=False)
    monkeypatch.setattr(ci, "get_installed_version", lambda package: "9.9.9")


@pytest.fixture
def cd120_source(monkeypatch):
    monkeypatch.setitem(
        ci.STATE_DATASETS,
        "test-cd120",
        {
            "dataset_name": "test-data",
            "repo_id": "example/test-data",
            "filename": "states/{state}.h5",
            "revision": "abc123",
            "district_congress": 120,
            "dataset_version": "2026.12.1",
        },
    )


def test_default_source_is_the_acs_local_area_slices():
    source = ci.state_dataset_source()
    assert source["name"] == "acs-local-766b7c7"
    assert source["dataset_name"] == "microcosm-us-2024-local"
    assert source["district_congress"] == 119
    assert source["modal_volume"] == "cpid-populace-slices"
    assert source["filename"].format(state="TX") == "766b7c7/TX.h5"
    assert ci.state_dataset_version(source) == (
        "populace-us-2024-buildo-acs-local-766b7c7-20261017T030317Z"
    )


def test_legacy_source_is_the_119th_congress_us_data_files():
    source = ci.state_dataset_source("us-data-cd119")
    assert source["district_congress"] == 119
    assert source["repo_id"] == "policyengine/policyengine-us-data"
    assert source["filename"].format(state="TX") == "states/TX.h5"
    assert source["revision"] == "6c57bd6043d7ead3ea3e9bcc51ac509732a67cfe"
    assert ci.state_dataset_version(source) == "9.9.9"


def test_environment_variable_and_argument_choose_the_source(monkeypatch, cd120_source):
    monkeypatch.setenv("TRACKER_STATE_DATASET", "test-cd120")
    source = ci.state_dataset_source()
    assert source["district_congress"] == 120
    assert ci.state_dataset_version(source) == "2026.12.1"
    assert ci.state_dataset_source("us-data-cd119")["district_congress"] == 119


def test_unknown_source_is_an_error():
    with pytest.raises(ValueError, match="Unknown state dataset"):
        ci.state_dataset_source("no-such-dataset")


def test_district_congress_notes_need_district_results_and_a_tag():
    assert ci.district_congress_notes(_impacts(120)) == {"district_congress": 120}
    assert ci.district_congress_notes(_impacts(districts=False)) == {}
    untagged = _impacts()
    del untagged["districtCongress"]
    assert ci.district_congress_notes(untagged) == {}


def test_single_year_write_tags_the_congress_and_dataset():
    supabase = FakeSupabase()
    ci.write_to_supabase(
        supabase, "tx-test", _impacts(120), {"p": 1}, 2027,
        dataset={"name": "test-data", "version": "2026.12.1"},
    )
    record = supabase.reform_impacts.upserts[-1]
    assert record["model_notes"] == {"analysis_year": 2027, "district_congress": 120}
    assert record["dataset_name"] == "test-data"
    assert record["dataset_version"] == "2026.12.1"


def test_write_without_dataset_keeps_the_old_dataset_fields():
    supabase = FakeSupabase()
    ci.write_to_supabase(supabase, "tx-test", _impacts(119), {"p": 1}, 2026)
    record = supabase.reform_impacts.upserts[-1]
    assert record["dataset_name"] == "policyengine-us-data"
    assert record["dataset_version"] == "9.9.9"


def test_multi_year_write_tags_the_new_year_and_leaves_old_years_alone():
    existing = {
        "policyengine_us_version": "1.0.0",
        "reform_params": {"p": 1},
        "model_notes": {
            "analysis_year": 2026,
            "district_congress": 119,
            "impacts_by_year": {"2026": {"districtImpacts": {"TX-1": {}}}},
        },
    }
    supabase = FakeSupabase(existing)
    ci.write_to_supabase(supabase, "tx-test", _impacts(120), {"p": 1}, 2027, multi_year=True)
    notes = supabase.reform_impacts.upserts[-1]["model_notes"]
    assert notes["district_congress"] == 120
    assert notes["impacts_by_year"]["2027"]["districtCongress"] == 120
    assert "districtCongress" not in notes["impacts_by_year"]["2026"]


def test_multi_year_write_records_each_years_dataset():
    existing = {
        "dataset_name": "policyengine-us-data",
        "dataset_version": "1.67.0",
        "model_notes": {
            "analysis_year": 2026,
            "impacts_by_year": {
                "2026": {"budgetaryImpact": {}},
                "2025": {"datasetName": "other-data", "datasetVersion": "0.1"},
            },
        },
    }
    supabase = FakeSupabase(existing)
    ci.write_to_supabase(
        supabase, "tx-test", _impacts(119), {"p": 1}, 2027, multi_year=True,
        dataset={"name": "microcosm-us-2024-local", "version": ACS_766B7C7},
    )
    record = supabase.reform_impacts.upserts[-1]
    years = record["model_notes"]["impacts_by_year"]
    assert years["2027"]["datasetName"] == "microcosm-us-2024-local"
    assert years["2027"]["datasetVersion"] == ACS_766B7C7
    # A year written before years recorded their dataset takes the stored
    # row's; a year that recorded one keeps it.
    assert years["2026"]["datasetName"] == "policyengine-us-data"
    assert years["2026"]["datasetVersion"] == "1.67.0"
    assert years["2025"]["datasetName"] == "other-data"
    assert record["dataset_name"] == "microcosm-us-2024-local"


def test_multi_year_write_without_districts_drops_the_root_tag():
    existing = {
        "model_notes": {"analysis_year": 2026, "district_congress": 119, "impacts_by_year": {}},
    }
    supabase = FakeSupabase(existing)
    ci.write_to_supabase(
        supabase, "tx-test", _impacts(districts=False), {"p": 1}, 2027, multi_year=True
    )
    notes = supabase.reform_impacts.upserts[-1]["model_notes"]
    assert "district_congress" not in notes
    assert "districtCongress" not in notes["impacts_by_year"]["2027"]


def test_district_notes_record_the_state_file_revision():
    impacts = _impacts(119)
    impacts["districtDatasetRevision"] = "abc123"
    assert ci.district_congress_notes(impacts) == {
        "district_congress": 119,
        "district_dataset_revision": "abc123",
    }
    impacts_without_districts = _impacts(districts=False)
    impacts_without_districts["districtDatasetRevision"] = "abc123"
    assert ci.district_congress_notes(impacts_without_districts) == {}


def test_multi_year_write_replaces_the_root_revision_and_tags_the_year():
    existing = {
        "model_notes": {
            "analysis_year": 2026,
            "district_congress": 119,
            "district_dataset_revision": "old",
            "impacts_by_year": {"2026": {"districtImpacts": {"TX-1": {}}, "districtDatasetRevision": "old"}},
        },
    }
    supabase = FakeSupabase(existing)
    untagged = _impacts(120)
    ci.write_to_supabase(supabase, "tx-test", untagged, {"p": 1}, 2027, multi_year=True)
    notes = supabase.reform_impacts.upserts[-1]["model_notes"]
    assert "district_dataset_revision" not in notes
    assert "districtDatasetRevision" not in notes["impacts_by_year"]["2027"]
    assert notes["impacts_by_year"]["2026"]["districtDatasetRevision"] == "old"

    tagged = _impacts(120)
    tagged["districtDatasetRevision"] = "new"
    ci.write_to_supabase(supabase, "tx-test", tagged, {"p": 1}, 2028, multi_year=True)
    notes = supabase.reform_impacts.upserts[-1]["model_notes"]
    assert notes["district_dataset_revision"] == "new"
    assert notes["impacts_by_year"]["2028"]["districtDatasetRevision"] == "new"


# ---- Which dataset a reform scores on ------------------------------------


def test_a_new_score_uses_the_acs_local_area_release():
    source, why = ci.choose_state_dataset({"id": "ky-hb1-2027", "computed": False})
    assert source["name"] == "acs-local-766b7c7"
    assert why == "new score"


def test_a_stored_2026_score_keeps_its_dataset():
    # A recompute, or another year of a 2026 analysis, stays on its files.
    for stored in ({"dataset_name": "policyengine-us-data"}, {"dataset_name": None}):
        source, why = ci.choose_state_dataset({"id": "ks-hb2620", "computed": True, **stored})
        assert source["name"] == "us-data-cd119"
        assert "stored score" in why


def test_a_stored_acs_local_score_stays_on_it():
    source, _ = ci.choose_state_dataset(
        {"id": "ky-hb1-2027", "computed": True, "dataset_name": "microcosm-us-2024-local"}
    )
    assert source["name"] == "acs-local-766b7c7"


ACS_766B7C7 = "populace-us-2024-buildo-acs-local-766b7c7-20261017T030317Z"


@pytest.fixture
def later_acs_build(monkeypatch):
    """A later ACS local-area build that has become the default."""
    monkeypatch.setitem(
        ci.STATE_DATASETS,
        "acs-local-later",
        {**ci.STATE_DATASETS["acs-local-766b7c7"], "dataset_version": "populace-us-2024-later"},
    )
    monkeypatch.setattr(ci, "DEFAULT_STATE_DATASET", "acs-local-later")


def test_a_stored_acs_local_score_stays_on_its_own_build(later_acs_build):
    stored = {
        "id": "ky-hb1-2027",
        "computed": True,
        "dataset_name": "microcosm-us-2024-local",
        "dataset_version": ACS_766B7C7,
    }
    source, why = ci.choose_state_dataset(stored)
    assert source["name"] == "acs-local-766b7c7"
    assert "acs-local-766b7c7" in why and "matched on its version" in why
    # A new score takes the later default.
    assert ci.choose_state_dataset({"id": "ky-hb2-2027"})[0]["name"] == "acs-local-later"


def test_a_stored_build_no_source_lists_is_an_error():
    stored = {
        "id": "ky-hb1-2027",
        "computed": True,
        "dataset_name": "microcosm-us-2024-local",
        "dataset_version": "populace-us-2024-retired-build",
    }
    with pytest.raises(ValueError, match="no\\s+longer lists"):
        ci.choose_state_dataset(stored)


def test_a_stored_2026_score_matches_on_its_name_whatever_the_package_version():
    stored = {"id": "ks-hb2620", "computed": True,
              "dataset_name": "policyengine-us-data", "dataset_version": "1.67.0"}
    source, why = ci.choose_state_dataset(stored)
    assert source["name"] == "us-data-cd119"
    assert why == (
        "keeps its stored score's source, us-data-cd119 "
        "(stored: policyengine-us-data 1.67.0; matched on its name)"
    )


def test_a_score_from_before_the_tracker_recorded_state_files_names_the_source():
    stored = {"id": "ga-hb1", "computed": True, "dataset_name": "enhanced_cps_2024"}
    source, why = ci.choose_state_dataset(stored)
    assert source["name"] == "us-data-cd119"
    assert why.startswith("keeps its stored score's source, us-data-cd119 (stored: enhanced_cps_2024;")
    assert "before the tracker recorded" in why


def test_an_explicit_choice_wins(monkeypatch):
    new = {"id": "ky-hb1-2027", "computed": False}
    assert ci.choose_state_dataset(new, "us-data-cd119")[0]["name"] == "us-data-cd119"
    monkeypatch.setenv("TRACKER_STATE_DATASET", "us-data-cd119")
    source, why = ci.choose_state_dataset(new)
    assert source["name"] == "us-data-cd119"
    assert why == "chosen explicitly"


# ---- Fetching and opening an ACS local-area slice --------------------------


def test_the_pinned_manifest_covers_every_state_and_dc():
    manifest = ci.slice_manifest(ci.state_dataset_source())
    assert len(manifest) == 51
    assert all(len(entry["sha256"]) == 64 for entry in manifest.values())
    assert sum(entry["households"] for entry in manifest.values()) == 1_586_908


class _FakeVolume:
    def __init__(self, data):
        self.data, self.reads = data, []

    def read_file(self, path):
        self.reads.append(path)
        yield self.data[: len(self.data) // 2]
        yield self.data[len(self.data) // 2 :]


def _fake_modal(monkeypatch, volume):
    import types

    modal = types.ModuleType("modal")
    modal.Volume = types.SimpleNamespace(from_name=lambda name: volume)
    monkeypatch.setitem(sys.modules, "modal", modal)


def _sliced(monkeypatch, tmp_path, data):
    import hashlib

    monkeypatch.setattr(ci, "DATASET_CACHE", tmp_path)
    monkeypatch.setattr(
        ci, "slice_manifest", lambda source: {"KS": {"sha256": hashlib.sha256(data).hexdigest()}}
    )
    return ci.state_dataset_source()


def test_a_slice_is_downloaded_once_and_checked(monkeypatch, tmp_path):
    data = b"ks slice bytes"
    source = _sliced(monkeypatch, tmp_path, data)
    volume = _FakeVolume(data)
    _fake_modal(monkeypatch, volume)
    path = ci.get_state_dataset("ks", source)
    assert Path(path).read_bytes() == data
    assert volume.reads == ["766b7c7/KS.h5"]
    # Cached: no second read.
    assert ci.get_state_dataset("ks", source) == path
    assert volume.reads == ["766b7c7/KS.h5"]


def test_a_slice_that_differs_from_the_manifest_is_refused(monkeypatch, tmp_path):
    source = _sliced(monkeypatch, tmp_path, b"the pinned bytes")
    _fake_modal(monkeypatch, _FakeVolume(b"other bytes"))
    with pytest.raises(ValueError, match="not the pinned"):
        ci.get_state_dataset("ks", source)
    assert list(tmp_path.rglob("*.h5")) == []
    assert list(tmp_path.rglob("*.part")) == []


def test_a_legacy_dataset_opens_as_its_path():
    assert ci.open_state_dataset("/x/KS.h5", ci.state_dataset_source("us-data-cd119")) == "/x/KS.h5"


def test_missing_parent_ids_become_unknown():
    import pandas as pd

    person = pd.DataFrame({"parent_1_id": [3.0, None], "parent_2_id": [float("nan")] * 2, "age": [9, 40]})
    ci.fill_missing_parent_ids(person)
    assert person["parent_1_id"].tolist() == [3, 0]
    assert person["parent_2_id"].tolist() == [0, 0]
    assert str(person["parent_1_id"].dtype) == "int64"


# ---- At-large district numbers ---------------------------------------------


def test_an_at_large_states_district_00_reads_as_district_1():
    import numpy as np

    # Microcosm numbers Alaska's one district 200; the map expects 201.
    geoids = np.array([200, 200, 201])
    assert ci.at_large_district_geoids(geoids, 2, 1).tolist() == [201, 201, 201]
    # States with several districts pass through, including any 00.
    kansas = np.array([2000, 2001, 2004])
    assert ci.at_large_district_geoids(kansas, 20, 4).tolist() == [2000, 2001, 2004]


class _ResearchQuery:
    def __init__(self, rows):
        self.rows = rows
        self.columns = None

    def select(self, columns):
        self.columns = columns
        return self

    def in_(self, *args):
        return self

    def eq(self, *args):
        return self

    def execute(self):
        return type("Result", (), {"data": self.rows})()


class _ResearchClient:
    def __init__(self, rows):
        self.query = _ResearchQuery(rows)

    def table(self, name):
        assert name == "research"
        return self.query


def test_a_stored_acs_score_loaded_from_the_database_stays_on_its_build(monkeypatch):
    """The loader reads dataset_version, so a stored score on 766b7c7 keeps
    that build after a later build becomes the default."""
    client = _ResearchClient([
        {
            "id": "ks-hb1-2027",
            "state": "KS",
            "title": "KS HB1",
            "reform_impacts": [
                {
                    "reform_params": {"p": 1},
                    "computed": True,
                    "dataset_name": "microcosm-us-2024-local",
                    "dataset_version": ACS_766B7C7,
                }
            ],
        }
    ])
    (reform,) = ci.load_reforms_from_db(client)
    assert "dataset_version" in client.query.columns
    assert reform["dataset_version"] == ACS_766B7C7
    later = {**ci.STATE_DATASETS["acs-local-766b7c7"], "dataset_version": "populace-us-2024-later"}
    monkeypatch.setitem(ci.STATE_DATASETS, "acs-local-later", later)
    monkeypatch.setattr(ci, "DEFAULT_STATE_DATASET", "acs-local-later")
    source, reason = ci.choose_state_dataset(reform)
    assert source["name"] == "acs-local-766b7c7"
    assert "matched on its version" in reason


def test_a_loaded_score_on_a_retired_build_refuses_to_move(monkeypatch):
    client = _ResearchClient([
        {
            "id": "ks-hb1-2027",
            "state": "KS",
            "title": "KS HB1",
            "reform_impacts": {
                "reform_params": {"p": 1},
                "computed": True,
                "dataset_name": "microcosm-us-2024-local",
                "dataset_version": "populace-us-2024-retired",
            },
        }
    ])
    (reform,) = ci.load_reforms_from_db(client)
    with pytest.raises(ValueError, match="no longer lists"):
        ci.choose_state_dataset(reform)


def test_multi_year_write_names_old_years_of_an_unversioned_row():
    """A row with no stored version (or no name) gives its old years the
    source the loader rule maps it to, with no version, so the footer can
    tell them apart from a new year on another dataset."""
    for stored in ({}, {"dataset_name": "enhanced_cps_2024"}):
        existing = {
            **stored,
            "model_notes": {
                "analysis_year": 2026,
                "impacts_by_year": {"2026": {"budgetaryImpact": {}}},
            },
        }
        supabase = FakeSupabase(existing)
        ci.write_to_supabase(
            supabase, "tx-test", _impacts(119), {"p": 1}, 2027, multi_year=True,
            dataset={"name": "microcosm-us-2024-local", "version": ACS_766B7C7},
        )
        years = supabase.reform_impacts.upserts[-1]["model_notes"]["impacts_by_year"]
        assert years["2026"]["datasetName"] == "policyengine-us-data"
        assert years["2026"]["datasetVersion"] is None
        assert years["2027"]["datasetVersion"] == ACS_766B7C7


# ---------- ENCODE_FILES_DIR (the auto-encode workflow's encode job) ----------

class _Args:
    def __init__(self, reform_json=None, output=None):
        self.reform_json, self.output = reform_json, output


def test_no_files_dir_allows_any_run(monkeypatch):
    monkeypatch.delenv(ci.FILES_DIR_ENV, raising=False)
    assert ci.files_dir_error(_Args()) is None
    assert ci.files_dir_error(_Args("/tmp/reform.json", "/tmp/out.json")) is None


@pytest.mark.parametrize(
    "reform_json, output, refused",
    [
        ("encode-out/reform.json", "encode-out/analysis-2027.json", None),
        ("encode-out/reform.json", "encode-out/sub/a.json", None),
        (None, "encode-out/a.json", "only --reform-json runs"),
        ("scripts/reform.json", "encode-out/a.json", "--reform-json must be inside encode-out/"),
        ("encode-out/reform.json", "scripts/numpy.py", "--output must be inside encode-out/"),
        ("encode-out/reform.json", "encode-out/../scripts/x.json", "--output must be inside encode-out/"),
        ("encode-out/reform.json", "/tmp/a.json", "--output must be inside encode-out/"),
        ("/proc/self/environ", "encode-out/a.json", "--reform-json must be inside encode-out/"),
    ],
)
def test_files_dir_confines_both_files(tmp_path, monkeypatch, reform_json, output, refused):
    monkeypatch.chdir(tmp_path)
    error = ci.files_dir_error(_Args(reform_json, output), files_dir="encode-out")
    assert error is None if refused is None else refused in error


def test_main_refuses_before_reading_anything(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(ci.FILES_DIR_ENV, "encode-out")
    monkeypatch.setattr(sys, "argv", ["compute_impacts.py", "--reform-json", "encode-out/r.json", "--output", "scripts/x.json"])
    assert ci.main() == 1
    assert "--output must be inside encode-out/" in capsys.readouterr().out
    assert not (tmp_path / "scripts").exists()
