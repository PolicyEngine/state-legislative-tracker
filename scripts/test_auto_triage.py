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
from datetime import date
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
        self.db.__dict__.setdefault("server_filters", []).append(("gt", k, v))
        return self

    def is_(self, k, v):
        self.db.__dict__.setdefault("server_filters", []).append(("is", k, v))
        return self

    def order(self, *a, **k):
        return self

    def range(self, start, end):
        self.window = (start, end)
        return self

    def update(self, data):
        self.db.updates.append(data)
        self.updating = data
        return self

    def execute(self):
        if any(c in self.cols for c in self.db.missing):
            raise Exception("{'code': 'PGRST204', 'message': 'column does not exist'}")
        if getattr(self, "updating", None) is not None:
            self.db.update_filters.append(dict(self.filters))
            return types.SimpleNamespace(data=[])
        self.db.selects.append(self.cols)
        rows = self.db.rows.get(self.table, [])
        if getattr(self, "window", None):
            start, end = self.window
            rows = rows[start : end + 1]
        return types.SimpleNamespace(data=rows)


# The columns migrations 011 and 009 add, as the selects name them.
COLUMNS_011 = ("bill_text_sha256", "priority_signals", "priority_score")
COLUMNS_009 = ("sponsors", "bill_text_url")


class FakeDB:
    """missing: column names whose select fails, as before a migration."""

    def __init__(self, rows, missing=()):
        self.rows, self.missing, self.updates = rows, tuple(missing), []
        self.selects, self.update_filters = [], []

    def table(self, name):
        return Query(self, name)


@pytest.fixture(autouse=True)
def _fresh_warnings(monkeypatch):
    monkeypatch.setattr(auto_triage, "_warned", set())


def test_select_falls_back_before_migrations(capsys):
    db = FakeDB({"processed_bills": BILLS, "research": []}, missing=COLUMNS_011 + COLUMNS_009)
    bills = auto_triage.fetch_unscored_bills(db, state="GA")
    assert [b["bill_id"] for b in bills] == [2, 3]
    out = capsys.readouterr().out
    assert "migration 009" in out and "titles and summaries only" in out
    assert "migration 011" in out


def test_select_keeps_the_009_columns_when_only_011_is_missing(capsys):
    db = FakeDB({"processed_bills": BILLS, "research": []}, missing=COLUMNS_011)
    auto_triage.fetch_unscored_bills(db)
    auto_triage.fetch_unscored_bills(db)
    bill_selects = [c for c in db.selects if "matched_query" in c]
    assert bill_selects and all("sponsors, bill_text_url" in c for c in bill_selects)
    out = capsys.readouterr().out
    assert out.count("migration 011") == 1  # warned once, by name
    assert "migration 009" not in out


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
    body, *_ = auto_triage.build_issue_body(FakeDB({"processed_bills": rows, "research": []}, missing=COLUMNS_011), "GA")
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


def v1_bill(bill_id, state, session, score, number=None):
    return {
        "bill_id": bill_id,
        "state": state,
        "bill_number": number or f"HB {bill_id}",
        "session_name": session,
        "confidence_score": score,
        "title": "Income tax",
    }


def test_rescore_v1_takes_state_bills_in_sessions_running_into_2027():
    rows = [
        v1_bill(1, "VA", "2027", 95, "SB 710"),  # 2026-2027 term
        v1_bill(2, "NJ", "2026-2027 Regular Session", 85),
        v1_bill(3, "MT", "2027", 88, "LC 4"),
        v1_bill(4, "GA", "2025_26", 92),  # ended in 2026
        v1_bill(5, "US", "119th Congress", 90),  # federal
        v1_bill(6, "NY", "2025-2026", 88),
        v1_bill(7, "MO", "2027", 70),
        v1_bill(8, "VA", "2027", 82, "HB 979"),  # already analyzed
    ]
    research = [{"id": "va-hb979", "legiscan_bill_id": None}]
    db = FakeDB({"processed_bills": rows, "research": research})
    bills = auto_triage.fetch_v1_scored_bills(db)
    assert [b["bill_id"] for b in bills] == [1, 3, 2, 7]  # highest v1 score first
    # Only v1 scores: scored, no triage_version, not skipped.
    assert ("gt", "confidence_score", 0) in db.server_filters
    assert ("is", "triage_version", "null") in db.server_filters
    assert ("is", "skipped_reason", "null") in db.server_filters
    limited = auto_triage.fetch_v1_scored_bills(db, limit=2)
    assert [b["bill_id"] for b in limited] == [1, 3]
    nj = auto_triage.fetch_v1_scored_bills(db, state="NJ")
    assert [b["bill_id"] for b in nj] == [2]


def test_main_rescore_v1_scores_the_v1_bills(monkeypatch, tmp_path):
    rows = [v1_bill(1, "VA", "2027", 95, "SB 710"), v1_bill(2, "GA", "2025_26", 92)]
    db = FakeDB({"processed_bills": rows, "research": []})
    scored = []

    def triage(client, bill, index, text, others):
        scored.append(bill["bill_id"])
        return fake_result(bill)

    monkeypatch.setattr(auto_triage, "create_client", lambda url, key: db)
    monkeypatch.setattr(auto_triage, "Anthropic", lambda api_key: None)
    monkeypatch.setattr(auto_triage, "parameter_index", lambda state: [])
    monkeypatch.setattr(auto_triage, "triage_bill", triage)
    for var in ("SUPABASE_URL", "SUPABASE_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.setenv(var, "x")
    out = tmp_path / "p.json"
    argv = ["auto_triage.py", "--rescore-v1", "--no-text", "--propose", str(out)]
    monkeypatch.setattr(sys, "argv", argv)
    assert auto_triage.main() == 0
    assert scored == [1]
    assert [p["bill"]["bill_id"] for p in json.loads(out.read_text())] == [1]


def test_rescore_v1_is_documented():
    assert "--rescore-v1" in (auto_triage.__doc__ or "")


def stored_signals(**overrides):
    return {
        "stage_points": 6, "sponsors": 1, "bipartisan": False, "companion": None,
        "breadth": "targeted", "fiscal_size": "medium", "text_url": None, **overrides,
    }


def test_issue_body_uses_the_current_stage():
    # Scored at introduction (targeted 25 + medium 15 + 6 = 46: hold); it
    # has since passed a chamber (16): 56, in the review band.
    rows = [
        {"bill_id": 1, "state": "GA", "bill_number": "HB 1", "title": "a", "confidence_score": 70,
         "priority_score": 46, "priority_signals": stored_signals(), "status": "Passed One Chamber",
         "reform_type": "structural", "legiscan_url": "u"},
    ]
    body, high, med, low = auto_triage.build_issue_body(FakeDB({"processed_bills": rows, "research": []}), "GA")
    assert (high, med, low) == (0, 1, 0)
    assert "| HB 1 | 70 | 56 |" in body


def test_issue_body_gives_the_earlier_bill_its_companion_points():
    # HB 10 was scored alone in an earlier run (no companion); SB 5 arrived
    # in a later run. Both now carry the companion points.
    title = "Income tax; reduce the flat rate to four percent"
    rows = [
        {"bill_id": 1, "state": "GA", "bill_number": "HB 10", "session_name": "2027_28", "title": title,
         "confidence_score": 70, "priority_score": 46, "priority_signals": stored_signals(),
         "status": "Introduced", "reform_type": "structural", "legiscan_url": "u"},
        {"bill_id": 2, "state": "GA", "bill_number": "SB 5", "session_name": "2027_28", "title": title,
         "confidence_score": 70, "priority_score": 51, "priority_signals": stored_signals(companion="HB 10"),
         "status": "Introduced", "reform_type": "structural", "legiscan_url": "u"},
    ]
    body, high, med, low = auto_triage.build_issue_body(FakeDB({"processed_bills": rows, "research": []}), "GA")
    assert "| HB 10 | 70 | 51 |" in body and "| SB 5 | 70 | 51 |" in body
    assert (high, med, low) == (0, 2, 0)


def test_score_bills_finds_a_companion_from_an_earlier_run(monkeypatch):
    title = "Income tax; reduce the flat rate to four percent"
    earlier = {"bill_id": 1, "state": "GA", "bill_number": "HB 10", "session_name": "2027_28", "title": title}
    later = {"bill_id": 2, "state": "GA", "bill_number": "SB 5", "session_name": "2027_28", "title": title,
             "status": "Introduced", "sponsors": [], "bill_text_url": None}
    reply = {"modelability": 70, "reform_type": "structural", "candidate_parameters": [],
             "breadth": "targeted", "fiscal_size": "medium", "reasoning": "r"}
    monkeypatch.setattr(auto_triage, "parameter_index", lambda state: [])
    monkeypatch.setattr(triage_core, "call_model", lambda client, index, prompt: (reply, "m"))
    quiet = {"read_text": False, "log": lambda *a, **k: None}
    (_, alone), = auto_triage.score_bills(None, [later], **quiet)[0]
    assert alone["priority_signals"]["companion"] is None
    (_, pooled), = auto_triage.score_bills(None, [later], pool={"GA": [earlier, dict(later)]}, **quiet)[0]
    assert pooled["priority_signals"]["companion"] == "HB 10"
    assert pooled["priority_score"] == alone["priority_score"] + 5


def test_main_passes_every_processed_bill_in_the_state(monkeypatch, tmp_path):
    db = FakeDB({"processed_bills": BILLS, "research": []})
    seen = {}

    def triage(client, bill, index, text, others):
        seen[bill["bill_id"]] = sorted(o["bill_id"] for o in others)
        return fake_result(bill)

    monkeypatch.setattr(auto_triage, "create_client", lambda url, key: db)
    monkeypatch.setattr(auto_triage, "Anthropic", lambda api_key: None)
    monkeypatch.setattr(auto_triage, "parameter_index", lambda state: [])
    monkeypatch.setattr(auto_triage, "triage_bill", triage)
    for var in ("SUPABASE_URL", "SUPABASE_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.setenv(var, "x")
    monkeypatch.setattr(sys, "argv", ["auto_triage.py", "--limit", "1", "--no-text", "--propose", str(tmp_path / "p.json")])
    assert auto_triage.main() == 0
    # One bill scored, but the companion pool is the state's processed bills.
    (pool,) = seen.values()
    assert len(pool) > 1
    assert any("bill_id, state, bill_number, session_name, title" == c for c in db.selects)


def retriage_rows():
    def row(i, url, scored_on, sha="old", priority=50):
        return {"bill_id": i, "state": "GA", "bill_number": f"HB {i}", "title": "t",
                "confidence_score": 70, "priority_score": priority, "bill_text_url": url,
                "bill_text_sha256": sha,
                "priority_signals": None if scored_on is False else stored_signals(text_url=scored_on)}
    return [
        row(1, "https://ga.gov/hb1/v2.pdf", "https://ga.gov/hb1/v1.pdf", priority=40),  # new version
        row(2, "https://ga.gov/hb2/v1.pdf", "https://ga.gov/hb2/v1.pdf"),               # same link
        row(3, "https://ga.gov/hb3/v1.pdf", None, priority=90),                          # had no link
        row(4, "https://ga.gov/hb4/v1.pdf", False),                                      # v1 score
        row(5, "https://ga.gov/hb5/v2.pdf", "https://ga.gov/hb5/v1.pdf", sha="same"),    # same text
        row(6, None, "https://ga.gov/hb6/v1.pdf"),                                       # no link now
    ]


def test_retriage_compares_links_before_fetching(monkeypatch):
    fetched = []

    def fetch(url, session=None):
        fetched.append(url)
        return {"text": url, "sha256": "same" if "hb5" in url else "new", "source": "bill_text"}

    monkeypatch.setattr(auto_triage, "fetch_bill_text", fetch)
    db = FakeDB({"processed_bills": retriage_rows(), "research": []})
    changed, moved, failed = auto_triage.fetch_changed_bills(db)
    # Only changed links are read, highest priority first.
    assert fetched == ["https://ga.gov/hb3/v1.pdf", "https://ga.gov/hb5/v2.pdf", "https://ga.gov/hb1/v2.pdf"]
    assert [b["bill_id"] for b, _ in changed] == [3, 1]
    assert [b["bill_id"] for b in moved] == [5]
    # The fetch cap holds however many links changed.
    fetched.clear()
    changed, moved, failed = auto_triage.fetch_changed_bills(db, max_fetches=1)
    assert fetched == ["https://ga.gov/hb3/v1.pdf"]


def test_retriage_records_a_new_link_to_the_same_text(monkeypatch):
    db = FakeDB({"processed_bills": retriage_rows(), "research": []})
    monkeypatch.setattr(auto_triage, "create_client", lambda url, key: db)
    monkeypatch.setattr(auto_triage, "Anthropic", lambda api_key: None)
    monkeypatch.setattr(auto_triage, "fetch_changed_bills", lambda supabase, max_fetches, state: ([], [retriage_rows()[4]], []))
    for var in ("SUPABASE_URL", "SUPABASE_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.setenv(var, "x")
    monkeypatch.setattr(sys, "argv", ["auto_triage.py", "--retriage-changed", "--dry-run"])
    assert auto_triage.main() == 0
    assert db.updates == []
    monkeypatch.setattr(sys, "argv", ["auto_triage.py", "--retriage-changed"])
    assert auto_triage.main() == 0
    (update,) = db.updates
    assert update["priority_signals"]["text_url"] == "https://ga.gov/hb5/v2.pdf"
    assert update["priority_signals"]["breadth"] == "targeted"
    assert db.update_filters == [{"bill_id": 5}]



@pytest.fixture
def clock(monkeypatch):
    """The date auto_triage takes as today; set clock["today"] to move it."""
    now = {"today": date(2026, 12, 4)}
    monkeypatch.setattr(auto_triage, "today_utc", lambda: now["today"])
    return now


def apply_updates(db):
    """Write the recorded priority_signals updates back to the rows, as the
    database would between runs."""
    by_id = {r["bill_id"]: r for r in db.rows["processed_bills"]}
    for data, where in zip(db.updates, db.update_filters):
        by_id[where["bill_id"]].update(data)
    db.updates.clear()
    db.update_filters.clear()


def test_a_text_that_cannot_be_read_stops_holding_a_retriage_slot(monkeypatch, clock):
    # 40 bills with a new link, the first 30 by priority unreadable (a PDF
    # over the cap, a page with no bill text). Each failed link is tried on
    # RETRIAGE_FETCH_TRIES runs, then skipped, so the other 10 get read.
    def row(i, readable):
        return {"bill_id": i, "state": "GA", "bill_number": f"HB {i}", "title": "t",
                "confidence_score": 70, "priority_score": 100 - i,
                "bill_text_url": f"https://ga.gov/{'ok' if readable else 'bad'}{i}/v2.pdf",
                "bill_text_sha256": "old",
                "priority_signals": stored_signals(text_url=f"https://ga.gov/{i}/v1.pdf")}

    db = FakeDB({"processed_bills": [row(i, readable=i >= 30) for i in range(40)], "research": []})
    fetched = []

    def fetch(url, session=None):
        fetched.append(url)
        return None if "/bad" in url else {"text": url, "sha256": "new", "source": "bill_text"}

    monkeypatch.setattr(auto_triage, "fetch_bill_text", fetch)
    reads = []
    for _ in range(3):
        fetched.clear()
        changed, moved, failed = auto_triage.fetch_changed_bills(db, max_fetches=30)
        for bill in failed:
            auto_triage.record_fetch_failure(db, bill)
        apply_updates(db)
        reads.append((len(fetched), len(changed), len(failed)))
    assert auto_triage.RETRIAGE_FETCH_TRIES == 2
    # Runs 1 and 2 retry the 30 unreadable links; run 3 reads the other 10.
    assert reads == [(30, 0, 30), (30, 0, 30), (10, 10, 0)]
    first = db.rows["processed_bills"][0]["priority_signals"]
    assert first["text_fetch_failed"] == {
        "url": "https://ga.gov/bad0/v2.pdf",
        "tries": 2,
        "last_try": "2026-12-04",
    }
    # The score's own link is kept.
    assert first["text_url"] == "https://ga.gov/0/v1.pdf"

    # A later version of a skipped bill is tried again.
    db.rows["processed_bills"][0]["bill_text_url"] = "https://ga.gov/ok0/v3.pdf"
    fetched.clear()
    changed, _, _ = auto_triage.fetch_changed_bills(db, max_fetches=30)
    assert [b["bill_id"] for b, _ in changed][0] == 0


def test_a_skipped_link_is_tried_again_a_week_after_its_last_failed_try(
    monkeypatch, clock, capsys
):
    # A legislature site that is down on the first two daily runs: the link
    # is skipped, then tried once RETRIAGE_RETRY_DAYS days after the last
    # failed try. A retry that fails starts the wait over; one that reads
    # the text rescores the bill.
    db = FakeDB({"processed_bills": retriage_rows()[:1], "research": []})
    site = {"up": False}

    def fetch(url, session=None):
        if not site["up"]:
            return None
        return {"text": url, "sha256": "new", "source": "bill_text"}

    monkeypatch.setattr(auto_triage, "fetch_bill_text", fetch)
    logs = {}

    def run(day):
        clock["today"] = date(2026, 12, day)
        site["up"] = day >= 16
        changed, _, failed = auto_triage.fetch_changed_bills(db)
        for bill in failed:
            auto_triage.record_fetch_failure(db, bill)
        apply_updates(db)
        logs[day] = capsys.readouterr().out
        return len(changed), len(failed)

    assert auto_triage.RETRIAGE_RETRY_DAYS == 7
    days = (1, 2, 3, 8, 9, 10, 15, 16)
    # (rescored, failed) on each run: tried on days 1 and 2, skipped until
    # day 9 (a week after day 2), skipped again until day 16.
    expected = [(0, 1), (0, 1), (0, 0), (0, 0), (0, 1), (0, 0), (0, 0), (1, 0)]
    assert [run(day) for day in days] == expected
    failed = db.rows["processed_bills"][0]["priority_signals"]["text_fetch_failed"]
    assert failed == {
        "url": "https://ga.gov/hb1/v2.pdf",
        "tries": 3,
        "last_try": "2026-12-09",
    }
    # The log counts the skipped bill on each run that leaves it out.
    skipped = "1 bills with a new text link are skipped"
    assert [day for day in days if skipped in logs[day]] == [3, 8, 10, 15]


def test_a_failed_read_recorded_without_a_date_is_tried_again(clock):
    # Records from before the date was stored hold {url, tries} only. The
    # link is tried on the next run (a failure then records the date), not
    # skipped for good. A date that cannot be read counts as none.
    rows = retriage_rows()[:1]
    failed = {"url": rows[0]["bill_text_url"], "tries": 2}
    rows[0]["priority_signals"]["text_fetch_failed"] = failed
    for last_try in (None, "not a date", "12/04/2026"):
        if last_try is not None:
            failed["last_try"] = last_try
        candidates, waiting = auto_triage.retriage_candidates(rows, set(), set())
        assert [b["bill_id"] for b in candidates] == [1] and waiting == 0
    # A dated record waits; a link tried on fewer runs than
    # RETRIAGE_FETCH_TRIES does not, whatever its date.
    failed["last_try"] = "2026-12-04"
    assert auto_triage.retriage_candidates(rows, set(), set()) == ([], 1)
    failed["tries"] = 1
    candidates, waiting = auto_triage.retriage_candidates(rows, set(), set())
    assert [b["bill_id"] for b in candidates] == [1] and waiting == 0


def test_retriage_records_failed_reads_except_in_a_dry_run(monkeypatch, clock):
    db = FakeDB({"processed_bills": retriage_rows(), "research": []})
    monkeypatch.setattr(auto_triage, "create_client", lambda url, key: db)
    monkeypatch.setattr(auto_triage, "Anthropic", lambda api_key: None)
    bill = retriage_rows()[0]
    monkeypatch.setattr(auto_triage, "fetch_changed_bills", lambda supabase, max_fetches, state: ([], [], [bill]))
    for var in ("SUPABASE_URL", "SUPABASE_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.setenv(var, "x")
    monkeypatch.setattr(sys, "argv", ["auto_triage.py", "--retriage-changed", "--dry-run"])
    assert auto_triage.main() == 0
    assert db.updates == []
    monkeypatch.setattr(sys, "argv", ["auto_triage.py", "--retriage-changed"])
    assert auto_triage.main() == 0
    (update,) = db.updates
    assert update["priority_signals"]["text_fetch_failed"] == {
        "url": "https://ga.gov/hb1/v2.pdf",
        "tries": 1,
        "last_try": "2026-12-04",
    }
    assert update["priority_signals"]["text_url"] == "https://ga.gov/hb1/v1.pdf"


def test_a_new_link_to_the_same_text_clears_a_failed_read():
    signals = stored_signals(text_url="https://ga.gov/hb5/v1.pdf",
                             text_fetch_failed={"url": "https://ga.gov/hb5/v2.pdf", "tries": 1})
    db = FakeDB({"processed_bills": [], "research": []})
    auto_triage.record_text_url(db, {"bill_id": 5, "bill_text_url": "https://ga.gov/hb5/v2.pdf",
                                     "priority_signals": signals})
    (update,) = db.updates
    assert "text_fetch_failed" not in update["priority_signals"]
    assert update["priority_signals"]["text_url"] == "https://ga.gov/hb5/v2.pdf"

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

