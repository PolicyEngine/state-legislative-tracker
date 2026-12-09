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
    session_suffix,
    session_years,
    special_session,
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
        # Special sessions: Mississippi and West Virginia put the session
        # number between the year and E or S
        ("20271E", "MS", {2027}),
        ("20272S", "WV", {2027}),
        # Bills never carry over into a special session, so a special session
        # keeps its own year in a state whose regular term spans two
        ("2027S1", "VA", {2027}),
        ("2028S1", "WI", {2028}),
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
        # Two special sessions match only with the same marker
        ("UT", "2027S1", "2027S2", False),
        ("UT", "2027S1", "2027 First Special Session", True),
        ("NM", "2027S", "2027S2", False),
        ("WI", "2027S1", "2028S1", False),
        # OpenStates special-session identifiers that don't say "special"
        ("KY", "2027SS", "2027RS", False),
        ("GA", "2027_ss", "2027_28", False),
        ("MS", "20271E", "2027", False),
        ("WV", "20271S", "2027", False),
        ("NC", "2027E1", "2027", False),
        # Before 2027 research IDs carry no session, so labels only the wider
        # rule finds, and specials told apart only by marker, still compare
        # as the same session (the bill drops as a duplicate, as before)
        ("KY", "2026SS", "2026RS", True),
        ("GA", "2026_ss", "2025_26", True),
        ("MS", "20261E", "2026", True),
        ("WV", "20262S", "2026", True),
        ("NC", "2025E1", "2025", True),
        ("NM", "2025S", "2025", True),
        ("ID", "2026spcl", "2026", True),
        ("IN", "2026ss1", "2026", True),
        ("UT", "2026S1", "2026S2", True),
        # ...while the forms the earlier rule found still stay apart
        ("KY", "2026S1", "2026RS", False),
        ("KY", "2026 Special Session", "2026RS", False),
        # Labels with no years compare as text; empty labels never match
        ("XX", "Session A", "session a", True),
        ("XX", "Session A", "Session B", False),
        ("GA", "", "", False),
    ],
)
def test_same_session(state, a, b, same):
    assert same_session(state, a, b) is same


# The same table is in src/lib/researchId.test.js ("specialSession").
@pytest.mark.parametrize(
    "label, state, marker",
    [
        ("2027S1", "KY", "s1"),
        ("2027s2", "AL", "s2"),
        ("901", "TX", "s1"),
        ("902", "TX", "s2"),
        ("2027 First Special Session", "TX", "s1"),
        ("2027 Second Special Session", "TX", "s2"),
        ("2027 1st Special Session", "LA", "s1"),
        ("2027, 2nd Extraordinary Session", "MO", "s2"),
        ("90th Legislature 1st Called Session", "TX", "s1"),
        ("58th-1st-special", "AZ", "s1"),
        ("20272028 Special Session 1", "CA", "s1"),
        ("2027-2028 Special Session #2", "PA", "s2"),
        ("2027Special37", "NV", "s37"),
        ("115S1", "TN", "s1"),
        ("70S1", "ND", "s1"),
        ("2027ss1", "IN", "s1"),
        ("2027SS2", "OK", "s2"),
        ("20271E", "MS", "s1"),
        ("20272S", "WV", "s2"),
        ("2027E1", "NC", "s1"),
        # A special session whose label gives no number
        ("2027 Special Session", "OR", "s"),
        ("2027SS", "KY", "s"),
        ("2027_ss", "GA", "s"),
        ("2027S", "NM", "s"),
        ("2027s", "SD", "s"),
        ("2027spcl", "ID", "s"),
        # Regular sessions
        ("90", "TX", None),
        ("2027RS", "KY", None),
        ("2027rs", "AL", None),
        ("2027", "VA", None),
        ("2027_28", "GA", None),
        ("2027 Regular Session", "OR", None),
        ("58th-1st-regular", "AZ", None),
        ("20272028", "CA", None),
        ("104th Legislature", "MI", None),
        # Colorado's "B" and Florida's lettered sessions put the letter in
        # the bill number instead ("HB27B-1001", "HB 1A")
        ("2027A", "CO", None),
        ("891", "MI", None),
        ("", "GA", None),
        (None, "GA", None),
    ],
)
def test_special_session(label, state, marker):
    assert special_session(label, state) == marker


@pytest.mark.parametrize(
    "label, state, suffix",
    [
        ("2027RS", "KY", "2027"),
        ("2027S1", "KY", "2027s1"),
        ("901", "TX", "2027s1"),
        ("2027SS", "KY", "2027s"),
        ("2027S1", "VA", "2027s1"),
        ("2027", "VA", None),
        ("2026S1", "AR", None),
        ("891", "TX", None),
        (None, "GA", None),
    ],
)
def test_session_suffix(label, state, suffix):
    assert session_suffix(label, state) == suffix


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
        ("TX", "HB 1", "90", "tx-hb1-2027"),
        ("GA", "HB 1", None, "ga-hb1"),
        # Special sessions from 2027 on carry their marker
        ("KY", "HB 1", "2027S1", "ky-hb1-2027s1"),
        ("KY", "HB 1", "2027s2", "ky-hb1-2027s2"),
        ("TX", "HB 1", "901", "tx-hb1-2027s1"),
        ("TX", "HB 1", "902", "tx-hb1-2027s2"),
        ("TX", "HB 1", "2027 First Special Session", "tx-hb1-2027s1"),
        ("LA", "HB 1", "2027 1st Extraordinary Session", "la-hb1-2027s1"),
        ("KY", "HB 1", "2027SS", "ky-hb1-2027s"),
        ("MS", "HB 1", "20271E", "ms-hb1-2027s1"),
        ("VA", "HB 1", "2027S1", "va-hb1-2027s1"),
        ("TN", "HB 1", "115S1", "tn-hb1-2027s1"),
        # Earlier special sessions keep their IDs
        ("AR", "HB 1001", "2026S1", "ar-hb1001"),
        ("TX", "HB 1", "892", "tx-hb1"),
    ],
)
def test_research_id(state, number, session, rid):
    assert research_id(state, number, session) == rid


@pytest.mark.parametrize(
    "state, regular, special, regular_rid, special_rid",
    [
        ("KY", "2027RS", "2027S1", "ky-hb1-2027", "ky-hb1-2027s1"),
        ("TX", "90", "901", "tx-hb1-2027", "tx-hb1-2027s1"),
        ("TX", "90", "2027 First Special Session", "tx-hb1-2027", "tx-hb1-2027s1"),
        ("KY", "2027RS", "2027SS", "ky-hb1-2027", "ky-hb1-2027s"),
    ],
)
def test_regular_and_special_session_research_stay_apart(
    state, regular, special, regular_rid, special_rid
):
    regular_bill = {"bill_id": 1, "state": state, "bill_number": "HB 1",
                    "session_name": regular}
    special_bill = {"bill_id": 2, "state": state, "bill_number": "HB 1",
                    "session_name": special}
    # The regular session's research does not cover the special-session bill
    assert is_encoded(regular_bill, set(), {regular_rid})
    assert not is_encoded(special_bill, set(), {regular_rid})
    # ...and the special session's research does not cover the regular bill
    assert is_encoded(special_bill, set(), {special_rid})
    assert not is_encoded(regular_bill, set(), {special_rid})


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


def test_processed_bills_keeps_special_sessions_apart():
    processed = ProcessedBills([
        {"bill_id": 1, "state": "UT", "bill_number": "HB 1",
         "session_name": "2027S1"},
    ])
    assert not processed.contains({"bill_id": 2, "state": "UT",
                                   "bill_number": "HB 1", "session_name": "2027S2"})
    assert not processed.contains({"bill_id": 3, "state": "UT",
                                   "bill_number": "HB 1", "session_name": "2027"})
    # The same special session under its long label
    assert processed.contains({"bill_id": 4, "state": "UT", "bill_number": "HB 1",
                               "session_name": "2027 First Special Session"})


def test_processed_bills_drops_a_special_session_bill_before_2027_as_before():
    # Before 2027 the special-session bill would take the regular bill's
    # research ID ("ky-hb1"), so it still drops as a duplicate of HB 1
    processed = ProcessedBills([
        {"bill_id": 1, "state": "KY", "bill_number": "HB 1",
         "session_name": "2026RS"},
    ])
    assert processed.contains({"bill_id": 2, "state": "KY",
                               "bill_number": "HB 1", "session_name": "2026SS"})
    assert research_id("KY", "HB 1", "2026SS") == "ky-hb1"
    # From 2027 it is a bill of its own, with its own research ID
    processed.add({"bill_id": 3, "state": "KY", "bill_number": "HB 1",
                   "session_name": "2027RS"})
    assert not processed.contains({"bill_id": 4, "state": "KY",
                                   "bill_number": "HB 1", "session_name": "2027SS"})
    assert research_id("KY", "HB 1", "2027SS") == "ky-hb1-2027s"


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

