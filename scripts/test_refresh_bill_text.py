"""Tests for the bill text link in refresh_bill_status.py: the status refresh
reads each bill's versions in its one OpenStates request and moves
bill_text_url to the latest version's link, so triage can find a new
version. No network and no keys. Run with:

    uv run --with pytest --with requests pytest scripts/test_refresh_bill_text.py
"""

import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import refresh_bill_status as rbs  # noqa: E402

INTRODUCED = "https://legis.ga.gov/api/legislation/document/20272028/1001.pdf"
SUBSTITUTE = "https://legis.ga.gov/api/legislation/document/20272028/1077.pdf"


def version(date, *links):
    return {"date": date, "note": "v", "links": [{"url": u, "media_type": m} for u, m in links]}


DETAIL = {
    "identifier": "HB 10",
    "session": "2027_28",
    "title": "Income tax; reduce the rate",
    "latest_action_description": "House Committee Favorably Reported By Substitute",
    "latest_action_date": "2027-02-03",
    "actions": [
        {"classification": ["introduction"], "organization": {"classification": "lower"}},
        {"classification": ["committee-passage"], "organization": {"classification": "lower"}},
    ],
    "versions": [
        version("2027-02-03", (SUBSTITUTE.replace(".pdf", ".htm"), "text/html"), (SUBSTITUTE, "application/pdf")),
        version("2027-01-12", (INTRODUCED, "application/pdf")),
        version("", ("https://example.gov/undated.pdf", "application/pdf")),
    ],
    "sources": [{"url": "https://www.legis.ga.gov/legislation/70001"}],
}


def test_latest_dated_version_is_picked_like_the_importer():
    # The latest dated version, its PDF over its HTML.
    assert rbs.latest_version_url(DETAIL) == SUBSTITUTE
    # No versions: None, even though the bill has a source page.
    assert rbs.latest_version_url({**DETAIL, "versions": []}) is None
    assert rbs.latest_version_url({"sources": DETAIL["sources"]}) is None


def test_text_url_change():
    assert rbs.text_url_change({"bill_text_url": INTRODUCED}, DETAIL) == SUBSTITUTE
    assert rbs.text_url_change({"bill_text_url": SUBSTITUTE}, DETAIL) is None
    assert rbs.text_url_change({"bill_text_url": None}, DETAIL) == SUBSTITUTE
    # A stored link (here a source page) stays when OpenStates lists no version.
    assert rbs.text_url_change({"bill_text_url": "https://www.legis.ga.gov/legislation/70001"}, {"versions": []}) is None


def test_search_reads_versions_in_the_same_request(monkeypatch):
    calls = []

    def openstates_request(endpoint, params=None, max_retries=3):
        calls.append((endpoint, params))
        return {"results": [DETAIL]}

    monkeypatch.setattr(rbs, "openstates_request", openstates_request)
    found = rbs.search_bill_on_openstates("Georgia", "HB 10", DETAIL["title"], state="GA", session_name="2027_28")
    assert found is DETAIL
    ((endpoint, params),) = calls  # one request per bill
    assert endpoint == "/bills"
    assert set(params["include"]) == {"actions", "versions"}


class Query:
    def __init__(self, db):
        self.db, self.cols, self.update_data, self.filters = db, "", None, {}

    def select(self, cols):
        self.cols = cols
        return self

    def update(self, data):
        self.update_data = data
        return self

    def eq(self, key, value):
        self.filters[key] = value
        return self

    def gt(self, *a):
        return self

    def is_(self, *a):
        return self

    def neq(self, *a):
        return self

    def order(self, *a, **k):
        return self

    def execute(self):
        if self.update_data is not None:
            self.db.updates.append((self.filters.get("id"), self.update_data))
            return types.SimpleNamespace(data=[])
        if self.db.no_text_url and "bill_text_url" in self.cols:
            raise Exception("{'code': 'PGRST204', 'message': 'column bill_text_url does not exist'}")
        return types.SimpleNamespace(data=[dict(r) for r in self.db.rows])


class DB:
    def __init__(self, rows, no_text_url=False):
        self.rows, self.no_text_url, self.updates = rows, no_text_url, []

    def table(self, name):
        assert name == "processed_bills"
        return Query(self)


def bill_row(i, url, status="Passed Committee"):
    return {
        "id": i, "bill_id": i, "state": "GA", "bill_number": f"HB {i}", "session_name": "2027_28",
        "title": DETAIL["title"], "status": status, "last_action": DETAIL["latest_action_description"],
        "last_action_date": DETAIL["latest_action_date"], "confidence_score": 70, "legiscan_url": "u",
        "bill_text_url": url,
    }


@pytest.fixture
def run(monkeypatch):
    def run(db, *argv):
        monkeypatch.setitem(sys.modules, "supabase", types.SimpleNamespace(create_client=lambda url, key: db))
        monkeypatch.setattr(rbs, "OPENSTATES_API_KEY", "k")
        monkeypatch.setattr(rbs, "search_bill_on_openstates", lambda *a, **k: DETAIL)
        monkeypatch.setattr(rbs.time, "sleep", lambda s: None)
        monkeypatch.setenv("SUPABASE_URL", "x")
        monkeypatch.setenv("SUPABASE_KEY", "y")
        monkeypatch.setattr(sys, "argv", ["refresh_bill_status.py", *argv])
        assert rbs.main() == 0
        return db.updates

    return run


def test_refresh_moves_the_link_to_the_new_version(run):
    # HB 1: status unchanged, but a substitute was posted at a new link.
    # HB 2: already on the substitute and nothing else changed.
    updates = run(DB([bill_row(1, INTRODUCED), bill_row(2, SUBSTITUTE)]))
    assert updates == [
        (
            1,
            {
                "last_action": DETAIL["latest_action_description"],
                "last_action_date": "2027-02-03",
                "status": "Passed Committee",
                "bill_text_url": SUBSTITUTE,
            },
        )
    ]


def test_refresh_dry_run_writes_nothing(run):
    assert run(DB([bill_row(1, INTRODUCED)]), "--dry-run") == []


def test_refresh_without_migration_009_updates_status_only(run, capsys):
    updates = run(DB([bill_row(1, INTRODUCED, status="Introduced")], no_text_url=True))
    ((bill_id, data),) = updates
    assert bill_id == 1 and data["status"] == "Passed Committee"
    assert "bill_text_url" not in data
    assert "migration 009" in capsys.readouterr().out
