"""Tests for the CRM record step (record_publication.py). No network or
Supabase. Run with:

    uv run --with pytest pytest scripts/test_record_publication.py
"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import record_publication as rp  # noqa: E402

TOKEN = "t" * 48
RESEARCH = {
    "id": "ga-hb12-2027",
    "state": "GA",
    "title": "Georgia HB 12: raise the retirement income exclusion",
    "legiscan_bill_id": 991,
    "session_name": "2027-2028 Regular Session",
    "session_year": 2027,
    "introduced_date": "2027-01-12",
    "app_report_id": "0b6f3c1e",
    "app_report_url": "https://policyengine.org/us/report/0b6f3c1e",
    "review_pr_url": "https://github.com/PolicyEngine/state-legislative-tracker/pull/400",
    "approved_at": "2027-02-02T21:30:00+00:00",
}


def test_payload_from_a_full_research_row():
    payload = rp.build_payload(
        RESEARCH,
        {"bill_number": "HB 12", "session_name": "2027_28"},
        pr_url="https://github.com/x/pull/1",
        merged_at="2027-02-02T21:30:05Z",
    )
    assert payload == {
        "kind": "state_bill",
        "research_id": "ga-hb12-2027",
        "title": RESEARCH["title"],
        "state": "GA",
        "bill_number": "HB 12",
        "session_name": "2027-2028 Regular Session",
        "session_year": 2027,
        "bill_page_url": "https://policyengine.org/us/report/bill/ga-hb12-2027",
        "app_report_url": RESEARCH["app_report_url"],
        "app_report_id": "0b6f3c1e",
        "review_pr_url": RESEARCH["review_pr_url"],
        "filed_date": "2027-01-12",
        "approved_at": "2027-02-02T21:30:00+00:00",
        "published_at": "2027-02-02T21:30:05Z",
        "project_id": "p301",
    }


def test_payload_before_migration_010_uses_the_pr_and_leaves_gaps_out():
    # A 2026 row: no session, report or approval columns yet.
    old = {"id": "ok-sb5", "state": "ok", "title": "Oklahoma SB 5"}
    payload = rp.build_payload(old, None, pr_url="https://github.com/x/pull/2", merged_at="2026-12-20T10:00:00Z")
    assert payload == {
        "kind": "state_bill",
        "research_id": "ok-sb5",
        "title": "Oklahoma SB 5",
        "state": "OK",
        "bill_number": "SB 5",
        "bill_page_url": "https://policyengine.org/us/report/bill/ok-sb5",
        "review_pr_url": "https://github.com/x/pull/2",
        "approved_at": "2026-12-20T10:00:00Z",
        "published_at": "2026-12-20T10:00:00Z",
        "project_id": "p301",
    }


def test_payload_options():
    payload = rp.build_payload(RESEARCH, project_id=None, app_base="https://app.example/")
    assert "project_id" not in payload
    assert payload["bill_page_url"] == "https://app.example/us/report/bill/ga-hb12-2027"
    assert "state" not in rp.build_payload({"id": "us-hr1", "state": "US federal", "title": "x"})
    assert "state" not in rp.build_payload({"id": "la-flat-tax", "state": "", "title": "x"})


@pytest.mark.parametrize(
    "rid, number",
    [("ga-hb12-2027", "HB 12"), ("ok-sb5", "SB 5"), ("ny-a1234b", "A 1234B"), ("la-flat-tax", None), ("x", None)],
)
def test_bill_number_from_id(rid, number):
    assert rp.bill_number_from_id(rid) == number


def test_record_url():
    assert rp.record_url("https://crm.example") == "https://crm.example/api/publications/record"
    assert rp.record_url("https://crm.example/ ") == "https://crm.example/api/publications/record"
    assert rp.record_url("https://crm.example/api/publications/record") == "https://crm.example/api/publications/record"


class FakeQuery:
    def __init__(self, rows):
        self.rows = rows

    def select(self, *_):
        return self

    def eq(self, *_):
        return self

    def execute(self):
        return type("R", (), {"data": self.rows})()


class FakeSupabase:
    def __init__(self, research, bills=()):
        self.tables = {"research": list(research), "processed_bills": list(bills)}

    def table(self, name):
        return FakeQuery(self.tables[name])


@pytest.fixture
def env(monkeypatch):
    values = {
        "REFORM_ID": "ga-hb12-2027",
        "PR_URL": "https://github.com/x/pull/400",
        "MERGED_AT": "2027-02-02T21:30:05Z",
        "CRM_PUBLICATIONS_URL": "https://crm.example",
        "CRM_PUBLICATIONS_TOKEN": TOKEN,
    }
    for key in ("CRM_PUBLICATIONS_PROJECT_ID", "APP_BASE_URL"):
        monkeypatch.delenv(key, raising=False)
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    return values


def test_skips_with_a_notice_when_the_crm_is_not_configured(env, monkeypatch, capsys):
    monkeypatch.delenv("CRM_PUBLICATIONS_TOKEN")
    monkeypatch.setattr(rp, "post", lambda *a: pytest.fail("must not post"))
    assert rp.main([], connect=lambda: pytest.fail("must not read")) == 0
    assert "::notice::" in capsys.readouterr().out


def test_posts_the_record_with_the_token(env, monkeypatch, capsys):
    sent = {}

    def fake_post(url, token, payload):
        sent.update(url=url, token=token, payload=payload)
        return 200, {"data": {"created": True, "days_from_filing": 21, "warnings": []}}

    monkeypatch.setattr(rp, "post", fake_post)
    db = FakeSupabase([RESEARCH], [{"bill_number": "HB 12", "session_name": "2027_28"}])
    assert rp.main([], connect=lambda: db) == 0
    assert sent["url"] == "https://crm.example/api/publications/record"
    assert sent["token"] == TOKEN
    assert sent["payload"]["research_id"] == "ga-hb12-2027"
    assert sent["payload"]["bill_number"] == "HB 12"
    out = capsys.readouterr().out
    assert "Created CRM record for ga-hb12-2027 (21 days from filing)" in out
    assert TOKEN not in out


@pytest.mark.parametrize(
    "outcome",
    [
        lambda *a: (503, {"message": "Publications not configured"}),
        lambda *a: (401, {}),
        lambda *a: (_ for _ in ()).throw(OSError("connection refused")),
    ],
)
def test_a_crm_failure_warns_and_exits_zero(env, monkeypatch, capsys, outcome):
    monkeypatch.setattr(rp, "post", outcome)
    assert rp.main([], connect=lambda: FakeSupabase([RESEARCH])) == 0
    out = capsys.readouterr().out
    assert "::warning::CRM record:" in out
    assert TOKEN not in out


def test_a_database_failure_or_missing_row_warns_and_exits_zero(env, monkeypatch, capsys):
    monkeypatch.setattr(rp, "post", lambda *a: pytest.fail("must not post"))
    assert rp.main([], connect=lambda: FakeSupabase([])) == 0
    assert "no research row for ga-hb12-2027" in capsys.readouterr().out

    def broken():
        raise RuntimeError("supabase down")

    assert rp.main([], connect=broken) == 0
    assert "RuntimeError: supabase down" in capsys.readouterr().out


def test_crm_warnings_are_shown(env, monkeypatch, capsys):
    monkeypatch.setattr(
        rp, "post", lambda *a: (200, {"data": {"created": False, "warnings": ["Unknown project_id p301; stored without a project."]}})
    )
    assert rp.main([], connect=lambda: FakeSupabase([RESEARCH])) == 0
    out = capsys.readouterr().out
    assert "Updated CRM record for ga-hb12-2027" in out
    assert "::warning::CRM record: Unknown project_id p301" in out


def test_dry_run_prints_the_record_without_a_token(env, monkeypatch, capsys):
    monkeypatch.delenv("CRM_PUBLICATIONS_TOKEN")
    monkeypatch.setattr(rp, "post", lambda *a: pytest.fail("must not post"))
    assert rp.main(["--dry-run"], connect=lambda: FakeSupabase([RESEARCH])) == 0
    assert json.loads(capsys.readouterr().out)["research_id"] == "ga-hb12-2027"
