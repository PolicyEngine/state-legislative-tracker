"""Tests for scripts/report_on_publish.py: which bills get a report made, for
which years, and what the summary says.

    uv run --with pytest --with supabase --with requests pytest scripts/test_report_on_publish.py
"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import report_on_publish as rp  # noqa: E402


@pytest.fixture(autouse=True)
def no_env(monkeypatch):
    monkeypatch.setattr(rp, "load_env", lambda: None)
    monkeypatch.delenv("TRACKER_REPORT_API", raising=False)


class Query:
    def __init__(self, rows):
        self.rows = rows
        self.id = None

    def select(self, columns):
        return self

    def eq(self, column, value):
        assert column == "id"
        self.id = value
        return self

    def execute(self):
        return type("Result", (), {"data": [r for r in self.rows if r["id"] == self.id]})()


class DB:
    """research and reform_impacts rows; anything else is refused, so the
    script can't write through its own client."""

    def __init__(self, research=None, impacts=None):
        self.tables = {"research": research or [], "reform_impacts": impacts or []}

    def table(self, name):
        return Query(self.tables[name])


def published(**fields):
    return {"id": "ga-hb12-2027", "status": "published", "app_report_id": None,
            "app_report_url": None, **fields}


def row(notes, revenue=-100_000_000.0, **fields):
    return {
        "id": "ga-hb12-2027",
        "model_notes": notes,
        "budgetary_impact": {"stateRevenueImpact": revenue},
        "policyengine_us_version": "2.226.2",
        "dataset_name": "populace_us_2024_acs_local",
        "dataset_version": "766b7c7",
        **fields,
    }


class Score:
    """score_via_api.main: records argv and writes --output as a --write run
    would."""

    def __init__(self, record=None, code=0, url="https://policyengine.org/us/report/abc"):
        self.calls = []
        self.record = record or {}
        self.code = code
        self.url = url

    def __call__(self, argv):
        self.calls.append(argv)
        if self.code:
            return self.code
        out = Path(argv[argv.index("--output") + 1])
        out.write_text(json.dumps({
            "record": self.record, "app_report_id": "abc", "app_report_url": self.url,
        }))
        return 0


def run(db, score, **kwargs):
    return rp.make_report(db, "ga-hb12-2027", pr="301", score=score, **kwargs)


# Years ------------------------------------------------------------------


def test_a_single_year_row_is_scored_for_its_analysis_year():
    assert rp.year_args({"analysis_year": 2027}) == ["--year", "2027"]


def test_a_multi_year_row_is_scored_first_through_last():
    notes = {"analysis_year": 2028, "impacts_by_year": {"2026": {}, "2027": {}, "2028": {}}}
    assert rp.year_args(notes) == ["--year", "2026", "--multi-year", "--through", "2028"]


def test_a_row_with_one_year_by_year_stays_multi_year():
    # --write without --multi-year would replace model_notes and drop it.
    assert rp.year_args({"impacts_by_year": {"2027": {}}}) == ["--year", "2027", "--multi-year"]


def test_years_stored_out_of_order_are_scored_first_through_last():
    notes = {"impacts_by_year": {"2028": {}, "2026": {}, "2027": {}}}
    assert rp.year_args(notes) == ["--year", "2026", "--multi-year", "--through", "2028"]


def test_a_skipped_year_is_scored_too():
    notes = {"impacts_by_year": {"2027": {}, "2029": {}}}
    assert rp.year_args(notes) == ["--year", "2027", "--multi-year", "--through", "2029"]


def test_notes_stored_as_text_are_read():
    notes = json.dumps({"impacts_by_year": {"2026": {}, "2027": {}}})
    assert rp.year_args(notes) == ["--year", "2026", "--multi-year", "--through", "2027"]


@pytest.mark.parametrize("notes", [None, {}, "", "not json", {"analysis_year": "soon"}])
def test_a_row_with_no_years_gets_the_reforms_first_year(notes):
    assert rp.year_args(notes) == []


# Which bills ------------------------------------------------------------


def test_a_published_bill_without_a_report_gets_one():
    score = Score(record=row({"analysis_year": 2027}, revenue=-90_000_000.0))
    db = DB([published()], [row({"analysis_year": 2027})])
    code, summary = run(db, score)
    assert code == 0
    (argv,) = score.calls
    assert argv[:5] == ["--reform-id", "ga-hb12-2027", "--write", "--year", "2027"]
    assert argv[5] == "--output"
    assert "Made: https://policyengine.org/us/report/abc" in summary


def test_a_bill_with_a_report_keeps_it_and_nothing_is_scored():
    score = Score()
    db = DB(
        [published(app_report_id="1b4e28ba-2fa1-11d2-883f-0016d3cca427",
                   app_report_url="https://policyengine.org/us/report/1b4e28ba")],
        [row({"analysis_year": 2027})],
    )
    code, summary = run(db, score)
    assert code == 0
    assert score.calls == []
    assert "already has its App v3 report" in summary
    assert "https://policyengine.org/us/report/1b4e28ba" in summary


@pytest.mark.parametrize("status", ["in_review", "not_modelable"])
def test_an_unpublished_bill_gets_no_report(status):
    score = Score()
    code, summary = run(DB([published(status=status)], [row({})]), score)
    assert code == 1
    assert score.calls == []
    assert f"`{status}`, not published" in summary


def test_a_missing_bill_gets_no_report():
    score = Score()
    code, summary = run(DB([], []), score)
    assert code == 1 and score.calls == []
    assert "no research row" in summary


def test_a_bill_with_no_stored_row_gets_no_report():
    score = Score()
    code, summary = run(DB([published()], []), score)
    assert code == 1 and score.calls == []
    assert "no reform_impacts row" in summary


def test_nothing_is_scored_while_paused(monkeypatch):
    monkeypatch.setenv("TRACKER_REPORT_API", "paused")
    score = Score()
    code, summary = run(DB([published()], [row({"analysis_year": 2027})]), score)
    assert code == 1 and score.calls == []
    assert "paused" in summary
    assert "gh workflow run publish-bill.yml -f pr=301" in summary


def test_a_mistyped_setting_scores_nothing(monkeypatch):
    monkeypatch.setenv("TRACKER_REPORT_API", "v3")
    score = Score()
    code, _ = run(DB([published()], [row({"analysis_year": 2027})]), score)
    assert code == 1 and score.calls == []


@pytest.mark.parametrize("stop", ["exit", "raise"])
def test_a_run_that_stops_says_how_to_make_the_report(stop):
    if stop == "exit":
        score = Score(code=2)
    else:
        def score(argv):
            raise SystemExit("ga-hb12-2027: no research row or no reform_params in reform_impacts")
    code, summary = run(DB([published()], [row({"impacts_by_year": {"2026": {}, "2027": {}}})]), score)
    assert code == 1
    assert "Not made" in summary
    assert "--year 2026 --multi-year --through 2027" in summary
    assert "gh workflow run publish-bill.yml -f pr=301" in summary


def test_a_run_that_writes_no_output_counts_as_stopped():
    code, summary = run(DB([published()], [row({"analysis_year": 2027})]), lambda argv: 0)
    assert code == 1 and "Not made" in summary


# The summary --------------------------------------------------------------


def by_year(revenues):
    return {
        "analysis_year": max(revenues),
        "impacts_by_year": {
            str(year): {"budgetaryImpact": {"stateRevenueImpact": value}}
            for year, value in revenues.items()
        },
    }


def test_the_summary_sets_each_years_reviewed_revenue_beside_the_reports():
    before = row(by_year({2026: -100_000_000.0, 2027: -200_000_000.0}))
    after = row(by_year({2026: -110_000_000.0, 2027: -200_000_000.0}),
                policyengine_us_version="2.2.3")
    code, summary = run(DB([published()], [before]), Score(record=after))
    assert code == 0
    assert "| 2026 | -$100.0M | -$110.0M | -10.0% |" in summary
    assert "| 2027 | -$200.0M | -$200.0M | +0.0% |" in summary
    assert "Reviewed: policyengine-us 2.226.2" in summary
    assert "App v3 report: policyengine-us 2.2.3" in summary


def test_a_single_year_summary_reads_the_root():
    before = row({"analysis_year": 2027}, revenue=-2_500_000_000.0)
    after = row({"analysis_year": 2027}, revenue=-2_400_000_000.0)
    _, summary = run(DB([published()], [before]), Score(record=after))
    assert "| 2027 | -$2.50B | -$2.40B | +4.0% |" in summary


def test_a_missing_revenue_reads_n_a():
    before = row({"analysis_year": 2027}, revenue=None)
    after = row({"analysis_year": 2027}, revenue=0.0)
    _, summary = run(DB([published()], [before]), Score(record=after))
    assert "| 2027 | n/a | $0 | n/a |" in summary


def test_main_writes_the_summary_and_returns_the_code(tmp_path, capsys):
    db = DB([published()], [row({"analysis_year": 2027})])
    out = tmp_path / "report.md"
    code = rp.main(
        ["--reform-id", "ga-hb12-2027", "--pr", "301", "--summary", str(out)],
        connect=lambda: db,
        score=Score(record=row({"analysis_year": 2027})),
    )
    assert code == 0
    assert out.read_text().startswith("### App v3 report for `ga-hb12-2027`")
    assert "Made:" in capsys.readouterr().out
