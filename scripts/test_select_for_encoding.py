"""Tests for the auto-encode selector (select_for_encoding.py). No network.

    uv run --with pytest --with pyyaml pytest scripts/test_select_for_encoding.py
"""

import json
import sys
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
sys.modules.setdefault("supabase", types.SimpleNamespace(create_client=None))

import select_for_encoding as sel  # noqa: E402

NOW = datetime(2027, 1, 20, 14, 0, tzinfo=timezone.utc)


def bill(bill_id, state="GA", number=None, session="2027_28", score=85, priority=50, **extra):
    return {
        "bill_id": bill_id,
        "state": state,
        "bill_number": number or f"HB {bill_id}",
        "session_name": session,
        "confidence_score": score,
        "priority_score": priority,
        "triage_version": "v2-2026-12",
        **extra,
    }


def picks(rows, encoded_ids=(), encoded_rids=(), branches=(), cap=10):
    return [b["bill_id"] for b in sel.pick(rows, set(encoded_ids), set(encoded_rids), set(branches), NOW, cap)]


def test_picks_highest_priority_first_up_to_the_cap():
    rows = [bill(1, priority=40), bill(2, priority=90), bill(3, priority=60, score=95), bill(4, priority=60)]
    assert picks(rows, cap=3) == [2, 3, 4]


@pytest.mark.parametrize(
    "row, reason",
    [
        (bill(1, state="US"), "federal"),
        (bill(1, session="2025_26"), "session ended before 2027"),
        (bill(1, state="NY", session="2025-2026"), "session ended before 2027"),
        (bill(1, session=None), "session ended before 2027"),
        (bill(1, triage_version=None), "not scored by triage v2"),
        (bill(1, score=79, priority=90), "below the band"),
        (bill(1, auto_encode_status="pr_opened"), "already pr_opened"),
        (bill(1, auto_encode_status="structural"), "already structural"),
        (bill(1, auto_encode_status="failed", auto_encode_attempts=2), "failed too often"),
        (
            bill(1, auto_encode_status="failed", auto_encode_attempts=1,
                 auto_encode_attempted_at=(NOW - timedelta(days=2)).isoformat()),
            "failed recently",
        ),
    ],
)
def test_reasons_a_bill_is_skipped(row, reason):
    assert sel.why_skipped(row, set(), set(), set(), NOW) == reason


@pytest.mark.parametrize(
    "state, session",
    [
        ("VA", "2027"),  # Virginia's 2026-2027 term: research IDs keep no suffix
        ("NJ", "2026-2027 Regular Session"),
        ("NJ", "222"),  # New Jersey's 222nd Legislature, 2026-2027
        ("MT", "2027"),
        ("GA", "2027_28"),
    ],
)
def test_sessions_that_continue_into_2027_qualify(state, session):
    assert sel.why_skipped(bill(1, state=state, session=session), set(), set(), set(), NOW) is None


def test_a_failed_bill_is_retried_once_after_a_week():
    row = bill(1, auto_encode_status="failed", auto_encode_attempts=1,
               auto_encode_attempted_at=(NOW - timedelta(days=8)).isoformat())
    assert sel.why_skipped(row, set(), set(), set(), NOW) is None


def test_encoded_or_open_pr_bills_are_skipped():
    rows = [bill(1, number="HB 12"), bill(2, number="HB 13"), bill(3, number="HB 14")]
    # bill 1 encoded by its bill_id, bill 2 has an open review PR on its
    # session-aware research ID.
    assert picks(rows, encoded_ids={1}, branches={"bill/ga-hb13-2027"}) == [3]
    assert picks(rows, encoded_rids={"ga-hb14-2027"}, branches=set()) == [1, 2]


def test_matrix_entry_uses_the_session_aware_research_id():
    entry = sel.matrix_entry(bill(7, number="HB 12"))
    assert entry == {
        "bill_id": 7, "state": "GA", "bill_number": "HB 12",
        "research_id": "ga-hb12-2027", "priority": 50, "modelability": 85,
    }
    assert sel.matrix_entry(bill(7, number="HB 12", session="2025_26"))["research_id"] == "ga-hb12"


class Query:
    def __init__(self, db, table):
        self.db, self.table, self.window, self.cols = db, table, None, ""

    def select(self, cols):
        self.cols = cols
        return self

    def gte(self, *a):
        return self

    def is_(self, *a):
        return self

    def eq(self, *a):
        return self

    def order(self, *a):
        return self

    def range(self, start, end):
        self.window = (start, end)
        return self

    def update(self, data):
        self.db.updates.append(data)
        return self

    def execute(self):
        if self.db.missing and "auto_encode_status" in self.cols:
            raise Exception("{'code': 'PGRST204', 'message': 'column auto_encode_status does not exist'}")
        rows = self.db.rows.get(self.table, [])
        if self.window:
            rows = rows[self.window[0]: self.window[1] + 1]
        return types.SimpleNamespace(data=rows)


class FakeDB:
    def __init__(self, rows, missing=False):
        self.rows, self.missing, self.updates = rows, missing, []

    def table(self, name):
        return Query(self, name)


def test_read_rows_pages_and_requires_the_migrations(monkeypatch):
    monkeypatch.setattr(sel, "PAGE", 2)
    db = FakeDB({"processed_bills": [bill(i) for i in range(5)]})
    assert [b["bill_id"] for b in sel.read_rows(db)] == [0, 1, 2, 3, 4]
    with pytest.raises(sel.MissingColumns, match="012_add_auto_encode_fields.sql"):
        sel.read_rows(FakeDB({"processed_bills": []}, missing=True))
    # A manual run on one named bill may read the v1 columns instead.
    old = FakeDB({"processed_bills": [bill(9)]}, missing=True)
    assert [b["bill_id"] for b in sel.read_rows(old, allow_base_columns=True)] == [9]


@pytest.mark.parametrize(
    "outcome, status",
    [
        ({"outcome": "pr_opened", "pr_url": "https://github.com/x/pull/9"}, "pr_opened"),
        ({"outcome": "structural", "reason": "new credit"}, "structural"),
        ({"outcome": "error", "reason": "already in research"}, "failed"),
        (None, "failed"),
    ],
)
def test_record_outcome(tmp_path, outcome, status):
    path = tmp_path / "outcome.json"
    if outcome is not None:
        path.write_text(json.dumps(outcome))
    db = FakeDB({"processed_bills": [{"auto_encode_attempts": 1}]})
    assert sel.record(db, 7, str(path), "https://run", NOW) == status
    (update,) = db.updates
    assert update["auto_encode_status"] == status
    assert update["auto_encode_attempts"] == 2
    assert update["auto_encode_run_url"] == "https://run"
    if outcome and outcome.get("pr_url"):
        assert update["auto_encode_pr_url"] == outcome["pr_url"]


def test_a_manual_run_on_one_bill_skips_the_session_and_version_checks():
    old = bill(1, session="2025_26", triage_version=None)
    assert sel.why_skipped(old, set(), set(), set(), NOW, strict=False) is None
    assert sel.pick([old], set(), set(), set(), NOW, 3, strict=False) == [old]


def test_zero_padded_bill_numbers_count_as_encoded():
    padded = bill(1, number="SB00078", session="2027_28")
    assert sel.why_skipped(padded, set(), {"ga-sb78-2027"}, set(), NOW) == "already encoded"



def test_read_rows_orders_by_the_priority_as_of_today():
    # Triaged at introduction (46), then passed a chamber: the picks see 56,
    # as the state issues do.
    signals = {"breadth": "targeted", "fiscal_size": "medium", "stage_points": 6}
    passed = {**bill(1), "status": "Passed One Chamber", "priority_score": 46, "priority_signals": signals}
    still = {**bill(2), "status": "Introduced", "priority_score": 46, "priority_signals": signals}
    v1 = {**bill(3), "priority_score": None}
    rows = sel.read_rows(FakeDB({"processed_bills": [passed, still, v1]}))
    assert [b["priority_score"] for b in rows] == [56, 46, None]
