"""Tests for session-aware bill identity (bill_identity.py).

Session labels below are the shapes stored in processed_bills, from the
legacy LegiScan import and from OpenStates. Run with:

    uv run --with pytest --with requests pytest scripts/test_bill_identity.py
"""

import sys
import types
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
sys.modules.setdefault("supabase", types.SimpleNamespace(create_client=None))

from bill_identity import (  # noqa: E402
    ProcessedBills,
    is_encoded,
    normalize_bill_number,
    research_id,
    same_session,
    session_end_year,
    session_start_year,
    session_years,
)
from congress_monitor import current_congress  # noqa: E402


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("A 5661", "A5661"),
        ("A05661", "A5661"),
        ("a.5661", "A5661"),
        ("HB 1001", "HB1001"),
        ("SB0007", "SB7"),
        ("", None),
    ],
)
def test_normalize_bill_number(raw, expected):
    assert normalize_bill_number(raw) == expected


@pytest.mark.parametrize(
    "label, state, years",
    [
        ("2025-2026 Regular Session", "GA", {2025, 2026}),
        ("20252026", "CA", {2025, 2026}),
        ("2025_26", "GA", {2025, 2026}),
        ("2026rs", "AL", {2026}),
        ("2026RS", "KY", {2026}),
        ("2026S1", "AR", {2026}),
        ("2026A", "CO", {2026}),
        # Virginia's term runs 2026-2027; bills carry over within it
        ("2026 Regular Regular Session", "VA", {2026, 2027}),
        ("2027", "VA", {2026, 2027}),
        ("2028", "VA", {2028, 2029}),
        ("2025", "NC", {2025, 2026}),
        ("2026", "HI", {2025, 2026}),
        ("2027RS", "KY", {2027}),
        ("94th Legislature 2025-2026", "MN", {2025, 2026}),
        ("Fifty-seventh Legislature - Second Regular Session (2026)", "AZ", {2026}),
        ("57th-2nd-regular", "AZ", {2026}),
        ("58th-1st-regular", "AZ", {2027}),
        ("103rd Legislature", "MI", {2025, 2026}),
        ("104th Legislature", "MI", {2027, 2028}),
        ("91st General Assembly", "IA", {2025, 2026}),
        ("126th General Assembly", "SC", {2025, 2026}),
        ("222", "NJ", {2026, 2027}),
        ("194th", "MA", {2025, 2026}),
        ("69th Legislative Assembly", "ND", {2025, 2026}),
        ("119th Congress", "US", {2025, 2026}),
        ("120th Congress", "US", {2027, 2028}),
        # Texas called sessions: "{legislature}{n}"
        ("89", "TX", {2025, 2026}),
        ("891", "TX", {2025, 2026}),
        ("892", "TX", {2025, 2026}),
        ("901", "TX", {2027, 2028}),
        ("890", "TX", set()),
        # An ordinal far from the state's anchor is not a legislature
        ("891", "MI", set()),
        ("3", "NJ", set()),
        ("119", "", set()),
        ("", "GA", set()),
    ],
)
def test_session_years(label, state, years):
    assert session_years(label, state) == frozenset(years)


@pytest.mark.parametrize(
    "label, state, start, end",
    [
        ("2027", "VA", 2026, 2027),
        ("2026-2027 Regular Session", "NJ", 2026, 2027),
        ("2025_26", "GA", 2025, 2026),
        ("2027", "MT", 2027, 2027),
        ("", "GA", None, None),
    ],
)
def test_session_start_and_end_years(label, state, start, end):
    assert session_start_year(label, state) == start
    assert session_end_year(label, state) == end


@pytest.mark.parametrize(
    "state, a, b, same",
    [
        # Legacy LegiScan label vs the OpenStates identifier for one session
        ("MI", "103rd Legislature", "2025-2026", True),
        ("IA", "91st General Assembly", "2025-2026", True),
        ("SC", "126th General Assembly", "2025-2026", True),
        ("NJ", "2026-2027 Regular Session", "222", True),
        ("NC", "2025-2026 Session", "2025", True),
        ("AZ", "Fifty-seventh Legislature - Second Regular Session (2026)",
         "57th-2nd-regular", True),
        # Virginia continues 2026 bills into the 2027 session (same term)
        ("VA", "2026 Regular Regular Session", "2027", True),
        # A reused number in the next session is a different bill
        ("VA", "2027", "2028", False),
        ("KY", "2026RS", "2027RS", False),
        ("MI", "103rd Legislature", "2027-2028", False),
        ("MI", "103rd Legislature", "104th Legislature", False),
        ("AZ", "57th-2nd-regular", "58th-1st-regular", False),
        ("US", "119th Congress", "120th Congress", False),
        # Special sessions number bills separately
        ("AR", "2026", "2026S1", False),
        ("TX", "2025 First Special Session", "2025 Regular Session", False),
        # A Texas called session matches only itself
        ("TX", "891", "89", False),
        ("TX", "891", "892", False),
        ("TX", "891", "891", True),
        ("TX", "901", "90", False),
        # Labels with no years compare as text; empty labels never match
        ("XX", "Session A", "session a", True),
        ("XX", "Session A", "Session B", False),
        ("GA", "", "", False),
    ],
)
def test_same_session(state, a, b, same):
    assert same_session(state, a, b) is same


@pytest.mark.parametrize(
    "state, number, session, rid",
    [
        ("UT", "SB 60", "2026 General Session", "ut-sb60"),
        ("VA", "HB 979", "2026 Regular Regular Session", "va-hb979"),
        ("VA", "HB 979", "2027", "va-hb979"),
        ("VA", "HB 979", "2028", "va-hb979-2028"),
        ("KY", "HB 1", "2026RS", "ky-hb1"),
        ("KY", "HB 1", "2027RS", "ky-hb1-2027"),
        ("MI", "HB 4001", "104th Legislature", "mi-hb4001-2027"),
        ("NJ", "A 1185", "222", "nj-a1185"),
        ("TX", "HB 1", "891", "tx-hb1"),
        ("TX", "HB 1", "901", "tx-hb1-2027"),
        ("GA", "HB 1", None, "ga-hb1"),
    ],
)
def test_research_id(state, number, session, rid):
    assert research_id(state, number, session) == rid


def test_a_2026_research_row_does_not_cover_the_2027_bill():
    research_ids = {"ky-hb1"}
    bill_2026 = {"bill_id": 1, "state": "KY", "bill_number": "HB 1",
                 "session_name": "2026RS"}
    bill_2027 = {"bill_id": 2, "state": "KY", "bill_number": "HB 1",
                 "session_name": "2027RS"}
    assert is_encoded(bill_2026, set(), research_ids)
    assert not is_encoded(bill_2027, set(), research_ids)
    assert is_encoded(bill_2027, {2}, research_ids)


def test_a_continued_virginia_bill_stays_encoded():
    continued = {"bill_id": 31097723, "state": "VA", "bill_number": "HB 979",
                 "session_name": "2027"}
    assert is_encoded(continued, set(), {"va-hb979"})


def test_processed_bills_admits_a_reused_number_from_a_new_session():
    processed = ProcessedBills([
        {"bill_id": 1, "state": "KY", "bill_number": "HB 1",
         "session_name": "2026 Regular Session"},
        {"bill_id": 2, "state": "MI", "bill_number": "HB 4001",
         "session_name": "103rd Legislature"},
        {"bill_id": 3, "state": "NY", "bill_number": "A05661",
         "session_name": "2025-2026 General Assembly"},
        {"bill_id": 4, "state": "VA", "bill_number": "SB268",
         "session_name": "2026 Regular Regular Session"},
    ])
    # Same OpenStates bill again
    assert processed.contains({"bill_id": 1, "state": "KY",
                               "bill_number": "HB1", "session_name": "2027RS"})
    # New bills that reuse a number in 2027
    assert not processed.contains({"bill_id": 9, "state": "KY",
                                   "bill_number": "HB 1", "session_name": "2027RS"})
    assert not processed.contains({"bill_id": 8, "state": "MI",
                                   "bill_number": "HB 4001",
                                   "session_name": "2027-2028"})
    # The legacy row's OpenStates twin from the same session stays deduped
    assert processed.contains({"bill_id": 7, "state": "MI",
                               "bill_number": "HB 4001", "session_name": "2025-2026"})
    assert processed.contains({"bill_id": 6, "state": "NY",
                               "bill_number": "A 5661", "session_name": "2025-2026"})
    # A Virginia bill continued into 2027 is the bill already stored
    assert processed.contains({"bill_id": 5, "state": "VA",
                               "bill_number": "SB 268", "session_name": "2027"})


@pytest.mark.parametrize(
    "day, congress",
    [
        (date(2026, 11, 30), 119),
        (date(2027, 1, 2), 119),
        (date(2027, 1, 3), 120),
        (date(2028, 12, 31), 120),
        (date(2029, 1, 3), 121),
    ],
)
def test_current_congress(day, congress):
    assert current_congress(day) == congress


@pytest.mark.parametrize(
    "state, number, session, encoded",
    [
        ("CT", "SB00078", "2026", "ct-sb78"),
        ("UT", "SB0060", "2026", "ut-sb60"),
        ("NY", "A05661", "2025-2026 Regular Session", "ny-a5661"),
        ("KY", "HB 001", "2027", "ky-hb1-2027"),
    ],
)
def test_is_encoded_ignores_leading_zeros(state, number, session, encoded):
    from bill_identity import is_encoded, research_id_key

    bill = {"bill_id": 1, "state": state, "bill_number": number, "session_name": session}
    assert is_encoded(bill, set(), {encoded})
    # A different bill number still doesn't match.
    assert not is_encoded({**bill, "bill_number": number + "1"}, set(), {encoded})
    assert research_id_key("ct-sb00078") == research_id_key("ct-sb78") == "ct-sb78"
    # Zeros inside a number stay.
    assert research_id_key("ny-a5061") == "ny-a5061"

