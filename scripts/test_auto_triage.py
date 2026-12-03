"""Tests for auto_triage.py on triage v2: the daily run, the propose/apply
round trip /triage-bills uses, the issue tables and the fallbacks before
migrations 009 and 011. The scoring call itself is tested in
test_triage_core.py. No network and no keys. Run with:

    uv run --with "anthropic>=1.9" --with pytest --with pyyaml --with pypdf \
        --with requests pytest scripts/test_auto_triage.py
"""

import json
import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
sys.modules.setdefault("supabase", types.SimpleNamespace(create_client=None))

import auto_triage  # noqa: E402
import triage_core  # noqa: E402

BILLS = [
    {"bill_id": 2, "state": "GA", "bill_number": "SB 40", "title": "Income tax; reduce rate", "bill_text_url": None},
    {"bill_id": 1, "state": "CO", "bill_number": "HB 3", "title": "Child tax credit; expand", "bill_text_url": None},
    {"bill_id": 3, "state": "GA", "bill_number": "HB 12", "title": "Income tax; reduce rate", "bill_text_url": None},
]


def fake_result(bill):
    return {
        "confidence_score": 85 if bill["state"] == "GA" else 60,
        "reform_type": "parametric",
        "scoring_reasoning": "r",
        "priority_score": 50,
        "triage_text_source": "summary",
    }


def test_score_bills_reads_each_state_parameter_list_once(monkeypatch):
    reads = []
    monkeypatch.setattr(auto_triage, "parameter_index", lambda state: reads.append(state) or [])
    monkeypatch.setattr(auto_triage, "triage_bill", lambda client, bill, index, text, others: fake_result(bill))
    scored, errors = auto_triage.score_bills(None, BILLS, read_text=False, log=lambda *a, **k: None)
    assert errors == 0
    assert sorted(reads) == ["CO", "GA"]
    # Grouped by state, so a state's cached prefix is reused back to back.
    assert [b["bill_id"] for b, _ in scored] == [1, 3, 2]


def test_score_bills_counts_errors_and_keeps_going(monkeypatch):
    monkeypatch.setattr(auto_triage, "parameter_index", lambda state: [])

    def triage(client, bill, index, text, others):
        if bill["bill_id"] == 3:
            raise RuntimeError("declined")
        return fake_result(bill)

    monkeypatch.setattr(auto_triage, "triage_bill", triage)
    scored, errors = auto_triage.score_bills(None, BILLS, read_text=False, log=lambda *a, **k: None)
    assert errors == 1 and len(scored) == 2


class Query:
    def __init__(self, db, table):
        self.db, self.table, self.cols, self.filters = db, table, "", {}

    def select(self, cols):
        self.cols = cols
        return self

    def eq(self, k, v):
        self.filters[k] = v
        return self

    def gt(self, k, v):
        return self

    def is_(self, k, v):
        return self

    def order(self, *a, **k):
        return self

    def range(self, start, end):
        self.window = (start, end)
        return self

    def update(self, data):
        self.db.updates.append(data)
        return self

    def execute(self):
        if self.db.missing and any(c in self.cols for c in ("sponsors", "priority_score")):
            raise Exception("{'code': 'PGRST204', 'message': 'column does not exist'}")
        rows = self.db.rows.get(self.table, [])
        if getattr(self, "window", None):
            start, end = self.window
            rows = rows[start : end + 1]
        return types.SimpleNamespace(data=rows)


class FakeDB:
    def __init__(self, rows, missing=False):
        self.rows, self.missing, self.updates = rows, missing, []

    def table(self, name):
        return Query(self, name)


def test_select_falls_back_before_migrations():
    db = FakeDB({"processed_bills": BILLS, "research": []}, missing=True)
    bills = auto_triage.fetch_unscored_bills(db, state="GA")
    assert [b["bill_id"] for b in bills] == [2, 3]


def test_propose_then_apply_round_trip(monkeypatch, tmp_path):
    db = FakeDB({"processed_bills": BILLS, "research": []})
    monkeypatch.setattr(auto_triage, "create_client", lambda url, key: db)
    monkeypatch.setattr(auto_triage, "Anthropic", lambda api_key: None)
    monkeypatch.setattr(auto_triage, "parameter_index", lambda state: [])
    monkeypatch.setattr(auto_triage, "triage_bill", lambda client, bill, index, text, others: fake_result(bill))
    monkeypatch.setattr(triage_core, "_V2_COLUMNS_MISSING", False)
    monkeypatch.setenv("SUPABASE_URL", "x")
    monkeypatch.setenv("SUPABASE_KEY", "y")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "z")
    proposals = tmp_path / "p.json"

    monkeypatch.setattr(sys, "argv", ["auto_triage.py", "--state", "GA", "--no-text", "--propose", str(proposals)])
    assert auto_triage.main() == 0
    assert db.updates == []  # proposing saves nothing
    written = json.loads(proposals.read_text())
    assert [p["bill"]["bill_id"] for p in written] == [3, 2]

    # A person drops one proposal and lowers another before approving.
    written[0]["skip"] = True
    written[1]["result"]["confidence_score"] = 70
    proposals.write_text(json.dumps(written))
    monkeypatch.delenv("ANTHROPIC_API_KEY")  # applying needs no model
    monkeypatch.setattr(sys, "argv", ["auto_triage.py", "--apply", str(proposals), "--skip-issues"])
    assert auto_triage.main() == 0
    assert len(db.updates) == 1
    assert db.updates[0]["confidence_score"] == 70


def test_issue_body_orders_by_priority_within_a_band():
    rows = [
        {"bill_id": 1, "state": "GA", "bill_number": "HB 1", "title": "a", "confidence_score": 85, "priority_score": 30, "reform_type": "parametric", "legiscan_url": "u"},
        {"bill_id": 2, "state": "GA", "bill_number": "HB 2", "title": "b", "confidence_score": 82, "priority_score": 90, "reform_type": "parametric", "legiscan_url": "u"},
        {"bill_id": 3, "state": "GA", "bill_number": "HB 3", "title": "c", "confidence_score": 55, "priority_score": None, "reform_type": "structural", "legiscan_url": "u"},
    ]
    db = FakeDB({"processed_bills": rows, "research": []})
    body, high, med, low = auto_triage.build_issue_body(db, "GA")
    # 55 with no priority is below the review band: hold.
    assert (high, med, low) == (2, 0, 1)
    assert "### Encode automatically (score 80+" in body
    assert "### Needs a person (score 60-79, priority 50+)" in body
    assert "| Bill | Score | Priority | Type | Auto-encode |" in body
    assert body.index("| HB 2 | 82 | 90 |") < body.index("| HB 1 | 85 | 30 |")
    assert "| HB 3 | 55 | — |" in body


def test_issue_body_before_migration_011():
    rows = [{"bill_id": 1, "state": "GA", "bill_number": "HB 1", "title": "a", "confidence_score": 85, "reform_type": "parametric", "legiscan_url": "u"}]
    body, *_ = auto_triage.build_issue_body(FakeDB({"processed_bills": rows, "research": []}, missing=True), "GA")
    assert "| HB 1 | 85 | — |" in body


@pytest.mark.parametrize("flag", ["--propose", "--apply"])
def test_flags_are_documented(flag):
    assert flag in (auto_triage.__doc__ or "")


def test_score_bills_with_workers_keeps_state_order(monkeypatch):
    monkeypatch.setattr(auto_triage, "parameter_index", lambda state: [])
    monkeypatch.setattr(auto_triage, "triage_bill", lambda client, bill, index, text, others: fake_result(bill))
    scored, errors = auto_triage.score_bills(None, BILLS, read_text=False, log=lambda *a, **k: None, workers=3)
    assert errors == 0
    assert [b["bill_id"] for b, _ in scored] == [1, 3, 2]


def test_bill_reads_page_past_1000_rows(monkeypatch):
    monkeypatch.setattr(auto_triage, "PAGE", 2)
    many = [{"bill_id": i, "state": "GA", "bill_number": f"HB {i}", "title": "t"} for i in range(5)]
    db = FakeDB({"processed_bills": many, "research": []})
    assert [b["bill_id"] for b in auto_triage.fetch_unscored_bills(db)] == [0, 1, 2, 3, 4]


def test_issue_body_review_band():
    rows = [
        {"bill_id": 1, "state": "GA", "bill_number": "HB 1", "title": "a", "confidence_score": 70, "priority_score": 55, "reform_type": "structural", "legiscan_url": "u"},
        {"bill_id": 2, "state": "GA", "bill_number": "HB 2", "title": "b", "confidence_score": 75, "priority_score": 40, "reform_type": "structural", "legiscan_url": "u"},
    ]
    body, high, med, low = auto_triage.build_issue_body(FakeDB({"processed_bills": rows, "research": []}), "GA")
    assert (high, med, low) == (0, 1, 1)


def test_issue_body_shows_auto_encode_outcomes():
    rows = [
        {"bill_id": 1, "state": "GA", "bill_number": "HB 1", "title": "a", "confidence_score": 90, "priority_score": 70, "reform_type": "parametric", "legiscan_url": "u", "auto_encode_status": "pr_opened", "auto_encode_pr_url": "https://github.com/x/pull/5"},
        {"bill_id": 2, "state": "GA", "bill_number": "HB 2", "title": "b", "confidence_score": 88, "priority_score": 60, "reform_type": "parametric", "legiscan_url": "u", "auto_encode_status": "structural"},
    ]
    body, high, med, low = auto_triage.build_issue_body(FakeDB({"processed_bills": rows, "research": []}), "GA")
    # Encoding found HB 2 needs new code: it moves to a person.
    assert (high, med, low) == (1, 1, 0)
    assert "| parametric | [PR](https://github.com/x/pull/5) |" in body
    assert "| parametric | needs new code |" in body

