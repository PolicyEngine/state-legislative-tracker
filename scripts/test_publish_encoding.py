"""Tests for publish_encoding.py, the auto-encode publish step. No network,
Supabase, git or gh: the Supabase client and the command runner are fakes.

    uv run --with pytest --with pyyaml --with requests pytest scripts/test_publish_encoding.py
"""

import copy
import importlib
import json
import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import publish_encoding as pe  # noqa: E402

RID = "ga-hb12-2027"
BILL_ID = 1234
DESCRIPTIONS = Path(__file__).parent.parent / "src" / "data" / "analysisDescriptions.js"
REFORM = {"gov.states.ga.tax.income.rate": {"2027-01-01.2100-12-31": 0.045}}
PROVISIONS = [
    {
        "label": "Georgia income tax rate",
        "baseline": "5.19%",
        "reform": "4.5%",
        "explanation": "Cuts the flat rate.",
        "parameter": "gov.states.ga.tax.income.rate",
        "bill_section": "Section 1",
        "extra": "dropped",
    }
]
RECORD = {
    "bill_id": BILL_ID,
    "state": "GA",
    "bill_number": "HB 12",
    "session_name": "2027_28",
    "title": "Income tax rate",
    "official_url": "https://openstates.org/ga/bills/2027_28/HB12/",
    "bill_text_url": "https://legis.ga.gov/hb12.pdf",
    "sponsors": [{"name": "A. Sponsor", "party": "Republican"}],
    "introduced_date": "2027-01-12",
    "confidence_score": 88,
    "priority_score": 56,
    "candidate_parameters": ["gov.states.ga.tax.income.rate", "not a path; rm -rf"],
}


def analysis(year, **overrides):
    record = {
        "id": RID,
        "computed": True,
        "computed_at": f"{year}-01-20T00:00:00+00:00",
        "budgetary_impact": {"stateRevenueImpact": -100.0 * year},
        "poverty_impact": {"baselineRate": 0.1, "reformRate": 0.09},
        "child_poverty_impact": {"baselineRate": 0.12, "reformRate": 0.11},
        "winners_losers": {"gainMore5Pct": 0.1},
        "decile_impact": {"relative": {"1": 0.01}},
        "district_impacts": {"GA-1": {"avgBenefit": year}},
        "reform_params": REFORM,
        "baseline_params": {"gov.states.ga.tax.income.rate": {"value": 0.0519, "year": year}},
        "model_notes": {"analysis_year": year, "district_congress": 120, "district_dataset_revision": f"rev{year}"},
        "policyengine_us_version": f"2.{year}.0",
        "dataset_name": "microcosm-us-2024-local",
        "dataset_version": "populace-us-2024-acs-local-abc",
    }
    record.update(overrides)
    return {"reform_impacts": record}


def write_run(out, outcome=None, years=(2027,), research=None, reform=None, pr="## Bill review\n\nBody.\n",
              marker="success"):
    out.mkdir(parents=True, exist_ok=True)
    if marker is not None:
        (out / "encode-step.txt").write_text(marker + "\n")
    files = {
        "outcome.json": {"outcome": "ready", "difference_pct": 12.4, "reason": ""} if outcome is None else outcome,
        "research.json": research if research is not None else {
            "title": "Georgia HB 12: income tax rate cut",
            "description": 'Cuts Georgia\'s rate to 4.5%, a "flat" cut.',
            "url": "https://www.legis.ga.gov/legislation/12345",
            "key_findings": ["Fiscal note: -$1.2B — https://example.org/note"],
            "status": "published",
            "id": "some-other-id",
        },
        "reform.json": reform if reform is not None else {"reform_params": REFORM, "provisions": PROVISIONS},
    }
    for name, value in files.items():
        if value is not None:
            (out / name).write_text(value if isinstance(value, str) else json.dumps(value))
    for year in years:
        (out / f"analysis-{year}.json").write_text(json.dumps(analysis(year)))
    if pr is not None:
        (out / "pr.md").write_text(pr)


class FakeRun:
    """Records each command; answers gh pr list and gh pr create."""

    def __init__(self, open_prs="[]", fail=None):
        self.calls, self.open_prs, self.fail = [], open_prs, fail

    def __call__(self, cmd):
        self.calls.append(list(cmd))
        if self.fail and cmd[:2] == self.fail:
            import subprocess

            raise subprocess.CalledProcessError(1, cmd, stderr="boom")
        if cmd[:3] == ["gh", "pr", "list"]:
            return types.SimpleNamespace(stdout=self.open_prs)
        if cmd[:3] == ["gh", "pr", "create"]:
            return types.SimpleNamespace(stdout="https://github.com/PolicyEngine/state-legislative-tracker/pull/321\n")
        return types.SimpleNamespace(stdout="")


class FakeSupabase:
    def __init__(self, stored=None):
        self.stored, self.upserts = stored, []

    def table(self, name):
        client = self

        class Query:
            def select(self, cols):
                return self

            def eq(self, *a):
                return self

            def upsert(self, row):
                client.upserts.append((name, copy.deepcopy(row)))
                return self

            def execute(self):
                rows = [client.stored] if (client.stored and name == "reform_impacts") else []
                return types.SimpleNamespace(data=rows)

        return Query()


@pytest.fixture
def run_publish(tmp_path, monkeypatch):
    descriptions = tmp_path / "analysisDescriptions.js"
    descriptions.write_text(DESCRIPTIONS.read_text())
    (tmp_path / "encode-in").mkdir()
    record_file = tmp_path / "encode-in" / f"{BILL_ID}.json"
    record_file.write_text(json.dumps(RECORD))
    out = tmp_path / "encode-out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "github-output"))

    def run(*extra, supabase=None, runner=None, research_id=RID):
        supabase = supabase or FakeSupabase()
        runner = runner or FakeRun()
        argv = [
            f"--research-id={research_id}", "--bill-id", str(BILL_ID), "--record-file", str(record_file),
            "--out-dir", str(out), "--run-url", "https://github.com/x/y/actions/runs/9",
            "--descriptions-file", str(descriptions), "--repo", "PolicyEngine/state-legislative-tracker",
            *extra,
        ]
        code = pe.main(argv, supabase_factory=lambda: supabase, run=runner)
        result = json.loads((out / "result.json").read_text())
        return code, result, supabase, runner

    run.out, run.descriptions, run.tmp = out, descriptions, tmp_path
    return run


# 1. The encode step never started.

@pytest.mark.parametrize("marker", [None, "skipped", ""])
def test_a_run_whose_encode_step_never_started_is_not_run(run_publish, marker):
    write_run(run_publish.out, marker=marker)
    code, result, supabase, runner = run_publish()
    assert (code, result) == (0, {"outcome": "not_run"})
    assert supabase.upserts == [] and runner.calls == []


@pytest.mark.parametrize("marker", ["failure", "cancelled"])
def test_an_encode_step_that_did_not_succeed_is_an_error_whatever_the_model_wrote(run_publish, marker):
    # A complete, valid set of files: the model said "ready", but the step
    # failed or was cut off (a timeout, the budget).
    write_run(run_publish.out, marker=marker)
    code, result, supabase, runner = run_publish()
    assert (code, result) == (1, {"outcome": "error", "reason": f"the encode step ended with {marker!r}"})
    assert supabase.upserts == [] and runner.calls == []


# 2. What the model said.

@pytest.mark.parametrize(
    "outcome, reason",
    [
        (None, "outcome.json is missing"),
        ("{not json", "outcome.json is not valid JSON"),
        ([1, 2], "outcome.json must be a JSON object"),
        ({"outcome": "pr_opened"}, "outcome.json has no known outcome"),
        ({"outcome": "error", "reason": "fiscal note not found"}, "fiscal note not found"),
        ({"outcome": "error"}, "the run reported an error"),
    ],
)
def test_outcomes_that_are_errors(run_publish, outcome, reason):
    write_run(run_publish.out, outcome=outcome)
    if outcome is None:
        (run_publish.out / "outcome.json").unlink()
    code, result, supabase, runner = run_publish()
    assert code == 1
    assert result == {"outcome": "error", "reason": reason}
    assert supabase.upserts == [] and runner.calls == []


@pytest.mark.parametrize("said", ["structural", "not_modelable"])
def test_structural_and_not_modelable_pass_through_with_a_capped_reason(run_publish, said):
    write_run(run_publish.out, outcome={"outcome": said, "reason": "Needs a new\ncredit. " * 200})
    code, result, supabase, runner = run_publish()
    assert code == 0
    assert result["outcome"] == said
    assert len(result["reason"]) == pe.REASON_MAX and "\n" not in result["reason"]
    assert supabase.upserts == [] and runner.calls == []


# 3. Each file is checked; any failure is an error and writes nothing.

def _bad_research(**changes):
    research = {"title": "T", "description": "D", "url": "https://x.org", "key_findings": []}
    research.update(changes)
    return research


@pytest.mark.parametrize(
    "kwargs, reason",
    [
        ({"research": _bad_research(title=7)}, "research.json title must be a string"),
        ({"research": _bad_research(description="")}, "research.json description is empty"),
        ({"research": _bad_research(url="javascript:alert(1)")}, "research.json url must be an http or https URL"),
        ({"research": _bad_research(url="ftp://x.org/a")}, "research.json url must be an http or https URL"),
        ({"research": _bad_research(key_findings="one")}, "research.json key_findings must be a list"),
        ({"research": _bad_research(key_findings=[3])}, "research.json key_findings item must be a string"),
        ({"research": _bad_research(title="x" * 301)}, "research.json title is longer than 300"),
        ({"research": ["not", "an", "object"]}, "research.json must be a JSON object"),
        ({"reform": {"reform_params": {}, "provisions": PROVISIONS}}, "reform_params must be a non-empty object"),
        ({"reform": {"reform_params": REFORM, "provisions": []}}, "provisions must be a list of 1 to"),
        ({"reform": {"reform_params": REFORM, "provisions": [{"label": "L", "baseline": 1, "reform": "r",
                                                               "explanation": "e"}]}},
         "reform.json provision 1 baseline must be a string"),
        ({"reform": {"reform_params": REFORM, "provisions": [{"baseline": "b", "reform": "r",
                                                               "explanation": "e"}]}},
         "reform.json provision 1 label must be a string"),
        ({"years": ()}, "no analysis-{year}.json file"),
        ({"pr": "   \n"}, "pr.md is empty"),
        ({"pr": None}, "pr.md is missing"),
    ],
)
def test_files_that_fail_their_checks(run_publish, kwargs, reason):
    write_run(run_publish.out, **kwargs)
    code, result, supabase, runner = run_publish()
    assert code == 1
    assert result["outcome"] == "error"
    assert reason in result["reason"]
    assert supabase.upserts == [] and runner.calls == []
    assert not (run_publish.out / "artifact.json").exists()


@pytest.mark.parametrize(
    "overrides, reason",
    [
        ({"id": "ga-hb12"}, "analysis-2027.json is for another reform id"),
        ({"reform_params": {"gov.states.ga.tax.income.rate": {"2027-01-01.2100-12-31": 0.04}}},
         "analysis-2027.json scored other reform_params than reform.json"),
        ({"model_notes": {"analysis_year": 2028}}, "analysis-2027.json model_notes.analysis_year is not 2027"),
        ({"model_notes": {"analysis_year": "2027"}}, "model_notes.analysis_year is not 2027"),
        ({"budgetary_impact": None}, "budgetary_impact must be an object"),
        ({"dataset_name": ""}, "dataset_name must be a non-empty string"),
    ],
)
def test_analysis_files_must_match_the_reform_and_year(run_publish, overrides, reason):
    write_run(run_publish.out)
    (run_publish.out / "analysis-2027.json").write_text(json.dumps(analysis(2027, **overrides)))
    code, result, supabase, runner = run_publish()
    assert (code, result["outcome"]) == (1, "error")
    assert reason in result["reason"]
    assert supabase.upserts == []


@pytest.mark.parametrize("rid", ["Ga-hb12", "-ga", "ga_hb12", "ga hb12", "ga-hb12\n", "../main", ""])
def test_the_research_id_must_be_a_plain_slug(run_publish, rid):
    write_run(run_publish.out)
    code, result, supabase, runner = run_publish(research_id=rid)
    assert (code, result["outcome"]) == (1, "error")
    assert "research id" in result["reason"]
    assert runner.calls == []


def test_the_record_must_be_this_bills(run_publish):
    write_run(run_publish.out)
    record_file = run_publish.tmp / "encode-in" / f"{BILL_ID}.json"
    record_file.write_text(json.dumps({**RECORD, "bill_id": 999}))
    code, result, _, _ = run_publish()
    assert (code, result["outcome"]) == (1, "error")


def test_files_the_model_planted_as_outputs_are_removed_first(run_publish):
    write_run(run_publish.out, outcome={"outcome": "error", "reason": "x"})
    (run_publish.out / "result.json").write_text(json.dumps({"outcome": "pr_opened", "pr_url": "https://evil"}))
    (run_publish.out / "artifact.json").write_text("{}")
    code, result, _, _ = run_publish()
    assert result["outcome"] == "error"
    assert not (run_publish.out / "artifact.json").exists()


# 4. The artifact.

def test_the_artifact_takes_trusted_fields_from_the_record(run_publish):
    write_run(run_publish.out)
    code, result, supabase, runner = run_publish("--dry-run")
    assert code == 0
    artifact = json.loads((run_publish.out / "artifact.json").read_text())
    research = artifact["research"]
    assert research == {
        "id": RID,
        "state": "GA",
        "type": "bill",
        "status": "in_review",
        "title": "Georgia HB 12: income tax rate cut",
        "description": 'Cuts Georgia\'s rate to 4.5%, a "flat" cut.',
        "url": "https://www.legis.ga.gov/legislation/12345",
        "key_findings": ["Fiscal note: -$1.2B — https://example.org/note"],
        "legiscan_bill_id": BILL_ID,
        "session_name": "2027_28",
        "session_year": 2027,
        "sponsors": RECORD["sponsors"],
        "introduced_date": "2027-01-12",
        "bill_text_url": "https://legis.ga.gov/hb12.pdf",
    }
    impacts = artifact["reform_impacts"]
    expected = analysis(2027)["reform_impacts"]
    assert impacts == {**expected, "provisions": [{k: v for k, v in PROVISIONS[0].items() if k != "extra"}]}


def test_the_research_url_falls_back_to_the_bills_page(run_publish):
    write_run(run_publish.out, research=_bad_research(url=None))
    run_publish("--dry-run")
    artifact = json.loads((run_publish.out / "artifact.json").read_text())
    assert artifact["research"]["url"] == RECORD["official_url"]


def test_unknown_fields_in_an_analysis_record_are_dropped(run_publish):
    write_run(run_publish.out)
    (run_publish.out / "analysis-2027.json").write_text(
        json.dumps(analysis(2027, policy_id=5, provisions=[], model_notes={"analysis_year": 2027, "x": 1}))
    )
    run_publish("--dry-run")
    impacts = json.loads((run_publish.out / "artifact.json").read_text())["reform_impacts"]
    assert "policy_id" not in impacts
    assert impacts["model_notes"] == {"analysis_year": 2027}
    assert impacts["provisions"][0]["label"] == "Georgia income tax rate"


@pytest.fixture
def compute_impacts(monkeypatch):
    """compute_impacts, with numpy and python-dotenv stubbed when they're
    missing (write_to_supabase uses neither). A module imported over stubs
    is dropped again afterwards."""
    for name, attrs in (("numpy", {}), ("dotenv", {"load_dotenv": lambda *a, **k: None})):
        try:
            importlib.import_module(name)
        except ImportError:
            monkeypatch.setitem(sys.modules, name, types.SimpleNamespace(**attrs))
    already = sys.modules.get("compute_impacts")
    yield already or importlib.import_module("compute_impacts")
    if already is None:
        sys.modules.pop("compute_impacts", None)


class RowStore:
    """A one-row reform_impacts table for write_to_supabase."""

    def __init__(self):
        self.row = None

    def table(self, name):
        store = self

        class Query:
            def select(self, cols):
                return self

            def eq(self, *a):
                return self

            def upsert(self, record):
                store.row = copy.deepcopy(record)
                return self

            def execute(self):
                return types.SimpleNamespace(data=[copy.deepcopy(store.row)] if store.row else [])

        return Query()


def _impacts_from_record(rec):
    """The impacts dict compute_impacts.main built for an --output record."""
    notes = rec["model_notes"]
    impacts = {
        "computedAt": rec["computed_at"],
        "budgetaryImpact": rec["budgetary_impact"],
        "povertyImpact": rec["poverty_impact"],
        "childPovertyImpact": rec["child_poverty_impact"],
        "winnersLosers": rec["winners_losers"],
        "decileImpact": rec["decile_impact"],
    }
    if rec.get("district_impacts"):
        impacts["districtImpacts"] = rec["district_impacts"]
        impacts["districtCongress"] = notes.get("district_congress")
        if notes.get("district_dataset_revision"):
            impacts["districtDatasetRevision"] = notes["district_dataset_revision"]
    return impacts


@pytest.mark.parametrize("years", [(2027, 2028), (2026, 2027, 2028)])
def test_the_multi_year_merge_matches_write_to_supabase(monkeypatch, compute_impacts, years):
    ci = compute_impacts
    records = [(y, pe._check_analysis(f"analysis-{y}.json", y, analysis(y), RID, REFORM)) for y in years]
    # The middle year has no district results, as a federal-style run.
    if len(records) == 3:
        mid = records[1][1]
        mid["district_impacts"] = None
        mid["model_notes"] = {"analysis_year": mid["model_notes"]["analysis_year"]}
    store = RowStore()
    for year, rec in records:
        monkeypatch.setattr(ci, "get_installed_version", lambda name, v=rec["policyengine_us_version"]: v)
        ci.write_to_supabase(
            store, RID, _impacts_from_record(rec), rec["reform_params"], year, multi_year=True,
            baseline_params=rec["baseline_params"],
            dataset={"name": rec["dataset_name"], "version": rec["dataset_version"]},
        )
    assert pe.merge_years(records) == store.row
    assert store.row["policyengine_us_version"] == f"2.{years[0]}.0"
    assert store.row["model_notes"]["analysis_year"] == years[-1]


def test_a_single_year_matches_write_to_supabase(monkeypatch, compute_impacts):
    ci = compute_impacts
    rec = pe._check_analysis("analysis-2027.json", 2027, analysis(2027), RID, REFORM)
    monkeypatch.setattr(ci, "get_installed_version", lambda name: rec["policyengine_us_version"])
    store = RowStore()
    ci.write_to_supabase(
        store, RID, _impacts_from_record(rec), REFORM, 2027, baseline_params=rec["baseline_params"],
        dataset={"name": rec["dataset_name"], "version": rec["dataset_version"]},
    )
    assert pe.merge_years([(2027, rec)]) == store.row


def test_a_phase_in_publishes_every_year(run_publish):
    write_run(run_publish.out, years=(2028, 2027))
    run_publish("--dry-run")
    impacts = json.loads((run_publish.out / "artifact.json").read_text())["reform_impacts"]
    assert sorted(impacts["model_notes"]["impacts_by_year"]) == ["2027", "2028"]
    assert impacts["model_notes"]["analysis_year"] == 2028
    assert impacts["budgetary_impact"] == {"stateRevenueImpact": -202800.0}


# 5. Draft or ready for review.

@pytest.mark.parametrize(
    "difference, draft",
    [
        (12.4, False), (-50, False), (50, False), (0, False),
        (50.01, True), (-75.2, True), (None, True), ("12", True), (True, True), (float("nan"), True),
    ],
)
def test_draft_rule(difference, draft):
    assert (pe.draft_reason(difference) is not None) == draft


def test_a_far_result_opens_a_draft_with_needs_attention(run_publish):
    write_run(run_publish.out, outcome={"outcome": "ready", "difference_pct": -72.5})
    code, result, supabase, runner = run_publish()
    assert (code, result["draft"]) == (0, True)
    create = runner.calls[-1]
    assert create[-5:-2] == ["--draft", "--label", "needs-attention"]
    body = (run_publish.out / "pr-body.md").read_text()
    assert "**Needs attention (opened as a draft):** The result is -72.5%" in body


def test_no_external_estimate_opens_a_draft(run_publish):
    write_run(run_publish.out, outcome={"outcome": "ready"})
    code, result, _, runner = run_publish()
    assert result["draft"] is True and result["difference_pct"] is None
    assert "--draft" in runner.calls[-1]


# The descriptions file.

def test_insert_description_appends_to_the_states_group():
    text = DESCRIPTIONS.read_text()
    updated = pe.insert_description(text, "ga-hb12-2027", "New Georgia bill.")
    lines = updated.split("\n")
    i = lines.index('  "ga-hb12-2027": "New Georgia bill.",')
    assert lines[i - 1].startswith('  "ga-sb520"') and lines[i + 1] == ""
    assert len(lines) == len(text.split("\n")) + 1


def test_insert_description_adds_a_group_in_state_order():
    text = DESCRIPTIONS.read_text()
    updated = pe.insert_description(text, "ky-hb1-2027", "Kentucky bill.")
    lines = updated.split("\n")
    i = lines.index("  // Kentucky")
    assert lines[i + 1] == '  "ky-hb1-2027": "Kentucky bill.",'
    assert lines[i + 2] == "" and lines[i + 3] == "  // Massachusetts"
    assert lines[i - 1] == ""


def test_insert_description_adds_a_last_group_at_the_end():
    text = DESCRIPTIONS.read_text()
    updated = pe.insert_description(text, "wy-hb5-2027", "Wyoming bill.")
    lines = updated.split("\n")
    i = lines.index("  // Wyoming")
    assert lines[i - 1] == "" and lines[i - 2].startswith('  "wv-sb392"')
    assert lines[i + 1] == '  "wy-hb5-2027": "Wyoming bill.",' and lines[i + 2] == "};"


def test_insert_description_replaces_an_existing_value():
    text = DESCRIPTIONS.read_text()
    updated = pe.insert_description(text, "ga-sb168", "Replaced.")
    assert '  "ga-sb168": "Replaced.",' in updated
    assert updated.count('"ga-sb168"') == 1
    assert len(updated.split("\n")) == len(text.split("\n"))


def test_insert_description_escapes_the_string():
    text = DESCRIPTIONS.read_text()
    nasty = 'Quotes " and \\ backslash,\nnewline, </script> and   separator: $1,000'
    updated = pe.insert_description(text, "ga-hb12-2027", nasty)
    (line,) = [x for x in updated.split("\n") if x.startswith('  "ga-hb12-2027"')]
    assert " " not in line
    value = line[len('  "ga-hb12-2027": '):-1]
    assert json.loads(value) == nasty


def test_every_entry_stays_one_parseable_line():
    updated = pe.insert_description(DESCRIPTIONS.read_text(), "ky-hb1-2027", 'A "b"\nc')
    body = updated.split("const descriptions = {\n")[1].split("\n};")[0]
    for line in body.split("\n"):
        if line.strip() and not line.strip().startswith("//"):
            key, _, value = line.strip().partition(": ")
            assert json.loads(key) and isinstance(json.loads(value.rstrip(",")), str)


def test_insert_description_refuses_a_key_it_cannot_edit():
    text = 'const descriptions = {\n  // Georgia\n  "ga-hb12-2027":\n    "two lines",\n};\n'
    with pytest.raises(ValueError):
        pe.insert_description(text, "ga-hb12-2027", "x")


# 6. A no-writes run.

def test_a_dry_run_builds_and_checks_everything_but_writes_nothing(run_publish):
    write_run(run_publish.out)
    before = run_publish.descriptions.read_text()
    code, result, supabase, runner = run_publish("--dry-run")
    assert (code, result) == (0, {"outcome": "no_writes", "research_id": RID, "difference_pct": 12.4, "draft": False})
    assert supabase.upserts == [] and runner.calls == []
    assert run_publish.descriptions.read_text() == before
    assert (run_publish.out / "artifact.json").exists() and (run_publish.out / "pr-body.md").exists()
    assert not (run_publish.tmp / "github-output").exists()


# 7. The writes, the git and gh calls and the PR body.

def test_a_ready_run_upserts_commits_and_opens_the_pr(run_publish):
    write_run(run_publish.out)
    code, result, supabase, runner = run_publish()
    assert code == 0
    url = "https://github.com/PolicyEngine/state-legislative-tracker/pull/321"
    assert result == {"outcome": "pr_opened", "pr_url": url, "research_id": RID, "difference_pct": 12.4, "draft": False}
    assert [table for table, _ in supabase.upserts] == ["research", "reform_impacts"]
    assert supabase.upserts[0][1]["status"] == "in_review"
    title = "Bill review: Georgia HB 12: income tax rate cut (GA)"
    repo = "PolicyEngine/state-legislative-tracker"
    branch = f"bill/{RID}"
    descriptions = str(run_publish.descriptions)
    assert runner.calls == [
        ["gh", "pr", "list", "--repo", repo, "--head", branch, "--state", "open", "--json", "number"],
        ["git", "checkout", "-B", branch],
        ["git", "add", "--", descriptions],
        ["git", "commit", "--allow-empty", "-m", title],
        ["git", "push", "--force", "-u", "origin", branch],
        ["gh", "pr", "create", "--repo", repo, "--base", "main", "--head", branch, "--title", title,
         "--label", "bill-review", "--label", "auto-encoded",
         "--body-file", str(run_publish.out / "pr-body.md")],
    ]
    assert f'"{RID}": ' in run_publish.descriptions.read_text()
    assert (run_publish.tmp / "github-output").read_text() == f"pr_url={url}\npr_number=321\n"


def test_the_pr_body_has_the_workflows_header_then_the_models_body(run_publish):
    write_run(run_publish.out, pr="## Bill Review: Georgia HB 12\n\nModel text.\n")
    run_publish()
    body = (run_publish.out / "pr-body.md").read_text()
    header, _, model = body.partition("---\n\n")
    assert header.startswith("Opened by the [auto-encode run](https://github.com/x/y/actions/runs/9)")
    assert "| Modelability (`confidence_score`) | 88 |" in header
    assert "| Priority (`priority_score`) | 56 |" in header
    assert "| Candidate parameters | `gov.states.ga.tax.income.rate` |" in header
    assert "rm -rf" not in header and "Needs attention" not in header
    assert model == "## Bill Review: Georgia HB 12\n\nModel text.\n"


def test_the_pr_body_and_title_are_capped(run_publish):
    write_run(run_publish.out, pr="x" * 100_000,
              research=_bad_research(title="A very long\ntitle " * 16, description="D"))
    code, result, _, runner = run_publish()
    assert code == 0
    body = (run_publish.out / "pr-body.md").read_text()
    assert len(body) <= pe.PR_BODY_MAX and body.endswith(pe.TRUNCATED_NOTE)
    title = runner.calls[-1][runner.calls[-1].index("--title") + 1]
    assert len(title) <= pe.PR_TITLE_MAX and "\n" not in title and title.endswith("… (GA)")


def test_an_open_pr_on_the_branch_stops_before_any_push(run_publish):
    write_run(run_publish.out)
    runner = FakeRun(open_prs='[{"number": 5}]')
    code, result, _, _ = run_publish(runner=runner)
    assert (code, result["outcome"]) == (1, "error")
    assert "already open" in result["reason"]
    assert [c[:2] for c in runner.calls] == [["gh", "pr"]]


def test_a_stored_score_on_another_dataset_is_not_replaced(run_publish):
    write_run(run_publish.out)
    stored = {"computed": True, "dataset_name": "policyengine-us-data", "dataset_version": "1.67.0"}
    code, result, supabase, runner = run_publish(supabase=FakeSupabase(stored))
    assert (code, result["outcome"]) == (1, "error")
    assert "not replacing reform_impacts row" in result["reason"]
    assert supabase.upserts == [] and runner.calls == []


def test_a_failed_push_is_an_error(run_publish, capsys):
    write_run(run_publish.out)
    code, result, _, runner = run_publish(runner=FakeRun(fail=["git", "push"]))
    assert (code, result) == (1, {"outcome": "error", "reason": "git push --force failed"})
    assert runner.calls[-1][:2] == ["git", "push"]


def test_no_environment_value_is_printed(run_publish, capsys, monkeypatch):
    monkeypatch.setenv("SUPABASE_KEY", "sentinel-key-value")
    monkeypatch.setenv("SUPABASE_URL", "https://sentinel.invalid")
    write_run(run_publish.out)
    run_publish()
    printed = capsys.readouterr()
    assert "sentinel" not in printed.out + printed.err
