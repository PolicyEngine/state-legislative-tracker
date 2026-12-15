"""Tests for the backtest's metrics (triage_backtest.py). No network."""

import sys
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
sys.modules.setdefault("supabase", types.SimpleNamespace(create_client=None))

import triage_backtest as tb  # noqa: E402


def test_auc():
    assert tb.auc([3, 4], [1, 2]) == 1.0
    assert tb.auc([1], [1]) == 0.5
    assert tb.auc([], [1]) is None


def test_weighted_precision_and_recall():
    rows = [
        {"analyzed": True, "v1": 90, "v2": 90, "priority": 70},
        {"analyzed": True, "v1": 40, "v2": 85, "priority": 60},
        {"analyzed": False, "v1": 90, "v2": 30, "priority": 20},
        {"analyzed": False, "v1": 85, "v2": 88, "priority": 25},
    ]
    # Each sampled unanalyzed bill stands for 10.
    s = tb.summarize(rows, neg_weight=10)
    assert s["v1_at"][80] == {"flagged": 21.0, "precision": round(1 / 21, 3), "recall": 0.5}
    assert s["v2_at"][80] == {"flagged": 12.0, "precision": round(2 / 12, 3), "recall": 1.0}
    assert s["v2_with_priority"]["80/50"] == {"flagged": 2.0, "precision": 1.0, "recall": 1.0}
    assert s["auc"]["v2_modelability"] == 0.75
    assert "| 80 | 21 | 5% | 50% | 12 | 17% | 100% |" in tb.markdown(s)


def test_priority_holds_the_stage_at_introduction():
    # Scored on a bill that ended the session signed (20 stage points).
    result = {
        "priority_score": 25 + 15 + 20,
        "priority_signals": {
            "stage_points": 20, "sponsors": 1, "bipartisan": False, "companion": None,
            "breadth": "targeted", "fiscal_size": "medium",
        },
    }
    assert tb.priority_at_introduction(result) == 25 + 15 + 6


def test_end_of_session_priority_is_reported_beside_it():
    rows = [
        {"analyzed": True, "v1": 90, "v2": 90, "priority": 46, "priority_end_stage": 60},
        {"analyzed": False, "v1": 90, "v2": 30, "priority": 50, "priority_end_stage": 50},
    ]
    s = tb.summarize(rows, neg_weight=1)
    assert s["auc"]["v2_priority"] == 0.0
    assert s["auc"]["v2_priority_end_stage"] == 1.0
    assert "holds the stage at Introduced" in tb.markdown(s)
