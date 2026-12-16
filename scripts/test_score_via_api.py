"""Tests for scoring through the Public API (public_api.py, score_via_api.py,
compare_estimates.py). Everything is mocked: no network, no credential.

    uv run --with pytest --with requests --with pyyaml pytest scripts/test_score_via_api.py

The two test_current_law_for_a_name_the_model_lacks_... tests read current
law through compute_impacts.py from a small policyengine-core parameter tree
(model_parameters in scripts/conftest.py), so they also need --with numpy
--with python-dotenv --with policyengine-core.
"""

import builtins
import copy
import inspect
import json
import re
import sys
import types
import uuid
from pathlib import Path

import pytest
import requests

sys.path.insert(0, str(Path(__file__).parent))
sys.modules.setdefault("supabase", types.SimpleNamespace(create_client=None))

import compare_estimates as ce  # noqa: E402
import public_api as pa  # noqa: E402
import score_via_api as sv  # noqa: E402

READINESS = Path(__file__).parent / "test_data" / "readiness"


@pytest.fixture(autouse=True)
def no_env_files(monkeypatch):
    """main() reads .env.local and .env; the tests use only what they set.
    These tests score through API v1, whatever TRACKER_REPORT_API the shell
    sets."""
    monkeypatch.setattr(sv, "load_env", lambda: None)
    monkeypatch.setattr(ce, "load_env", lambda: None)
    monkeypatch.delenv("TRACKER_REPORT_API", raising=False)

# A Georgia economy result in the shape the Public API returns: the API
# repo's own US fixture (tests/fixtures/economy_results.py), with Georgia
# districts and the policyengine_bundle API v1 adds to every result.
GA_RESULT = {
    "model_version": "2.2.2",
    "data_version": "28f355b8931d14fd9705ebe818554f578f1719d6",
    "budget": {
        "tax_revenue_impact": -690_000_000.0,
        "state_tax_revenue_impact": -697_000_000.0,
        "benefit_spending_impact": 0.0,
        "budgetary_impact": -690_000_000.0,
        "households": 4_100_000.4,
        "baseline_net_income": 5.0e11,
    },
    "decile": {
        "average": {str(d): 10.0 * d for d in range(1, 11)},
        "relative": {str(d): d / 1000 for d in range(1, 11)},
    },
    "poverty": {
        "poverty": {
            "child": {"baseline": 0.17, "reform": 0.168},
            "adult": {"baseline": 0.12, "reform": 0.119},
            "senior": {"baseline": 0.15, "reform": 0.15},
            "all": {"baseline": 0.14, "reform": 0.139},
        },
        "deep_poverty": {"all": {"baseline": 0.05, "reform": 0.05}},
    },
    "intra_decile": {
        "deciles": {
            "Lose more than 5%": [0.0] * 10,
            "Lose less than 5%": [0.01] * 10,
            "No change": [0.6 - 0.05 * i for i in range(10)],
            "Gain less than 5%": [0.39 + 0.05 * i for i in range(10)],
            "Gain more than 5%": [0.0] * 10,
        },
        "all": {
            "Lose more than 5%": 0.0,
            "Lose less than 5%": 0.01,
            "No change": 0.375,
            "Gain less than 5%": 0.615,
            "Gain more than 5%": 0.0,
        },
    },
    "congressional_district_impact": {
        "districts": [
            {
                "district": "GA-05",
                "average_household_income_change": 412.4,
                "relative_household_income_change": 0.004,
                "winner_percentage": 0.612,
                "loser_percentage": 0.01,
                "no_change_percentage": 0.378,
                "population": 780_000.0,
            },
            {
                "district": "GA-14",
                "average_household_income_change": 210.0,
                "relative_household_income_change": 0.003,
                "winner_percentage": 0.55,
                "loser_percentage": 0.02,
                "no_change_percentage": 0.43,
                "population": 765_000.0,
            },
            {
                "district": "AL-01",
                "average_household_income_change": 0.0,
                "relative_household_income_change": 0.0,
                "winner_percentage": 0.0,
                "loser_percentage": 0.0,
                "no_change_percentage": 1.0,
                "population": 700_000.0,
            },
        ]
    },
    "policyengine_bundle": {
        "model_version": "2.2.2",
        "policyengine_version": "6.20.0",
        "data_version": "28f355b8931d14fd9705ebe818554f578f1719d6",
        "dataset": "hf://policyengine/populace-us/releases/microcosm-us-2024-local/"
        "populace-us-2024-buildo-acs-local-766b7c7-20261017T030317Z/populace_us_2024_acs_local.h5"
        "@28f355b8931d14fd9705ebe818554f578f1719d6",
        "dataset_sha256": "3ce781c4" + "0" * 56,
    },
}


class Response:
    def __init__(self, status, body):
        self.status_code = status
        self._body = body
        self.text = json.dumps(body)

    def json(self):
        return self._body


class FakeSession:
    """Auth0 and the Public API: queued answers per (method, path)."""

    def __init__(self, answers=None, token_answers=None):
        self.answers = {k: list(v) for k, v in (answers or {}).items()}
        self.token_answers = list(
            token_answers
            or [Response(200, {"access_token": "tok-1", "expires_in": 86400})]
        )
        self.token_posts = []
        self.calls = []

    def post(self, url, json, timeout):
        self.token_posts.append({"url": url, "json": json})
        return (
            self.token_answers.pop(0)
            if len(self.token_answers) > 1
            else self.token_answers[0]
        )

    def request(self, method, url, params, json, headers, timeout):
        path = url.removeprefix("https://api.policyengine.org")
        self.calls.append(
            {
                "method": method,
                "path": path,
                "params": params,
                "json": json,
                "headers": headers,
            }
        )
        queue = self.answers.get((method, path)) or []
        if not queue:
            raise AssertionError(f"unexpected {method} {path}")
        answer = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(answer, Exception):  # no response at all
            raise answer
        return answer


class Clock:
    def __init__(self):
        self.t = 1000.0
        self.slept = []

    def __call__(self):
        return self.t

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.t += seconds


def api_with(session, clock=None):
    clock = clock or Clock()
    return pa.PublicAPI(
        "client-123", "secret-456", session=session, clock=clock, sleep=clock.sleep
    ), clock


# ============== client ==============


def test_from_env_is_none_without_the_credential(monkeypatch):
    monkeypatch.delenv("PUBLIC_API_CLIENT_ID", raising=False)
    monkeypatch.delenv("PUBLIC_API_CLIENT_SECRET", raising=False)
    assert pa.PublicAPI.from_env() is None
    monkeypatch.setenv("PUBLIC_API_CLIENT_ID", "id")
    monkeypatch.setenv("PUBLIC_API_CLIENT_SECRET", "secret")
    monkeypatch.setenv("PUBLIC_API_URL", "https://staging-api.policyengine.org/")
    monkeypatch.setenv(
        "PUBLIC_API_AUTH0_DOMAIN", "https://policyengine-api-staging.uk.auth0.com/"
    )
    monkeypatch.setenv("PUBLIC_API_AUDIENCE", "https://staging-api.policyengine.org/")
    api = pa.PublicAPI.from_env(session=FakeSession())
    assert api.base_url == "https://staging-api.policyengine.org"
    assert api.token_url == "https://policyengine-api-staging.uk.auth0.com/oauth/token"
    assert api.audience == "https://staging-api.policyengine.org/"


def test_token_request_and_caching():
    session = FakeSession(
        token_answers=[
            Response(200, {"access_token": "tok-1", "expires_in": 3600}),
            Response(200, {"access_token": "tok-2", "expires_in": 3600}),
        ]
    )
    api, clock = api_with(session)
    assert api.token() == "tok-1"
    assert api.token() == "tok-1"
    assert session.token_posts == [
        {
            "url": "https://policyengine-api.uk.auth0.com/oauth/token",
            "json": {
                "grant_type": "client_credentials",
                "client_id": "client-123",
                "client_secret": "secret-456",
                "audience": "https://api.policyengine.org/",
            },
        }
    ]
    clock.t += 3600 - 59  # inside the renewal margin
    assert api.token() == "tok-2"
    assert len(session.token_posts) == 2


def test_token_refusal_names_auth0_reason_not_the_secret():
    session = FakeSession(
        token_answers=[
            Response(
                403, {"error": "access_denied", "error_description": "Unauthorized"}
            )
        ]
    )
    api, _ = api_with(session)
    with pytest.raises(pa.PublicAPIError, match="access_denied: Unauthorized") as err:
        api.token()
    assert "secret-456" not in str(err.value)


def test_create_policy_sends_the_bearer_and_returns_the_id():
    session = FakeSession(
        {
            ("POST", "/us/policy"): [
                Response(201, {"status": "ok", "result": {"policy_id": 98765}})
            ]
        }
    )
    api, _ = api_with(session)
    assert (
        api.create_policy("us", {"gov.x": {"2026-01-01.2100-12-31": 1}}, "GA HB 12")
        == 98765
    )
    call = session.calls[0]
    assert call["headers"]["Authorization"] == "Bearer tok-1"
    assert call["json"] == {
        "label": "GA HB 12",
        "data": {"gov.x": {"2026-01-01.2100-12-31": 1}},
    }


def test_economy_polls_until_ok():
    computing = Response(
        200,
        {"status": "computing", "message": None, "result": None, "stage": "simulating"},
    )
    session = FakeSession(
        {
            ("GET", "/us/economy/98765/over/0"): [
                computing,
                computing,
                Response(200, {"status": "ok", "result": GA_RESULT}),
            ]
        }
    )
    api, clock = api_with(session)
    assert api.economy("us", 98765, 0, "state/ga", 2027, poll_seconds=5) == GA_RESULT
    assert clock.slept == [5, 5]
    assert session.calls[0]["params"] == {"region": "state/ga", "time_period": "2027"}


def test_a_failed_run_waits_out_retry_after_once_then_succeeds():
    failed = Response(
        502,
        {
            "status": "error",
            "message": "worker crashed",
            "result": None,
            "retry_after_seconds": 30,
            "delete_after_seconds": 0,
        },
    )
    session = FakeSession(
        {
            ("GET", "/us/economy/1/over/0"): [
                failed,
                Response(200, {"status": "ok", "result": GA_RESULT}),
            ]
        }
    )
    api, clock = api_with(session)
    assert api.economy("us", 1, 0, "state/ga", 2026) == GA_RESULT
    assert clock.slept == [30]


def test_a_failed_run_with_a_long_wait_raises():
    failed = Response(
        502,
        {
            "status": "error",
            "message": "worker crashed",
            "result": None,
            "retry_after_seconds": 900,
        },
    )
    session = FakeSession({("GET", "/us/economy/1/over/0"): [failed]})
    api, clock = api_with(session)
    with pytest.raises(pa.PublicAPIError, match="worker crashed"):
        api.economy("us", 1, 0, "state/ga", 2026)
    assert clock.slept == []


COMPUTING = Response(200, {"status": "computing", "result": None})
OK = Response(200, {"status": "ok", "result": GA_RESULT})
# The API got no answer from the simulation service and stored nothing.
UNREACHABLE = Response(
    502,
    {
        "status": "error",
        "message": "Simulation service unreachable",
        "result": None,
        "retry_after_seconds": None,
        "delete_after_seconds": None,
    },
)
ECONOMY = ("GET", "/us/economy/1/over/0")


def test_a_502_with_no_retry_after_is_retried():
    api, clock = api_with(FakeSession({ECONOMY: [UNREACHABLE, OK]}))
    assert api.economy("us", 1, 0, "state/ga", 2026) == GA_RESULT
    assert clock.slept == [15]


def test_polls_survive_dropped_connections_and_odd_answers():
    session = FakeSession(
        {
            ECONOMY: [
                COMPUTING,
                requests.exceptions.ConnectionError("connection reset"),
                requests.exceptions.ReadTimeout("read timed out"),
                UNREACHABLE,
                Response(200, ["not", "an", "object"]),
                COMPUTING,  # a good poll resets the backoff
                requests.exceptions.ConnectionError("reset again"),
                OK,
            ]
        }
    )
    api, clock = api_with(session)
    assert api.economy("us", 1, 0, "state/ga", 2026, poll_seconds=10) == GA_RESULT
    assert clock.slept == [10, 15, 30, 60, 120, 10, 15]


def test_polling_gives_up_after_repeated_failures():
    session = FakeSession({ECONOMY: [requests.exceptions.ConnectionError("down")]})
    api, clock = api_with(session)
    with pytest.raises(
        pa.PublicAPIError,
        match=r"no usable answer 6 times in a row; the last was no response "
        r"\(ConnectionError\)",
    ):
        api.economy("us", 1, 0, "state/ga", 2026)
    assert clock.slept == [15, 30, 60, 120, 240]


def test_polling_gives_up_at_the_deadline():
    api, clock = api_with(FakeSession({ECONOMY: [UNREACHABLE]}))
    with pytest.raises(
        pa.PublicAPIError,
        match="gave up on the economy run after 100s; the last poll got 502: "
        "Simulation service unreachable",
    ):
        api.economy("us", 1, 0, "state/ga", 2026, timeout_seconds=100)
    # The last wait is cut short at the deadline.
    assert clock.slept == [15, 30, 55]


def test_a_refused_request_is_not_retried():
    session = FakeSession(
        {ECONOMY: [Response(404, {"status": "error", "message": "Policy #1 not found."})]}
    )
    api, clock = api_with(session)
    with pytest.raises(pa.PublicAPIError, match="gave 404: Policy #1 not found"):
        api.economy("us", 1, 0, "state/ga", 2026)
    assert clock.slept == []


def test_a_run_still_computing_at_the_timeout_raises():
    session = FakeSession(
        {
            ("GET", "/us/economy/1/over/0"): [
                Response(200, {"status": "computing", "result": None})
            ]
        }
    )
    api, _ = api_with(session)
    with pytest.raises(pa.PublicAPIError, match="still computing"):
        api.economy("us", 1, 0, "state/ga", 2026, poll_seconds=10, timeout_seconds=25)


@pytest.mark.parametrize(
    "call",
    [
        lambda api: api.economy("us", 1, 0, "state/ga/../x", 2026),
        lambda api: api.economy("us", "1/../2", 0, "state/ga", 2026),
        lambda api: api.create_policy("../uk", {}, None),
    ],
)
def test_bill_values_never_reach_a_url_path(call):
    api, _ = api_with(FakeSession())
    with pytest.raises(ValueError):
        call(api)


def _method(target, name):
    """The function or method a test needs. Before it exists, the test fails
    on this assertion rather than on an AttributeError."""
    found = getattr(target, name, None)
    assert found is not None, f"{name} is missing"
    return found


def _item(association_id, **fields):
    return {
        "status": "ok",
        "message": None,
        "result": {"item": {"id": association_id, **fields}},
    }


def test_report_record_and_team_report():
    team_id = str(uuid.uuid4())
    session = FakeSession(
        {
            ("POST", "/us/simulation"): [
                Response(201, {"status": "ok", "result": {"id": 501}}),
                Response(201, {"status": "ok", "result": {"id": 502}}),
            ],
            ("POST", "/us/report"): [
                Response(201, {"status": "ok", "result": {"id": 601}})
            ],
            ("PATCH", "/us/report"): [
                Response(200, {"status": "ok", "result": {"id": 601}})
            ],
            ("POST", "/v2/team-reports"): [Response(201, _item(team_id, user_id=None))],
        }
    )
    api, _ = api_with(session)
    assert api.create_simulation("us", "state/ga", 2) == 501
    assert api.create_simulation("us", "state/ga", 98765) == 502
    assert api.create_report("us", 501, 502, 2027) == 601
    api.complete_report("us", 601, GA_RESULT)
    save_team_report = _method(api, "save_team_report")
    assert save_team_report("us", 601, name="GA HB 12", source_note="note") == team_id
    sim, _, report, patch, saved = session.calls
    assert sim["json"] == {
        "population_id": "state/ga",
        "population_type": "geography",
        "policy_id": 2,
    }
    assert report["json"] == {
        "simulation_1_id": 501,
        "simulation_2_id": 502,
        "year": "2027",
    }
    # App v3 stores the output as a JSON string.
    assert (
        patch["json"]["status"] == "complete"
        and json.loads(patch["json"]["output"]) == GA_RESULT
    )
    assert saved["params"] == {"country_id": "us"}
    assert saved["json"] == {
        "country_id": "us",
        "legacy_report_id": 601,
        "name": "GA HB 12",
        "source_note": "note",
    }
    # The tracker's own server token is the only credential: no made-up owner.
    assert saved["headers"] == {"Authorization": "Bearer tok-1"}
    assert (
        pa.PublicAPI.report_url("us", team_id)
        == f"https://policyengine.org/us/report/{team_id}"
    )


def test_repoint_and_delete_a_team_report():
    team_id = str(uuid.uuid4())
    session = FakeSession(
        {
            ("PATCH", f"/v2/team-reports/{team_id}"): [Response(200, _item(team_id))],
            ("DELETE", f"/v2/team-reports/{team_id}"): [Response(204, None)],
        }
    )
    api, _ = api_with(session)
    repoint_team_report = _method(api, "repoint_team_report")
    assert (
        repoint_team_report("us", team_id, 602, name="GA HB 12", source_note="note")
        == team_id
    )
    assert _method(api, "delete_team_report")("us", team_id) is True
    patch, delete = session.calls
    assert patch["params"] == {"country_id": "us"}
    assert patch["json"] == {
        "legacy_report_id": 602,
        "name": "GA HB 12",
        "source_note": "note",
    }
    assert delete["params"] == {"country_id": "us"} and delete["json"] is None
    for call in session.calls:
        assert call["headers"] == {"Authorization": "Bearer tok-1"}


def test_a_team_report_that_is_gone_is_not_deleted_and_a_refusal_raises():
    team_id = str(uuid.uuid4())
    gone = Response(
        404,
        {
            "status": "error",
            "message": "No team report this server created has this ID in this country.",
        },
    )
    refused = Response(403, {"status": "error", "message": "No team_reports:write."})
    session = FakeSession({("DELETE", f"/v2/team-reports/{team_id}"): [gone, refused]})
    api, _ = api_with(session)
    delete_team_report = _method(api, "delete_team_report")
    assert delete_team_report("us", team_id) is False
    with pytest.raises(pa.PublicAPIError) as err:
        delete_team_report("us", team_id)
    assert err.value.status == 403


def _page(items, offset, has_more):
    return Response(
        200,
        {
            "status": "ok",
            "message": None,
            "result": {
                "items": items,
                "offset": offset,
                "limit": 100,
                "has_more": has_more,
            },
        },
    )


def test_temporary_associations_are_listed_and_deleted_as_their_owner():
    owner = str(uuid.uuid4())
    first, second = str(uuid.uuid4()), str(uuid.uuid4())
    session = FakeSession(
        {
            ("GET", "/v2/user-reports"): [
                _page([{"id": first, "legacy_report_id": 601}], 0, True),
                _page([{"id": second, "legacy_report_id": 590}], 100, False),
            ],
            ("DELETE", f"/v2/user-reports/{first}"): [Response(204, None)],
            ("DELETE", f"/v2/user-reports/{second}"): [
                Response(404, {"status": "error", "message": "Not found."})
            ],
        }
    )
    api, _ = api_with(session)
    listed = _method(api, "list_user_reports")("us", owner=owner)
    assert [item["id"] for item in listed] == [first, second]
    delete_user_report = _method(api, "delete_user_report")
    assert delete_user_report("us", first, owner=owner) is True
    assert delete_user_report("us", second, owner=owner) is False  # already gone
    first_page, second_page, *_ = session.calls
    assert first_page["params"] == {"country_id": "us", "offset": 0, "limit": 100}
    assert second_page["params"] == {"country_id": "us", "offset": 100, "limit": 100}
    for call in session.calls:
        assert call["headers"]["PolicyEngine-Unauthenticated-User"] == owner


@pytest.mark.parametrize("method", ["GET", "DELETE"])
def test_a_refused_owner_request_never_repeats_the_owner(method):
    owner, saved_id = str(uuid.uuid4()), str(uuid.uuid4())
    path = "/v2/user-reports" if method == "GET" else f"/v2/user-reports/{saved_id}"
    refused = Response(
        403, {"status": "error", "message": f"user {owner} may not do that"}
    )
    api, _ = api_with(FakeSession({(method, path): [refused]}))
    with pytest.raises(pa.PublicAPIError) as err:
        if method == "GET":
            _method(api, "list_user_reports")("us", owner=owner)
        else:
            _method(api, "delete_user_report")("us", saved_id, owner=owner)
    assert err.value.status == 403 and err.value.body is None
    assert owner not in str(err.value) and "<owner>" in str(err.value)
    assert err.value.__cause__ is None and err.value.__suppress_context__


@pytest.mark.parametrize(
    "name, args, kwargs",
    [
        ("save_team_report", ("../uk", 601), {}),
        ("save_team_report", ("us", "601"), {}),
        ("repoint_team_report", ("us", "x/../y", 601), {}),
        ("delete_team_report", ("us", "x/../y"), {}),
        ("list_user_reports", ("us",), {"owner": "not-a-uuid"}),
        (
            "delete_user_report",
            ("us", "0b8f4e1a-2c3d-4e5f-8a9b-1c2d3e4f5a6b"),
            {"owner": None},
        ),
        (
            "delete_user_report",
            ("us", "x/../y"),
            {"owner": "5d1c9e7a-3b2f-4c6d-9e8f-7a6b5c4d3e2f"},
        ),
    ],
)
def test_report_calls_check_their_values_before_any_request(name, args, kwargs):
    session = FakeSession()
    api, _ = api_with(session)
    with pytest.raises(ValueError) as err:
        _method(api, name)(*args, **kwargs)
    assert "not-a-uuid" not in str(err.value)
    assert session.calls == []


def test_the_tracker_makes_no_owner_for_a_bills_report():
    # Each bill's report is a team report: API v1 holds it for the tracker's
    # server client, so there is no owner UUID to make up, keep or leak.
    for name in ("save_user_report", "repoint_user_report"):
        assert not hasattr(pa.PublicAPI, name)
    assert not hasattr(sv, "report_owner")


def test_only_api_v1_production_counts_as_production(monkeypatch):
    for name in ("PUBLIC_API_URL", "PUBLIC_API_AUTH0_DOMAIN", "PUBLIC_API_AUDIENCE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PUBLIC_API_CLIENT_ID", "client-123")
    monkeypatch.setenv("PUBLIC_API_CLIENT_SECRET", "secret-456")

    def production():
        api = pa.PublicAPI.from_env(session=FakeSession())
        return getattr(api, "production", None)

    assert production() is True
    monkeypatch.setenv("PUBLIC_API_URL", "https://api.policyengine.org/")
    assert production() is True
    monkeypatch.setenv("PUBLIC_API_URL", "https://staging-api.policyengine.org")
    assert production() is False


def test_load_env_reads_env_local_then_env(monkeypatch, tmp_path):
    loaded = []
    monkeypatch.setitem(
        sys.modules,
        "dotenv",
        types.SimpleNamespace(load_dotenv=lambda p: loaded.append(Path(p).name)),
    )
    (tmp_path / "scripts").mkdir()
    (tmp_path / ".env.local").write_text("X=1\n")
    (tmp_path / ".env").write_text("X=2\n")
    monkeypatch.setattr(pa, "__file__", str(tmp_path / "scripts" / "public_api.py"))
    pa.load_env()
    assert loaded == [".env.local", ".env"]
    (tmp_path / ".env.local").unlink()
    loaded.clear()
    pa.load_env()
    assert loaded == [".env"]


def test_load_env_is_skipped_without_python_dotenv(monkeypatch):
    monkeypatch.setitem(sys.modules, "dotenv", None)  # the import fails
    pa.load_env()


# ============== mapping ==============


def test_policy_data_normalizes_periods_and_drops_internal_keys():
    data = sv.policy_data(
        {
            "gov.states.ga.tax.income.main.flat_rate": {
                "2027": 0.0449,
                "2028-01-01": 0.0439,
            },
            "gov.states.ga.tax.income.x": {"2027-01-01.2027-12-31": 1},
            "gov.states.ga.y": 5,
            "_skip_params": ["gov.skipped"],
            "gov.skipped.z": {"2027": 1},
        }
    )
    assert data == {
        "gov.states.ga.tax.income.main.flat_rate": {
            "2027-01-01.2100-12-31": 0.0449,
            "2028-01-01.2100-12-31": 0.0439,
        },
        "gov.states.ga.tax.income.x": {"2027-01-01.2027-12-31": 1},
        "gov.states.ga.y": {"2026-01-01.2100-12-31": 5},
    }
    assert sv.effective_year({"gov.a": {"2028": 1, "2027-06-01": 2}, "_x": {}}) == 2027


def test_a_built_in_reform_is_refused():
    with pytest.raises(ValueError, match="compute_impacts.py"):
        sv.policy_data(
            {"_use_reform": "ny_working_families_tax_credit", "gov.x": {"2027": 1}}
        )


def test_result_maps_to_compute_impacts_shapes():
    impacts = sv.map_result(copy.deepcopy(GA_RESULT), "ga")
    assert impacts["budgetaryImpact"] == {
        "stateRevenueImpact": -697_000_000.0,
        "netCost": -697_000_000.0,
        "households": 4_100_000,
    }
    assert impacts["povertyImpact"]["baselineRate"] == 0.14
    assert impacts["povertyImpact"]["change"] == pytest.approx(-0.001)
    assert impacts["childPovertyImpact"]["percentChange"] == pytest.approx(
        -0.002 / 0.17 * 100
    )
    wl = impacts["winnersLosers"]
    assert wl["gainLess5Pct"] == 0.615 and wl["noChange"] == 0.375
    assert wl["intraDecile"]["deciles"]["10"]["gainLess5Pct"] == pytest.approx(0.84)
    assert impacts["decileImpact"]["average"]["3"] == 30.0
    assert set(impacts["districtImpacts"]) == {
        "GA-5",
        "GA-14",
    }  # Alabama's row is dropped
    ga5 = impacts["districtImpacts"]["GA-5"]
    assert ga5["districtName"] == "Congressional District 5"
    assert (
        ga5["avgBenefit"] == 412.0
        and ga5["winnersShare"] == 0.61
        and ga5["population"] == 780_000.0
    )
    assert ga5["householdsAffected"] is None and ga5["povertyPctChange"] is None
    assert impacts["districtCongress"] == 119
    assert (
        impacts["districtDatasetRevision"] == "28f355b8931d14fd9705ebe818554f578f1719d6"
    )


def test_dataset_and_model_version_come_from_the_bundle():
    dataset = sv.dataset_from_bundle(GA_RESULT)
    assert dataset["name"] == "microcosm-us-2024-local"
    assert (
        dataset["version"]
        == "populace-us-2024-buildo-acs-local-766b7c7-20261017T030317Z"
    )
    assert dataset["model_version"] == "2.2.2"
    assert dataset["sha256"].startswith("3ce781c4")
    plain = sv.dataset_from_bundle(
        {
            "policyengine_bundle": {
                "dataset": "populace_us_2024@abc",
                "data_version": "abc",
            }
        }
    )
    assert (plain["name"], plain["version"]) == ("populace_us_2024", "abc")


def test_an_at_large_district_00_is_district_1():
    result = {
        "congressional_district_impact": {
            "districts": [
                {
                    "district": "AK-00",
                    "average_household_income_change": 5,
                    "winner_percentage": 0.1,
                    "loser_percentage": 0,
                    "population": 1,
                }
            ]
        }
    }
    assert set(sv.district_impacts(result, "ak")) == {"AK-1"}


SAVED_UUID = "0b8f4e1a-2c3d-4e5f-8a9b-1c2d3e4f5a6b"
EXISTING_UUID = "9a8b7c6d-5e4f-4a3b-8c2d-1e0f9a8b7c6d"
OTHER_RELEASE = (
    "hf://policyengine/populace-us/releases/microcosm-us-2024-local/"
    "populace-us-2024-buildp-acs-local-1a2b3c4-20261201T000000Z/x.h5@feedbeef"
)


class FakeAPI:
    """API v1 as score_via_api calls it. Any other call fails the test, as an
    unexpected path does in FakeSession."""

    def __init__(
        self,
        repoint_error=None,
        bundles=None,
        no_revenue=False,
        gone=False,
        production=True,
    ):
        self.calls = []
        self.next_policy = iter([98765, 98766])
        self.repoint_error = repoint_error
        self.bundles = bundles or {}
        self.no_revenue = no_revenue
        self.gone = gone  # the bill's team report is gone, or another client's
        self.production = production

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        raise AssertionError(f"unexpected API call: {name}")

    def team_report(self, country, report_uuid):
        # An API v1 --write reads the bill's team report first (D8 · 8): here
        # it names an API v1 report only, unless it is gone. Not recorded in
        # calls, which these tests compare whole.
        if self.gone:
            return None
        return {"id": report_uuid, "report_id": None, "legacy_report_id": 600}

    def create_policy(self, country, data, label):
        self.calls.append(("policy", label))
        return next(self.next_policy)

    def economy(self, country, policy_id, baseline_id, region, year):
        self.calls.append(("economy", policy_id, baseline_id, region, year))
        result = copy.deepcopy(GA_RESULT)
        result["budget"]["state_tax_revenue_impact"] -= (year - 2027) * 10_000_000
        if self.no_revenue:
            result["budget"]["state_tax_revenue_impact"] = None
        if year in self.bundles:
            result["policyengine_bundle"] = {
                **result["policyengine_bundle"],
                **self.bundles[year],
            }
        return result

    def create_simulation(self, country, region, policy_id):
        self.calls.append(("simulation", region, policy_id))
        return 500 + policy_id % 10

    def create_report(self, country, baseline_sim, reform_sim, year):
        self.calls.append(("report", baseline_sim, reform_sim, year))
        return 601

    def complete_report(self, country, report_id, output):
        revenue = output["budget"]["state_tax_revenue_impact"]
        self.calls.append(("complete", report_id, revenue))

    def save_team_report(
        self, country, report_id, *, name=None, description=None, source_note=None
    ):
        self.calls.append(("saved", report_id, name, source_note))
        return SAVED_UUID

    def repoint_team_report(
        self,
        country,
        report_uuid,
        report_id,
        *,
        name=None,
        description=None,
        source_note=None,
    ):
        self.calls.append(("repointed", report_uuid, report_id))
        if self.repoint_error:
            raise pa.PublicAPIError("refused", self.repoint_error)
        return report_uuid

    def delete_team_report(self, country, report_uuid):
        self.calls.append(("deleted", report_uuid))
        return not self.gone

    report_url = staticmethod(pa.PublicAPI.report_url)


SAVED = ("saved", 601, "GA HB 12", sv.SOURCE_NOTE)

REFORM = {
    "id": "ga-hb12-2027",
    "state": "GA",
    "label": "GA HB 12",
    "reform": {"gov.states.ga.tax.income.main.flat_rate": {"2027": 0.0449}},
}
BASELINE = {"gov.states.ga.tax.income.main.flat_rate": {"2027": 0.0499}}
QUIET = {"log": lambda *a: None}


def _save_report(api, scored, **kwargs):
    """save_report() as a --write or --save-report run calls it."""
    takes_owner = "owner" in inspect.signature(sv.save_report).parameters
    assert not takes_owner, "save_report still takes a made-up owner"
    return sv.save_report(api, scored, **kwargs)


def _scored(api, years, **kwargs):
    """score(), then save_report() as a --write run does."""
    scored = sv.score(api, REFORM, years, **QUIET)
    scored.update(_save_report(api, scored, **kwargs, **QUIET))
    return scored


def test_score_runs_each_year_and_saves_nothing():
    api = FakeAPI()
    scored = sv.score(api, REFORM, [2028, 2027], **QUIET)
    assert scored["years"] == [2027, 2028]
    assert [call[0] for call in api.calls] == ["policy", "economy", "economy"]
    assert ("economy", 98765, 0, "state/ga", 2027) in api.calls
    assert ("economy", 98765, 0, "state/ga", 2028) in api.calls
    assert scored["report_id"] is None and scored["app_report_url"] is None


def test_save_report_saves_a_team_report_holding_the_latest_year():
    api = FakeAPI()
    scored = _scored(api, [2027, 2028])
    # The baseline simulation uses the stored current-law policy (2).
    assert ("simulation", "state/ga", 2) in api.calls
    assert ("report", 502, 505, 2028) in api.calls
    assert ("complete", 601, -707_000_000.0) in api.calls  # 2028's result
    assert SAVED in api.calls
    assert (scored["report_id"], scored["app_report_id"]) == (601, SAVED_UUID)
    assert (
        scored["app_report_url"] == f"https://policyengine.org/us/report/{SAVED_UUID}"
    )


def test_a_multi_year_record_matches_compute_impacts():
    revision = "28f355b8931d14fd9705ebe818554f578f1719d6"
    api = FakeAPI(bundles={2028: {"dataset": OTHER_RELEASE, "data_version": "feedbeef"}})
    scored = _scored(api, [2027, 2028])
    record = sv.record_for(
        REFORM,
        scored,
        BASELINE,
        multi_year=True,
        existing_notes={
            "impacts_by_year": {"2026": {"x": 1}},
            "keep": True,
            "district_congress": 118,
            "district_dataset_revision": "stale",
        },
    )
    # The root is the latest year's, as compute_impacts leaves it.
    assert record["budgetary_impact"]["stateRevenueImpact"] == -707_000_000.0
    assert record["dataset_name"] == "microcosm-us-2024-local"
    assert record["dataset_version"].startswith("populace-us-2024-buildp")
    assert record["policyengine_us_version"] == "2.2.2"
    notes = record["model_notes"]
    assert notes["analysis_year"] == 2028
    assert notes["scored_via"] == "public_api" and notes["report_id"] == 601
    assert notes["keep"] is True
    assert notes["district_congress"] == 119
    assert notes["district_dataset_revision"] == "feedbeef"
    # Other years stay, as compute_impacts keeps them.
    assert notes["impacts_by_year"]["2026"] == {"x": 1}
    y2027, y2028 = notes["impacts_by_year"]["2027"], notes["impacts_by_year"]["2028"]
    assert y2027["budgetaryImpact"]["stateRevenueImpact"] == -697_000_000.0
    assert y2027["districtCongress"] == 119
    assert y2027["districtDatasetRevision"] == revision
    assert y2027["datasetVersion"].startswith("populace-us-2024-buildo")
    assert y2028["districtDatasetRevision"] == "feedbeef"
    assert y2028["datasetVersion"].startswith("populace-us-2024-buildp")
    assert y2028["datasetName"] == "microcosm-us-2024-local"


def test_a_single_year_record_replaces_model_notes():
    scored = sv.score(FakeAPI(), REFORM, [2027], **QUIET)
    record = sv.record_for(
        REFORM,
        scored,
        None,
        multi_year=False,
        existing_notes={"impacts_by_year": {"2026": {"x": 1}}, "keep": True},
    )
    notes = record["model_notes"]
    assert "impacts_by_year" not in notes and "keep" not in notes
    assert notes["analysis_year"] == 2027 and notes["district_congress"] == 119
    assert notes["report_id"] is None  # nothing was saved


def test_an_enacted_bill_scores_over_its_baseline_policy():
    api = FakeAPI()
    reform = {
        **REFORM,
        "baseline": {"gov.states.ga.tax.income.main.flat_rate": {"2027": 0.0519}},
    }
    scored = sv.score(api, reform, [2027], **QUIET)
    _save_report(api, scored, **QUIET)
    assert ("economy", 98765, 98766, "state/ga", 2027) in api.calls
    assert ("simulation", "state/ga", 98766) in api.calls
    assert sv.baseline_values(reform) == {
        "gov.states.ga.tax.income.main.flat_rate": {"2027": 0.0519}
    }


def test_current_law_for_a_name_the_model_lacks_stops_the_run_and_names_it(
    monkeypatch, model_parameters
):
    misspelled = "gov.states.ga.tax.income.main.singel[0].rate"
    reform = {**REFORM, "reform": {misspelled: {"2027": 0.01}}}
    monkeypatch.setattr(sv, "_model_parameters", lambda: model_parameters)
    with pytest.raises(Exception, match=re.escape(misspelled)) as stopped:
        sv.baseline_values(reform)
    assert stopped.type is ValueError
    # Without policyengine-us, baseline_params is still left empty.
    monkeypatch.setattr(sv, "_model_parameters", lambda: None)
    assert sv.baseline_values(reform) is None


def test_current_law_for_a_name_the_model_lacks_stops_the_run_before_scoring(
    monkeypatch, tmp_path, model_parameters
):
    misspelled = "gov.states.ga.tax.income.main.singel[0].rate"
    reform_file = tmp_path / "reform.json"
    reform_file.write_text(json.dumps({**REFORM, "reform": {misspelled: {"2027": 0.01}}}))
    monkeypatch.setattr(sv, "_model_parameters", lambda: model_parameters)
    api = FakeAPI()
    _cli(monkeypatch, api)
    with pytest.raises(ValueError, match=re.escape(misspelled)):
        sv.main(["--reform-json", str(reform_file), "--year", "2027"])
    # No policy or economy run is made for a bill whose name the model lacks.
    assert api.calls == []


def test_a_rerun_points_the_bills_team_report_at_the_new_numbers():
    api = FakeAPI()
    scored = _scored(api, [2027], existing=EXISTING_UUID)
    assert ("repointed", EXISTING_UUID, 601) in api.calls
    assert not any(call[0] == "saved" for call in api.calls)
    assert scored["app_report_id"] == EXISTING_UUID


def test_a_link_that_isnt_this_clients_team_report_gets_a_new_one():
    # 404: the team report is gone, another client made it, or the link is a
    # temporary user-report association from before team reports.
    api = FakeAPI(repoint_error=404)
    scored = sv.score(api, REFORM, [2027], **QUIET)
    logged = []
    report = _save_report(api, scored, existing=EXISTING_UUID, log=logged.append)
    assert ("repointed", EXISTING_UUID, 601) in api.calls
    assert SAVED in api.calls
    assert report["app_report_id"] == SAVED_UUID
    assert any(
        "isn't a team report of this client" in line and EXISTING_UUID in line
        for line in logged
    )


# 400: after API v1 moves report outputs to API v2, a moved team report
# refuses another API v1 report.
@pytest.mark.parametrize("status", [400, 409, 500])
def test_any_other_repoint_failure_stops_the_run(status):
    api = FakeAPI(repoint_error=status)
    scored = sv.score(api, REFORM, [2027], **QUIET)
    with pytest.raises(pa.PublicAPIError):
        _save_report(api, scored, existing=EXISTING_UUID, **QUIET)
    assert not any(call[0] == "saved" for call in api.calls)


def _pgrst204(column, table):
    return Exception(
        f"{{'code': 'PGRST204', 'message': \"Could not find the '{column}' column "
        f"of '{table}' in the schema cache\"}}"
    )


NOT_NULL = (
    "{'code': '23502', 'message': 'null value in column \"id\" of relation "
    "\"research\" violates not-null constraint'}"
)


class Table:
    def __init__(self, db, name):
        self.db, self.name = db, name

    def upsert(self, data):
        self.db.log.append((self.name, "upsert", data))
        return self

    def update(self, data):
        self.db.log.append((self.name, "update", data))
        self._pending = data
        return self

    def eq(self, *a):
        return self

    def execute(self):
        table, _, data = self.db.log[-1]
        if table in self.db.fail:
            raise Exception(self.db.fail[table])
        missing = [k for k in self.db.missing.get(table, ()) if k in data]
        if missing:
            raise _pgrst204(missing[0], table)
        return types.SimpleNamespace(data=[])


class DB:
    def __init__(self, missing=None, fail=None):
        self.log, self.missing, self.fail = [], missing or {}, fail or {}

    def table(self, name):
        return Table(self, name)


def test_write_sets_the_report_link_and_falls_back_before_migration_010(capsys):
    scored = _scored(FakeAPI(), [2027])
    record = sv.record_for(REFORM, scored, None, multi_year=False)
    db = DB()
    sv.write(db, copy.deepcopy(record), scored)
    assert db.log[1] == (
        "research",
        "update",
        {
            "app_report_id": scored["app_report_id"],
            "app_report_url": scored["app_report_url"],
        },
    )
    db = DB(missing={"research": {"app_report_id"}})
    sv._MISSING_WARNED.clear()
    sv.write(db, copy.deepcopy(record), scored)
    assert db.log[-1][0] == "reform_impacts"
    assert db.log[-1][2]["model_notes"]["app_report_url"] == scored["app_report_url"]
    assert "010_add_app_v3_bill_fields.sql" in capsys.readouterr().out


@pytest.mark.parametrize(
    "error, missing",
    [
        (str(_pgrst204("app_report_id", "research")), True),
        ("{'code': '42703', 'message': 'column research.app_report_url does not exist'}", True),
        (NOT_NULL, False),
        (str(_pgrst204("title", "research")), False),
        ("column app_report_id is fine, the server is not", False),
    ],
)
def test_only_a_missing_report_column_counts_as_missing(error, missing):
    assert sv._missing_column(Exception(error)) is missing


def test_write_raises_any_other_database_error(capsys):
    scored = _scored(FakeAPI(), [2027])
    record = sv.record_for(REFORM, scored, None, multi_year=False)
    db = DB(fail={"research": NOT_NULL})
    with pytest.raises(Exception, match="23502"):
        sv.write(db, copy.deepcopy(record), scored)
    # No fallback write of the link into model_notes.
    assert [entry[:2] for entry in db.log] == [
        ("reform_impacts", "upsert"),
        ("research", "update"),
    ]
    assert "Warning" not in capsys.readouterr().out


# ============== the bill's rows in Supabase ==============


class BillQuery:
    def __init__(self, db, table):
        self.db, self.table, self.op, self.filters = db, table, None, {}

    def select(self, columns):
        self.op = ("select", columns)
        return self

    def eq(self, column, value):
        self.filters[column] = value
        return self

    def upsert(self, row, **kwargs):
        self.op = ("upsert", row, kwargs)
        return self

    def update(self, data):
        self.op = ("update", data)
        return self

    def execute(self):
        db = self.db
        db.log.append((self.table, self.op[0], self.op[1:], dict(self.filters)))
        failure = db.error(self.op) if db.error else None
        if failure:
            raise failure
        if self.table == "research" and self.op[0] == "select":
            if self.op[1] == "app_report_id":
                return types.SimpleNamespace(
                    data=[{"app_report_id": db.research_report}]
                )
            return types.SimpleNamespace(
                data=[{"id": "ga-hb12-2027", "state": "GA", "title": "GA HB 12"}]
            )
        if self.table == "research" and self.op[0] == "update":
            db.research_report = self.op[1].get("app_report_id", db.research_report)
            db.research_url = self.op[1].get("app_report_url", db.research_url)
        if self.table == "reform_impacts" and self.op[0] == "select":
            return types.SimpleNamespace(
                data=[
                    {
                        "reform_params": REFORM["reform"],
                        "baseline_params": BASELINE,
                        "model_notes": db.notes,
                    }
                ]
            )
        if self.table == "reform_impacts" and self.op[0] == "update":
            db.notes = self.op[1].get("model_notes", db.notes)
        return types.SimpleNamespace(data=[])


class BillDB:
    def __init__(self, error=None):
        self.error, self.log = error, []
        self.research_report = None  # research.app_report_id
        self.research_url = None  # research.app_report_url
        self.notes = {}  # reform_impacts.model_notes

    def table(self, name):
        return BillQuery(self, name)


def test_the_report_link_falls_back_to_model_notes_before_migration_010(capsys):
    store_report_link = _method(sv, "store_report_link")

    def no_010(op):
        if op[0] == "update" and "app_report_id" in op[1]:
            return _pgrst204("app_report_id", "research")
        return None

    db = BillDB(error=no_010)
    db.notes = {"keep": True}
    url = f"https://policyengine.org/us/report/{SAVED_UUID}"
    store_report_link(db, "ga-hb12-2027", SAVED_UUID, url)
    assert db.notes == {"keep": True, "app_report_url": url}
    store_report_link(db, "ga-hb12-2027", None, None)
    assert db.notes == {"keep": True}


def test_saved_report_id_reads_research_then_the_pre_010_link():
    db = BillDB()
    assert sv.saved_report_id(db, "ga-hb12-2027") is None
    db.research_report = EXISTING_UUID
    assert sv.saved_report_id(db, "ga-hb12-2027") == EXISTING_UUID

    def no_010(op):
        if op == ("select", "app_report_id"):
            return Exception(
                "{'code': '42703', 'message': 'column research.app_report_id does not exist'}"
            )
        return None

    db = BillDB(error=no_010)
    db.notes = {"app_report_url": f"https://policyengine.org/us/report/{EXISTING_UUID}"}
    assert sv.saved_report_id(db, "ga-hb12-2027") == EXISTING_UUID


def _cli(monkeypatch, api, db=None):
    monkeypatch.setattr(sv.PublicAPI, "from_env", classmethod(lambda cls: api))
    if db is not None:
        monkeypatch.setitem(
            sys.modules, "supabase", types.SimpleNamespace(create_client=lambda *a: db)
        )
        monkeypatch.setenv("SUPABASE_URL", "https://example.invalid")
        monkeypatch.setenv("SUPABASE_KEY", "test")


def _reform_file(tmp_path):
    reform_file = tmp_path / "reform.json"
    reform_file.write_text(json.dumps({**REFORM, "_stored_baseline_params": BASELINE}))
    return reform_file


def _run(argv):
    """main()'s exit code, an argparse refusal included."""
    try:
        return sv.main(argv)
    except SystemExit as stop:
        return stop.code


def test_a_write_run_saves_a_team_report_and_keeps_no_owner(
    monkeypatch, capsys, tmp_path
):
    api, db = FakeAPI(), BillDB()
    _cli(monkeypatch, api, db)
    out_file = tmp_path / "out.json"
    args = [
        "--reform-id", "ga-hb12-2027", "--year", "2027", "--write",
        "--output", str(out_file),
    ]  # fmt: skip
    assert _run(args) == 0
    assert SAVED in api.calls
    assert db.research_report == SAVED_UUID
    assert db.research_url == f"https://policyengine.org/us/report/{SAVED_UUID}"
    assert json.loads(out_file.read_text())["app_report_id"] == SAVED_UUID
    assert not any(table == "app_report_owners" for table, *_ in db.log)


def _refuse_upsert(op):
    if op[0] == "upsert":
        return Exception("{'code': '57014', 'message': 'canceling statement'}")
    return None


def test_a_write_that_stores_no_link_deletes_its_new_team_report(monkeypatch, capsys):
    # API v1 has no listing of a client's team reports: one the bill doesn't
    # link to could never be found again.
    api, db = FakeAPI(), BillDB(error=_refuse_upsert)
    _cli(monkeypatch, api, db)
    with pytest.raises(Exception, match="57014"):
        _run(["--reform-id", "ga-hb12-2027", "--year", "2027", "--write"])
    assert api.calls[-1] == ("deleted", SAVED_UUID)
    assert db.research_report is None
    assert f"deleted team report {SAVED_UUID}" in capsys.readouterr().out


def test_a_write_that_stores_no_link_keeps_the_bills_own_team_report(monkeypatch):
    api, db = FakeAPI(), BillDB(error=_refuse_upsert)
    db.research_report = EXISTING_UUID
    _cli(monkeypatch, api, db)
    with pytest.raises(Exception, match="57014"):
        _run(["--reform-id", "ga-hb12-2027", "--year", "2027", "--write"])
    assert ("repointed", EXISTING_UUID, 601) in api.calls
    assert not any(call[0] == "deleted" for call in api.calls)
    assert db.research_report == EXISTING_UUID


def test_an_interrupted_write_deletes_its_new_team_report(monkeypatch):
    def interrupt_the_upsert(op):
        return KeyboardInterrupt() if op[0] == "upsert" else None

    api, db = FakeAPI(), BillDB(error=interrupt_the_upsert)
    _cli(monkeypatch, api, db)
    with pytest.raises(KeyboardInterrupt):
        _run(["--reform-id", "ga-hb12-2027", "--year", "2027", "--write"])
    assert api.calls[-1] == ("deleted", SAVED_UUID)


def test_a_failure_after_the_link_is_stored_keeps_the_team_report(monkeypatch):
    real_print = builtins.print

    def broken_pipe(*args, **kwargs):
        if args and "saved to reform_impacts" in str(args[0]):
            raise BrokenPipeError
        real_print(*args, **kwargs)

    api, db = FakeAPI(), BillDB()
    _cli(monkeypatch, api, db)
    monkeypatch.setattr(builtins, "print", broken_pipe)
    with pytest.raises(BrokenPipeError):
        _run(["--reform-id", "ga-hb12-2027", "--year", "2027", "--write"])
    assert db.research_report == SAVED_UUID
    assert not any(call[0] == "deleted" for call in api.calls)


def _delete_unlinked(api, db, report_uuid):
    """delete_unlinked_report as main calls it, for the bill ga-hb12-2027."""
    parameters = inspect.signature(sv.delete_unlinked_report).parameters
    assert "supabase" in parameters, "the clean-up doesn't read the bill's link"
    sv.delete_unlinked_report(api, db, "ga-hb12-2027", report_uuid)


def test_an_unlinked_team_report_already_gone_is_not_reported_deleted(capsys):
    api = FakeAPI(gone=True)
    _delete_unlinked(api, BillDB(), SAVED_UUID)
    printed = capsys.readouterr().out
    assert f"deleted team report {SAVED_UUID}" not in printed
    assert SAVED_UUID in printed


class LinkCommitsThenRaises(BillDB):
    """The research update commits, then the client raises, as on a
    connection dropped while the answer is read."""

    def table(self, name):
        query = super().table(name)
        if name == "research":
            execute = query.execute

            def commit_then_raise():
                result = execute()
                if query.op[0] == "update":
                    raise ConnectionError("connection reset reading the response")
                return result

            query.execute = commit_then_raise
        return query


def test_a_link_stored_before_the_failure_keeps_its_team_report(monkeypatch, capsys):
    api, db = FakeAPI(), LinkCommitsThenRaises()
    _cli(monkeypatch, api, db)
    with pytest.raises(ConnectionError):
        _run(["--reform-id", "ga-hb12-2027", "--year", "2027", "--write"])
    assert db.research_report == SAVED_UUID
    assert not any(call[0] == "deleted" for call in api.calls)
    assert f"kept team report {SAVED_UUID}" in capsys.readouterr().out


def test_a_clean_up_that_cant_read_the_link_keeps_the_team_report(capsys):
    def refuse_reads(op):
        if op[0] == "select":
            return ConnectionError("connection refused")
        return None

    api = FakeAPI()
    _delete_unlinked(api, BillDB(error=refuse_reads), SAVED_UUID)
    assert api.calls == []
    assert f"kept team report {SAVED_UUID}" in capsys.readouterr().out


def test_a_write_stores_the_link_before_writing_output(monkeypatch, tmp_path):
    api, db = FakeAPI(), BillDB()
    _cli(monkeypatch, api, db)
    out = tmp_path / "missing" / "out.json"
    args = [
        "--reform-id", "ga-hb12-2027", "--year", "2027", "--write",
        "--output", str(out),
    ]  # fmt: skip
    with pytest.raises(FileNotFoundError):
        _run(args)
    assert db.research_report == SAVED_UUID
    assert not any(call[0] == "deleted" for call in api.calls)


def test_a_rerun_with_write_keeps_the_bills_team_report(monkeypatch):
    api, db = FakeAPI(), BillDB()
    _cli(monkeypatch, api, db)
    args = ["--reform-id", "ga-hb12-2027", "--year", "2027", "--write"]
    assert _run(args) == 0
    assert db.research_report == SAVED_UUID
    api.calls.clear()
    assert _run(args) == 0
    assert ("repointed", SAVED_UUID, 601) in api.calls
    assert not any(call[0] == "saved" for call in api.calls)
    assert db.research_report == SAVED_UUID  # the same link


def test_a_run_without_write_saves_no_report(monkeypatch, capsys, tmp_path):
    # The real client: any call but the policy and the economy runs is an
    # unexpected path, so a simulation, report or saved report fails here.
    session = FakeSession(
        {
            ("POST", "/us/policy"): [
                Response(201, {"status": "ok", "result": {"policy_id": 98765}})
            ],
            ("GET", "/us/economy/98765/over/0"): [OK],
        }
    )
    api, _ = api_with(session)
    _cli(monkeypatch, api)
    out = tmp_path / "out.json"
    args = [
        "--reform-json", str(_reform_file(tmp_path)), "--year", "2027",
        "--multi-year", "--through", "2028", "--output", str(out),
    ]  # fmt: skip
    assert sv.main(args) == 0
    assert {call["path"] for call in session.calls} == {
        "/us/policy",
        "/us/economy/98765/over/0",
    }
    assert "no App v3 report saved" in capsys.readouterr().out
    stored = json.loads(out.read_text())
    assert stored["app_report_id"] is None and stored["app_report_url"] is None
    assert stored["record"]["model_notes"]["analysis_year"] == 2028


@pytest.mark.parametrize("production", [True, False])
def test_save_report_saves_a_team_report_and_writes_nothing_to_supabase(
    monkeypatch, capsys, tmp_path, production
):
    api = FakeAPI(production=production)
    _cli(monkeypatch, api)  # no Supabase client: creating one fails the test
    out = tmp_path / "out.json"
    args = [
        "--reform-json", str(_reform_file(tmp_path)), "--year", "2027",
        "--save-report", "--output", str(out),
    ]  # fmt: skip
    assert _run(args) == 0
    assert SAVED in api.calls
    assert not any(call[0] == "repointed" for call in api.calls)
    printed = capsys.readouterr().out
    assert f"team report {SAVED_UUID}" in printed
    stored = json.loads(out.read_text())
    assert stored["app_report_id"] == SAVED_UUID
    # App v3 at policyengine.org reads API v1 production only, so a team
    # report saved anywhere else gets no link there.
    link = f"https://policyengine.org/us/report/{SAVED_UUID}"
    assert (link in printed) is production
    assert stored["app_report_url"] == (link if production else None)


def test_save_report_with_a_reform_id_only_reads_supabase(monkeypatch):
    api, db = FakeAPI(), BillDB()
    db.research_report = EXISTING_UUID
    _cli(monkeypatch, api, db)
    assert _run(["--reform-id", "ga-hb12-2027", "--year", "2027", "--save-report"]) == 0
    assert SAVED in api.calls
    # Never the bill's own team report: a new one each run.
    assert not any(call[0] == "repointed" for call in api.calls)
    assert {op for _, op, _, _ in db.log} == {"select"}
    assert db.research_report == EXISTING_UUID


def test_save_report_and_write_are_one_or_the_other(monkeypatch, capsys, tmp_path):
    api = FakeAPI()
    _cli(monkeypatch, api)
    args = ["--reform-json", str(_reform_file(tmp_path)), "--write", "--save-report"]
    assert _run(args) == 2
    assert "not allowed with argument" in capsys.readouterr().err
    assert api.calls == []


@pytest.mark.parametrize("flag", ["--write", "--delete-report"])
def test_writing_a_bills_link_needs_api_v1_production(monkeypatch, capsys, flag):
    api, db = FakeAPI(production=False), BillDB()
    _cli(monkeypatch, api, db)
    assert _run(["--reform-id", "ga-hb12-2027", flag]) == 2
    assert "API v1 production" in capsys.readouterr().err
    assert api.calls == [] and db.log == []


def test_delete_report_deletes_the_bills_team_report_and_clears_its_link(
    monkeypatch, capsys
):
    api, db = FakeAPI(), BillDB()
    db.research_report = EXISTING_UUID
    db.research_url = f"https://policyengine.org/us/report/{EXISTING_UUID}"
    _cli(monkeypatch, api, db)
    assert _run(["--reform-id", "ga-hb12-2027", "--delete-report"]) == 0
    assert api.calls == [("deleted", EXISTING_UUID)]  # nothing scored
    assert db.research_report is None and db.research_url is None
    assert f"deleted team report {EXISTING_UUID}" in capsys.readouterr().out


def test_delete_report_clears_a_link_api_v1_no_longer_holds(monkeypatch, capsys):
    api, db = FakeAPI(gone=True), BillDB()
    db.research_report = EXISTING_UUID
    _cli(monkeypatch, api, db)
    assert _run(["--reform-id", "ga-hb12-2027", "--delete-report"]) == 0
    assert api.calls == [("deleted", EXISTING_UUID)]
    assert db.research_report is None
    assert "no team report of this client" in capsys.readouterr().out


def test_delete_report_without_a_report_changes_nothing(monkeypatch, capsys):
    api, db = FakeAPI(), BillDB()
    _cli(monkeypatch, api, db)
    assert _run(["--reform-id", "ga-hb12-2027", "--delete-report"]) == 0
    assert api.calls == []
    assert {op for _, op, _, _ in db.log} == {"select"}
    assert "has no report to delete" in capsys.readouterr().out


@pytest.mark.parametrize(
    "flags, message",
    [
        (["--reform-json", "reform.json"], "--delete-report needs --reform-id"),
        (
            ["--reform-id", "ga-hb12-2027", "--year", "2027"],
            "--delete-report scores nothing",
        ),
        (
            ["--reform-id", "ga-hb12-2027", "--output", "out.json"],
            "--delete-report scores nothing",
        ),
    ],
)
def test_delete_report_takes_only_a_stored_bill(monkeypatch, capsys, flags, message):
    api, db = FakeAPI(), BillDB()
    _cli(monkeypatch, api, db)
    assert _run([*flags, "--delete-report"]) == 2
    assert message in capsys.readouterr().err
    assert api.calls == [] and db.log == []


@pytest.mark.parametrize(
    "flags, message",
    [
        (
            ["--year", "2028", "--multi-year", "--through", "2026"],
            "--through 2026 is before the first year, 2028",
        ),
        # Without --year, the first year is the reform's (2027).
        (["--multi-year", "--through", "2026"], "--through 2026 is before the first year, 2027"),
        (["--year", "2027", "--through", "2028"], "--through needs --multi-year"),
    ],
)
def test_bad_year_flags_stop_before_any_call(monkeypatch, capsys, tmp_path, flags, message):
    api = FakeAPI()
    _cli(monkeypatch, api)
    with pytest.raises(SystemExit) as stop:
        sv.main(["--reform-json", str(_reform_file(tmp_path)), *flags])
    assert stop.value.code == 2
    assert message in capsys.readouterr().err
    assert api.calls == []


def test_analysis_years():
    assert sv.analysis_years(2027, None, False) == [2027]
    assert sv.analysis_years(2027, None, True) == [2027]
    assert sv.analysis_years(2026, 2028, True) == [2026, 2027, 2028]
    assert sv.analysis_years(2027, 2027, True) == [2027]


def test_a_missing_revenue_prints_n_a_and_still_writes(monkeypatch, capsys, tmp_path):
    api, db = FakeAPI(no_revenue=True), BillDB()
    _cli(monkeypatch, api, db)
    out = tmp_path / "out.json"
    args = ["--reform-id", "ga-hb12-2027", "--write", "--output", str(out)]
    assert _run(args) == 0
    assert "revenue change n/a (2027)" in capsys.readouterr().out
    stored = json.loads(out.read_text())
    assert stored["record"]["budgetary_impact"]["stateRevenueImpact"] is None
    assert any(
        table == "reform_impacts" and op == "upsert" for table, op, _, _ in db.log
    )


# ============== comparisons ==============


@pytest.mark.parametrize(
    "text, pe, expected",
    [
        ("-$83.6M (annual)", -70e6, (-83.6e6, "")),
        ("FY2028 -$680M individual income tax", -697e6, (-680e6, "")),
        ("$1.2 billion revenue loss", -1e9, (-1.2e9, "")),
        ("revenue increase of $241 million", 240e6, (241e6, "")),
        ("$5.0M", -4.9e6, (-5.0e6, "sign taken from PolicyEngine's estimate")),
        (
            "about 300 thousand dollars",
            1e5,
            (300e3, "sign taken from PolicyEngine's estimate"),
        ),
        ("FY2028", -1.0, (None, "no amount found")),
        # Review cases: a parenthesized year is not accounting style, a
        # spaced hyphen between years is a range, a count of filers is not
        # money, and a multi-year total still reads (it is flagged
        # separately, by multi_year_window).
        ("$50 million revenue increase (2027)", -1e6, (50e6, "")),
        ("FY2027 - 2028: $5M revenue gain", -1e6, (5e6, "")),
        ("affects 1.2 million filers and reduces revenue by $50M", 1e6, (-50e6, "")),
        (
            "$1.2 billion over 10 years",
            -1e9,
            (-1.2e9, "sign taken from PolicyEngine's estimate"),
        ),
        ("($5.0M)", 1e6, (-5e6, "")),
        ("$-5M", 1e6, (-5e6, "")),
        ("$50M capital gains tax cut", 1e6, (-50e6, "")),
        ("cuts taxes; the first year is $12.5 million", 1e6, (-12.5e6, "")),
        ("affects 1.2 million filers", -1.0, (None, "no amount found")),
    ],
)
def test_parse_amount(text, pe, expected):
    value, note = ce.parse_amount(text, pe)
    assert (value if value is None else pytest.approx(value), note) == (
        expected[0] if expected[0] is None else pytest.approx(expected[0]),
        expected[1],
    )


@pytest.mark.parametrize(
    "text, window",
    [
        ("$1.2 billion over 10 years", "10 years"),
        ("five-year cost of $300 million", "5 years"),
        ("over the next three years, -$90M", "3 years"),
        ("FY2027-2031 total: -$1.1B", "FY2027-2031"),
        ("2027–2031 total $400M loss", "2027-2031"),
        ("$12M over the FY2027-29 biennium", "FY2027-2029"),
        ("$9M cumulative", "cumulative"),
        # One year, or no window given.
        ("FY2027 - 2028: $5M revenue gain", None),
        ("-$40M in FY2027-28", None),
        ("-$83.6M (annual)", None),
        ("$50 million revenue increase (2027)", None),
        ("1-year cost of $5M", None),
        (None, None),
    ],
)
def test_multi_year_window(text, window):
    assert ce.multi_year_window(text) == window


def test_a_multi_year_estimate_is_not_banded():
    bill = {
        "pe_estimate": -120e6,
        "fiscal_note": {
            "source": "Legislative Fiscal Office fiscal note",
            "estimate": -600e6,
            "window": "FY2027-2031",
            "url": "https://example.org/note",
        },
        "key_findings": [
            "Tax Foundation: $1.2 billion over 10 years — https://taxfoundation.org/y",
            "ITEP: -$118M (2027) — https://itep.org/z",
        ],
    }
    note, tf, itep = ce.comparisons(bill)
    assert (note["multi_year"], note["ratio"], note["band"]) == (True, None, None)
    assert note["window"] == "FY2027-2031"
    assert (tf["multi_year"], tf["ratio"], tf["band"]) == (True, None, None)
    assert (tf["estimate"], tf["window"]) == (-1.2e9, "10 years")
    assert (itep["multi_year"], itep["band"]) == (False, "under_10")
    table = ce.markdown([note, tf, itep], -120e6)
    assert (
        "| −$1.20B | −$120.0M | — | multi-year window (10 years), not compared |"
        in table
    )
    assert "| 1.02 | under 10% |" in table


def test_a_finding_without_an_amount_is_reported(capsys):
    bill = {
        "pe_estimate": -1e6,
        "key_findings": ["Somebody: affects 1.2 million filers — https://example.org"],
    }
    assert ce.comparisons(bill) == []
    assert "no dollar amount read" in capsys.readouterr().err


@pytest.mark.parametrize(
    "source, tier",
    [
        ("Georgia Department of Audits and Accounts fiscal note", "official"),
        ("Kansas Legislative Research Department", "official"),
        ("Joint Committee on Taxation", "official"),
        ("Tax Foundation", "think_tank"),
        ("ITEP", "think_tank"),
        ("PolicyEngine back-of-envelope", "approximation"),
    ],
)
def test_tier_of(source, tier):
    assert ce.tier_of(source) == tier


@pytest.mark.parametrize(
    "ratio, band",
    [
        (1.03, "under_10"),
        (0.85, "10_to_25"),
        (1.32, "25_to_50"),
        (0.13, "over_50"),
        (None, None),
        # Exact edges go to the wider band on both sides of 1.
        (0.9, "10_to_25"),
        (1.1, "10_to_25"),
        (-612_000_000 / -680_000_000, "10_to_25"),
        (0.75, "25_to_50"),
        (1.25, "25_to_50"),
        (0.5, "over_50"),
        (1.5, "over_50"),
        (0.9001, "under_10"),
    ],
)
def test_band_of(ratio, band):
    assert ce.band_of(ratio) == band


def test_comparison_rows_from_every_source():
    bill = {
        "pe_estimate": -697e6,
        "fiscal_note": {
            "source": "Georgia DOAA fiscal note",
            "url": "https://opb.georgia.gov/x",
            "estimate": -680e6,
        },
        "key_findings": [
            "Georgia DOAA fiscal note: -$680M — https://opb.georgia.gov/x",  # same estimate: deduplicated
            "Tax Foundation: $650 million cut — https://taxfoundation.org/y",
            "A line without a URL",
        ],
        "external_analyses": [
            {"source": "ITEP", "estimate": -720e6, "url": "https://itep.org/z"}
        ],
    }
    claims = [
        {
            "name": "CO HB1062 — retirement income deduction expansion",
            "source": "co_fiscal_note",
            "state": "CO",
            "external_value": -530e6,
            "pe_value": -702e6,
            "dataset": "acs_local",
            "value_kind": "usd",
            "url": None,
        }
    ]
    rows = ce.comparisons(bill, claims)
    assert [r["source"] for r in rows] == [
        "Georgia DOAA fiscal note",
        "Tax Foundation",
        "ITEP",
        "CO HB1062 — retirement income deduction expansion",
    ]
    note, tf, itep, co = rows
    assert (note["tier"], note["kind"], note["band"]) == (
        "official",
        "fiscal_note",
        "under_10",
    )
    assert note["ratio"] == pytest.approx(697 / 680, abs=1e-4)
    assert (tf["tier"], tf["kind"], tf["estimate"]) == (
        "think_tank",
        "third_party",
        -650e6,
    )
    assert itep["estimate"] == -720e6
    assert (co["kind"], co["band"], co["pe_estimate"]) == (
        "scorecard",
        "25_to_50",
        -702e6,
    )
    assert "not this bill" in co["note"]
    assert set(note) == {
        "source",
        "tier",
        "kind",
        "estimate",
        "unit",
        "window",
        "multi_year",
        "pe_estimate",
        "ratio",
        "band",
        "url",
        "note",
    }
    table = ce.markdown(rows, -697e6)
    assert (
        "| [Georgia DOAA fiscal note](https://opb.georgia.gov/x) | official | fiscal_note | −$680.0M | −$697.0M | 1.02 | under 10% |"
        in table
    )
    assert "PolicyEngine estimate: −$697.0M a year." in table


def test_no_estimates_says_so():
    assert "No outside estimate found" in ce.markdown([], None)


def test_calibration_check_runs_the_readiness_lookup_offline():
    import readiness_lookup as rl

    loaders = {
        "deps": json.loads((READINESS / "dependency_map.json").read_text()),
        "kinds": rl.load_kinds(),
        "release_data": json.loads((READINESS / "targets_local.json").read_text()),
        "national_data": json.loads((READINESS / "targets_national.json").read_text()),
        "scorecard": json.loads((READINESS / "populations.json").read_text()),
    }
    reform = {
        "gov.states.ga.tax.income.agi.exclusions.retirement.cap.older": {
            "2027-01-01.2100-12-31": 100000
        },
        "_skip_params": [],
    }
    check = ce.calibration_check("GA", reform, loaders=loaders)
    assert check["kinds"] == ["retirement_exclusion"]
    assert check["scorecard"]["nearest"]
    rows = ce.comparisons({"pe_estimate": -1e8}, check["scorecard"]["nearest"])
    assert rows and all(r["kind"] == "scorecard" for r in rows)


@pytest.mark.parametrize("reform", [{}, {"_skip_params": []}, None])
def test_calibration_check_skips_a_reform_with_no_paths(reform, capsys, monkeypatch):
    import readiness_lookup as rl

    def no_download(*a, **k):
        raise AssertionError("downloaded for an empty reform")

    monkeypatch.setattr(rl, "load_dependency_map", no_download)
    assert ce.calibration_check("GA", reform) is None
    assert "no parameter paths" in capsys.readouterr().err
    assert ce.calibration_note(None) == ""


def test_write_falls_back_before_migration_010(capsys):
    db = DB(missing={"validation_metadata": {"comparisons"}})
    assert ce.write(db, "ga-hb12-2027", [{"source": "x"}], {"state": "GA"}) is False
    assert "010_add_app_v3_bill_fields.sql" in capsys.readouterr().out
    db = DB()
    assert ce.write(db, "ga-hb12-2027", [{"source": "x"}], None) is True
    assert db.log[0][2] == {"id": "ga-hb12-2027", "comparisons": [{"source": "x"}]}


def test_comparison_write_raises_any_other_database_error(capsys):
    db = DB(fail={"validation_metadata": NOT_NULL})
    with pytest.raises(Exception, match="23502"):
        ce.write(db, "ga-hb12-2027", [{"source": "x"}], None)
    assert "Warning" not in capsys.readouterr().out


def test_calibration_note_flags_paths_the_trace_does_not_record():
    unrecorded = [{"path": "gov.contrib.states.ct.refundable_ctc.in_effect"}]
    note = ce.calibration_note(
        {"resolved": {"status": "not resolved", "unrecorded": unrecorded}}
    )
    assert note.startswith("Calibration check: not resolved.")
    assert "`gov.contrib.states.ct.refundable_ctc.in_effect`" in note
    assert "not a finding of no gaps" in note
    partly = ce.calibration_note(
        {"resolved": {"status": "partly traced", "unrecorded": unrecorded}}
    )
    assert partly.startswith("Calibration check: partly traced.")
    assert (
        ce.calibration_note({"resolved": {"status": "traced", "unrecorded": []}}) == ""
    )
    assert ce.calibration_note(None) == ""
