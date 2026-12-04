#!/usr/bin/env python3
"""Compare a bill's PolicyEngine estimate with every outside estimate (p451).

Builds validation_metadata.comparisons, one row per estimate, in the format
docs/APP_V3_BILL_CONTRACT.md (section 3) sets out:

    {source, tier, kind, estimate, unit, window, pe_estimate, ratio, band, url, note}

from three sources:
- the fiscal note stored in validation_metadata (official, fiscal_note);
- the fiscal-finder's findings in research.key_findings, written as
  "{source}: {estimate} — {url}", and validation_metadata.external_analyses;
- the scorecard's nearest scored bills (scripts/readiness_lookup.py), each
  with its own ratio (kind scorecard).

It also stores the readiness lookup for the bill's reform and state as
validation_metadata.calibration_check: which of the reform's inputs the
release is calibrated to, how closely, and which it isn't.

Usage:
    python scripts/compare_estimates.py --reform-id ga-hb12-2027              # JSON + markdown
    python scripts/compare_estimates.py --reform-id ga-hb12-2027 --write
    python scripts/compare_estimates.py --input bill.json --markdown table.md  # offline

--input takes {"id", "state", "reform_params", "pe_estimate", "key_findings",
"fiscal_note": {source, url, estimate}, "external_analyses": [...]}.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

OFFICIAL = re.compile(
    r"fiscal note|fiscal (?:office|division|bureau|services|research|analysis)|legislative (?:fiscal|budget|services|council|research|analyst|reference)"
    r"|revenue estimat|consensus revenue|state budget|governor's budget"
    r"|department of (?:revenue|taxation|finance)|office of (?:management|budget|tax|revenue|fiscal)"
    r"|budget office|revenue (?:office|department|division)|comptroller|treasur|\bLFO\b|\bLBO\b|\bOFM\b"
    r"|\bDOAA\b|\bOPB\b|\bJCT\b|\bCBO\b|joint committee on taxation|congressional budget",
    re.I,
)
THINK_TANK = re.compile(
    r"tax foundation|\bITEP\b|institute on taxation|\bCBPP\b|center on budget|tax policy center"
    r"|urban institute|brookings|heritage|cato|\bCRFB\b|committee for a responsible|institute|foundation|center for",
    re.I,
)
APPROXIMATION = re.compile(
    r"approximat|back.of.(?:the.)?envelope|our (?:own )?(?:estimate|derivation)|derived",
    re.I,
)
NEGATIVE = re.compile(
    r"(?:^|\s)[-−]\s*\$?|\((?:\$|\d)|\b(?:loss|lose|decrease|reduc|cost|cut|lower|less revenue)",
    re.I,
)
POSITIVE = re.compile(r"\b(?:increase|gain|raise|more revenue)", re.I)
MONEY = re.compile(
    r"(\$)?\s*([\d][\d,]*(?:\.\d+)?)\s*(k|thousand|m|mn|mil|million|b|bn|billion)?\b",
    re.I,
)
SCALE = {
    "k": 1e3,
    "thousand": 1e3,
    "m": 1e6,
    "mn": 1e6,
    "mil": 1e6,
    "million": 1e6,
    "b": 1e9,
    "bn": 1e9,
    "billion": 1e9,
}
FINDING = re.compile(
    r"^\s*(?P<source>[^:]{2,120}):\s*(?P<estimate>.+?)\s*(?:—|--|–)\s*(?P<url>https?://\S+)\s*$"
)


def tier_of(source: str) -> str:
    if APPROXIMATION.search(source or ""):
        return "approximation"
    if OFFICIAL.search(source or ""):
        return "official"
    if THINK_TANK.search(source or ""):
        return "think_tank"
    return "approximation"


def band_of(ratio: float | None) -> str | None:
    """The bill-review PRs' thresholds, from |ratio - 1|. The gap is rounded
    to four places first, so an exact edge goes to the wider band on both
    sides of 1 (0.9 and 1.1 are both 10_to_25), as the contract says;
    unrounded, float error put 0.9 in under_10."""
    if ratio is None or not math.isfinite(ratio):
        return None
    gap = round(abs(ratio - 1), 4)
    if gap < 0.10:
        return "under_10"
    if gap < 0.25:
        return "10_to_25"
    if gap < 0.50:
        return "25_to_50"
    return "over_50"


def parse_amount(text: str, pe_estimate: float | None) -> tuple[float | None, str]:
    """A dollar amount from text such as "-$83.6M (annual)" or "$1.2 billion
    revenue loss". Returns (value, note): the sign comes from the text when
    it says, otherwise from PolicyEngine's estimate, which the note records."""
    # A number counts as money only with a $ or a scale word, so a year
    # ("FY2028") or a bill number is never read as the amount.
    match = next(
        (m for m in MONEY.finditer(text or "") if m.group(1) or m.group(3)), None
    )
    if not match:
        return None, "no amount found"
    value = float(match.group(2).replace(",", "")) * SCALE.get(
        (match.group(3) or "").lower(), 1
    )
    if NEGATIVE.search(text):
        return -value, ""
    if POSITIVE.search(text):
        return value, ""
    if pe_estimate is not None and pe_estimate < 0:
        return -value, "sign taken from PolicyEngine's estimate"
    return (
        value,
        "sign taken from PolicyEngine's estimate" if pe_estimate is not None else "",
    )


def _row(
    source,
    tier,
    kind,
    estimate,
    pe_estimate,
    *,
    url=None,
    window=None,
    note="",
    unit="usd",
):
    ratio = (pe_estimate / estimate) if estimate and pe_estimate is not None else None
    return {
        "source": source,
        "tier": tier,
        "kind": kind,
        "estimate": estimate,
        "unit": unit,
        "window": window,
        "pe_estimate": pe_estimate,
        "ratio": round(ratio, 4) if ratio is not None else None,
        "band": band_of(ratio),
        "url": url,
        "note": note,
    }


def comparisons(bill: dict, scorecard_claims: list[dict] | None = None) -> list[dict]:
    """Every outside estimate for the bill, one contract row each."""
    pe = bill.get("pe_estimate")
    rows, seen = [], set()

    def add(row):
        key = ((row["source"] or "").strip().lower(), row["estimate"])
        if row["estimate"] is None or key in seen:
            return
        seen.add(key)
        rows.append(row)

    note = bill.get("fiscal_note") or {}
    if note.get("estimate") is not None:
        add(
            _row(
                note.get("source") or "Fiscal note",
                "official",
                "fiscal_note",
                float(note["estimate"]),
                pe,
                url=note.get("url"),
                window=note.get("window"),
            )
        )
    for finding in bill.get("key_findings") or []:
        m = FINDING.match(finding or "")
        if not m:
            continue
        estimate, parse_note = parse_amount(m["estimate"], pe)
        source = m["source"].strip()
        tier = tier_of(source)
        kind = (
            "fiscal_note"
            if tier == "official"
            and re.search(r"fiscal note", source + m["estimate"], re.I)
            else ("revenue_estimate" if tier == "official" else "third_party")
        )
        add(_row(source, tier, kind, estimate, pe, url=m["url"], note=parse_note))
    for analysis in bill.get("external_analyses") or []:
        raw = analysis.get("estimate")
        if isinstance(raw, (int, float)):
            estimate, parse_note = float(raw), ""
        else:
            estimate, parse_note = parse_amount(str(raw or ""), pe)
        source = analysis.get("source") or "External analysis"
        add(
            _row(
                source,
                tier_of(source),
                "third_party",
                estimate,
                pe,
                url=analysis.get("url"),
                note=parse_note,
            )
        )
    for claim in scorecard_claims or []:
        if claim.get("external_value") is None or claim.get("pe_value") is None:
            continue
        row = _row(
            claim.get("name") or "Scorecard claim",
            tier_of(claim.get("source") or ""),
            "scorecard",
            float(claim["external_value"]),
            float(claim["pe_value"]),
            url=claim.get("url"),
            note=f"our nearest scored bill ({claim.get('state')}, {claim.get('dataset')}), not this bill",
            unit=claim.get("value_kind") or "usd",
        )
        add(row)
    return rows


def calibration_check(state: str, reform_params: dict, *, loaders=None) -> dict | None:
    """scripts/readiness_lookup.py's result for this reform and state, or
    None when the reform has no parameter paths (only `_` keys, or none):
    there is nothing to trace, so the check is skipped, as with
    --no-calibration, and nothing is downloaded.

    loaders maps deps, kinds, release_data, national_data and scorecard to
    already-loaded data (tests pass them; otherwise they're fetched)."""
    reform = {k: v for k, v in (reform_params or {}).items() if not k.startswith("_")}
    if not reform:
        print("Calibration check skipped: the reform has no parameter paths.", file=sys.stderr)
        return None
    import readiness_lookup as rl

    loaders = loaders or {}
    deps = loaders.get("deps") or rl.load_dependency_map()
    kinds = loaders.get("kinds") or rl.load_kinds()
    release_data = loaders.get("release_data") or rl.load_targets(rl.LOCAL_AREA_RELEASE)
    national = (
        loaders.get("national_data")
        if "national_data" in loaders
        else rl.load_targets(None)
    )
    scorecard = loaders.get("scorecard") or rl.load_scorecard()
    return rl.lookup(
        state,
        reform=reform,
        deps=deps,
        kinds=kinds,
        release_data=release_data,
        national_data=national,
        scorecard=scorecard,
    )


def calibration_note(check: dict | None) -> str:
    """A line for the review PR when the readiness lookup could not trace
    every reform path, so the reviewer doesn't read an empty calibration
    check as "no gaps". Empty when it traced them all (or didn't run)."""
    resolved = (check or {}).get("resolved") or {}
    status = resolved.get("status")
    if status not in ("not resolved", "partly traced"):
        return ""
    paths = ", ".join(f"`{r['path']}`" for r in resolved.get("unrecorded", []))
    if status == "not resolved":
        return (
            f"Calibration check: not resolved. The dependency trace records none of "
            f"this reform's paths ({paths}), so the check reports no targets and no "
            "gaps. That is not a finding of no gaps: check the paths, then run "
            "`scripts/readiness_lookup.py` for the bill's kind."
        )
    return (
        f"Calibration check: partly traced. The dependency trace does not record "
        f"{paths}, so their inputs are not in the check."
    )


def _money(value) -> str:
    if value is None:
        return "—"
    sign = "−" if value < 0 else ""
    v = abs(value)
    if v >= 1e9:
        return f"{sign}${v / 1e9:,.2f}B"
    if v >= 1e6:
        return f"{sign}${v / 1e6:,.1f}M"
    return f"{sign}${v:,.0f}"


BAND_LABEL = {
    "under_10": "under 10%",
    "10_to_25": "10–25%",
    "25_to_50": "25–50%",
    "over_50": "over 50%",
    None: "—",
}


def markdown(rows: list[dict], pe_estimate: float | None) -> str:
    lines = [
        f"PolicyEngine estimate: {_money(pe_estimate)} a year.",
        "",
        "| Source | Tier | Kind | Estimate | PolicyEngine | Ratio | Gap |",
        "|---|---|---|---:|---:|---:|---|",
    ]
    for r in rows:
        source = f"[{r['source']}]({r['url']})" if r.get("url") else r["source"]
        ratio = "—" if r["ratio"] is None else f"{r['ratio']:.2f}"
        unit_value = (
            _money
            if r["unit"] == "usd"
            else (lambda v: "—" if v is None else f"{v:,.3g}")
        )
        lines.append(
            f"| {source} | {r['tier']} | {r['kind']} | {unit_value(r['estimate'])} | {unit_value(r['pe_estimate'])} | {ratio} | {BAND_LABEL[r['band']]} |"
        )
    if not rows:
        lines.append("| No outside estimate found | | | | | | |")
    notes = [f"- {r['source']}: {r['note']}" for r in rows if r.get("note")]
    if notes:
        lines += ["", *notes]
    return "\n".join(lines) + "\n"


# ============== Supabase ==============


def load_bill(supabase, reform_id: str) -> dict:
    research = (
        supabase.table("research")
        .select("id, state, key_findings")
        .eq("id", reform_id)
        .execute()
        .data
    )
    impacts = (
        supabase.table("reform_impacts")
        .select("reform_params, budgetary_impact")
        .eq("id", reform_id)
        .execute()
        .data
    )
    validation = (
        supabase.table("validation_metadata")
        .select(
            "fiscal_note_source, fiscal_note_url, fiscal_note_estimate, external_analyses"
        )
        .eq("id", reform_id)
        .execute()
        .data
    )
    if not research or not impacts:
        raise SystemExit(f"{reform_id}: no research or reform_impacts row")
    v = validation[0] if validation else {}
    return {
        "id": reform_id,
        "state": research[0]["state"],
        "key_findings": research[0].get("key_findings") or [],
        "reform_params": impacts[0].get("reform_params") or {},
        "pe_estimate": (impacts[0].get("budgetary_impact") or {}).get(
            "stateRevenueImpact"
        ),
        "fiscal_note": {
            "source": v.get("fiscal_note_source"),
            "url": v.get("fiscal_note_url"),
            "estimate": v.get("fiscal_note_estimate"),
        },
        "external_analyses": v.get("external_analyses") or [],
    }


def write(supabase, reform_id: str, rows: list[dict], check: dict | None) -> bool:
    """Upsert comparisons and calibration_check; False (with a warning)
    before migration 010 adds the columns."""
    data = {"id": reform_id, "comparisons": rows}
    if check is not None:
        data["calibration_check"] = check
    try:
        supabase.table("validation_metadata").upsert(data).execute()
        return True
    except Exception as e:
        if "PGRST204" not in str(e) and "column" not in str(e):
            raise
        print(
            "  Warning: validation_metadata has no comparisons/calibration_check yet "
            "(apply scripts/sql/010_add_app_v3_bill_fields.sql); the table goes in the PR only"
        )
        return False


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--reform-id")
    source.add_argument("--input", help="A bill JSON (see the module docstring)")
    parser.add_argument(
        "--no-calibration", action="store_true", help="Skip the readiness lookup"
    )
    parser.add_argument("--markdown", help="Write the PR table here")
    parser.add_argument(
        "--output", help="Write {comparisons, calibration_check} JSON here"
    )
    parser.add_argument(
        "--write", action="store_true", help="Upsert validation_metadata"
    )
    args = parser.parse_args(argv)

    supabase = None
    if args.reform_id or args.write:
        from supabase import create_client

        supabase = create_client(os.environ["SUPABASE_URL"], os.environ["SUPABASE_KEY"])
    bill = (
        load_bill(supabase, args.reform_id)
        if args.reform_id
        else json.loads(Path(args.input).read_text())
    )

    check = (
        None
        if args.no_calibration
        else calibration_check(bill["state"].upper(), bill["reform_params"])
    )
    claims = (check or {}).get("scorecard", {}).get("nearest", [])
    rows = comparisons(bill, claims)
    table = markdown(rows, bill.get("pe_estimate"))
    note = calibration_note(check)
    if note:
        table = f"{table}\n\n{note}\n"
    print(table)
    if args.markdown:
        Path(args.markdown).write_text(table)
    if args.output:
        Path(args.output).write_text(
            json.dumps(
                {"comparisons": rows, "calibration_check": check}, indent=1, default=str
            )
        )
    if args.write:
        write(supabase, bill["id"], rows, check)
    return 0


if __name__ == "__main__":
    sys.exit(main())
