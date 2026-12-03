"""Tests for the intake funnel (intake_funnel.py). No network."""

import sys
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
sys.modules.setdefault("supabase", types.SimpleNamespace(create_client=None))

import intake_funnel as fun  # noqa: E402


def test_funnel_counts_by_session():
    bills = [
        {"bill_id": 1, "state": "GA", "bill_number": "HB 1", "session_name": "2027_28", "confidence_score": 90, "priority_score": 70, "introduced_date": "2027-01-12", "auto_encode_status": "pr_opened"},
        {"bill_id": 2, "state": "GA", "bill_number": "HB 2", "session_name": "2027_28", "confidence_score": 70, "priority_score": 55},
        {"bill_id": 3, "state": "GA", "bill_number": "HB 3", "session_name": "2027_28", "confidence_score": 0},
        {"bill_id": 4, "state": "GA", "bill_number": "HB 4", "session_name": "2027_28", "confidence_score": 5, "skipped_reason": "not_modelable"},
        {"bill_id": 5, "state": "GA", "bill_number": "HB 5", "session_name": "2025_26", "confidence_score": 85},
    ]
    research = [{"id": "ga-hb1-2027", "state": "GA", "status": "published", "legiscan_bill_id": None, "approved_at": "2027-01-20T15:00:00Z"}]
    counts = fun.funnel(bills, research)
    r = counts[2027]
    assert (r["imported"], r["triaged"], r.get("analyzed"), r.get("published")) == (4, 3, 1, 1)
    assert r["bands"]["auto_encode"] == 1 and r["bands"]["review"] == 1 and r["bands"]["not_modelable"] == 1
    assert r["auto"]["pr_opened"] == 1
    assert r["days"] == [8]
    assert counts[2025]["imported"] == 1
    table = fun.markdown(counts)
    assert "| 2027 | 4 | 3 | 1 | 1 | 0 | 1 | 1 | 0 | 0 | 1 | 1 | 8 |" in table
    assert list(fun.funnel(bills, research, since=2027)) == [2027]
