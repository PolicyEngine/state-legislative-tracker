"""Tests for triage v2 (triage_core.py).

No network and no API key: the real Anthropic SDK builds each request and a
mock transport answers it. Run with:

    uv run --with "anthropic>=1.9" --with pytest --with pyyaml --with pypdf \
        --with requests pytest scripts/test_triage_core.py
"""

import json
import sys
import types
from pathlib import Path

import httpx2
import pytest
from anthropic import Anthropic, DefaultHttpxClient

sys.path.insert(0, str(Path(__file__).parent))

import triage_core as tc  # noqa: E402

BILL = {
    "bill_id": 1,
    "state": "GA",
    "bill_number": "HB 12",
    "session_name": "2027_28",
    "title": "Income tax; reduce the rate to 4.49 percent",
    "description": "Lowers the flat income tax rate from 4.99% to 4.49%.",
    "status": "Introduced",
    "last_action": "House Second Readers",
    "sponsors": [
        {"name": "A", "primary": True, "party": "Republican"},
        {"name": "B", "primary": False, "party": "Democratic"},
    ],
}
INDEX = [
    ("gov.states.ga.tax.income.main.rate", "Georgia flat income tax rate."),
    ("gov.states.ga.tax.income.deductions.standard.amount", "Georgia standard deduction."),
]
THINKING = {"type": "thinking", "thinking": "", "signature": "sig"}


def reply(payload, stop_reason="end_turn", stop_details=None, thinking=True):
    blocks = ([THINKING] if thinking else []) + (
        [{"type": "text", "text": json.dumps(payload)}] if payload is not None else []
    )
    return {
        "id": "msg_test",
        "type": "message",
        "role": "assistant",
        "model": "claude-sonnet-5-5",
        "content": blocks,
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "stop_details": stop_details,
        "usage": {"input_tokens": 10, "output_tokens": 5},
    }


def client_returning(body, requests=None):
    def handler(request):
        if requests is not None:
            requests.append({"body": json.loads(request.content), "headers": request.headers})
        return httpx2.Response(200, json=body)

    return Anthropic(
        api_key="test-key",
        max_retries=0,
        http_client=DefaultHttpxClient(transport=httpx2.MockTransport(handler)),
    )


GOOD = {
    "modelability": 92,
    "reform_type": "parametric",
    "candidate_parameters": ["gov.states.ga.tax.income.main.rate", "gov.states.ga.tax.made.up"],
    "breadth": "broad",
    "fiscal_size": "large",
    "reasoning": "From the bill text: a rate cut on an existing parameter.",
}


def test_request_is_valid_for_sonnet_5_5_and_caches_the_parameter_list():
    requests = []
    tc.triage_bill(client_returning(reply(GOOD), requests), BILL, INDEX, None)

    (sent,) = requests
    body = sent["body"]
    assert body["model"] == "claude-sonnet-5-5"
    assert body["output_config"]["effort"] == "low"
    assert body["output_config"]["format"]["type"] == "json_schema"
    assert body["output_config"]["format"]["schema"] == tc.OUTPUT_SCHEMA
    assert body["fallbacks"] == "default"
    assert "server-side-fallback-2026-07-01" in sent["headers"]["anthropic-beta"]
    for rejected in ("temperature", "top_p", "top_k", "thinking", "tool_choice"):
        assert rejected not in body
    assert [m["role"] for m in body["messages"]] == ["user"]
    index_block, bill_block = body["messages"][0]["content"]
    # The state's parameter list comes first and is the cached prefix.
    assert index_block["cache_control"] == {"type": "ephemeral"}
    assert "gov.states.ga.tax.income.main.rate — Georgia flat income tax rate." in index_block["text"]
    assert "cache_control" not in bill_block
    assert "Bill text: not available" in bill_block["text"]


def test_result_keeps_listed_parameters_and_scores_priority():
    result = tc.triage_bill(client_returning(reply(GOOD)), BILL, INDEX, None)
    assert result["confidence_score"] == 92
    assert result["reform_type"] == "parametric"
    assert result["candidate_parameters"] == ["gov.states.ga.tax.income.main.rate"]
    assert result["dropped_parameters"] == ["gov.states.ga.tax.made.up"]
    # broad 40 + large 25 + introduced 6 + bipartisan 5
    assert result["priority_score"] == 76
    assert result["priority_signals"]["bipartisan"] is True
    assert result["triage_version"] == tc.TRIAGE_VERSION
    assert result["triage_model"] == "claude-sonnet-5-5"
    assert result["triage_text_source"] == "summary"
    assert result["bill_text_sha256"] is None


def test_parametric_without_a_listed_parameter_is_capped_at_79():
    payload = {**GOOD, "candidate_parameters": ["gov.states.ga.not.real"]}
    result = tc.triage_bill(client_returning(reply(payload)), BILL, INDEX, None)
    assert result["confidence_score"] == 79
    assert result["reform_type"] == "structural"
    # Without a parameter list there is nothing to check against.
    result = tc.triage_bill(client_returning(reply(payload)), BILL, [], None)
    assert result["confidence_score"] == 92


def test_bill_text_goes_in_and_long_text_is_marked_as_an_excerpt():
    requests = []
    long_text = {"text": "x" * (tc.MAX_TEXT_CHARS + 10), "sha256": "abc", "source": "bill_text"}
    result = tc.triage_bill(client_returning(reply(GOOD), requests), BILL, INDEX, long_text)
    prompt = requests[0]["body"]["messages"][0]["content"][1]["text"]
    assert f"the first {tc.MAX_TEXT_CHARS:,} characters of {tc.MAX_TEXT_CHARS + 10:,}" in prompt
    assert result["triage_text_truncated"] is True
    assert result["triage_text_source"] == "bill_text"
    assert result["bill_text_sha256"] == "abc"


def test_refusal_and_truncation_raise():
    refusal = reply(None, "refusal", {"type": "refusal", "category": "general_harms", "explanation": None})
    with pytest.raises(RuntimeError, match="declined.*general_harms"):
        tc.triage_bill(client_returning(refusal), BILL, INDEX, None)
    cut = reply(None, "max_tokens")
    with pytest.raises(RuntimeError, match="max_tokens"):
        tc.triage_bill(client_returning(cut), BILL, INDEX, None)


def test_parameter_index_reads_nested_parameters_and_scales(tmp_path):
    base = tmp_path / "gov" / "states" / "ga" / "tax" / "income"
    (base / "main").mkdir(parents=True)
    (base / "main" / "flat_rate.yaml").write_text("description: Georgia flat income tax rate.\nvalues: {2026-01-01: 0.0519}\n")
    (base / "main" / "single.yaml").write_text("description: Georgia single brackets.\nbrackets:\n  - threshold: {values: {2026-01-01: 0}}\n    rate: {values: {2026-01-01: 0.01}}\n")
    (base / "exemptions.yaml").write_text(
        "personal:\n  description: Personal exemption.\n  values: {2026-01-01: 2700}\n"
        "dependent:\n  description: Dependent exemption.\n  values: {2026-01-01: 3000}\n"
        "metadata: {unit: currency-USD}\n"
    )
    (base / "index.yaml").write_text("description: Georgia income tax.\n")
    (base / "deductions").mkdir()
    (base / "deductions" / "standard.yaml").write_text(
        "description: Georgia standard deduction.\nmetadata: {breakdown: [filing_status]}\n"
        "JOINT: {2026-01-01: 24000}\nSINGLE: {2026-01-01: 12000}\n"
    )
    # A placeholder date PyYAML can't build as a date.
    (base / "main" / "placeholder.yaml").write_text("description: Placeholder.\nvalues: {0000-01-01: 0}\n")
    (tmp_path / "gov" / "states" / "co").mkdir(parents=True)
    index = tc.parameter_index("GA", root=tmp_path)
    assert index == [
        ("gov.states.ga.tax.income.deductions.standard", "Georgia standard deduction. [breakdown: JOINT, SINGLE]"),
        ("gov.states.ga.tax.income.exemptions.personal", "Personal exemption."),
        ("gov.states.ga.tax.income.exemptions.dependent", "Dependent exemption."),
        ("gov.states.ga.tax.income.main.flat_rate", "Georgia flat income tax rate."),
        ("gov.states.ga.tax.income.main.placeholder", "Placeholder."),
        ("gov.states.ga.tax.income.main.single", "Georgia single brackets."),
    ]
    known = {path for path, _ in index}
    breakdowns = {path for path, desc in index if tc.BREAKDOWN_MARK in desc}
    assert tc.is_known_parameter("gov.states.ga.tax.income.deductions.standard.JOINT", known, breakdowns)
    assert not tc.is_known_parameter("gov.states.ga.tax.income.exemptions.personal.JOINT", known, breakdowns)
    assert tc.is_known_parameter("gov.states.ga.tax.income.main.single.brackets[2].rate", known)
    assert tc.is_known_parameter("gov.states.ga.tax.income.main.single[0].threshold", known)
    assert not tc.is_known_parameter("gov.states.ga.tax.income.main.married[0].rate", known)
    assert tc.parameter_index("CO", root=tmp_path) == []
    assert "unavailable" in tc.format_index([], "GA")


def test_html_text_and_short_pages():
    html = "<html><style>p{}</style><body><h1>HB 12</h1><p>" + "Section 1. " * 40 + "</p><script>x()</script></body></html>"
    text = tc.html_to_text(html)
    assert text.startswith("HB 12 Section 1.")
    assert "x()" not in text and "p{}" not in text

    class Resp:
        def __init__(self, body, kind):
            self.text, self.content = body, body.encode()
            self.headers = {"content-type": kind}

        def raise_for_status(self):
            pass

    class Session:
        def __init__(self, resp):
            self.resp = resp

        def get(self, url, timeout, headers):
            return self.resp

    got = tc.fetch_bill_text("https://example.gov/hb12", session=Session(Resp(html, "text/html")))
    assert got["source"] == "bill_text" and len(got["sha256"]) == 64
    # A viewer shell with almost no text is not the bill.
    assert tc.fetch_bill_text("https://x", session=Session(Resp("<p>Loading</p>", "text/html"))) is None
    assert tc.fetch_bill_text(None) is None


@pytest.mark.parametrize(
    "status, action, points",
    [
        ("Passed", "Sent to Governor", 20),
        ("In committee", "Reported favorably with substitute", 12),
        ("Introduced", "Referred to Ways and Means", 6),
        ("Prefiled", "", 4),
        ("", "", 4),
    ],
)
def test_stage_points(status, action, points):
    assert tc.stage_points({"status": status, "last_action": action}) == points


def test_companion_bill_from_the_other_chamber():
    senate = {**BILL, "bill_id": 2, "bill_number": "SB 40"}
    other_session = {**BILL, "bill_id": 3, "bill_number": "SB 41", "session_name": "2025_26"}
    house_twin = {**BILL, "bill_id": 4, "bill_number": "HB 99"}
    assert tc.companion_of(BILL, [BILL, senate, other_session, house_twin]) is senate
    assert tc.companion_of(BILL, [BILL, other_session, house_twin]) is None


def test_priority_score_bounds():
    assert tc.priority_score("niche", "small", {"stage_points": 4}) == 19
    assert tc.priority_score(
        "broad", "large", {"stage_points": 20, "bipartisan": True, "companion": "SB 1", "sponsors": 12}
    ) == 100


class _FakeTable:
    def __init__(self, missing):
        self.missing, self.saved, self._pending = missing, [], None

    def update(self, data):
        self._pending = dict(data)
        return self

    def eq(self, key, value):
        return self

    def execute(self):
        if self.missing and "priority_score" in self._pending:
            raise Exception("{'code': 'PGRST204', 'message': \"Could not find the 'priority_score' column\"}")
        self.saved.append(self._pending)


class _FakeSupabase:
    def __init__(self, missing):
        self.t = _FakeTable(missing)

    def table(self, name):
        assert name == "processed_bills"
        return self.t


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    monkeypatch.setattr(tc, "_V2_COLUMNS_MISSING", False)


def test_save_writes_v2_fields_and_skips_unmodelable():
    supabase = _FakeSupabase(missing=False)
    result = tc.triage_bill(client_returning(reply({**GOOD, "modelability": 8, "reform_type": "not_modelable"})), BILL, INDEX, None)
    tc.save_triage(supabase, 1, result, "2027-01-02T00:00:00+00:00")
    saved = supabase.t.saved[0]
    assert saved["confidence_score"] == 8
    assert saved["skipped_reason"] == "not_modelable"
    assert saved["priority_score"] == result["priority_score"]
    assert saved["triaged_at"] == "2027-01-02T00:00:00+00:00"
    assert "dropped_parameters" not in saved


def test_save_falls_back_to_v1_columns_once(capsys):
    supabase = _FakeSupabase(missing=True)
    result = tc.triage_bill(client_returning(reply(GOOD)), BILL, INDEX, None)
    tc.save_triage(supabase, 1, result, "now")
    tc.save_triage(supabase, 2, result, "now")
    assert [sorted(s) for s in supabase.t.saved] == [["confidence_score", "reform_type", "scoring_reasoning"]] * 2
    assert capsys.readouterr().out.count("011_add_triage_v2_fields.sql") == 1


def test_claude_code_client_runs_the_cli_with_the_same_prompt_and_schema(monkeypatch):
    calls = []
    monkeypatch.setenv("ANTHROPIC_API_KEY", "should-not-be-passed")

    def runner(cmd, input, capture_output, text, timeout, env):
        calls.append({"cmd": cmd, "input": input, "env": env})
        out = {"is_error": False, "subtype": "success", "structured_output": GOOD}
        return types.SimpleNamespace(stdout=json.dumps(out), stderr="")

    client = tc.ClaudeCodeClient(runner=runner)
    result = tc.triage_bill(client, BILL, INDEX, None)
    assert result["confidence_score"] == 92
    (call,) = calls
    cmd = call["cmd"]
    assert cmd[:2] == ["claude", "-p"]
    assert cmd[cmd.index("--model") + 1] == "claude-sonnet-5-5"
    assert cmd[cmd.index("--system-prompt") + 1] == tc.SYSTEM_PROMPT
    assert json.loads(cmd[cmd.index("--json-schema") + 1]) == tc.OUTPUT_SCHEMA
    assert cmd[cmd.index("--tools") + 1] == ""
    assert "--no-session-persistence" in cmd
    assert call["input"].startswith("Parameter list for GA")
    # The CLI uses its own login; an API key in the environment would win.
    assert "ANTHROPIC_API_KEY" not in call["env"]


def test_claude_code_client_errors(monkeypatch):
    def reply_with(out, stdout=None):
        return lambda *a, **k: types.SimpleNamespace(stdout=stdout or json.dumps(out), stderr="boom")

    with pytest.raises(RuntimeError, match="did not score"):
        tc.ClaudeCodeClient(runner=reply_with({"is_error": True, "subtype": "error_max_turns"})).triage("i", "p")
    with pytest.raises(RuntimeError, match="no structured output"):
        tc.ClaudeCodeClient(runner=reply_with({"is_error": False, "result": "hi"})).triage("i", "p")
    with pytest.raises(RuntimeError, match="failed: boom"):
        tc.ClaudeCodeClient(runner=reply_with({}, stdout="not json")).triage("i", "p")


@pytest.mark.parametrize(
    "modelability, priority, band",
    [
        (95, None, "auto_encode"),
        (80, 10, "auto_encode"),
        (79, 50, "review"),
        (60, 50, "review"),
        (60, 49, "hold"),
        (59, 90, "hold"),
        (20, 0, "hold"),
        (19, 90, "not_modelable"),
    ],
)
def test_triage_band(modelability, priority, band):
    assert tc.triage_band(modelability, priority) == band

