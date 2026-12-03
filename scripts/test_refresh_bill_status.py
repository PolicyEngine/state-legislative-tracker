"""Tests for the session check in refresh_bill_status.search_bill_on_openstates.

No network: openstates_request is stubbed to return a 2026 and a 2027 bill
with the same number and title. Run with:

    uv run --with pytest --with requests pytest scripts/test_refresh_bill_status.py
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import refresh_bill_status  # noqa: E402

TITLE = "An Act relating to the individual income tax"


def result(session, openstates_id):
    return {
        "id": openstates_id,
        "identifier": "HB 1",
        "session": session,
        "title": TITLE,
        "latest_action_date": f"{session[:4]}-02-01",
    }


@pytest.fixture
def openstates(monkeypatch):
    """Stub OpenStates search: returns the given results for any query."""

    def stub(results):
        def openstates_request(endpoint, params=None, max_retries=3):
            return {"results": list(results)}

        monkeypatch.setattr(
            refresh_bill_status, "openstates_request", openstates_request
        )

    return stub


@pytest.mark.parametrize(
    "session_name, expected_id",
    [
        ("2026RS", "ocd-bill/ky-2026-hb1"),
        ("2026 Regular Session", "ocd-bill/ky-2026-hb1"),
        ("2027RS", "ocd-bill/ky-2027-hb1"),
    ],
)
def test_picks_the_result_from_the_bills_session(openstates, session_name, expected_id):
    # Same number and title, so only the session tells the two bills apart.
    # Either order: the pick must not depend on which result comes first.
    for results in (
        [
            result("2026RS", "ocd-bill/ky-2026-hb1"),
            result("2027RS", "ocd-bill/ky-2027-hb1"),
        ],
        [
            result("2027RS", "ocd-bill/ky-2027-hb1"),
            result("2026RS", "ocd-bill/ky-2026-hb1"),
        ],
    ):
        openstates(results)
        found = refresh_bill_status.search_bill_on_openstates(
            "Kentucky", "HB 1", TITLE, state="KY", session_name=session_name
        )
        assert found["id"] == expected_id


def test_skips_a_reused_number_from_another_session(openstates):
    openstates([result("2026RS", "ocd-bill/ky-2026-hb1")])
    found = refresh_bill_status.search_bill_on_openstates(
        "Kentucky", "HB 1", TITLE, state="KY", session_name="2027RS"
    )
    assert found is None


def test_keeps_a_virginia_bill_continued_within_its_term(openstates):
    # OpenStates files a 2026 Virginia bill continued to 2027 under "2027".
    openstates([{**result("2027", "ocd-bill/va-2027-hb979"), "identifier": "HB 979"}])
    found = refresh_bill_status.search_bill_on_openstates(
        "Virginia",
        "HB 979",
        TITLE,
        state="VA",
        session_name="2026 Regular Regular Session",
    )
    assert found["id"] == "ocd-bill/va-2027-hb979"


@pytest.mark.parametrize("session_name", [None, "", "Session A"])
def test_a_row_without_session_years_keeps_every_candidate(openstates, session_name):
    # Legacy rows with no readable session fall back to title scoring.
    openstates([result("2026RS", "ocd-bill/ky-2026-hb1")])
    found = refresh_bill_status.search_bill_on_openstates(
        "Kentucky", "HB 1", TITLE, state="KY", session_name=session_name
    )
    assert found["id"] == "ocd-bill/ky-2026-hb1"
