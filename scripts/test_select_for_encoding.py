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


def rows_by_status(ids, status="published"):
    """Research rows as select_for_encoding.read_research maps them."""
    return ids if isinstance(ids, dict) else {i: status for i in ids}


def picks(rows, encoded_ids=(), encoded_rids=(), branches=(), cap=10):
    return [
        b["bill_id"]
        for b in sel.pick(
            rows, rows_by_status(encoded_ids), rows_by_status(encoded_rids), set(branches), NOW, cap
        )
    ]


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
        "bill_id": 7, "state": "GA", "bill_number": "HB 12", "session_name": "2027_28",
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
        if self.db.error and "auto_encode_status" in self.cols:
            raise Exception(self.db.error)
        rows = self.db.rows.get(self.table, [])
        if self.window:
            rows = rows[self.window[0]: self.window[1] + 1]
        return types.SimpleNamespace(data=rows)


MISSING_COLUMN = "{'code': 'PGRST204', 'message': 'column auto_encode_status does not exist'}"


class FakeDB:
    def __init__(self, rows, missing=False, error=None):
        self.rows, self.updates = rows, []
        self.error = error or (MISSING_COLUMN if missing else None)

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


# Item 1: a named bill is matched in its session.

@pytest.mark.parametrize(
    "value, parsed",
    [
        ("GA HB 12", (None, "GA", "HB12", None)),
        ("ga hb12 2027", (None, "GA", "hb12", 2027)),
        ("GA HB 12 2027", (None, "GA", "HB12", 2027)),
        ("GA HB 2027", (None, "GA", "HB2027", None)),  # bill HB 2027, no year
        ("GA HB 2027 2028", (None, "GA", "HB2027", 2028)),
        ("123456", (123456, None, None, None)),
    ],
)
def test_parse_bill_arg(value, parsed):
    assert sel.parse_bill_arg(value) == parsed


def test_parse_bill_arg_refuses_a_bare_state():
    with pytest.raises(ValueError):
        sel.parse_bill_arg("GA")


TWO_SESSIONS = [
    bill(1, number="HB 12", session="2025_26"),
    bill(2, number="HB 12", session="2027_28"),
    bill(3, number="HB 13", session="2027_28"),
]


def test_a_bill_in_two_sessions_needs_a_year_or_bill_id():
    with pytest.raises(sel.AmbiguousBill) as raised:
        sel.match_bill(TWO_SESSIONS, "GA HB 12")
    assert [b["bill_id"] for b in raised.value.matches] == [1, 2]
    assert [b["bill_id"] for b in sel.match_bill(TWO_SESSIONS, "GA HB 12 2027")] == [2]
    assert [b["bill_id"] for b in sel.match_bill(TWO_SESSIONS, "GA HB 12 2028")] == [2]
    assert [b["bill_id"] for b in sel.match_bill(TWO_SESSIONS, "GA HB 12 2025")] == [1]
    assert sel.match_bill(TWO_SESSIONS, "GA HB 12 2031") == []
    assert [b["bill_id"] for b in sel.match_bill(TWO_SESSIONS, "1")] == [1]
    # One session: no year needed; leading zeros and spacing don't matter.
    assert [b["bill_id"] for b in sel.match_bill(TWO_SESSIONS, "ga hb0013")] == [3]


class SelectorDB(FakeDB):
    """FakeDB whose select("*") of one bill returns that bill's row."""

    def table(self, name):
        query = super().table(name)
        if name == "processed_bills":
            db = self

            class One(type(query)):
                def eq(self, column, value):
                    if column == "bill_id":
                        self.only = value
                    return self

                def execute(self):
                    result = super().execute()
                    if getattr(self, "only", None) is not None:
                        result.data = [r for r in result.data if r["bill_id"] == self.only]
                    return result

            return One(db, name)
        return query


def run_main(monkeypatch, tmp_path, rows, research=(), branches=(), *argv):
    monkeypatch.setattr(sel, "open_review_branches", lambda repo: set(branches))
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "output"))
    db = SelectorDB({"processed_bills": rows, "research": list(research)})
    code = sel.main(list(argv), supabase=db)
    output = (tmp_path / "output").read_text() if (tmp_path / "output").exists() else ""
    return code, output


def test_main_lists_an_ambiguous_bill_and_exits_2(monkeypatch, tmp_path, capsys):
    code, output = run_main(monkeypatch, tmp_path, TWO_SESSIONS, (), (), "--bill", "GA HB 12", "--github-output")
    assert code == 2
    printed = capsys.readouterr().out
    assert "bill_id 1: GA HB 12, session 2025_26" in printed
    assert "bill_id 2: GA HB 12, session 2027_28" in printed
    assert output == ""


def test_main_picks_the_named_session_and_writes_its_record(monkeypatch, tmp_path):
    code, output = run_main(
        monkeypatch, tmp_path, TWO_SESSIONS, (), (),
        "--bill", "GA HB 12 2027", "--github-output", "--records-dir", str(tmp_path / "encode-in"),
    )
    assert code == 0
    matrix = json.loads(output.split("matrix=")[1].split("\n")[0])
    assert [(e["bill_id"], e["session_name"], e["research_id"]) for e in matrix] == [
        (2, "2027_28", "ga-hb12-2027")
    ]
    assert sorted(p.name for p in (tmp_path / "encode-in").iterdir()) == ["2.json"]
    assert json.loads((tmp_path / "encode-in" / "2.json").read_text())["session_name"] == "2027_28"


def test_write_records_writes_each_full_row(tmp_path):
    rows = [{**bill(5), "sponsors": [{"name": "A"}], "official_url": "https://x"}, bill(6)]
    paths = sel.write_records(SelectorDB({"processed_bills": rows}), rows, tmp_path)
    assert [p.name for p in paths] == ["5.json", "6.json"]
    assert json.loads(paths[0].read_text()) == rows[0]


# The bill's text, saved for the model next to its record.


def text_row(**extra):
    return {**bill(5, number="HB 62", state="UT", session="2027"),
            "bill_text_url": "https://le.utah.gov/Session/2027/bills/introduced/HB0062.pdf", **extra}


def test_write_records_saves_the_bill_text_for_the_model(tmp_path, capsys):
    row = text_row()
    fetched = []

    def fetch(url):
        fetched.append(url)
        return {"text": "Be it enacted by the Legislature of the state of Utah: Section 1.",
                "sha256": "x", "source": "bill_text", "complete": True}

    paths = sel.write_records(SelectorDB({"processed_bills": [row]}), [row], tmp_path, NOW, fetch_text=fetch)
    assert [p.name for p in paths] == ["5.json"]
    assert fetched == [row["bill_text_url"]]
    saved = (tmp_path / "5.txt").read_text()
    assert saved.startswith(f"Source: {row['bill_text_url']}\nRead: 2027-01-20T14:00:00+00:00")
    assert "Complete: yes\n\nBe it enacted by the Legislature of the state of Utah: Section 1.\n" in saved
    assert "saved 65 characters of bill text" in capsys.readouterr().out


def test_long_text_is_saved_in_short_lines(tmp_path):
    # The text comes back as one line; Read pages a file by lines.
    words = [f"word{i}" if i % 7 else "pass-through-entity" for i in range(30000)]
    words.append("https://le.utah.gov/" + "x" * 150)
    text = " ".join(words)
    path = sel.write_bill_text(text_row(), tmp_path, NOW, fetch=lambda url: {"text": text, "complete": True})
    body = path.read_text().split("\n\n", 1)[1]
    lines = body.splitlines()
    assert len(lines) > 1000
    # Every line fits, except a word longer than the width, which keeps a line of its own.
    assert all(len(line) <= sel.TEXT_LINE_WIDTH or " " not in line for line in lines)
    assert lines[-1] == words[-1]
    # Nothing is lost or split.
    assert " ".join(lines).split() == words


def test_an_excerpt_says_so(tmp_path):
    row = text_row()
    path = sel.write_bill_text(row, tmp_path, NOW, fetch=lambda url: {"text": "Section 1.", "complete": False})
    assert "Complete: no: the download or the PDF's pages stopped early" in path.read_text()


def test_the_text_is_tried_twice(tmp_path, capsys):
    row = text_row()
    answers = [None, {"text": "Section 1. The rate is 4.4%.", "complete": True}]
    path = sel.write_bill_text(row, tmp_path, NOW, fetch=lambda url: answers.pop(0), wait=0)
    assert path == tmp_path / "5.txt" and answers == []
    calls = []
    assert sel.write_bill_text(row, tmp_path / "none", NOW, fetch=lambda url: calls.append(url), wait=0) is None
    assert len(calls) == sel.TEXT_TRIES
    assert "couldn't read the bill text" in capsys.readouterr().out
    assert not (tmp_path / "none").exists()


def test_no_url_means_no_fetch_and_no_text(tmp_path):
    row = text_row(bill_text_url=None)
    assert sel.write_bill_text(row, tmp_path, NOW, fetch=lambda url: pytest.fail("fetched")) is None
    assert list(tmp_path.iterdir()) == []


def test_the_text_is_read_whole(monkeypatch):
    calls = []
    monkeypatch.setattr(sel, "fetch_bill_text", lambda url, **kw: calls.append((url, kw)))
    sel._read_whole_text("https://x")
    assert calls == [("https://x", {"max_pdf_chars": None})]


# Item 2: a failed run that left its research row in review is retried.

ORPHAN = {"auto_encode_status": "failed", "auto_encode_attempts": 1,
          "auto_encode_attempted_at": (NOW - timedelta(days=8)).isoformat()}


def test_an_orphaned_research_row_is_retried():
    row = bill(1, number="HB 12", **ORPHAN)
    assert sel.why_skipped(row, {}, {"ga-hb12-2027": "in_review"}, set(), NOW) is None
    # Matched by the bill_id the row names, too.
    assert sel.why_skipped(row, {1: "in_review"}, {}, set(), NOW) is None


def test_an_orphaned_row_follows_the_retry_rules():
    recent = bill(1, number="HB 12", **{**ORPHAN, "auto_encode_attempted_at": (NOW - timedelta(days=2)).isoformat()})
    assert sel.why_skipped(recent, {}, {"ga-hb12-2027": "in_review"}, set(), NOW) == "failed recently"
    spent = bill(1, number="HB 12", **{**ORPHAN, "auto_encode_attempts": 2})
    assert (
        sel.why_skipped(spent, {}, {"ga-hb12-2027": "in_review"}, set(), NOW)
        == "orphaned in review, failed too often"
    )


@pytest.mark.parametrize(
    "extra, research_status, branches",
    [
        (ORPHAN, "published", set()),  # merged: published, not orphaned
        (ORPHAN, "in_review", {"bill/ga-hb12-2027"}),  # its review PR is open
        ({}, "in_review", set()),  # a row a person made by hand
        ({**ORPHAN, "auto_encode_status": "pr_opened"}, "in_review", set()),
    ],
)
def test_other_research_rows_still_count_as_encoded(extra, research_status, branches):
    row = bill(1, number="HB 12", **extra)
    assert sel.why_skipped(row, {}, {"ga-hb12-2027": research_status}, branches, NOW) == "already encoded"


def test_read_research_maps_rows_to_their_status():
    db = FakeDB({"research": [
        {"id": "ga-hb12-2027", "legiscan_bill_id": 9, "status": "in_review"},
        {"id": "ut-sb60", "legiscan_bill_id": None, "status": "published"},
    ]})
    assert sel.read_research(db) == (
        {9: "in_review"},
        {"ga-hb12-2027": "in_review", "ut-sb60": "published"},
    )


# Item 5: dead and vetoed bills are not picked by the queue.

@pytest.mark.parametrize("status", ["Vetoed", "Dead/Withdrawn", "Failed", " vetoed "])
def test_dead_or_vetoed_bills_are_skipped(status):
    row = bill(1, status=status)
    assert sel.why_skipped(row, {}, {}, set(), NOW) == "dead or vetoed"
    assert picks([row, bill(2, status="Passed One Chamber")]) == [2]
    # A manual run on one named bill may still pick it.
    assert sel.why_skipped(row, {}, {}, set(), NOW, strict=False) is None


# Smaller items.

@pytest.mark.parametrize(
    "error",
    [
        MISSING_COLUMN,
        "{'code': '42703', 'message': 'column processed_bills.triage_version does not exist'}",
        "column auto_encode_attempts does not exist",
    ],
)
def test_missing_columns_are_reported_as_missing_migrations(error):
    with pytest.raises(sel.MissingColumns):
        sel.read_rows(FakeDB({"processed_bills": []}, error=error))


@pytest.mark.parametrize(
    "error",
    ["{'code': 'PGRST301', 'message': 'JWT expired'}", "{'code': 'PGRST116', 'message': 'no rows'}"],
)
def test_other_errors_are_not_reported_as_missing_migrations(error):
    with pytest.raises(Exception, match=error.split("'")[3]) as raised:
        sel.read_rows(FakeDB({"processed_bills": []}, error=error))
    assert not isinstance(raised.value, sel.MissingColumns)


def test_the_review_pr_check_ignores_leading_zeros():
    padded = bill(1, number="SB00078")
    assert sel.why_skipped(padded, {}, {}, {"bill/ga-sb78-2027"}, NOW) == "review PR open"
    plain = bill(2, number="SB 78")
    assert sel.why_skipped(plain, {}, {}, {"bill/ga-sb0078-2027"}, NOW) == "review PR open"
    assert sel.why_skipped(plain, {}, {}, {"bill/ga-sb780-2027"}, NOW) is None


def test_companions_count_toward_the_priority():
    signals = {"breadth": "targeted", "fiscal_size": "medium", "stage_points": 6}
    title = "An act relating to the earned income tax credit"
    house = {**bill(1, number="HB 5"), "title": title, "status": "Introduced", "priority_signals": signals}
    senate = {**bill(2, number="SB 7"), "title": title, "status": "Introduced", "priority_signals": signals}
    alone = {**bill(3, number="HB 9"), "title": "Another title entirely, long enough", "status": "Introduced",
             "priority_signals": signals}
    rows = sel.read_rows(FakeDB({"processed_bills": [house, senate, alone]}))
    assert [b["priority_score"] for b in rows] == [51, 51, 46]


def test_not_run_records_nothing(tmp_path, monkeypatch):
    path = tmp_path / "result.json"
    path.write_text(json.dumps({"outcome": "not_run"}))
    db = FakeDB({"processed_bills": [{"auto_encode_attempts": 1}]})
    assert sel.record(db, 7, str(path), "https://run", NOW) == "not_run"
    assert db.updates == []
    assert sel.main(["--record", "--bill-id", "7", "--outcome-file", str(path)], supabase=db) == 0
    assert db.updates == []


def test_ready_means_the_publish_did_not_finish(tmp_path):
    path = tmp_path / "result.json"
    path.write_text(json.dumps({"outcome": "ready"}))
    db = FakeDB({"processed_bills": [{"auto_encode_attempts": 0}]})
    assert sel.record(db, 7, str(path), "", NOW) == "failed"
    assert db.updates[0]["auto_encode_attempts"] == 1


def test_the_record_step_reads_the_publish_result_by_default():
    assert sel.DEFAULT_OUTCOME_FILE == "encode-out/result.json"


# Copies of one bill: LegiScan and Open States each inserted it, under
# different bill_ids, spellings and session names but one research ID.


def copies(**second_extra):
    legiscan = bill(1, state="NJ", number="A1185", session="2026-2027 Regular Session",
                    score=88, priority=76)
    open_states = bill(2, state="NJ", number="A 1185", session="222", score=85, priority=71,
                       **second_extra)
    return legiscan, open_states


def reasons(rows, encoded_rids=(), branches=()):
    ranked = sel.queue(rows, {}, rows_by_status(encoded_rids), set(branches), NOW)
    return {b["bill_id"]: reason for b, reason in ranked}


def test_copies_of_one_bill_are_picked_once():
    legiscan, open_states = copies()
    assert picks([open_states, legiscan, bill(3, priority=60)]) == [1, 3]
    assert reasons([legiscan, open_states]) == {1: None, 2: sel.SAME_BILL}


@pytest.mark.parametrize(
    "history, reason",
    [
        ({"auto_encode_status": "pr_opened"}, "already pr_opened"),
        ({"auto_encode_status": "structural"}, "already structural"),
        (
            {"auto_encode_status": "failed", "auto_encode_attempts": 1,
             "auto_encode_attempted_at": (NOW - timedelta(days=2)).isoformat()},
            "failed recently",
        ),
        (
            {"auto_encode_status": "failed", "auto_encode_attempts": 2,
             "auto_encode_attempted_at": (NOW - timedelta(days=30)).isoformat()},
            "failed too often",
        ),
    ],
)
def test_one_copy_s_history_holds_back_the_other(history, reason):
    legiscan, open_states = copies(**history)
    assert reasons([legiscan, open_states]) == {1: reason, 2: reason}


def test_copies_share_their_attempts():
    failed_once = {"auto_encode_status": "failed", "auto_encode_attempts": 1,
                   "auto_encode_attempted_at": (NOW - timedelta(days=30)).isoformat()}
    legiscan, open_states = copies(**failed_once)
    # One failure between them: the bill is retried once, through either copy.
    assert picks([legiscan, open_states]) == [1]
    # A failure on each copy is two for the bill.
    legiscan.update(failed_once)
    assert reasons([legiscan, open_states]) == {1: "failed too often", 2: "failed too often"}


def test_the_latest_attempt_of_any_copy_counts():
    legiscan, open_states = copies(
        auto_encode_status="failed", auto_encode_attempts=1,
        auto_encode_attempted_at=(NOW - timedelta(days=2)).isoformat(),
    )
    legiscan.update(auto_encode_status="failed", auto_encode_attempts=0,
                    auto_encode_attempted_at=(NOW - timedelta(days=30)).isoformat())
    assert reasons([legiscan, open_states])[1] == "failed recently"


def test_an_orphaned_bill_with_copies_is_retried_once():
    legiscan, open_states = copies(**ORPHAN)
    assert reasons([legiscan, open_states], encoded_rids={"nj-a1185": "in_review"}) == {
        1: None, 2: sel.SAME_BILL,
    }
    # A research row a person made (no copy's run failed) still counts.
    legiscan, open_states = copies()
    assert reasons([legiscan, open_states], encoded_rids={"nj-a1185": "in_review"}) == {
        1: "already encoded", 2: "already encoded",
    }


def test_a_copy_that_does_not_qualify_on_its_own_leaves_the_bill_to_the_other():
    # The higher-ranked copy has no v2 score yet; the other copy has one.
    legiscan, open_states = copies()
    legiscan["triage_version"] = None
    assert picks([legiscan, open_states]) == [2]
    assert reasons([legiscan, open_states]) == {1: "not scored by triage v2", 2: None}


def test_bills_that_only_look_alike_are_not_copies():
    # Same number, different research IDs: a 2026 bill and a 2027 one.
    old, new = bill(1, number="HB 12", session="2025_26"), bill(2, number="HB 12")
    assert sel.bill_key(old) != sel.bill_key(new)
    assert picks([old, new], cap=3) == [2]  # the 2025-26 one for its session, not as a copy
    assert reasons([old, new])[1] == "session ended before 2027"


def test_a_named_bill_with_copies_is_one_bill():
    legiscan, open_states = copies()
    assert sel.match_bill([legiscan, open_states, bill(3)], "NJ A 1185") == [legiscan, open_states]
    assert sel.match_bill([legiscan, open_states], "NJ A1185 2027") == [legiscan, open_states]
    assert sel.pick([legiscan, open_states], set(), set(), set(), NOW, 3, strict=False) == [legiscan]


def test_main_counts_the_copies_it_leaves_out(monkeypatch, tmp_path, capsys):
    legiscan, open_states = copies()
    code, output = run_main(monkeypatch, tmp_path, [legiscan, open_states], (), (), "--github-output")
    assert code == 0
    matrix = json.loads(output.split("matrix=")[1].split("\n")[0])
    assert [(e["bill_id"], e["research_id"]) for e in matrix] == [(1, "nj-a1185")]
    assert f"skipped, {sel.SAME_BILL}: 1" in capsys.readouterr().out
