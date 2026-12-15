"""Structure checks for .github/workflows/auto-encode.yml: the model's job
holds no write credential, and the steps run under the right conditions.

    uv run --with pytest --with pyyaml pytest scripts/test_auto_encode_workflow.py
"""

import re
from pathlib import Path

import pytest
import yaml

WORKFLOW = Path(__file__).parent.parent / ".github" / "workflows" / "auto-encode.yml"
TEXT = WORKFLOW.read_text()
FLOW = yaml.safe_load(TEXT)
JOBS = FLOW["jobs"]
ENCODE_ENV = {
    "ANTHROPIC_API_KEY", "MODAL_TOKEN_ID", "MODAL_TOKEN_SECRET", "BILL_ID", "BILL_STATE",
    "BILL_NUMBER", "RESEARCH_ID", "MAX_USD", "RUN_URL", "ENCODE_FILES_DIR",
}
ALLOWED_BASH = (
    "python scripts/compute_impacts.py --reform-json",
    "python3 scripts/compute_impacts.py --reform-json",
    "python scripts/fetch_document.py",
    "python3 scripts/fetch_document.py",
)


def step(job, name=None, step_id=None):
    for s in JOBS[job]["steps"]:
        if (name and s.get("name") == name) or (step_id and s.get("id") == step_id):
            return s
    raise KeyError(name or step_id)


def checkout(job):
    (s,) = [s for s in JOBS[job]["steps"] if s.get("uses", "").startswith("actions/checkout")]
    return s


def allowed_tools():
    run = step("encode", step_id="encode")["run"]
    match = re.search(r'--allowedTools "([^"]+)"', run)
    assert match, "the encode step passes --allowedTools as one quoted list"
    return re.findall(r"[^,(]+(?:\([^)]*\))?", match.group(1))


def test_top_level_permissions_are_read_only():
    assert FLOW["permissions"] == {"contents": "read", "pull-requests": "read"}


def test_the_encode_job_holds_no_write_credential():
    job = JOBS["encode"]
    assert set(job["env"]) == ENCODE_ENV
    assert job["env"]["ENCODE_FILES_DIR"] == "encode-out"
    assert job["permissions"] == {"contents": "read"}
    for s in job["steps"]:
        for key in s.get("env", {}):
            assert not key.startswith(("SUPABASE", "GH_", "GITHUB_TOKEN", "PUBLIC_API"))
    assert checkout("encode")["with"]["persist-credentials"] is False


def test_no_public_api_settings_remain():
    assert "PUBLIC_API" not in TEXT
    assert "api" not in FLOW[True]["workflow_dispatch"]["inputs"]


def test_bash_is_narrowed_to_two_scripts():
    tools = allowed_tools()
    assert "Bash" not in tools
    bash = [t for t in tools if t.startswith("Bash")]
    assert bash, "the encode step allows the two scripts"
    for rule in bash:
        inner = re.fullmatch(r"Bash\((.+):\*\)", rule)
        assert inner and inner.group(1) in ALLOWED_BASH, rule
    assert set(tools) - set(bash) <= {
        "Read(./**)", "Glob(./**)", "Grep(./**)", "Edit(encode-out/**)", "WebFetch", "WebSearch", "Agent", "Task"
    }


def test_the_model_reads_only_inside_the_checkout():
    # A bare Read, Glob or Grep reaches the whole runner: /proc/self/environ
    # holds the Anthropic key and the Modal tokens.
    tools = allowed_tools()
    reads = [t for t in tools if t.startswith(("Read", "Glob", "Grep"))]
    assert sorted(reads) == ["Glob(./**)", "Grep(./**)", "Read(./**)"]


def test_the_model_writes_only_inside_encode_out():
    # A bare Write or Edit (or acceptEdits, which accepts any edit in the
    # repository) would let the model change the scripts Bash may run.
    tools = allowed_tools()
    assert "Write" not in tools and "Edit" not in tools
    assert [t for t in tools if t.startswith(("Write", "Edit"))] == ["Edit(encode-out/**)"]
    run = step("encode", step_id="encode")["run"]
    assert "acceptEdits" not in run and "bypassPermissions" not in run
    assert "--permission-mode default" in run


def test_claude_code_is_pinned():
    install = step("encode", name="Install Claude Code and dependencies")
    assert re.fullmatch(r"\d+\.\d+\.\d+", install["env"]["CLAUDE_CODE_VERSION"])
    assert '@anthropic-ai/claude-code@${CLAUDE_CODE_VERSION}"' in install["run"]
    assert re.findall(r"@anthropic-ai/claude-code\S*", TEXT) == ['@anthropic-ai/claude-code@${CLAUDE_CODE_VERSION}"']


def test_the_prompt_names_the_bill_through_env():
    run = step("encode", step_id="encode")["run"]
    assert '"/encode-bill $BILL_STATE $BILL_NUMBER --ci --bill-id $BILL_ID --research-id $RESEARCH_ID"' in run
    assert "${{" not in run
    assert "--max-budget-usd" in run


def test_the_marker_says_how_the_encode_step_ended():
    marker = step("encode", name="Mark how the encode step ended")
    assert marker["if"] == "always()"
    assert 'echo "${{ steps.encode.outcome }}" > encode-out/encode-step.txt' in marker["run"]


def test_the_encode_step_takes_claude_s_own_exit_status():
    # A pipe after claude (| tee) would give the step the last command's
    # status, so a failed or budget-stopped run would be marked success.
    run = step("encode", step_id="encode")["run"]
    command = run[run.index("claude -p"):]
    assert "|" not in command
    assert "shell" not in step("encode", step_id="encode")


def test_the_model_s_output_stays_out_of_the_artifact():
    # The encode-out/ artifact is public on this repository.
    for s in JOBS["encode"]["steps"]:
        run = s.get("run", "")
        assert "claude-output" not in run and "tee " not in run, s.get("name")
    upload = step("encode", name="Upload the encode files")
    assert upload["if"] == "always()"
    assert upload["with"]["path"] == "encode-out/"
    assert upload["with"]["name"] == "encode-${{ matrix.bill.research_id }}"


def test_only_the_encode_job_runs_the_model():
    for job in ("select", "publish"):
        for s in JOBS[job]["steps"]:
            assert not re.search(r"\bclaude\b", s.get("run", "")), (job, s.get("name"))
    assert "ANTHROPIC_API_KEY" not in JOBS["publish"]["env"]
    assert not any(k.startswith("MODAL") for k in JOBS["publish"]["env"])


def test_the_publish_job_runs_after_encode_whatever_happened():
    job = JOBS["publish"]
    assert job["needs"] == ["select", "encode"]
    assert job["if"].startswith("always() && needs.select.result == 'success'")
    assert "inputs.dry_run" in job["if"]
    assert job["strategy"]["max-parallel"] == 1 and job["strategy"]["fail-fast"] is False
    assert job["permissions"] == {"contents": "write", "pull-requests": "write"}


def test_the_publish_steps_conditions():
    download = step("publish", step_id="download")
    assert download["continue-on-error"] is True
    assert download["with"]["name"] == "encode-${{ matrix.bill.research_id }}"
    publish = step("publish", step_id="publish")
    assert publish["if"] == "steps.download.outcome == 'success'"
    assert "scripts/publish_encoding.py" in publish["run"] and "--dry-run" in publish["run"]
    chart = step("publish", name="Post the household chart")
    assert chart["if"] == "steps.publish.outputs.pr_number != ''"
    assert chart["continue-on-error"] is True


def test_the_record_step_runs_only_after_the_publish_step_ran():
    record = step("publish", name="Record the outcome")
    assert record["if"] == (
        "always() && steps.download.outcome == 'success' && (steps.publish.outcome == 'success' "
        "|| steps.publish.outcome == 'failure') && env.NO_WRITES != 'true'"
    )
    assert "--outcome-file encode-out/result.json" in record["run"]


def test_output_files_the_model_planted_are_dropped_before_publishing():
    names = [s.get("name") for s in JOBS["publish"]["steps"]]
    drop = step("publish", name="Drop output files the model may have left")
    assert names.index(drop["name"]) == names.index(step("publish", step_id="download")["name"]) + 1
    assert drop["if"] == "steps.download.outcome == 'success'"
    for name in ("result.json", "artifact.json", "pr-body.md"):
        assert f"encode-out/{name}" in drop["run"]


def test_no_writes_is_a_manual_choice_only():
    env = JOBS["publish"]["env"]
    assert env["NO_WRITES"] == "${{ github.event_name == 'workflow_dispatch' && inputs.no_writes && 'true' || 'false' }}"
    labels = step("publish", name="Prepare git and labels")
    assert labels["if"] == "env.NO_WRITES != 'true'"


@pytest.mark.parametrize("job", ["encode", "publish"])
def test_matrix_jobs_skip_a_manual_dry_run(job):
    assert "!(github.event_name == 'workflow_dispatch' && inputs.dry_run)" in JOBS[job]["if"]


def test_the_select_job_hands_over_the_bill_records():
    pick = step("select", step_id="pick")
    assert "--records-dir encode-in" in pick["run"]
    upload = step("select", name="Upload the bills' records")
    assert upload["with"]["name"] == "encode-input"
    for job in ("encode", "publish"):
        download = step(job, name="Download the bill's record")
        assert download["with"] == {"name": "encode-input", "path": "encode-in"}
