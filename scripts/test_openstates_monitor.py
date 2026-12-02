"""Tests for the OpenStates intake (openstates_monitor.py): sponsors, bill text
links, session dates, the relevance filter, the request budget and the save
fallback before migration 009. No network. Run with:

    uv run --with pytest --with requests pytest scripts/test_openstates_monitor.py
"""

import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
sys.modules.setdefault("supabase", types.SimpleNamespace(create_client=None))

import openstates_monitor as om  # noqa: E402

# One OpenStates v3 bill with include=sponsorships,abstracts,versions,sources.
BILL = {
    "id": "ocd-bill/7f1c-2027-ga-hb12",
    "session": "2027_28",
    "jurisdiction": {"id": "ocd-jurisdiction/country:us/state:ga/government", "name": "Georgia"},
    "identifier": "HB 12",
    "title": "Income tax; retirement income exclusion; increase",
    "abstracts": [{"abstract": "Raises the retirement income exclusion to $100,000."}],
    "openstates_url": "https://openstates.org/ga/bills/2027_28/HB12/",
    "first_action_date": "2027-01-12T05:00:00+00:00",
    "latest_action_date": "2027-01-13",
    "latest_action_description": "House Second Readers",
    "sponsorships": [
        {
            "name": "Cosponsor Name",
            "primary": False,
            "classification": "cosponsor",
            "entity_type": "person",
            "person": {"name": "Cosponsor Name", "party": "Democratic", "current_role": {"district": "41", "org_classification": "lower"}},
        },
        {
            "name": "Primary Name",
            "primary": True,
            "classification": "primary",
            "entity_type": "person",
            "person": {"name": "Primary Name", "party": "Republican", "current_role": {"district": "7", "org_classification": "lower"}},
        },
        {"name": "Ways and Means", "primary": False, "classification": "cosponsor", "entity_type": "organization", "person": None},
    ],
    "versions": [
        {"note": "As Introduced", "date": "2027-01-12", "links": [{"url": "https://example.gov/hb12-intro.pdf", "media_type": "application/pdf"}]},
        {"note": "LC 1 2345S", "date": "2027-02-02", "links": [
            {"url": "https://example.gov/hb12-sub.html", "media_type": "text/html"},
            {"url": "https://example.gov/hb12-sub.pdf", "media_type": "application/pdf"},
        ]},
    ],
    "sources": [{"url": "https://example.gov/hb12"}],
}

JURISDICTIONS = [
    {
        "name": "Georgia",
        "legislative_sessions": [
            {"identifier": "2025_26", "name": "2025-2026 Regular Session", "classification": "primary", "start_date": "2025-01-13", "end_date": "2026-04-04"},
            {"identifier": "2027_28", "name": "2027-2028 Regular Session", "classification": "primary", "start_date": "2027-01-11", "end_date": None},
        ],
    },
    {"name": "Puerto Rico", "legislative_sessions": [{"identifier": "2025-2028", "name": "x"}]},
]


def test_normalize_reads_sponsors_text_link_and_session():
    sessions = om.sessions_by_state(JURISDICTIONS)
    bill = om.normalize_bill(BILL, sessions)
    assert bill["state"] == "GA"
    assert bill["bill_number"] == "HB 12"
    assert bill["session_name"] == "2027_28"
    assert bill["introduced_date"] == "2027-01-12"
    # Primary sponsors first, with party and district from the person record;
    # a committee sponsor has neither.
    assert [s["name"] for s in bill["sponsors"]] == ["Primary Name", "Cosponsor Name", "Ways and Means"]
    assert bill["sponsors"][0] == {
        "name": "Primary Name", "primary": True, "classification": "primary",
        "entity_type": "person", "party": "Republican", "district": "7", "chamber": "lower",
    }
    assert bill["sponsors"][2]["party"] is None
    # The latest version's PDF, not the introduced one and not the HTML.
    assert bill["bill_text_url"] == "https://example.gov/hb12-sub.pdf"
    assert bill["session_start_date"] == "2027-01-11"
    assert bill["session_end_date"] is None
    assert bill["session_classification"] == "primary"


def test_normalize_without_sessions_or_versions():
    bare = {k: v for k, v in BILL.items() if k not in ("versions", "sponsorships")}
    bill = om.normalize_bill(bare)
    assert bill["sponsors"] == []
    assert bill["bill_text_url"] == "https://example.gov/hb12"  # first source page
    assert bill["session_start_date"] is None
    nothing = {k: v for k, v in bare.items() if k != "sources"}
    assert om.normalize_bill(nothing)["bill_text_url"] is None


def test_sessions_by_state_skips_non_states():
    sessions = om.sessions_by_state(JURISDICTIONS)
    assert set(sessions) == {"GA"}
    assert set(sessions["GA"]) == {"2025_26", "2027_28"}


@pytest.mark.parametrize(
    "title, expected",
    [
        ("Income tax; retirement income exclusion; increase", True),
        ("Homestead property tax credit; increase the maximum credit", True),
        ("Property tax relief credit for seniors on the income tax return", True),
        ("Income tax surcharge on incomes above $1 million", True),
        ("Military retirement income exclusion", True),
        ("Renters' credit; expand eligibility", True),
        ("Income tax; exclude overtime compensation", True),
        ("Property tax; ad valorem assessment of motor vehicles", False),
        ("Film tax credit; extend", False),
        ("Sales and use tax; exempt groceries", False),
        ("Surcharge on hotel stays", False),
        ("Modifies the senior citizens property tax relief \"circuit breaker\" credit", True),
        ("Authorizes a personal property tax credit for disabled veterans", False),
        ("Authorizes a real property tax credit for disabled veterans", False),
        ("An Act Increasing And Expanding The Property Tax Credit", True),
    ],
)
def test_relevance(title, expected):
    assert om.is_relevant_bill({"title": title}) is expected


class _Response:
    def __init__(self, payload):
        self.status_code = 200
        self._payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self._payload


def test_search_sends_includes_and_since(monkeypatch):
    seen = []
    monkeypatch.setattr(om, "OPENSTATES_API_KEY", "test")
    monkeypatch.setattr(om, "BUDGET", om.RequestBudget(10))
    monkeypatch.setattr(om.time, "sleep", lambda s: None)

    def get(url, headers, params, timeout):
        seen.append(dict(params))
        return _Response({"results": [BILL], "pagination": {"max_page": 1}})

    monkeypatch.setattr(om.requests, "get", get)
    results = om.search_bills_openstates("retirement income", since="2026-11-01")
    assert results == [BILL]
    assert seen[0]["created_since"] == "2026-11-01"
    assert seen[0]["include"] == ["sponsorships", "abstracts", "versions", "sources"]
    assert om.BUDGET.used == 1


def test_budget_stops_pages_and_skips_later_queries(monkeypatch):
    monkeypatch.setattr(om, "OPENSTATES_API_KEY", "test")
    monkeypatch.setattr(om, "BUDGET", om.RequestBudget(2))
    monkeypatch.setattr(om.time, "sleep", lambda s: None)
    monkeypatch.setattr(
        om.requests, "get",
        lambda url, headers, params, timeout: _Response({"results": [BILL], "pagination": {"max_page": 5}}),
    )
    # Two of five pages, then the budget stops the search without an error.
    assert len(om.search_bills_openstates("income tax rate")) == 2
    assert om.BUDGET.exhausted()
    with pytest.raises(om.BudgetExhausted):
        om.openstates_request("/bills")

    class Processed:
        def __len__(self):
            return 0

        def contains(self, bill):
            return False

    monkeypatch.setattr(om, "get_processed_bills", lambda supabase: Processed())
    new_bills, stats = om.run_search_scan(None, None, ["flat tax", "tax bracket"], True)
    assert new_bills == []
    assert stats["skipped_queries"] == ["flat tax", "tax bracket"]


class _FakeTable:
    def __init__(self, missing_columns):
        self.missing_columns = missing_columns
        self.saved = []
        self._pending = None

    def upsert(self, data):
        self._pending = dict(data)
        return self

    def execute(self):
        if self.missing_columns and any(c in self._pending for c in om.INTAKE_COLUMNS):
            raise Exception("{'code': 'PGRST204', 'message': \"Could not find the 'sponsors' column\"}")
        self.saved.append(self._pending)


class _FakeSupabase:
    def __init__(self, missing_columns):
        self.t = _FakeTable(missing_columns)

    def table(self, name):
        assert name == "processed_bills"
        return self.t


@pytest.fixture(autouse=True)
def _reset_missing_flag(monkeypatch):
    monkeypatch.setattr(om, "_INTAKE_COLUMNS_MISSING", False)


def test_save_writes_intake_columns():
    supabase = _FakeSupabase(missing_columns=False)
    bill = om.normalize_bill(BILL, om.sessions_by_state(JURISDICTIONS))
    assert om.save_processed_bill(supabase, bill, "retirement income")
    saved = supabase.t.saved[0]
    assert saved["sponsors"][0]["name"] == "Primary Name"
    assert saved["introduced_date"] == "2027-01-12"
    assert saved["bill_text_url"] == "https://example.gov/hb12-sub.pdf"
    assert saved["session_start_date"] == "2027-01-11"


def test_save_falls_back_once_before_migration_009(capsys):
    supabase = _FakeSupabase(missing_columns=True)
    bill = om.normalize_bill(BILL)
    assert om.save_processed_bill(supabase, bill, "q")
    assert om.save_processed_bill(supabase, bill, "q")
    assert len(supabase.t.saved) == 2
    assert all("sponsors" not in row for row in supabase.t.saved)
    # One warning for the run, not one per bill.
    assert capsys.readouterr().out.count("009_add_bill_intake_metadata.sql") == 1


def test_save_reports_other_errors():
    class Broken(_FakeTable):
        def execute(self):
            raise Exception("duplicate key value violates unique constraint")

    supabase = _FakeSupabase(missing_columns=False)
    supabase.t = Broken(False)
    assert om.save_processed_bill(supabase, om.normalize_bill(BILL), "q") is False
    assert om._INTAKE_COLUMNS_MISSING is False


def test_sessions_page_through_jurisdictions(monkeypatch):
    pages = []
    monkeypatch.setattr(om, "OPENSTATES_API_KEY", "test")
    monkeypatch.setattr(om, "BUDGET", om.RequestBudget(10))

    def request(endpoint, params=None, max_retries=3):
        pages.append(params["page"])
        rows = JURISDICTIONS[:1] if params["page"] == 1 else [
            {"name": "Ohio", "legislative_sessions": [{"identifier": "136", "start_date": "2025-01-06"}]}
        ]
        return {"results": rows, "pagination": {"max_page": 2}}

    monkeypatch.setattr(om, "openstates_request", request)
    sessions = om.fetch_sessions()
    assert pages == [1, 2]
    assert set(sessions) == {"GA", "OH"}

