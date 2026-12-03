"""Triage v2: one scoring path for /triage-bills and the daily pipeline.

A bill gets two scores:

- modelability (0-100, the rubric triage has always used): can PolicyEngine
  model it by changing existing parameters (80-100), with new parameters or
  light structure (50-79), only with new code (20-49), or not at all (0-19);
- priority (0-100): how much an analysis would matter, from the model's read
  of breadth and fiscal size plus signals the import records (stage,
  bipartisan sponsors, a companion bill, cosponsors).

Two things ground the modelability score that v1 lacked. The model reads the
bill's text (the import's bill_text_url), not only its title. And it reads
the state's parameter list from the installed policyengine-us package, not
from api.policyengine.org (which needs a credential since 2026-11-17), and
names the parameters a bill would change; paths not in the list are dropped.

Each score records TRIAGE_VERSION, the model, the text source and a SHA-256
of the text, so a bill whose text changes can be found and re-triaged.
"""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import os
import re
from html.parser import HTMLParser
from pathlib import Path

TRIAGE_VERSION = "v2-2026-12"
# The team moved triage to Claude Sonnet 5.5 in #222; override per run.
TRIAGE_MODEL = os.environ.get("TRIAGE_MODEL", "claude-sonnet-5-5")
# Bill text sent to the model, in characters. Longer bills are cut and the
# score records that the model read an excerpt (text_truncated).
MAX_TEXT_CHARS = 40_000

# The bands triage sorts bills into, set from the 2026 backtest
# (scripts/triage_backtest.py, 2 December 2026): 80+ flagged about 7% of
# scored bills, one in five of them analyzed in 2026; 60-79 with priority 50+
# brings recall of the analyzed bills to about 72%.
AUTO_ENCODE_MIN_MODELABILITY = 80   # /encode-bill runs headless (p452)
REVIEW_MIN_MODELABILITY = 60        # a person decides
REVIEW_MIN_PRIORITY = 50
NOT_MODELABLE_BELOW = 20


def triage_band(modelability: int, priority: int | None) -> str:
    """auto_encode, review, hold or not_modelable."""
    if modelability < NOT_MODELABLE_BELOW:
        return "not_modelable"
    if modelability >= AUTO_ENCODE_MIN_MODELABILITY:
        return "auto_encode"
    if modelability >= REVIEW_MIN_MODELABILITY and (priority or 0) >= REVIEW_MIN_PRIORITY:
        return "review"
    return "hold"


REFORM_TYPES = ["parametric", "structural", "not_modelable", "unknown"]
BREADTH = ["broad", "targeted", "niche"]
FISCAL = ["large", "medium", "small", "unknown"]

SYSTEM_PROMPT = """You triage U.S. legislative bills (state or federal) for PolicyEngine, a microsimulation model of household taxes and benefits at the federal and state levels.

Score MODELABILITY 0-100:
- 80-100 parametric: changes only the VALUE of parameters that already exist (a tax rate, credit percentage, threshold, standard deduction amount, EITC match). Every parameter it changes must be in the state's parameter list you are given.
- 50-79 structural: adds or removes brackets, creates a credit with a simple formula, or restructures an existing program; needs new parameter entries or light code.
- 20-49 structural: an entirely new program or complex eligibility rules needing significant new code.
- 0-19 not_modelable: administrative, procedural, enforcement, or outside household tax-and-benefit scope. That includes corporate, business, windfall and excise taxes, tariffs, local property tax levies and assessments, benefit-fraud procedures, occupation-specific rules, theft or casualty losses, niche credits (conservation, long-term care), disaster-specific relief, and trust taxation.
Adding a bracket is structural (50-79) even though brackets are parameters. A new credit is structural. Exempting overtime or tips is structural (a new exclusion variable).

List CANDIDATE_PARAMETERS: the parameter paths, copied exactly from the list, that the bill would change. Leave it empty when no listed parameter fits or the list is unavailable. Never invent a path.

Judge BREADTH: broad (most filers or most benefit recipients in the state), targeted (a defined group such as families with children, seniors or low-income workers), or niche (a small group).
Judge FISCAL size from the text: large (roughly $100 million a year or more for a state, $10 billion for federal), medium, small, or unknown when the text gives no basis.

Base every judgment on the bill text when it is given, otherwise on the title and summary, and say in the reasoning which one you used. Reasoning is one sentence."""

OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "modelability": {"type": "integer"},
        "reform_type": {"type": "string", "enum": REFORM_TYPES},
        "candidate_parameters": {"type": "array", "items": {"type": "string"}},
        "breadth": {"type": "string", "enum": BREADTH},
        "fiscal_size": {"type": "string", "enum": FISCAL},
        "reasoning": {"type": "string"},
    },
    "required": [
        "modelability",
        "reform_type",
        "candidate_parameters",
        "breadth",
        "fiscal_size",
        "reasoning",
    ],
    "additionalProperties": False,
}

# Federal bills: the parameter subtrees a household bill touches.
FEDERAL_SUBTREES = ["gov/irs", "gov/usda/snap", "gov/ssa", "gov/hhs"]


# ============== Parameter list ==============

def parameters_root() -> Path | None:
    """The installed policyengine-us parameters directory, or None.

    PE_US_PARAMETERS_DIR overrides it. The package is found without being
    imported, so `pip install --no-deps policyengine-us` is enough."""
    override = os.environ.get("PE_US_PARAMETERS_DIR")
    if override:
        return Path(override)
    spec = importlib.util.find_spec("policyengine_us")
    if not spec or not spec.submodule_search_locations:
        return None
    root = Path(list(spec.submodule_search_locations)[0]) / "parameters"
    return root if root.is_dir() else None


# Keys in a parameter file that describe it rather than name a child.
_META_KEYS = {"description", "metadata", "reference", "documentation", "values", "brackets"}
_BRACKET_PATH = re.compile(r"^(.*)\[\d+\]\.(rate|threshold|amount|base)$")


_DATE_KEY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _short(description) -> str:
    return " ".join(str(description or "").split())[:160]
BREAKDOWN_MARK = " [breakdown: "


def _children(node: dict) -> dict:
    return {k: v for k, v in node.items() if k not in _META_KEYS}


def _is_leaf(node) -> bool:
    """A value series: a scalar, {values: …}, or a dict keyed by dates."""
    if not isinstance(node, dict):
        return True
    if "values" in node:
        return True
    keys = _children(node)
    return bool(keys) and all(_DATE_KEY.match(str(k)) for k in keys)


def _is_bare_series(node) -> bool:
    """A scalar or a dict keyed only by dates: one category's values in a
    breakdown. A child with its own description or values key is a separate
    parameter instead."""
    if not isinstance(node, dict):
        return True
    return bool(node) and all(_DATE_KEY.match(str(k)) for k in node)


def _is_breakdown(node) -> bool:
    """A parameter broken down by a category (filing status, zone, household
    size): every child is a bare value series or another breakdown."""
    if not isinstance(node, dict) or "values" in node or "brackets" in node:
        return False
    kids = _children(node)
    return bool(kids) and not _is_leaf(node) and all(
        _is_bare_series(child) or _is_breakdown(child) for child in kids.values()
    )


def _parameters_in(prefix: str, node, inherited: str = ""):
    """Every parameter in one YAML node: a dict with values (a parameter),
    brackets (a scale) or dated keys, a breakdown by category (listed once,
    with its categories), else its non-metadata children, recursively."""
    if not isinstance(node, dict):
        return
    description = node.get("description") or inherited
    if "values" in node or "brackets" in node or _is_leaf(node):
        yield prefix, _short(description)
        return
    if _is_breakdown(node):
        keys = [str(k) for k in _children(node)]
        shown = ", ".join(keys[:8]) + (", …" if len(keys) > 8 else "")
        yield prefix, f"{_short(description)}{BREAKDOWN_MARK}{shown}]"
        return
    for key, child in node.items():
        if key in _META_KEYS or not isinstance(child, dict):
            continue
        yield from _parameters_in(f"{prefix}.{key}", child, "")


def _load_yaml(text: str):
    """YAML without date parsing: parameter files key values by date, and
    some use placeholder dates such as 0000-01-01 that PyYAML rejects."""
    import yaml

    class NoDates(yaml.SafeLoader):
        pass

    NoDates.yaml_implicit_resolvers = {
        first: [(tag, rx) for tag, rx in resolvers if tag != "tag:yaml.org,2002:timestamp"]
        for first, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
    }
    return yaml.load(text, Loader=NoDates)


def is_known_parameter(path: str, known: set[str], breakdowns: set[str] = frozenset()) -> bool:
    """A listed parameter, a bracket of a listed scale (…brackets[2].rate or
    …[2].rate), or a category of a listed breakdown (….JOINT)."""
    if path in known:
        return True
    match = _BRACKET_PATH.match(path)
    if match:
        base = match.group(1)
        if base in known or base.removesuffix(".brackets") in known:
            return True
    parts = path.split(".")
    return any(".".join(parts[:i]) in breakdowns for i in range(len(parts) - 1, 0, -1))


def parameter_index(state: str, root: Path | None = None) -> list[tuple[str, str]]:
    """(dotted path, description) for every parameter of a state, or of the
    federal household subtrees for "US": each file's parameters and scales,
    nested ones included. Empty when the package is missing."""

    root = root if root is not None else parameters_root()
    if root is None:
        return []
    if state.upper() == "US":
        dirs = [root / sub for sub in FEDERAL_SUBTREES]
    else:
        dirs = [root / "gov" / "states" / state.lower()]
    out = []
    for base in dirs:
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.yaml")):
            rel = path.relative_to(root).with_suffix("")
            if rel.name == "index":
                continue  # a folder's own metadata, not a parameter
            dotted = ".".join(rel.parts)
            try:
                data = _load_yaml(path.read_text()) or {}
            except Exception as e:
                print(f"  Warning: could not read parameter file {rel}: {e}")
                continue
            out.extend(_parameters_in(dotted, data))
    return out


def format_index(index: list[tuple[str, str]], state: str) -> str:
    if not index:
        return (
            f"Parameter list for {state}: unavailable (policyengine-us is not "
            "installed). Leave candidate_parameters empty."
        )
    lines = [f"{path} — {desc}" if desc else path for path, desc in index]
    return f"Parameter list for {state} ({len(lines)} parameters):\n" + "\n".join(lines)


# ============== Bill text ==============

class _TextOnly(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self._skip += 1

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self._skip:
            self._skip -= 1

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def html_to_text(html: str) -> str:
    parser = _TextOnly()
    parser.feed(html)
    return re.sub(r"\s+", " ", " ".join(parser.parts)).strip()


def pdf_to_text(data: bytes) -> str:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    text = " ".join((page.extract_text() or "") for page in reader.pages)
    return re.sub(r"\s+", " ", text).strip()


def fetch_bill_text(url: str | None, session=None, timeout: int = 30) -> dict | None:
    """The bill's text from its URL: {"text", "sha256", "source"}. None when
    there is no URL or the fetch fails; triage then reads the summary."""
    if not url:
        return None
    import requests

    get = (session or requests).get
    try:
        response = get(
            url, timeout=timeout, headers={"User-Agent": "PolicyEngine bill triage"}
        )
        response.raise_for_status()
    except Exception:
        return None
    kind = (response.headers.get("content-type") or "").lower()
    try:
        if "pdf" in kind or response.content[:5] == b"%PDF-":
            text = pdf_to_text(response.content)
        else:
            text = html_to_text(response.text)
    except Exception:
        return None
    if len(text) < 200:
        # A landing page or a viewer shell, not the bill.
        return None
    return {
        "text": text,
        "sha256": hashlib.sha256(text.encode()).hexdigest(),
        "source": "bill_text",
    }


# ============== Priority ==============

STAGE_POINTS = [
    # (pattern in status/last action, points), first match wins
    (r"signed|enacted|chaptered|became law|effective", 20),
    (r"passed both|enrolled|sent to (the )?governor|to governor", 20),
    (r"passed|third reading|read third time|adopted", 16),
    (r"reported|do pass|favorabl|committee substitute|amended in committee", 12),
    (r"referred|committee|first reading|introduced|read first time", 6),
    (r"prefiled|pre-filed|prefile", 4),
]
BREADTH_POINTS = {"broad": 40, "targeted": 25, "niche": 10}
FISCAL_POINTS = {"large": 25, "medium": 15, "small": 5, "unknown": 10}


def stage_points(bill: dict) -> int:
    text = f"{bill.get('status') or ''} {bill.get('last_action') or ''}".lower()
    for pattern, points in STAGE_POINTS:
        if re.search(pattern, text):
            return points
    return 4


def companion_of(bill: dict, others: list[dict]) -> dict | None:
    """Another bill in the same state and session with the same title from
    the other chamber (HB vs SB, A vs S)."""
    def chamber(number):
        return (number or "").strip().upper()[:1]

    def norm(title):
        return re.sub(r"[^a-z0-9]+", " ", (title or "").lower()).strip()

    mine = norm(bill.get("title"))
    if len(mine) < 20:
        return None
    for other in others:
        if other is bill or other.get("bill_id") == bill.get("bill_id"):
            continue
        if (
            other.get("state") == bill.get("state")
            and other.get("session_name") == bill.get("session_name")
            and chamber(other.get("bill_number")) != chamber(bill.get("bill_number"))
            and norm(other.get("title")) == mine
        ):
            return other
    return None


def priority_signals(bill: dict, others: list[dict] | None = None) -> dict:
    sponsors = bill.get("sponsors") or []
    parties = {
        (s.get("party") or "").split()[0].lower()
        for s in sponsors
        if s.get("party")
    }
    companion = companion_of(bill, others or [])
    return {
        "stage_points": stage_points(bill),
        "sponsors": len(sponsors),
        "bipartisan": len(parties & {"democratic", "republican"}) == 2,
        "companion": companion.get("bill_number") if companion else None,
    }


def priority_score(breadth: str, fiscal: str, signals: dict) -> int:
    """0-100. Breadth up to 40, fiscal size up to 25, stage up to 20, and 5
    each for bipartisan sponsors, a companion bill and ten or more sponsors.
    The weights are a starting point; scripts/triage_backtest.py checks them
    against which 2026 bills were analyzed."""
    points = BREADTH_POINTS.get(breadth, 10) + FISCAL_POINTS.get(fiscal, 10)
    points += signals.get("stage_points", 4)
    points += 5 if signals.get("bipartisan") else 0
    points += 5 if signals.get("companion") else 0
    points += 5 if signals.get("sponsors", 0) >= 10 else 0
    return max(0, min(100, points))


# ============== Scoring ==============

def bill_prompt(bill: dict, text: dict | None) -> tuple[str, bool]:
    jurisdiction = (
        "Federal (U.S. Congress)" if bill.get("state") == "US" else f"State: {bill.get('state')}"
    )
    lines = [
        f"Jurisdiction: {jurisdiction}",
        f"Bill: {bill.get('state')} {bill.get('bill_number')}",
        f"Session: {bill.get('session_name') or 'unknown'}",
        f"Status: {bill.get('status') or ''} — {bill.get('last_action') or ''}".rstrip(" —"),
        f"Title: {bill.get('title') or ''}",
        f"Summary: {bill.get('description') or bill.get('title') or ''}",
    ]
    truncated = False
    if text:
        body = text["text"]
        if len(body) > MAX_TEXT_CHARS:
            body = body[:MAX_TEXT_CHARS]
            truncated = True
            lines.append(
                f"Bill text (the first {MAX_TEXT_CHARS:,} characters of "
                f"{len(text['text']):,}):"
            )
        else:
            lines.append("Bill text:")
        lines.append(body)
    else:
        lines.append("Bill text: not available; judge from the title and summary.")
    lines.append("\nTriage this bill.")
    return "\n".join(lines), truncated


class ClaudeCodeClient:
    """Score through the Claude Code CLI (`claude -p`) instead of the API.

    For local runs (the backtest, /triage-bills): the requests use whatever
    login Claude Code has, such as a Claude Max subscription, so no API key
    is needed. Same system prompt, schema and model; no tools, no saved
    session. GitHub Actions has no such login and uses the API.
    """

    def __init__(self, binary: str = "claude", timeout: int = 300, runner=None):
        import subprocess

        self.binary = binary
        self.timeout = timeout
        self.run = runner or subprocess.run

    def triage(self, index_text: str, prompt: str) -> dict:
        env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}
        done = self.run(
            [
                self.binary,
                "-p",
                "--output-format", "json",
                "--model", TRIAGE_MODEL,
                "--effort", "low",
                "--system-prompt", SYSTEM_PROMPT,
                "--json-schema", json.dumps(OUTPUT_SCHEMA),
                "--tools", "",
                "--no-session-persistence",
            ],
            input=f"{index_text}\n\n{prompt}",
            capture_output=True,
            text=True,
            timeout=self.timeout,
            env=env,
        )
        try:
            out = json.loads(done.stdout)
        except json.JSONDecodeError:
            raise RuntimeError(f"claude -p failed: {(done.stderr or done.stdout)[:300]}")
        if out.get("is_error") or out.get("safety_stops"):
            raise RuntimeError(f"claude -p did not score the bill: {out.get('subtype') or out.get('result')}")
        result = out.get("structured_output")
        if not isinstance(result, dict):
            raise RuntimeError("claude -p returned no structured output")
        return result


def call_model(client, index_text: str, prompt: str) -> dict:
    """One structured-output request. The system prompt and the state's
    parameter list are cached, so bills from one state share that prefix.
    A ClaudeCodeClient scores through the Claude Code CLI instead."""
    if isinstance(client, ClaudeCodeClient):
        return client.triage(index_text, prompt)
    response = client.beta.messages.create(
        model=TRIAGE_MODEL,
        # Thinking counts toward max_tokens; the reply itself is short JSON.
        max_tokens=8192,
        output_config={
            "effort": "low",
            "format": {"type": "json_schema", "schema": OUTPUT_SCHEMA},
        },
        # A safety decline re-runs on a fallback model in the same call.
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        system=[{"type": "text", "text": SYSTEM_PROMPT}],
        messages=[
            {
                "role": "user",
                "content": [
                    {
                        "type": "text",
                        "text": index_text,
                        "cache_control": {"type": "ephemeral"},
                    },
                    {"type": "text", "text": prompt},
                ],
            }
        ],
    )
    if response.stop_reason == "refusal":
        details = getattr(response, "stop_details", None)
        category = getattr(details, "category", None) or "unspecified"
        raise RuntimeError(f"Claude declined to triage this bill (category: {category})")
    if response.stop_reason == "max_tokens":
        raise RuntimeError("Response hit max_tokens before the JSON was complete")
    text = "".join(b.text for b in response.content if b.type == "text")
    return json.loads(text)


def triage_bill(
    client,
    bill: dict,
    index: list[tuple[str, str]],
    text: dict | None,
    others: list[dict] | None = None,
) -> dict:
    """Score one bill. Returns the row fields triage writes (save_triage)."""
    prompt, truncated = bill_prompt(bill, text)
    raw = call_model(client, format_index(index, bill.get("state", "")), prompt)
    known = {path for path, _ in index}
    breakdowns = {path for path, desc in index if BREAKDOWN_MARK in desc}
    candidates = [
        p
        for p in raw.get("candidate_parameters", [])
        if is_known_parameter(p, known, breakdowns)
    ]
    modelability = max(0, min(100, int(raw["modelability"])))
    signals = priority_signals(bill, others)
    reform_type = raw["reform_type"]
    if modelability >= 80 and not candidates and index:
        # Parametric means existing parameters; none named means it isn't.
        modelability = 79
        reform_type = "structural"
    return {
        "confidence_score": modelability,
        "reform_type": reform_type,
        "scoring_reasoning": raw["reasoning"][:500],
        "priority_score": priority_score(raw["breadth"], raw["fiscal_size"], signals),
        "priority_signals": {
            **signals,
            "breadth": raw["breadth"],
            "fiscal_size": raw["fiscal_size"],
        },
        "candidate_parameters": candidates,
        "triage_version": TRIAGE_VERSION,
        "triage_model": TRIAGE_MODEL,
        "triage_text_source": text["source"] if text else "summary",
        "triage_text_truncated": truncated,
        "bill_text_sha256": text["sha256"] if text else None,
        "dropped_parameters": [
            p
            for p in raw.get("candidate_parameters", [])
            if not is_known_parameter(p, known, breakdowns)
        ],
    }


# ============== Saving ==============

# Columns added by scripts/sql/011_add_triage_v2_fields.sql. Until it runs,
# saves keep v1's three columns and print one warning.
V2_COLUMNS = (
    "priority_score",
    "priority_signals",
    "candidate_parameters",
    "triage_version",
    "triage_model",
    "triage_text_source",
    "triage_text_truncated",
    "bill_text_sha256",
    "triaged_at",
)
_V2_COLUMNS_MISSING = False


def _missing_column(err) -> bool:
    text = str(err)
    return "PGRST204" in text or ("column" in text and any(c in text for c in V2_COLUMNS))


def save_triage(supabase, bill_id, result: dict, now: str) -> None:
    global _V2_COLUMNS_MISSING
    update = {
        "confidence_score": result["confidence_score"],
        "reform_type": result["reform_type"],
        "scoring_reasoning": result["scoring_reasoning"],
    }
    if result["confidence_score"] < NOT_MODELABLE_BELOW:
        update["skipped_reason"] = "not_modelable"
    if not _V2_COLUMNS_MISSING:
        update.update({c: result.get(c) for c in V2_COLUMNS if c != "triaged_at"})
        update["triaged_at"] = now
    table = supabase.table("processed_bills")
    try:
        table.update(update).eq("bill_id", bill_id).execute()
    except Exception as e:
        if _V2_COLUMNS_MISSING or not _missing_column(e):
            raise
        _V2_COLUMNS_MISSING = True
        print(
            "  Warning: processed_bills has no triage v2 columns yet "
            "(apply scripts/sql/011_add_triage_v2_fields.sql); saving the "
            "v1 fields only"
        )
        for c in V2_COLUMNS:
            update.pop(c, None)
        table.update(update).eq("bill_id", bill_id).execute()
