#!/usr/bin/env python3
"""Backtest triage v2 against the 2026 bills: which scores would have picked
the bills the tracker went on to analyze?

The label is a proxy: a bill counts as "analyzed" when it has a research row
(type bill), which reflects past choices as much as merit. The backtest
reports how v1's stored score and v2's modelability and priority separate
analyzed from unanalyzed bills, and the thresholds that would have kept most
analyzed bills while flagging few others.

Every analyzed bill is scored; unanalyzed bills are sampled (--sample), and
precision weights each sampled one by (all unanalyzed / sampled). By default
the model reads only titles and summaries, because most 2026 rows have no
bill text link and reading text for only some bills would bias the result.

Priority holds the stage at "Introduced". The 2026 rows carry their
end-of-session status, and analyzed bills more often advanced, so scoring
the stage they ended at would credit priority with hindsight triage never
has. The score with the end-of-session stage is reported beside it
(v2_priority_end_stage) to show the size of that bias.

Usage (reads Supabase, calls Claude, writes nothing to the database):
    python scripts/triage_backtest.py --sample 150 --out backtest/
    # with the local Claude Code login (e.g. Claude Max) instead of an API key:
    python scripts/triage_backtest.py --sample 150 --via claude-code --workers 4
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from bill_identity import is_encoded  # noqa: E402
from triage_core import STAGE_KEY_POINTS, priority_score  # noqa: E402

THRESHOLDS = [50, 60, 70, 80, 90]
PRIORITY_THRESHOLDS = [30, 40, 50, 60, 70]


def auc(scores_pos: list[float], scores_neg: list[float]) -> float | None:
    """P(score of an analyzed bill > score of an unanalyzed one), ties half."""
    if not scores_pos or not scores_neg:
        return None
    wins = 0.0
    for p in scores_pos:
        for n in scores_neg:
            wins += 1.0 if p > n else 0.5 if p == n else 0.0
    return wins / (len(scores_pos) * len(scores_neg))


def rule_metrics(rows: list[dict], flag, neg_weight: float) -> dict:
    """Weighted precision and recall of a flagging rule."""
    tp = sum(1 for r in rows if r["analyzed"] and flag(r))
    fp = sum(neg_weight for r in rows if not r["analyzed"] and flag(r))
    positives = sum(1 for r in rows if r["analyzed"])
    flagged = tp + fp
    return {
        "flagged": round(flagged, 1),
        "precision": round(tp / flagged, 3) if flagged else None,
        "recall": round(tp / positives, 3) if positives else None,
    }


def summarize(rows: list[dict], neg_weight: float) -> dict:
    pos = [r for r in rows if r["analyzed"]]
    neg = [r for r in rows if not r["analyzed"]]
    out = {
        "analyzed": len(pos),
        "unanalyzed_sampled": len(neg),
        "unanalyzed_weight": round(neg_weight, 3),
        "auc": {
            "v1_score": auc([r["v1"] for r in pos], [r["v1"] for r in neg]),
            "v2_modelability": auc([r["v2"] for r in pos], [r["v2"] for r in neg]),
            "v2_priority": auc([r["priority"] for r in pos], [r["priority"] for r in neg]),
        },
        "v1_at": {},
        "v2_at": {},
        "v2_with_priority": {},
    }
    if all("priority_end_stage" in r for r in rows):
        out["auc"]["v2_priority_end_stage"] = auc(
            [r["priority_end_stage"] for r in pos], [r["priority_end_stage"] for r in neg]
        )
    for t in THRESHOLDS:
        out["v1_at"][t] = rule_metrics(rows, lambda r, t=t: r["v1"] >= t, neg_weight)
        out["v2_at"][t] = rule_metrics(rows, lambda r, t=t: r["v2"] >= t, neg_weight)
        for p in PRIORITY_THRESHOLDS:
            out["v2_with_priority"][f"{t}/{p}"] = rule_metrics(
                rows, lambda r, t=t, p=p: r["v2"] >= t and r["priority"] >= p, neg_weight
            )
    return out


def markdown(summary: dict) -> str:
    def fmt(m):
        prec = "—" if m["precision"] is None else f"{m['precision']:.0%}"
        rec = "—" if m["recall"] is None else f"{m['recall']:.0%}"
        return f"{m['flagged']:.0f} | {prec} | {rec}"

    lines = [
        f"Analyzed bills: {summary['analyzed']}; unanalyzed bills sampled: "
        f"{summary['unanalyzed_sampled']} (each weighted {summary['unanalyzed_weight']}).",
        "",
        "v2_priority holds the stage at Introduced, as at triage. "
        "v2_priority_end_stage uses each bill's end-of-session status, which "
        "favors bills that advanced (more often the analyzed ones), so it "
        "overstates how well priority separates them at triage.",
        "",
        "| Score | AUC |",
        "|---|---:|",
    ]
    for name, value in summary["auc"].items():
        lines.append(f"| {name} | {'—' if value is None else f'{value:.2f}'} |")
    lines += ["", "| Threshold | v1 flagged | v1 precision | v1 recall | v2 flagged | v2 precision | v2 recall |", "|---:|---:|---:|---:|---:|---:|---:|"]
    for t in THRESHOLDS:
        lines.append(f"| {t} | {fmt(summary['v1_at'][t])} | {fmt(summary['v2_at'][t])} |")
    lines += ["", "| v2 modelability / priority | flagged | precision | recall |", "|---|---:|---:|---:|"]
    for key, m in summary["v2_with_priority"].items():
        lines.append(f"| {key} | {fmt(m)} |")
    return "\n".join(lines) + "\n"


def priority_at_introduction(result: dict) -> int:
    """A triage result's priority with the stage held at Introduced."""
    signals = result["priority_signals"]
    return priority_score(
        signals["breadth"],
        signals["fiscal_size"],
        {**signals, "stage_points": STAGE_KEY_POINTS["introduced"]},
    )


def load_rows(supabase):
    from auto_triage import select_bills

    bills = select_bills(
        supabase,
        lambda cols: supabase.table("processed_bills")
        .select(cols + ", confidence_score, skipped_reason")
        .gt("confidence_score", 0)
        .order("bill_id"),
    )
    research = supabase.table("research").select("id, legiscan_bill_id").eq("type", "bill").execute().data
    ids = {r["legiscan_bill_id"] for r in research if r.get("legiscan_bill_id")}
    rids = {r["id"] for r in research}
    for b in bills:
        b["analyzed"] = is_encoded(b, ids, rids)
    return bills


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--sample", type=int, default=150, help="Unanalyzed bills to score")
    parser.add_argument("--seed", type=int, default=2027)
    parser.add_argument("--with-text", action="store_true", help="Read bill text where a link exists")
    parser.add_argument("--out", default="backtest", help="Directory for results.json and summary.md")
    parser.add_argument("--via", choices=["api", "claude-code"], default="api")
    parser.add_argument("--workers", type=int, default=1, help="Bills scored at once")
    args = parser.parse_args()

    from supabase import create_client

    from auto_triage import score_bills
    from triage_core import ClaudeCodeClient

    supabase = create_client(os.environ["SUPABASE_URL"], os.environ["SUPABASE_KEY"])
    bills = load_rows(supabase)
    pos = [b for b in bills if b["analyzed"]]
    neg = [b for b in bills if not b["analyzed"]]
    random.Random(args.seed).shuffle(neg)
    sample = neg[: args.sample]
    neg_weight = len(neg) / len(sample) if sample else 1.0
    print(f"{len(pos)} analyzed and {len(neg)} unanalyzed scored bills; sampling {len(sample)}")

    if args.via == "claude-code":
        client = ClaudeCodeClient()
    else:
        from anthropic import Anthropic

        client = Anthropic()
    pool = {}
    for b in bills:
        pool.setdefault(b["state"], []).append(b)
    scored, errors = score_bills(
        client, pos + sample, read_text=args.with_text, workers=args.workers, pool=pool
    )
    rows = [
        {
            "bill_id": b["bill_id"],
            "bill": f"{b['state']} {b['bill_number']}",
            "analyzed": b["analyzed"],
            "v1": b["confidence_score"],
            "v2": r["confidence_score"],
            "priority": priority_at_introduction(r),
            "priority_end_stage": r["priority_score"],
            "reform_type": r["reform_type"],
            "candidate_parameters": r["candidate_parameters"],
            "reasoning": r["scoring_reasoning"],
        }
        for b, r in scored
    ]
    summary = summarize(rows, neg_weight)
    summary["errors"] = errors
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "results.json").write_text(json.dumps({"summary": summary, "rows": rows}, indent=1))
    (out / "summary.md").write_text(markdown(summary))
    print(markdown(summary))
    return 0


if __name__ == "__main__":
    sys.exit(main())
