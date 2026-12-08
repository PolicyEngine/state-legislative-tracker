"""Tests for scoring through the Public API (public_api.py, score_via_api.py,
compare_estimates.py). Everything is mocked: no network, no credential.

    uv run --with pytest --with requests --with pyyaml pytest scripts/test_score_via_api.py
"""

import copy
import json
import re
import sys
import types
import uuid
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
sys.modules.setdefault("supabase", types.SimpleNamespace(create_client=None))

import compare_estimates as ce  # noqa: E402
import public_api as pa  # noqa: E402
import score_via_api as sv  # noqa: E402

READINESS = Path(__file__).parent / "test_data" / "readiness"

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
        return queue.pop(0) if len(queue) > 1 else queue[0]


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


@pytest.mark.parametrize("retry_after", [None, 900])
def test_a_failed_run_with_no_or_a_long_wait_raises(retry_after):
    failed = Response(
        502,
        {
            "status": "error",
            "message": "worker crashed",
            "result": None,
            "retry_after_seconds": retry_after,
        },
    )
    session = FakeSession({("GET", "/us/economy/1/over/0"): [failed]})
    api, _ = api_with(session)
    with pytest.raises(pa.PublicAPIError, match="worker crashed"):
        api.economy("us", 1, 0, "state/ga", 2026)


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


def test_report_record_and_saved_report():
    owner = str(uuid.uuid4())
    saved_id = str(uuid.uuid4())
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
            ("POST", "/v2/user-reports"): [
                Response(
                    201,
                    {
                        "status": "ok",
                        "message": None,
                        "result": {"item": {"id": saved_id}},
                    },
                )
            ],
        }
    )
    api, _ = api_with(session)
    assert api.create_simulation("us", "state/ga", 2) == 501
    assert api.create_simulation("us", "state/ga", 98765) == 502
    assert api.create_report("us", 501, 502, 2027) == 601
    api.complete_report("us", 601, GA_RESULT)
    assert (
        api.save_user_report(
            "us", 601, name="GA HB 12", source_note="note", owner=owner
        )
        == saved_id
    )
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
    assert saved["headers"]["PolicyEngine-Unauthenticated-User"] == owner
    assert saved["headers"]["Authorization"] == "Bearer tok-1"
    assert (
        pa.PublicAPI.report_url("us", saved_id)
        == f"https://policyengine.org/us/report/{saved_id}"
    )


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


class FakeAPI:
    def __init__(self):
        self.calls = []
        self.next_policy = iter([98765, 98766])

    def create_policy(self, country, data, label):
        self.calls.append(("policy", label))
        return next(self.next_policy)

    def economy(self, country, policy_id, baseline_id, region, year):
        self.calls.append(("economy", policy_id, baseline_id, region, year))
        result = copy.deepcopy(GA_RESULT)
        result["budget"]["state_tax_revenue_impact"] -= (year - 2027) * 10_000_000
        return result

    def create_simulation(self, country, region, policy_id):
        self.calls.append(("simulation", region, policy_id))
        return 500 + policy_id % 10

    def create_report(self, country, baseline_sim, reform_sim, year):
        self.calls.append(("report", baseline_sim, reform_sim, year))
        return 601

    def complete_report(self, country, report_id, output):
        self.calls.append(("complete", report_id))

    def save_user_report(self, country, report_id, **kwargs):
        self.calls.append(("saved", report_id, kwargs["owner"]))
        return "0b8f4e1a-2c3d-4e5f-8a9b-1c2d3e4f5a6b"

    report_url = staticmethod(pa.PublicAPI.report_url)


OWNER = "5d1c9e7a-3b2f-4c6d-9e8f-7a6b5c4d3e2f"

REFORM = {
    "id": "ga-hb12-2027",
    "state": "GA",
    "label": "GA HB 12",
    "reform": {"gov.states.ga.tax.income.main.flat_rate": {"2027": 0.0449}},
}


def test_score_runs_each_year_and_saves_one_report():
    api = FakeAPI()
    scored = sv.score(api, REFORM, [2027, 2028], owner=OWNER, log=lambda *a: None)
    assert ("economy", 98765, 0, "state/ga", 2027) in api.calls
    assert ("economy", 98765, 0, "state/ga", 2028) in api.calls
    # The baseline simulation uses the stored current-law policy (2).
    assert ("simulation", "state/ga", 2) in api.calls
    assert ("report", 502, 505, 2027) in api.calls
    assert ("saved", 601, OWNER) in api.calls
    record = sv.record_for(
        REFORM,
        scored,
        {"gov.states.ga.tax.income.main.flat_rate": {"2027": 0.0499}},
        multi_year=True,
        existing_notes={"impacts_by_year": {"2026": {"x": 1}}, "keep": True},
    )
    assert record["id"] == "ga-hb12-2027"
    assert record["budgetary_impact"]["stateRevenueImpact"] == -697_000_000.0
    assert record["dataset_name"] == "microcosm-us-2024-local"
    assert record["policyengine_us_version"] == "2.2.2"
    notes = record["model_notes"]
    assert (
        notes["scored_via"] == "public_api"
        and notes["report_id"] == 601
        and notes["keep"] is True
    )
    assert notes["district_congress"] == 119
    assert set(notes["impacts_by_year"]) == {"2026", "2027", "2028"}
    assert (
        notes["impacts_by_year"]["2028"]["budgetaryImpact"]["stateRevenueImpact"]
        == -707_000_000.0
    )
    assert notes["impacts_by_year"]["2028"]["datasetName"] == "microcosm-us-2024-local"
    assert (
        scored["app_report_url"]
        == "https://policyengine.org/us/report/0b8f4e1a-2c3d-4e5f-8a9b-1c2d3e4f5a6b"
    )


def test_an_enacted_bill_scores_over_its_baseline_policy():
    api = FakeAPI()
    reform = {
        **REFORM,
        "baseline": {"gov.states.ga.tax.income.main.flat_rate": {"2027": 0.0519}},
    }
    sv.score(api, reform, [2027], log=lambda *a: None)
    assert ("economy", 98765, 98766, "state/ga", 2027) in api.calls
    assert ("simulation", "state/ga", 98766) in api.calls
    assert sv.baseline_values(reform) == {
        "gov.states.ga.tax.income.main.flat_rate": {"2027": 0.0519}
    }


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
        last = self.db.log[-1]
        if last[0] in self.db.missing and any(
            k in last[2] for k in self.db.missing[last[0]]
        ):
            raise Exception("{'code': 'PGRST204', 'message': 'column does not exist'}")
        return types.SimpleNamespace(data=[])


class DB:
    def __init__(self, missing=None):
        self.log, self.missing = [], missing or {}

    def table(self, name):
        return Table(self, name)


def test_write_sets_the_report_link_and_falls_back_before_migration_010(capsys):
    scored = sv.score(FakeAPI(), REFORM, [2027], log=lambda *a: None)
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


# ============== the saved report's owner ==============


class OwnerQuery:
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
        if self.table == "app_report_owners":
            if self.op[0] == "select":
                row = db.owners.get(self.filters["reform_id"])
                return types.SimpleNamespace(data=[{"owner_uuid": row}] if row else [])
            if self.op[0] == "upsert":
                row, kwargs = self.op[1], self.op[2]
                assert kwargs == {"on_conflict": "reform_id", "ignore_duplicates": True}
                if db.racer:  # another run stores its owner first
                    db.owners.setdefault(row["reform_id"], db.racer)
                db.owners.setdefault(row["reform_id"], row["owner_uuid"])
                return types.SimpleNamespace(data=[])
        if self.table == "research" and self.op[0] == "select":
            return types.SimpleNamespace(
                data=[{"id": "ga-hb12-2027", "state": "GA", "title": "GA HB 12"}]
            )
        if self.table == "reform_impacts" and self.op[0] == "select":
            return types.SimpleNamespace(
                data=[
                    {
                        "reform_params": REFORM["reform"],
                        "baseline_params": {
                            "gov.states.ga.tax.income.main.flat_rate": {"2027": 0.0499}
                        },
                        "model_notes": {},
                    }
                ]
            )
        return types.SimpleNamespace(data=[])


class OwnerDB:
    def __init__(self, owners=None, error=None, racer=None):
        self.owners, self.error, self.racer, self.log = (
            dict(owners or {}),
            error,
            racer,
            [],
        )

    def table(self, name):
        return OwnerQuery(self, name)


def test_a_bill_gets_a_random_owner_once_and_keeps_it():
    db = OwnerDB()
    owner = sv.report_owner(db, "ga-hb12-2027")
    assert uuid.UUID(owner).version == 4
    assert db.owners == {"ga-hb12-2027": owner}
    # The next run reads it back and stores nothing.
    writes = len(db.log)
    assert sv.report_owner(db, "ga-hb12-2027") == owner
    assert [entry[1] for entry in db.log[writes:]] == ["select"]


def test_an_owner_cant_be_worked_out_from_the_reform_id():
    # The old derivation from the public reform ID, which anyone could repeat.
    derived = str(uuid.uuid5(uuid.NAMESPACE_URL, "policyengine-tracker:ga-hb12-2027"))
    owners = {sv.report_owner(OwnerDB(), "ga-hb12-2027") for _ in range(5)}
    assert len(owners) == 5 and derived not in owners
    assert not hasattr(pa, "owner_for")


def test_two_runs_at_once_share_the_first_owner_stored():
    first = str(uuid.uuid4())
    db = OwnerDB(racer=first)
    assert sv.report_owner(db, "ga-hb12-2027") == first


def test_no_owners_table_stops_before_saving(capsys):
    def missing(op):
        return Exception(
            "{'code': 'PGRST205', 'message': \"Could not find the table "
            "'public.app_report_owners' in the schema cache\"}"
        )

    with pytest.raises(SystemExit) as stop:
        sv.report_owner(OwnerDB(error=missing), "ga-hb12-2027")
    assert "014_add_app_report_owners.sql" in str(stop.value)


def test_a_database_error_never_repeats_the_owner():
    def refused(op):
        if op[0] == "upsert":
            return Exception(
                f"Failing row contains (ga-hb12-2027, {op[1]['owner_uuid']})"
            )
        return None

    with pytest.raises(RuntimeError) as err:
        sv.report_owner(OwnerDB(error=refused), "ga-hb12-2027")
    assert "<owner>" in str(err.value)
    assert not re.search(
        r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}",
        str(err.value),
    )
    assert err.value.__cause__ is None and err.value.__suppress_context__


def test_without_an_owner_each_saved_report_gets_a_random_one():
    saved = []

    class Session(FakeSession):
        def request(self, method, url, **kwargs):
            if url.endswith("/v2/user-reports"):
                saved.append(kwargs["headers"]["PolicyEngine-Unauthenticated-User"])
                return Response(
                    201, {"status": "ok", "result": {"item": {"id": str(uuid.uuid4())}}}
                )
            return super().request(method, url, **kwargs)

    api, _ = api_with(Session())
    api.save_user_report("us", 601)
    api.save_user_report("us", 601)
    assert len(set(saved)) == 2
    assert all(uuid.UUID(owner).version == 4 for owner in saved)


def test_write_run_saves_under_the_stored_owner_and_never_prints_it(
    monkeypatch, capsys, tmp_path
):
    api = FakeAPI()
    db = OwnerDB()
    monkeypatch.setattr(sv.PublicAPI, "from_env", classmethod(lambda cls: api))
    monkeypatch.setitem(
        sys.modules, "supabase", types.SimpleNamespace(create_client=lambda *a: db)
    )
    monkeypatch.setenv("SUPABASE_URL", "https://example.invalid")
    monkeypatch.setenv("SUPABASE_KEY", "test")
    out_file = tmp_path / "out.json"
    assert (
        sv.main(
            [
                "--reform-id",
                "ga-hb12-2027",
                "--year",
                "2027",
                "--write",
                "--output",
                str(out_file),
            ]
        )
        == 0
    )
    owner = db.owners["ga-hb12-2027"]
    assert ("saved", 601, owner) in api.calls
    # Stored before any compute.
    first_owner_call = next(
        i for i, entry in enumerate(db.log) if entry[0] == "app_report_owners"
    )
    assert first_owner_call < next(
        i
        for i, entry in enumerate(db.log)
        if entry[0] == "reform_impacts" and entry[1] != "select"
    )
    printed = capsys.readouterr()
    assert owner not in printed.out + printed.err
    assert owner not in out_file.read_text()
    # Only the private table holds it.
    for table, op, args, _ in db.log:
        if table != "app_report_owners":
            assert owner not in json.dumps(args, default=str)


def test_a_run_without_write_keeps_no_owner(monkeypatch, capsys, tmp_path):
    api = FakeAPI()
    monkeypatch.setattr(sv.PublicAPI, "from_env", classmethod(lambda cls: api))
    reform_file = tmp_path / "reform.json"
    reform_file.write_text(
        json.dumps(
            {
                **REFORM,
                "_stored_baseline_params": {
                    "gov.states.ga.tax.income.main.flat_rate": {"2027": 0.0499}
                },
            }
        )
    )
    assert (
        sv.main(
            [
                "--reform-json",
                str(reform_file),
                "--year",
                "2027",
                "--output",
                str(tmp_path / "out.json"),
            ]
        )
        == 0
    )
    assert ("saved", 601, None) in api.calls
    assert "random owner that isn't kept" in capsys.readouterr().out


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
    ],
)
def test_parse_amount(text, pe, expected):
    value, note = ce.parse_amount(text, pe)
    assert (value if value is None else pytest.approx(value), note) == (
        expected[0] if expected[0] is None else pytest.approx(expected[0]),
        expected[1],
    )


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
