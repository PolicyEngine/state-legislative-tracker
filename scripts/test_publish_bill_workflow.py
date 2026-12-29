"""Tests for .github/workflows/publish-bill.yml's report and comment jobs:
what they wait for, which secret reaches which step, and what each token
may do.

    uv run --with pytest --with pyyaml pytest scripts/test_publish_bill_workflow.py
"""

from pathlib import Path

import yaml

WORKFLOW = (
    Path(__file__).resolve().parent.parent
    / ".github"
    / "workflows"
    / "publish-bill.yml"
)


def _jobs():
    assert WORKFLOW.is_file(), f"{WORKFLOW.name} is missing"
    return yaml.safe_load(WORKFLOW.read_text())["jobs"]


def _step(job, name):
    (step,) = [step for step in job["steps"] if step.get("name") == name]
    return step


def test_the_publish_job_hands_on_the_bill_and_its_pr():
    publish = _jobs()["publish"]
    assert publish["outputs"] == {
        "reform_id": "${{ steps.pr.outputs.reform_id }}",
        "pr_number": "${{ steps.pr.outputs.pr_number }}",
        "pr_url": "${{ steps.pr.outputs.pr_url }}",
    }
    run = _step(publish, "Read the review PR")["run"]
    assert 'echo "pr_number=$PR_NUMBER"' in run
    # A manual run takes the number it was given, already checked as digits.
    assert 'PR_NUMBER="$INPUT_PR"' in run


def test_the_report_waits_for_the_publish_and_the_deploy_never_waits_for_it():
    jobs = _jobs()
    assert jobs["report"]["needs"] == "publish"
    assert jobs["deploy"]["needs"] == "publish"


def test_the_report_shares_score_via_apis_group():
    # So it never saves a team report for a bill while a run of
    # score-via-api.yml does.
    report = _jobs()["report"]
    assert report["concurrency"] == {"group": "score-via-api", "cancel-in-progress": False}
    score_via_api = yaml.safe_load(
        (WORKFLOW.parent / "score-via-api.yml").read_text()
    )
    assert score_via_api["concurrency"]["group"] == "score-via-api"
    assert report["timeout-minutes"] == 180


def test_only_the_scoring_step_gets_secrets_and_they_are_production_s():
    report = _jobs()["report"]
    scoring = _step(report, "Make the App v3 report")
    env = scoring["env"]
    # API v1 production's own client: every team report the tracker saves
    # belongs to it, and no staging secret can stand in for it.
    assert env["PUBLIC_API_CLIENT_ID"] == "${{ secrets.PUBLIC_API_CLIENT_ID }}"
    assert env["PUBLIC_API_CLIENT_SECRET"] == "${{ secrets.PUBLIC_API_CLIENT_SECRET }}"
    assert env["SUPABASE_URL"] == "${{ secrets.SUPABASE_URL }}"
    assert env["SUPABASE_KEY"] == "${{ secrets.SUPABASE_KEY }}"
    assert env["TRACKER_REPORT_API"] == "${{ vars.TRACKER_REPORT_API }}"
    assert "STAGING" not in str(report)
    for step in report["steps"]:
        if step is not scoring:
            assert "secrets." not in str(step) and "secrets[" not in str(step)
    assert "--reform-id \"$REFORM_ID\"" in scoring["run"]


def test_the_report_job_reads_the_repository_only():
    report = _jobs()["report"]
    assert report["permissions"] == {"contents": "read"}
    checkout = _step(report, "Checkout code")
    assert checkout["with"] == {"ref": "main", "persist-credentials": False}


def test_the_comment_job_writes_the_pr_and_holds_no_secret():
    comment = _jobs()["comment"]
    assert comment["permissions"] == {"pull-requests": "write"}
    assert "secrets." not in str(comment) and "secrets[" not in str(comment)
    env = _step(comment, "Comment on the review PR")["env"]
    assert env["GH_TOKEN"] == "${{ github.token }}"
    assert env["SUMMARY"] == "${{ needs.report.outputs.summary }}"
    assert env["RESULT"] == "${{ needs.report.result }}"


def test_the_comment_comes_whatever_the_report_did():
    # A report job cancelled while it waited, or one that failed, still gets
    # a comment, so a missing report is never silent. No publish, no
    # comment.
    comment = _jobs()["comment"]
    assert comment["needs"] == ["publish", "report"]
    assert comment["if"] == "always() && needs.publish.result == 'success'"
    report = _jobs()["report"]
    assert _step(report, "Pass the summary on")["if"] == "success() || failure()"
    assert report["outputs"] == {"summary": "${{ steps.summary.outputs.summary }}"}


def test_values_reach_the_shell_only_through_env():
    # Never ${{ }} inside a script: a branch name or a summary could
    # otherwise inject commands.
    for job in _jobs().values():
        for step in job.get("steps", []):
            assert "${{" not in step.get("run", "")
