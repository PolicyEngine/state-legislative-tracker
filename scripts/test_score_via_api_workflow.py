"""Tests for .github/workflows/score-via-api.yml: what starts it, what each
input may be, and which secret reaches which step.

    uv run --with pytest --with pyyaml pytest scripts/test_score_via_api_workflow.py
"""

from pathlib import Path

import yaml

WORKFLOW = (
    Path(__file__).resolve().parent.parent
    / ".github"
    / "workflows"
    / "score-via-api.yml"
)
STAGING = "inputs.api_environment == 'staging'"


def _workflow():
    assert WORKFLOW.is_file(), f"{WORKFLOW.name} is missing"
    return yaml.safe_load(WORKFLOW.read_text())


def _triggers(workflow):
    # PyYAML reads the key `on` as True.
    return workflow.get("on", workflow.get(True))


def _steps(workflow):
    (job,) = workflow["jobs"].values()
    return job["steps"]


def _run_step(workflow):
    (step,) = [
        step
        for step in _steps(workflow)
        if "PUBLIC_API_CLIENT_ID" in step.get("env", {})
    ]
    return step


def test_only_a_person_starts_it():
    workflow = _workflow()
    triggers = _triggers(workflow)
    assert set(triggers) == {"workflow_dispatch"}
    inputs = triggers["workflow_dispatch"]["inputs"]
    assert inputs["action"]["options"] == [
        "score",
        "delete-report",
        "replace-temporary-reports",
    ]
    assert inputs["action"]["default"] == "score"
    assert inputs["api_environment"]["options"] == ["production", "staging"]
    for name in ("save_report", "apply", "multi_year"):
        assert inputs[name]["type"] == "boolean" and inputs[name]["default"] is False


def test_each_api_v1_environment_gets_its_own_credential():
    workflow = _workflow()
    env = _run_step(workflow)["env"]
    # The secret is picked by name, so an empty staging secret can't fall
    # back to production's: the script then stops without a credential.
    assert env["PUBLIC_API_CLIENT_ID"] == (
        f"${{{{ secrets[{STAGING} && 'PUBLIC_API_STAGING_CLIENT_ID' || 'PUBLIC_API_CLIENT_ID'] }}}}"
    )
    assert env["PUBLIC_API_CLIENT_SECRET"] == (
        f"${{{{ secrets[{STAGING} && 'PUBLIC_API_STAGING_CLIENT_SECRET' "
        "|| 'PUBLIC_API_CLIENT_SECRET'] }}"
    )
    # Staging's settings; empty on production, where the scripts' defaults
    # are API v1 production's.
    assert env["PUBLIC_API_URL"] == (
        f"${{{{ {STAGING} && 'https://staging-api.policyengine.org' || '' }}}}"
    )
    assert env["PUBLIC_API_AUTH0_DOMAIN"] == (
        f"${{{{ {STAGING} && 'policyengine-api-staging.uk.auth0.com' || '' }}}}"
    )
    assert env["PUBLIC_API_AUDIENCE"] == (
        f"${{{{ {STAGING} && 'https://staging-api.policyengine.org/' || '' }}}}"
    )
    assert env["SUPABASE_URL"] == "${{ secrets.SUPABASE_URL }}"
    assert env["SUPABASE_KEY"] == "${{ secrets.SUPABASE_KEY }}"


def test_no_other_step_gets_a_secret():
    workflow = _workflow()
    run_step = _run_step(workflow)
    for step in _steps(workflow):
        if step is not run_step:
            assert "secrets." not in str(step) and "secrets[" not in str(step)


def test_inputs_reach_the_shell_only_through_env():
    workflow = _workflow()
    # Never ${{ }} inside a script: an input could otherwise inject commands.
    for step in _steps(workflow):
        assert "${{" not in step.get("run", "")
    env = _run_step(workflow)["env"]
    for name in (
        "action",
        "reform_id",
        "year",
        "multi_year",
        "through",
        "save_report",
        "apply",
    ):
        assert f"${{{{ inputs.{name} }}}}" in env.values()


def test_the_job_can_only_read_the_repository():
    workflow = _workflow()
    (job,) = workflow["jobs"].values()
    assert job["permissions"] == {"contents": "read"}


def test_one_run_at_a_time():
    # A score run and the one-off move could otherwise both save a team
    # report for the same bill.
    workflow = _workflow()
    assert workflow["concurrency"] == {
        "group": "score-via-api",
        "cancel-in-progress": False,
    }
