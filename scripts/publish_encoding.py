#!/usr/bin/env python3
"""Check one auto-encode run's files and publish them (p452).

The auto-encode workflow's encode job runs /encode-bill --ci with no
Supabase key and no GitHub token, and leaves its files in encode-out/. The
publish job runs this script on a fresh runner that never runs the model. It
treats every file in encode-out/ as untrusted data: it parses and checks
them and never runs them. Then it:

  1. builds the research and reform_impacts rows (encode-out/artifact.json),
     taking the ID, state, status (in_review), bill ID and intake fields from
     the bill's processed_bills row, never from the model's files;
  2. upserts them with publish_analysis.upload, stored-dataset check
     included, which overwrites a row an earlier failed run left in review;
  3. adds the description to src/data/analysisDescriptions.js, commits only
     that file to bill/{research id}, pushes it and opens the review PR, as
     a draft with the needs-attention label when the result is more than 50%
     from the best external estimate or there is none.

It always writes encode-out/result.json, which select_for_encoding.py
--record reads. Its "outcome" is one of:

  not_run          the encode step never started (a setup failure)
  error            also when the encode step didn't succeed (it failed, timed
                   out or hit the budget), whatever outcome.json says
  structural       passed through from the model, with its reason
  not_modelable    passed through from the model, with its reason
  no_writes        --dry-run: everything built and checked, nothing written
  pr_opened        with pr_url
  error            with a short reason; the script exits 1

The files the encode job leaves in encode-out/:

  encode-step.txt       the encode step's outcome, written by the workflow
  outcome.json          {"outcome": "ready" | "structural" | "not_modelable" | "error",
                         "difference_pct": 12.4, "reason": "..."}
  research.json         {"title", "description", "url", "key_findings"}
  reform.json           {"reform_params": {...}, "provisions": [...]}
  analysis-{year}.json  compute_impacts.py --output, one file per year
  pr.md                 the PR body below the header this script writes

Usage:
    python scripts/publish_encoding.py --research-id ga-hb12-2027 --bill-id 123 \\
        --record-file encode-in/123.json --out-dir encode-out --run-url URL [--dry-run]
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import subprocess
import sys
import traceback
from pathlib import Path
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).parent))

from bill_identity import session_start_year  # noqa: E402
from publish_analysis import UploadRefused, upload  # noqa: E402
from refresh_bill_status import ABBR_TO_STATE  # noqa: E402

DEFAULT_REPO = "PolicyEngine/state-legislative-tracker"
DESCRIPTIONS_FILE = "src/data/analysisDescriptions.js"
# More than this far from the best external estimate opens a draft.
DRAFT_OVER_PCT = 50
MAX_FILE_BYTES = 5_000_000
REASON_MAX = 500
TITLE_MAX = 300
DESCRIPTION_MAX = 4000
URL_MAX = 2048
FINDINGS_MAX = 30
FINDING_MAX = 2000
PROVISIONS_MAX = 60
PROVISION_TEXT_MAX = 4000
PARAMETER_MAX = 300
PR_TITLE_MAX = 250
# GitHub refuses a PR body over 65,536 characters.
PR_BODY_MAX = 60_000
TRUNCATED_NOTE = "\n\n_The body was cut to fit GitHub's limit; the run's artifacts hold the rest._\n"
ANALYSIS_FILE_RE = re.compile(r"analysis-(\d{4})\.json")
# The fields compute_impacts.py --output writes into its reform_impacts record.
ANALYSIS_FIELDS = (
    "id", "computed", "computed_at", "budgetary_impact", "poverty_impact",
    "child_poverty_impact", "winners_losers", "decile_impact", "district_impacts",
    "reform_params", "baseline_params", "model_notes", "policyengine_us_version",
    "dataset_name", "dataset_version",
)
IMPACT_FIELDS = (
    "budgetary_impact", "poverty_impact", "child_poverty_impact", "winners_losers",
    "decile_impact",
)
NOTE_FIELDS = ("analysis_year", "district_congress", "district_dataset_revision")
# Outputs this script writes. A file of the same name the model left in
# encode-out/ is deleted first, so record never reads a planted result.
OUTPUT_FILES = ("result.json", "artifact.json", "pr-body.md")
PARAMETER_RE = re.compile(r"[A-Za-z0-9_.\[\]-]+")
PR_URL_RE = re.compile(r"https://github\.com/[\w.-]+/[\w.-]+/pull/(\d+)")


class Refused(Exception):
    """A check failed; the message is the short reason."""


# ---------------------------------------------------------------------------
# Reading untrusted files
# ---------------------------------------------------------------------------

def _read_text(path: Path) -> str:
    if not path.is_file():
        raise Refused(f"{path.name} is missing")
    if path.stat().st_size > MAX_FILE_BYTES:
        raise Refused(f"{path.name} is larger than {MAX_FILE_BYTES} bytes")
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        raise Refused(f"{path.name} is not UTF-8 text") from None


def _read_json(path: Path):
    text = _read_text(path)
    try:
        return json.loads(text)
    except ValueError:
        raise Refused(f"{path.name} is not valid JSON") from None


def _string(value, field, limit, allow_empty=False) -> str:
    if not isinstance(value, str):
        raise Refused(f"{field} must be a string")
    if not allow_empty and not value.strip():
        raise Refused(f"{field} is empty")
    if len(value) > limit:
        raise Refused(f"{field} is longer than {limit} characters")
    return value


def _url(value, field) -> str:
    _string(value, field, URL_MAX)
    parsed = urlparse(value)
    if parsed.scheme not in ("http", "https") or not parsed.netloc or re.search(r"\s", value):
        raise Refused(f"{field} must be an http or https URL")
    return value


def _one_line(text: str) -> str:
    return " ".join(text.split())


def short_reason(value) -> str:
    """The model's reason as one line of at most REASON_MAX characters."""
    return _one_line(value)[:REASON_MAX] if isinstance(value, str) else ""


def read_marker(out_dir: Path) -> str | None:
    """The encode step's outcome as the workflow wrote it, or None."""
    path = out_dir / "encode-step.txt"
    if not path.is_file():
        return None
    return path.read_text(encoding="utf-8", errors="replace").strip()[:20]


def clean_research(raw) -> dict:
    """research.json's title, description, url and key_findings, checked.
    Every other field is dropped."""
    if not isinstance(raw, dict):
        raise Refused("research.json must be a JSON object")
    title = _one_line(_string(raw.get("title"), "research.json title", TITLE_MAX))
    description = _string(raw.get("description"), "research.json description", DESCRIPTION_MAX)
    url = raw.get("url")
    url = None if url in (None, "") else _url(url, "research.json url")
    findings = raw.get("key_findings")
    if findings is None:
        findings = []
    if not isinstance(findings, list) or len(findings) > FINDINGS_MAX:
        raise Refused(f"research.json key_findings must be a list of at most {FINDINGS_MAX} strings")
    for item in findings:
        _string(item, "research.json key_findings item", FINDING_MAX)
    return {"title": title, "description": description, "url": url, "key_findings": findings}


def clean_reform(raw) -> tuple[dict, list]:
    """reform.json's reform_params and provisions, checked. A provision
    keeps label, baseline, reform and explanation, plus parameter,
    parameters and bill_section when given."""
    if not isinstance(raw, dict):
        raise Refused("reform.json must be a JSON object")
    params = raw.get("reform_params")
    if not isinstance(params, dict) or not params or not all(isinstance(k, str) and k for k in params):
        raise Refused("reform.json reform_params must be a non-empty object")
    provisions = raw.get("provisions")
    if not isinstance(provisions, list) or not provisions or len(provisions) > PROVISIONS_MAX:
        raise Refused(f"reform.json provisions must be a list of 1 to {PROVISIONS_MAX} objects")
    cleaned = []
    for n, raw_item in enumerate(provisions, 1):
        field = f"reform.json provision {n}"
        if not isinstance(raw_item, dict):
            raise Refused(f"{field} must be an object")
        item = {"label": _string(raw_item.get("label"), f"{field} label", PROVISION_TEXT_MAX)}
        for key in ("baseline", "reform", "explanation"):
            item[key] = _string(raw_item.get(key), f"{field} {key}", PROVISION_TEXT_MAX, allow_empty=True)
        if raw_item.get("parameter") is not None:
            item["parameter"] = _string(raw_item["parameter"], f"{field} parameter", PARAMETER_MAX)
        if raw_item.get("parameters") is not None:
            values = raw_item["parameters"]
            if not isinstance(values, list):
                raise Refused(f"{field} parameters must be a list of strings")
            item["parameters"] = [_string(v, f"{field} parameters item", PARAMETER_MAX) for v in values]
        if raw_item.get("bill_section") is not None:
            item["bill_section"] = _string(raw_item["bill_section"], f"{field} bill_section", PROVISION_TEXT_MAX)
        cleaned.append(item)
    return params, cleaned


def _check_analysis(name, year, data, research_id, reform_params) -> dict:
    if not isinstance(data, dict) or not isinstance(data.get("reform_impacts"), dict):
        raise Refused(f"{name} must hold a reform_impacts object")
    rec = data["reform_impacts"]
    if rec.get("id") != research_id:
        raise Refused(f"{name} is for another reform id")
    if rec.get("reform_params") != reform_params:
        raise Refused(f"{name} scored other reform_params than reform.json")
    notes = rec.get("model_notes")
    if not isinstance(notes, dict) or type(notes.get("analysis_year")) is not int or notes["analysis_year"] != year:
        raise Refused(f"{name} model_notes.analysis_year is not {year}")
    for key in IMPACT_FIELDS:
        if not isinstance(rec.get(key), dict):
            raise Refused(f"{name} {key} must be an object")
    if not isinstance(rec.get("computed_at"), str):
        raise Refused(f"{name} computed_at must be a string")
    if not isinstance(rec.get("dataset_name"), str) or not rec["dataset_name"]:
        raise Refused(f"{name} dataset_name must be a non-empty string")
    for key in ("dataset_version", "policyengine_us_version"):
        if rec.get(key) is not None and not isinstance(rec[key], str):
            raise Refused(f"{name} {key} must be a string")
    if rec.get("district_impacts") is not None and not isinstance(rec["district_impacts"], (dict, list)):
        raise Refused(f"{name} district_impacts must be an object or a list")
    if rec.get("baseline_params") is not None and not isinstance(rec["baseline_params"], dict):
        raise Refused(f"{name} baseline_params must be an object")
    clean = {key: rec.get(key) for key in ANALYSIS_FIELDS}
    clean["computed"] = True
    clean["model_notes"] = {key: notes[key] for key in NOTE_FIELDS if key in notes}
    return clean


def load_analyses(out_dir: Path, research_id: str, reform_params: dict) -> list[tuple[int, dict]]:
    """Each analysis-{year}.json record, checked against the research id,
    reform.json's reform_params and the file's year, in year order."""
    found = []
    for path in sorted(out_dir.iterdir()):
        match = ANALYSIS_FILE_RE.fullmatch(path.name)
        if match:
            year = int(match.group(1))
            record = _check_analysis(path.name, year, _read_json(path), research_id, reform_params)
            found.append((year, record))
    if not found:
        raise Refused("no analysis-{year}.json file")
    return sorted(found, key=lambda pair: pair[0])


# ---------------------------------------------------------------------------
# Building the rows
# ---------------------------------------------------------------------------

def merge_years(records: list[tuple[int, dict]]) -> dict:
    """One reform_impacts row from the per-year records, as successive
    compute_impacts.write_to_supabase(..., multi_year=True) calls in year
    order leave a fresh row: the latest year's impacts at the root, every
    year under model_notes.impacts_by_year, and the first write's
    policyengine_us_version, which later writes of the same reform keep.
    A single year is its record unchanged."""
    if len(records) == 1:
        return dict(records[0][1])
    impacts_by_year = {}
    for year, rec in records:
        notes = rec.get("model_notes") or {}
        entry = {
            "budgetaryImpact": rec["budgetary_impact"],
            "povertyImpact": rec["poverty_impact"],
            "childPovertyImpact": rec["child_poverty_impact"],
            "winnersLosers": rec["winners_losers"],
            "decileImpact": rec["decile_impact"],
            "districtImpacts": rec.get("district_impacts"),
            "computedAt": rec["computed_at"],
            "datasetName": rec["dataset_name"],
            "datasetVersion": rec.get("dataset_version"),
        }
        if "district_congress" in notes:
            entry["districtCongress"] = notes["district_congress"]
            if "district_dataset_revision" in notes:
                entry["districtDatasetRevision"] = notes["district_dataset_revision"]
        impacts_by_year[str(year)] = entry
    latest_year, latest = records[-1]
    latest_notes = latest.get("model_notes") or {}
    model_notes = {"analysis_year": latest_year, "impacts_by_year": impacts_by_year}
    for key in ("district_congress", "district_dataset_revision"):
        if key in latest_notes:
            model_notes[key] = latest_notes[key]
    return {
        "id": latest["id"],
        "computed": True,
        "computed_at": latest["computed_at"],
        "budgetary_impact": latest["budgetary_impact"],
        "poverty_impact": latest["poverty_impact"],
        "child_poverty_impact": latest["child_poverty_impact"],
        "winners_losers": latest["winners_losers"],
        "decile_impact": latest["decile_impact"],
        "district_impacts": latest.get("district_impacts"),
        "reform_params": latest["reform_params"],
        "baseline_params": latest.get("baseline_params"),
        "model_notes": model_notes,
        "policyengine_us_version": records[0][1].get("policyengine_us_version"),
        "dataset_name": latest["dataset_name"],
        "dataset_version": latest.get("dataset_version"),
    }


def build_research(clean: dict, record: dict, research_id: str, bill_id: int) -> dict:
    """The research row: the model's four fields, then everything else from
    the bill's processed_bills row (migration 010's intake fields too)."""
    state = record["state"]
    session = record.get("session_name")
    return {
        "id": research_id,
        "state": state,
        "type": "bill",
        "status": "in_review",
        "title": clean["title"],
        "description": clean["description"],
        "url": clean["url"] or record.get("official_url") or None,
        "key_findings": clean["key_findings"],
        "legiscan_bill_id": bill_id,
        "session_name": session,
        "session_year": session_start_year(session, state),
        "sponsors": record.get("sponsors"),
        "introduced_date": record.get("introduced_date"),
        "bill_text_url": record.get("bill_text_url"),
    }


def draft_reason(difference_pct) -> str | None:
    """Why the PR opens as a draft with needs-attention, or None."""
    if difference_pct is None:
        return "No external estimate was found to compare the result with."
    if (
        isinstance(difference_pct, bool)
        or not isinstance(difference_pct, (int, float))
        or not math.isfinite(difference_pct)
    ):
        return "The run gave no numeric difference from the external estimate."
    if abs(difference_pct) > DRAFT_OVER_PCT:
        return (
            f"The result is {difference_pct:+.1f}% from the best external estimate, "
            f"more than {DRAFT_OVER_PCT}%."
        )
    return None


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value if math.isfinite(value) else None


# ---------------------------------------------------------------------------
# analysisDescriptions.js
# ---------------------------------------------------------------------------

_ENTRY_RE = re.compile(r'^  "([^"\\]+)": ".*",$')
_GROUP_RE = re.compile(r"^  // \S")


def _js_string(value: str) -> str:
    # JSON is a JS string literal, apart from the two line separators older
    # engines reject inside one.
    return json.dumps(value, ensure_ascii=False).replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")


def insert_description(text: str, rid: str, description: str) -> str:
    """analysisDescriptions.js with rid's description added or replaced.

    Entries are one line each, grouped by state under a "// State" comment.
    An existing key gets the new value in place. A new key goes at the end
    of its state's group, as entries have been added so far; a state with
    no group gets one before the first group whose state code sorts after
    it, or at the end."""
    lines = text.split("\n")
    try:
        start = next(i for i, line in enumerate(lines) if line.startswith("const descriptions = {"))
        end = next(i for i in range(start + 1, len(lines)) if lines[i] == "};")
    except StopIteration:
        raise ValueError("analysisDescriptions.js has no descriptions object") from None
    entry = f"  {json.dumps(rid)}: {_js_string(description)},"
    state = rid.split("-", 1)[0]
    last_of_state = None
    group_codes = []  # (line index of the group comment, its state code)
    pending_group = None
    for i in range(start + 1, end):
        if _GROUP_RE.match(lines[i]):
            pending_group = i
            continue
        match = _ENTRY_RE.match(lines[i])
        if not match:
            continue
        key = match.group(1)
        if key == rid:
            lines[i] = entry
            return "\n".join(lines)
        code = key.split("-", 1)[0]
        if pending_group is not None:
            group_codes.append((pending_group, code))
            pending_group = None
        if code == state:
            last_of_state = i
    if f"{json.dumps(rid)}:" in text:
        raise ValueError(f"{rid} is in analysisDescriptions.js in a form this script can't edit")
    if last_of_state is not None:
        lines.insert(last_of_state + 1, entry)
        return "\n".join(lines)
    name = ABBR_TO_STATE.get(state.upper(), state.upper())
    later = [i for i, code in group_codes if code > state]
    if later:
        lines[later[0]:later[0]] = [f"  // {name}", entry, ""]
    else:
        block = [f"  // {name}", entry]
        if lines[end - 1].strip() and not lines[end - 1].rstrip().endswith("{"):
            block.insert(0, "")
        lines[end:end] = block
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# The PR
# ---------------------------------------------------------------------------

def _score(value) -> str:
    number = _number(value)
    return "—" if number is None else f"{number:g}"


def pr_header(record: dict, run_url: str, reason: str | None) -> str:
    """What the workflow says above the model's PR body: who opened it, the
    triage scores from the bill's processed_bills row, the run link and the
    draft reason."""
    try:
        run = f"[auto-encode run]({_url(run_url, 'run url')})"
    except Refused:
        run = "auto-encode workflow"
    params = record.get("candidate_parameters")
    if isinstance(params, str):
        try:
            params = json.loads(params)
        except ValueError:
            params = None
    if not isinstance(params, list):
        params = []
    shown = [f"`{p}`" for p in params if isinstance(p, str) and PARAMETER_RE.fullmatch(p)]
    lines = [
        f"Opened by the {run} (`.github/workflows/auto-encode.yml`) for a bill triage "
        "put in the encode-automatically band. Merging this PR publishes the bill.",
    ]
    if reason:
        lines += ["", f"**Needs attention (opened as a draft):** {reason}"]
    lines += [
        "",
        "| Triage | Value |",
        "|---|---|",
        f"| Modelability (`confidence_score`) | {_score(record.get('confidence_score'))} |",
        f"| Priority (`priority_score`) | {_score(record.get('priority_score'))} |",
        f"| Candidate parameters | {', '.join(shown) or '—'} |",
        "",
        "---",
        "",
        "",
    ]
    return "\n".join(lines)


def pr_body(header: str, model_body: str) -> str:
    """Header plus the model's body, cut to stay under GitHub's limit."""
    if len(header) + len(model_body) > PR_BODY_MAX:
        model_body = model_body[: max(0, PR_BODY_MAX - len(header) - len(TRUNCATED_NOTE))] + TRUNCATED_NOTE
    return header + model_body


def pr_title(title: str, state: str) -> str:
    """"Bill review: {title} ({STATE})", one line, at most PR_TITLE_MAX."""
    title, state = _one_line(title), state.upper()
    room = PR_TITLE_MAX - len(f"Bill review:  ({state})")
    if len(title) > room:
        title = title[: room - 1].rstrip() + "…"
    return f"Bill review: {title} ({state})"


def _run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True, check=True)


def open_pr(run, repo, research_id, title, body_file, descriptions_file, draft) -> tuple[str, int]:
    """Commit the descriptions file to bill/{research_id}, push it and open
    the review PR. Returns the PR's URL and number."""
    branch = f"bill/{research_id}"
    listed = run(["gh", "pr", "list", "--repo", repo, "--head", branch, "--state", "open", "--json", "number"])
    try:
        already_open = json.loads(listed.stdout or "[]")
    except ValueError:
        raise Refused("gh pr list gave no JSON") from None
    if already_open:
        raise Refused(f"a PR from {branch} is already open")
    run(["git", "checkout", "-B", branch])
    run(["git", "add", "--", descriptions_file])
    run(["git", "commit", "--allow-empty", "-m", title])
    run(["git", "push", "--force", "-u", "origin", branch])
    create = [
        "gh", "pr", "create", "--repo", repo, "--base", "main", "--head", branch,
        "--title", title, "--label", "bill-review", "--label", "auto-encoded",
    ]
    if draft:
        create += ["--draft", "--label", "needs-attention"]
    create += ["--body-file", str(body_file)]
    output = (run(create).stdout or "").strip().splitlines()
    match = PR_URL_RE.fullmatch(output[-1].strip()) if output else None
    if not match:
        raise Refused("gh pr create gave no PR URL")
    return output[-1].strip(), int(match.group(1))


# ---------------------------------------------------------------------------
# The run
# ---------------------------------------------------------------------------

def _supabase_from_env():
    url, key = os.environ.get("SUPABASE_URL"), os.environ.get("SUPABASE_KEY")
    if not url or not key:
        raise Refused("SUPABASE_URL and SUPABASE_KEY are required")
    from supabase import create_client

    return create_client(url, key)


def publish(args, supabase_factory=None, run=None) -> tuple[dict, int]:
    """(result, exit code) for one run's files."""
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    for name in OUTPUT_FILES:
        (out / name).unlink(missing_ok=True)

    # 1. The encode step never started: a setup failure, not an attempt.
    # One that started and didn't succeed (it failed, timed out, or hit the
    # budget) is an error, whatever the model's files say.
    marker = read_marker(out)
    if marker in (None, "", "skipped"):
        return {"outcome": "not_run"}, 0
    if marker != "success":
        return {"outcome": "error", "reason": f"the encode step ended with {marker!r}"}, 1

    # 2. What the model says it did.
    try:
        outcome = _read_json(out / "outcome.json")
    except Refused as e:
        return {"outcome": "error", "reason": str(e)}, 1
    if not isinstance(outcome, dict):
        return {"outcome": "error", "reason": "outcome.json must be a JSON object"}, 1
    said = outcome.get("outcome")
    reason = short_reason(outcome.get("reason"))
    if said in ("structural", "not_modelable"):
        return {"outcome": said, "research_id": args.research_id, "reason": reason}, 0
    if said == "error":
        return {"outcome": "error", "reason": reason or "the run reported an error"}, 1
    if said != "ready":
        return {"outcome": "error", "reason": "outcome.json has no known outcome"}, 1

    # 3. Check every file.
    try:
        rid = args.research_id
        if not isinstance(rid, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]*", rid):
            raise Refused("the research id must match ^[a-z0-9][a-z0-9-]*$")
        record = json.loads(Path(args.record_file).read_text())
        if not isinstance(record, dict) or record.get("bill_id") != args.bill_id:
            raise Refused("the record file is not this bill's processed_bills row")
        if not isinstance(record.get("state"), str) or not re.fullmatch(r"[A-Z]{2}", record["state"]):
            raise Refused("the record file has no state")
        research = clean_research(_read_json(out / "research.json"))
        reform_params, provisions = clean_reform(_read_json(out / "reform.json"))
        analyses = load_analyses(out, rid, reform_params)
        model_body = _read_text(out / "pr.md")
        if not model_body.strip():
            raise Refused("pr.md is empty")

        # 4. The rows.
        impacts = {**merge_years(analyses), "provisions": provisions}
        artifact = {"research": build_research(research, record, rid, args.bill_id), "reform_impacts": impacts}
        (out / "artifact.json").write_text(json.dumps(artifact, indent=2))

        # 5. Draft or ready for review.
        difference = outcome.get("difference_pct")
        why_draft = draft_reason(difference)
        title = pr_title(research["title"], record["state"])
        body_file = out / "pr-body.md"
        body_file.write_text(pr_body(pr_header(record, args.run_url, why_draft), model_body))
        descriptions_path = Path(args.descriptions_file)
        descriptions = insert_description(descriptions_path.read_text(), rid, research["description"])
        summary = {"research_id": rid, "difference_pct": _number(difference), "draft": why_draft is not None}

        # 6. A no-writes run stops here.
        if args.dry_run:
            print(f"Dry run: built and checked {rid}; nothing written, no PR opened.")
            return {"outcome": "no_writes", **summary}, 0

        # 7. Write, then open the PR.
        upload((supabase_factory or _supabase_from_env)(), artifact)
        descriptions_path.write_text(descriptions)
        pr_url, pr_number = open_pr(
            run or _run, args.repo, rid, title, body_file, args.descriptions_file, why_draft is not None,
        )
        if os.environ.get("GITHUB_OUTPUT"):
            with open(os.environ["GITHUB_OUTPUT"], "a") as f:
                f.write(f"pr_url={pr_url}\npr_number={pr_number}\n")
        print(f"Opened {pr_url}")
        return {"outcome": "pr_opened", "pr_url": pr_url, **summary}, 0
    except (Refused, UploadRefused, ValueError, OSError) as e:
        return {"outcome": "error", "reason": str(e)[:REASON_MAX]}, 1
    except subprocess.CalledProcessError as e:
        print((e.stderr or "")[-2000:])
        return {"outcome": "error", "reason": f"{' '.join(e.cmd[:3])} failed"}, 1


def main(argv=None, supabase_factory=None, run=None) -> int:
    parser = argparse.ArgumentParser(description="Check an auto-encode run's files and publish them")
    parser.add_argument("--research-id", required=True)
    parser.add_argument("--bill-id", type=int, required=True)
    parser.add_argument("--record-file", required=True, help="The bill's processed_bills row (encode-in/{bill_id}.json)")
    parser.add_argument("--out-dir", default="encode-out")
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY") or DEFAULT_REPO)
    parser.add_argument("--run-url", default="")
    parser.add_argument("--descriptions-file", default=DESCRIPTIONS_FILE)
    parser.add_argument("--dry-run", action="store_true", help="Build and check everything; write nothing")
    args = parser.parse_args(argv)

    result, code = {"outcome": "error", "reason": "publish_encoding.py stopped early"}, 1
    try:
        result, code = publish(args, supabase_factory, run)
    except Exception as e:
        traceback.print_exc()
        result, code = {"outcome": "error", "reason": f"unexpected {type(e).__name__}"}, 1
    finally:
        out = Path(args.out_dir)
        out.mkdir(parents=True, exist_ok=True)
        (out / "result.json").write_text(json.dumps(result, indent=2))
    print(json.dumps(result))
    return code


if __name__ == "__main__":
    sys.exit(main())
