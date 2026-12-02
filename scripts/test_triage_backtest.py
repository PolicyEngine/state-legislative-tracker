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
