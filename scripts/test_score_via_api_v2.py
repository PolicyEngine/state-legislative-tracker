"""Tests for scoring a bill through API v2: public_api.py's /v2/policies,
/v2/reports and /v2/team-reports calls, score_via_api.py's API v2 path and
the TRACKER_REPORT_API setting, and score-via-api.yml. Everything is faked:
no network, no credential. numpy and python-dotenv are needed because
score_via_api.py reads compute_impacts.py's list of state datasets.

    uv run --with pytest --with requests --with pyyaml --with numpy --with python-dotenv pytest scripts/test_score_via_api_v2.py
"""

import copy
import importlib
import importlib.util
import inspect
import json
import os
import subprocess
import sys
import types
from pathlib import Path

import pytest
import requests
import yaml

sys.path.insert(0, str(Path(__file__).parent))
sys.modules.setdefault("supabase", types.SimpleNamespace(create_client=None))

import public_api as pa  # noqa: E402
import score_via_api as sv  # noqa: E402

WORKFLOW = (
    Path(__file__).resolve().parent.parent
    / ".github"
    / "workflows"
    / "score-via-api.yml"
)
MODEL_ID = "6b0a1d4e-1c1f-4b7e-9d36-2c0f6f1f0a01"
FLAT_RATE = "gov.states.ga.tax.income.main.flat_rate"
FLAT_RATE_ID = "0f6e1c2a-3b4d-4e5f-8a9b-0c1d2e3f4a5b"
POLICY_UUID = "1c3e5a7b-9d0f-4a2b-8c4d-6e8f0a1b2c3d"
BASELINE_POLICY_UUID = "2d4f6b8c-0e1a-4b3c-9d5e-7f9a1b2c3d4e"
REPORT_2027 = "3e5a7c9d-1f2b-4c4d-8e6f-8a0b2c4d6e8f"
RUN_2027 = "4f6b8d0e-2a3c-4d5e-9f7a-9b1c3d5e7f9a"
REPORT_2028 = "5a7c9e1f-3b4d-4e6f-8a8b-0c2d4e6f8a0b"
RUN_2028 = "6b8d0f2a-4c5e-4f7a-9b9c-1d3e5f7a9b1c"
SAVED_UUID = "7c9e1a3b-5d6f-4a8b-8cad-2e4f6a8b0c2d"
EXISTING_UUID = "8d0f2b4c-6e7a-4b9c-9dbe-3f5a7b9c1d3e"
# The model catalog's name for the dataset an API v2 report runs on.
DATASET_NAME = "populace_us_2024_acs_local"
# That file's Hugging Face commit, which an API v2 state run reports as its
# data_version. compute_impacts.STATE_DATASETS lists it as the revision of
# the ACS local-area release below, the dataset API v1's economy route names.
REVISION = "28f355b8931d14fd9705ebe818554f578f1719d6"
TRACKER_DATASET_NAME = "microcosm-us-2024-local"
# A later build's commit, which STATE_DATASETS doesn't list.
OTHER_REVISION = "0123456789abcdef0123456789abcdef01234567"
TRACKER_DATASET_VERSION = "populace-us-2024-buildo-acs-local-766b7c7-20261017T030317Z"
REFORM = {
    "id": "ga-hb12-2027",
    "state": "GA",
    "label": "GA HB 12",
    "reform": {FLAT_RATE: {"2027": 0.0449}},
}
BASELINE = {FLAT_RATE: {"2027": 0.0519}}
# A bill that changes tax brackets. Stored reforms name a bracket as
# compute_impacts walks it (schedule.brackets[0].rate); the models, API v1's
# policy check and API v2's catalog name it schedule[0].rate.
SINGLE_SCHEDULE = "gov.states.ga.tax.income.main.single"
JOINT_SCHEDULE = "gov.states.ga.tax.income.main.joint"
# A scale that is itself called brackets, as gov.irs.income.amt.brackets
# and gov.contrib.states.ky.hb13.brackets are: the model names its first
# bracket's rate AMT_SCHEDULE[0].rate, which is also a stored name.
AMT_SCHEDULE = "gov.irs.income.amt.brackets"
BRACKET_REFORM = {
    "id": "ga-hb99-2027",
    "state": "GA",
    "label": "GA HB 99",
    "reform": {
        f"{SINGLE_SCHEDULE}.brackets[0].rate": {"2027": 0.01},
        f"{SINGLE_SCHEDULE}.brackets[1].threshold": {"2027": 1_000},
        f"{JOINT_SCHEDULE}.brackets[0].rate": {"2027": 0.02},
        # _skip_params matches the stored names.
        "_skip_params": [f"{JOINT_SCHEDULE}.brackets"],
    },
}
BRACKET_POLICY_DATA = {
    f"{SINGLE_SCHEDULE}[0].rate": {"2027-01-01.2100-12-31": 0.01},
    f"{SINGLE_SCHEDULE}[1].threshold": {"2027-01-01.2100-12-31": 1_000},
}
QUIET = {"log": lambda *args: None}


@pytest.fixture(autouse=True)
def no_env_files(monkeypatch):
    """main() reads .env.local and .env; the tests use only what they set."""
    monkeypatch.setattr(sv, "load_env", lambda: None)
    monkeypatch.delenv("TRACKER_REPORT_API", raising=False)


def _pair(baseline, reform):
    return {"baseline": baseline, "reform": reform}


def _age_poverty(child, everyone):
    return {
        "child": _pair(*child),
        "adult": _pair(0.12, 0.119),
        "senior": _pair(0.15, 0.15),
        "all": _pair(*everyone),
    }


# A Georgia report run's result as API v2 reads it (EconomyResult in API v1's
# services/v2/stored_reports/economy_results/types.py: every field, nothing
# else), with the numbers of test_score_via_api.py's API v1 result. The
# shape follows API v1's own US fixture (tests/fixtures/economy_results.py).
GA_API_V2_RESULT = {
    "spm_provenance": None,
    "model_version": "2.2.2",
    "data_version": REVISION,
    "budget": {
        "tax_revenue_impact": -690_000_000.0,
        "state_tax_revenue_impact": -697_000_000.0,
        "benefit_spending_impact": 0.0,
        "budgetary_impact": -690_000_000.0,
        "households": 4_100_000.4,
        "baseline_net_income": 5.0e11,
    },
    "detailed_budget": {},
    "decile": {
        "average": {str(decile): 10.0 * decile for decile in range(1, 11)},
        "relative": {str(decile): decile / 1000 for decile in range(1, 11)},
    },
    "inequality": {
        "gini": _pair(0.41, 0.409),
        "top_10_pct_share": _pair(0.32, 0.319),
        "top_1_pct_share": _pair(0.11, 0.11),
    },
    "poverty": {
        "poverty": _age_poverty((0.17, 0.168), (0.14, 0.139)),
        "deep_poverty": _age_poverty((0.05, 0.05), (0.05, 0.05)),
    },
    "poverty_by_gender": {
        "poverty": {"male": _pair(0.13, 0.129), "female": _pair(0.15, 0.149)},
        "deep_poverty": {"male": _pair(0.04, 0.04), "female": _pair(0.05, 0.05)},
    },
    "poverty_by_race": {
        "poverty": {
            "white": _pair(0.1, 0.099),
            "black": _pair(0.2, 0.198),
            "hispanic": _pair(0.18, 0.178),
            "other": _pair(0.12, 0.119),
        }
    },
    "intra_decile": {
        "deciles": {
            "Lose more than 5%": [0.0] * 10,
            "Lose less than 5%": [0.01] * 10,
            "No change": [0.6 - 0.05 * index for index in range(10)],
            "Gain less than 5%": [0.39 + 0.05 * index for index in range(10)],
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
    "wealth_decile": None,
    "intra_wealth_decile": None,
    "labor_supply_response": None,
    "constituency_impact": None,
    "local_authority_impact": None,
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
        ]
    },
    "cliff_impact": None,
}
# The same result as API v1's economy route answers it: API v1 adds the
# versions it ran as policyengine_bundle.
GA_API_V1_RESULT = {
    **GA_API_V2_RESULT,
    "policyengine_bundle": {
        "model_version": "2.2.2",
        "policyengine_version": "6.20.0",
        "data_version": REVISION,
        "dataset": "hf://policyengine/populace-us/releases/microcosm-us-2024-local/"
        "populace-us-2024-buildo-acs-local-766b7c7-20261017T030317Z/"
        f"populace_us_2024_acs_local.h5@{REVISION}",
        "dataset_sha256": "3ce781c4" + "0" * 56,
    },
}


def report_item(report_id, run_id, *, status="succeeded", year=2027, error=None):
    """A GET /v2/reports/{id} item (ReportItem in API v1's
    fastapi_routes/v2/reports/response_models.py) for a Georgia report."""
    result = copy.deepcopy(GA_API_V2_RESULT)
    result["budget"]["state_tax_revenue_impact"] -= (year - 2027) * 10_000_000
    return {
        "id": report_id,
        "country_id": "us",
        "kind": "economy",
        "label": None,
        "description": None,
        "dataset_independent_key": "economy:us:state/ga",
        "year": year,
        "region_code": "state/ga",
        "dataset_name": DATASET_NAME,
        "data_source": None,
        "baseline_simulation": None,
        "reform_simulation": None,
        "options": {"include_cliffs": False},
        "created_at": "2026-12-11T12:00:00Z",
        "status": status,
        "run": {
            "id": run_id,
            "status": status,
            "country_package_version": "2.2.2",
            "policyengine_version": "6.20.0",
            "baseline_simulation_run_id": RUN_2027,
            "reform_simulation_run_id": RUN_2028,
            "error_message": error,
            "created_at": "2026-12-11T12:00:00Z",
            "started_at": None,
            "completed_at": None,
        },
        "current_versions": {
            "country_package_version": "2.2.2",
            "policyengine_version": "6.20.0",
        },
        "result": result if status == "succeeded" else None,
        "cliffs": None,
    }


def ok(result, status=200):
    return Response(status, {"status": "ok", "message": None, "result": result})


class Response:
    def __init__(self, status, body):
        self.status_code = status
        self._body = body
        self.text = json.dumps(body)

    def json(self):
        return self._body


class FakeSession:
    """Auth0 and API v1: queued answers per (method, path), the last one
    repeated. A request with no queued answer fails the test."""

    def __init__(self, answers=None):
        self.answers = {key: list(queue) for key, queue in (answers or {}).items()}
        self.calls = []

    def post(self, url, json, timeout):
        return Response(200, {"access_token": "token-1", "expires_in": 86400})

    def request(self, method, url, params, json, headers, timeout):
        path = url.removeprefix("https://api.policyengine.org")
        self.calls.append(
            {"method": method, "path": path, "params": params, "json": json}
        )
        queue = self.answers.get((method, path)) or []
        if not queue:
            raise AssertionError(f"unexpected {method} {path}")
        answer = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(answer, Exception):  # no response at all
            raise answer
        return answer

    def made(self, method, path):
        return [
            call
            for call in self.calls
            if call["method"] == method and call["path"] == path
        ]


class Clock:
    def __init__(self):
        self.now = 1000.0
        self.slept = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


def api_with(session):
    clock = Clock()
    api = pa.PublicAPI(
        "client-123", "secret-456", session=session, clock=clock, sleep=clock.sleep
    )
    return api, clock


def _method(target, name):
    """The function or method a test needs. Before it exists, the test fails
    on this assertion rather than on an AttributeError."""
    found = getattr(target, name, None)
    assert found is not None, f"{name} is missing"
    return found


def _score_v2(api, reform, years):
    """score() through API v2."""
    parameters = inspect.signature(sv.score).parameters
    assert "report_api" in parameters, "score() has no report_api"
    return sv.score(api, reform, years, report_api="v2", **QUIET)


CATALOG = ok(
    {
        "policyengine_version": "6.20.0",
        "catalog_format": 2,
        "model": {"id": MODEL_ID, "name": "policyengine-us", "description": None},
    }
)


def _parameters(*names, missing=()):
    return ok(
        {
            "policyengine_version": "6.20.0",
            "catalog_format": 2,
            "parameters": [
                {
                    "id": FLAT_RATE_ID if name == FLAT_RATE else f"id-{name}",
                    "name": name,
                }
                for name in names
            ],
            "node_labels": {},
            "missing_names": list(missing),
        }
    )


class ModelParameter:
    """A policyengine-core Parameter: its name, and its value at a date."""

    def __init__(self, name, value):
        self.name = name
        self.value = value

    def __call__(self, period):
        return self.value


class ModelScale:
    """A policyengine-core ParameterScale as compute_impacts walks it: its
    brackets in .brackets, each named scale[N] (its rate scale[N].rate),
    and indexing the scale gives the same bracket. Checked against
    policyengine-core with a parameter tree loaded from YAML files."""

    def __init__(self, name, count):
        self.name = name
        self.brackets = [
            types.SimpleNamespace(
                name=f"{name}[{index}]",
                rate=ModelParameter(f"{name}[{index}].rate", 0.01 * (index + 1)),
                threshold=ModelParameter(f"{name}[{index}].threshold", 1_000 * index),
            )
            for index in range(count)
        ]

    def __getitem__(self, index):
        return self.brackets[index]


def _model_tree():
    """The parts of policyengine-us's parameter tree these tests name."""
    main = types.SimpleNamespace(
        single=ModelScale(SINGLE_SCHEDULE, 2),
        joint=ModelScale(JOINT_SCHEDULE, 2),
        flat_rate=ModelParameter(FLAT_RATE, 0.0519),
    )
    amt = types.SimpleNamespace(brackets=ModelScale(AMT_SCHEDULE, 2))
    return types.SimpleNamespace(
        gov=types.SimpleNamespace(
            states=types.SimpleNamespace(
                ga=types.SimpleNamespace(
                    tax=types.SimpleNamespace(income=types.SimpleNamespace(main=main))
                )
            ),
            irs=types.SimpleNamespace(income=types.SimpleNamespace(amt=amt)),
        )
    )


@pytest.fixture
def installed_model(monkeypatch):
    """policyengine-us installed, as the score workflow installs it."""
    monkeypatch.setattr(sv, "_model_parameters", _model_tree, raising=False)


# ============== client: API v2 policies ==============


@pytest.mark.parametrize("stored_status", [201, 200])
def test_api_v2_policy_names_each_parameter_by_its_catalog_id(stored_status):
    # 200: the same content is stored already, and its ID comes back.
    session = FakeSession(
        {
            ("GET", "/v2/model-catalog"): [CATALOG],
            ("GET", "/v2/model-catalog/parameters"): [_parameters(FLAT_RATE)],
            ("POST", "/v2/policies"): [
                ok({"item": {"id": POLICY_UUID}}, status=stored_status)
            ],
        }
    )
    api, _ = api_with(session)
    policy_id = _method(api, "create_v2_policy")("us", sv.policy_data(REFORM["reform"]))
    assert policy_id == POLICY_UUID
    (catalog_read,) = session.made("GET", "/v2/model-catalog")
    assert catalog_read["params"] == {"country_id": "us"}
    (parameter_read,) = session.made("GET", "/v2/model-catalog/parameters")
    assert parameter_read["params"] == {
        "country_id": "us",
        "policyengine_version": "6.20.0",
        "name": [FLAT_RATE],
    }
    (created,) = session.made("POST", "/v2/policies")
    # Bound to the catalog version whose parameter IDs it names.
    assert created["params"] == {"country_id": "us", "policyengine_version": "6.20.0"}
    # Periods become UTC-midnight dates, as API v1's move of API v1 policies
    # writes them, so a bill's policy matches its moved one.
    assert created["json"] == {
        "country_id": "us",
        "tax_benefit_model_id": MODEL_ID,
        "parameter_values": [
            {
                "parameter_id": FLAT_RATE_ID,
                "value": 0.0449,
                "start_date": "2027-01-01T00:00:00Z",
                "end_date": "2100-12-31T00:00:00Z",
            }
        ],
    }


def test_api_v2_policy_stops_on_parameters_the_catalog_lacks():
    session = FakeSession(
        {
            ("GET", "/v2/model-catalog"): [CATALOG],
            ("GET", "/v2/model-catalog/parameters"): [_parameters(missing=[FLAT_RATE])],
        }
    )
    api, _ = api_with(session)
    create_v2_policy = _method(api, "create_v2_policy")
    with pytest.raises(ValueError, match=FLAT_RATE):
        create_v2_policy("us", sv.policy_data(REFORM["reform"]))
    assert not session.made("POST", "/v2/policies")


def test_a_bracket_policy_finds_its_parameters_in_the_catalog(installed_model):
    names = sorted(BRACKET_POLICY_DATA)
    session = FakeSession(
        {
            ("GET", "/v2/model-catalog"): [CATALOG],
            ("GET", "/v2/model-catalog/parameters"): [_parameters(*names)],
            ("POST", "/v2/policies"): [ok({"item": {"id": POLICY_UUID}}, status=201)],
        }
    )
    api, _ = api_with(session)
    create_v2_policy = _method(api, "create_v2_policy")
    assert create_v2_policy("us", sv.policy_data(BRACKET_REFORM["reform"])) == (
        POLICY_UUID
    )
    (parameter_read,) = session.made("GET", "/v2/model-catalog/parameters")
    assert parameter_read["params"]["name"] == names


def test_api_v2_policy_refuses_a_period_that_ends_before_it_starts():
    session = FakeSession(
        {
            ("GET", "/v2/model-catalog"): [CATALOG],
            ("GET", "/v2/model-catalog/parameters"): [_parameters(FLAT_RATE)],
            ("POST", "/v2/policies"): [ok({"item": {"id": POLICY_UUID}}, status=201)],
        }
    )
    api, _ = api_with(session)
    create_v2_policy = _method(api, "create_v2_policy")
    with pytest.raises(ValueError, match="ends before it starts"):
        create_v2_policy("us", {FLAT_RATE: {"2028-01-01.2027-12-31": 0.0449}})
    assert not session.made("POST", "/v2/policies")
    # A period of one day is allowed.
    create_v2_policy("us", {FLAT_RATE: {"2027-01-01.2027-01-01": 0.0449}})
    (created,) = session.made("POST", "/v2/policies")
    (value,) = created["json"]["parameter_values"]
    assert value["start_date"] == value["end_date"] == "2027-01-01T00:00:00Z"


def test_api_v2_policy_asks_for_at_most_100_parameters_at_once():
    names = [f"gov.states.ga.parameter_{index:03d}" for index in range(150)]
    session = FakeSession(
        {
            ("GET", "/v2/model-catalog"): [CATALOG],
            ("GET", "/v2/model-catalog/parameters"): [
                _parameters(*names[:100]),
                _parameters(*names[100:]),
            ],
            ("POST", "/v2/policies"): [ok({"item": {"id": POLICY_UUID}})],
        }
    )
    api, _ = api_with(session)
    _method(api, "create_v2_policy")(
        "us", {name: {"2027-01-01.2100-12-31": 1} for name in names}
    )
    reads = session.made("GET", "/v2/model-catalog/parameters")
    assert [read["params"]["name"] for read in reads] == [names[:100], names[100:]]
    (created,) = session.made("POST", "/v2/policies")
    assert [value["parameter_id"] for value in created["json"]["parameter_values"]] == [
        f"id-{name}" for name in names
    ]


def test_a_refused_api_v2_policy_raises_with_the_refusal():
    # 422 dynamic_parameters: the policy sets a model assumption.
    session = FakeSession(
        {
            ("GET", "/v2/model-catalog"): [CATALOG],
            ("GET", "/v2/model-catalog/parameters"): [_parameters(FLAT_RATE)],
            ("POST", "/v2/policies"): [
                Response(422, {"status": "error", "message": "sets dynamic parameters"})
            ],
        }
    )
    api, _ = api_with(session)
    create_v2_policy = _method(api, "create_v2_policy")
    with pytest.raises(pa.PublicAPIError) as refused:
        create_v2_policy("us", sv.policy_data(REFORM["reform"]))
    assert refused.value.status == 422
    assert "sets dynamic parameters" in str(refused.value)


# ============== client: API v2 economy reports ==============


def test_api_v2_economy_report_is_created_then_read_until_its_run_succeeds():
    path = f"/v2/reports/{REPORT_2027}"
    session = FakeSession(
        {
            ("POST", "/v2/reports"): [
                ok({"item": report_item(REPORT_2027, RUN_2027, status="pending")}, 201)
            ],
            ("GET", path): [
                ok({"item": report_item(REPORT_2027, RUN_2027, status="pending")}),
                ok({"item": report_item(REPORT_2027, RUN_2027, status="running")}),
                ok({"item": report_item(REPORT_2027, RUN_2027)}),
            ],
        }
    )
    api, clock = api_with(session)
    created = _method(api, "create_economy_report")(
        "us", year=2027, region="state/ga", reform_policy_id=POLICY_UUID
    )
    assert created == (REPORT_2027, RUN_2027)
    (request,) = session.made("POST", "/v2/reports")
    assert request["params"] == {"country_id": "us"}
    # An empty baseline is current law.
    assert request["json"] == {
        "kind": "economy",
        "country_id": "us",
        "year": 2027,
        "region_code": "state/ga",
        "baseline": {},
        "reform": {"policy_id": POLICY_UUID},
    }
    item = _method(api, "economy_report")("us", REPORT_2027, RUN_2027)
    assert item["result"]["budget"]["state_tax_revenue_impact"] == -697_000_000.0
    reads = session.made("GET", path)
    assert [read["params"] for read in reads] == [
        {"country_id": "us", "run_id": RUN_2027}
    ] * 3
    assert clock.slept == [10, 10]


def test_api_v2_economy_report_names_a_baseline_policy():
    session = FakeSession(
        {
            ("POST", "/v2/reports"): [
                ok({"item": report_item(REPORT_2027, RUN_2027, status="pending")}, 201)
            ]
        }
    )
    api, _ = api_with(session)
    _method(api, "create_economy_report")(
        "us",
        year=2027,
        region="state/ga",
        reform_policy_id=POLICY_UUID,
        baseline_policy_id=BASELINE_POLICY_UUID,
    )
    (request,) = session.made("POST", "/v2/reports")
    assert request["json"]["baseline"] == {"policy_id": BASELINE_POLICY_UUID}


def test_a_report_created_but_not_read_back_is_read_by_its_ids():
    # 502 CreatedReportUnreadableResponse: the report and its run exist.
    session = FakeSession(
        {
            ("POST", "/v2/reports"): [
                Response(
                    502,
                    {
                        "status": "error",
                        "message": "created, but unreadable",
                        "report_id": REPORT_2027,
                        "run_id": RUN_2027,
                    },
                )
            ]
        }
    )
    api, _ = api_with(session)
    created = _method(api, "create_economy_report")(
        "us", year=2027, region="state/ga", reform_policy_id=POLICY_UUID
    )
    assert created == (REPORT_2027, RUN_2027)


@pytest.mark.parametrize(
    "answer",
    [
        Response(502, {"status": "error", "message": "the service answered badly"}),
        Response(503, {"status": "error", "message": "the run failed to start"}),
        Response(422, {"status": "error", "message": "unknown region"}),
    ],
    ids=["502 without IDs", "503", "422"],
)
def test_api_v2_report_creation_raises_on_any_other_answer(answer):
    # Without both IDs the report may or may not exist: never read again or
    # retried, so the run stops before anything is saved.
    session = FakeSession({("POST", "/v2/reports"): [answer]})
    api, _ = api_with(session)
    with pytest.raises(pa.PublicAPIError) as refused:
        api.create_economy_report(
            "us", year=2027, region="state/ga", reform_policy_id=POLICY_UUID
        )
    assert refused.value.status == answer.status_code
    assert len(session.made("POST", "/v2/reports")) == 1


def test_api_v2_economy_report_raises_its_runs_error_when_it_fails():
    session = FakeSession(
        {
            ("GET", f"/v2/reports/{REPORT_2027}"): [
                ok(
                    {
                        "item": report_item(
                            REPORT_2027,
                            RUN_2027,
                            status="failed",
                            error="the worker ran out of memory",
                        )
                    }
                )
            ]
        }
    )
    api, _ = api_with(session)
    economy_report = _method(api, "economy_report")
    with pytest.raises(pa.PublicAPIError, match="the worker ran out of memory"):
        economy_report("us", REPORT_2027, RUN_2027)


def test_api_v2_report_reads_retry_answers_that_say_nothing_about_the_run():
    path = f"/v2/reports/{REPORT_2027}"
    session = FakeSession(
        {
            ("GET", path): [
                Response(503, {"status": "error", "message": "unavailable"}),
                requests.exceptions.ConnectionError("reset"),
                ok({"item": report_item(REPORT_2027, RUN_2027)}),
            ]
        }
    )
    api, clock = api_with(session)
    item = _method(api, "economy_report")("us", REPORT_2027, RUN_2027)
    assert item["run"]["status"] == "succeeded"
    assert clock.slept == [15, 30]

    always_502 = FakeSession(
        {("GET", path): [Response(502, {"status": "error", "message": "bad gateway"})]}
    )
    api, _ = api_with(always_502)
    with pytest.raises(pa.PublicAPIError, match="bad gateway"):
        _method(api, "economy_report")("us", REPORT_2027, RUN_2027, max_retries=2)
    assert len(always_502.made("GET", path)) == 3

    gone = FakeSession(
        {("GET", path): [Response(404, {"status": "error", "message": "no report"})]}
    )
    api, _ = api_with(gone)
    economy_report = _method(api, "economy_report")
    with pytest.raises(pa.PublicAPIError) as refused:
        economy_report("us", REPORT_2027, RUN_2027)
    assert refused.value.status == 404
    assert len(gone.made("GET", path)) == 1


def test_api_v2_report_reads_count_only_unusable_answers_in_a_row():
    # A read that says the run is still going starts the count again, so
    # two unusable answers either side of it stay within max_retries=2.
    path = f"/v2/reports/{REPORT_2027}"
    unavailable = Response(503, {"status": "error", "message": "unavailable"})
    running = ok({"item": report_item(REPORT_2027, RUN_2027, status="running")})
    session = FakeSession(
        {
            ("GET", path): [
                unavailable,
                unavailable,
                running,
                unavailable,
                unavailable,
                ok({"item": report_item(REPORT_2027, RUN_2027)}),
            ]
        }
    )
    api, clock = api_with(session)
    economy_report = _method(api, "economy_report")
    item = economy_report("us", REPORT_2027, RUN_2027, max_retries=2)
    assert item["run"]["status"] == "succeeded"
    assert clock.slept == [15, 30, 10, 15, 30]


class NotJSON:
    """A 200 answer whose body isn't JSON, as a proxy's page would be."""

    status_code = 200
    text = "<html>upstream starting</html>"

    def json(self):
        raise ValueError("not JSON")


def test_api_v2_report_reads_retry_a_200_that_names_no_run():
    path = f"/v2/reports/{REPORT_2027}"
    session = FakeSession(
        {
            ("GET", path): [
                NotJSON(),
                Response(200, {"status": "ok"}),
                ok({"item": report_item(REPORT_2027, RUN_2027)}),
            ]
        }
    )
    api, clock = api_with(session)
    item = _method(api, "economy_report")("us", REPORT_2027, RUN_2027)
    assert item["run"]["status"] == "succeeded"
    assert clock.slept == [15, 30]


def test_api_v2_report_reads_stop_at_the_deadline():
    session = FakeSession(
        {
            ("GET", f"/v2/reports/{REPORT_2027}"): [
                ok({"item": report_item(REPORT_2027, RUN_2027, status="running")})
            ]
        }
    )
    api, _ = api_with(session)
    economy_report = _method(api, "economy_report")
    with pytest.raises(pa.PublicAPIError, match="still running after 60s"):
        economy_report("us", REPORT_2027, RUN_2027, timeout_seconds=60)


def test_api_v2_report_ids_never_reach_a_path_unchecked():
    api, _ = api_with(FakeSession())
    economy_report = _method(api, "economy_report")
    create_economy_report = _method(api, "create_economy_report")
    with pytest.raises(ValueError):
        economy_report("us", "../v1/report", RUN_2027)
    with pytest.raises(ValueError):
        create_economy_report(
            "us", year=2027, region="state/ga/../x", reform_policy_id=POLICY_UUID
        )


# ============== client: team reports naming an API v2 report ==============


def _item(association_id):
    return ok({"item": {"id": association_id}})


def test_team_reports_name_an_api_v2_report_and_its_run():
    patch_path = f"/v2/team-reports/{EXISTING_UUID}"
    session = FakeSession(
        {
            ("POST", "/v2/team-reports"): [_item(SAVED_UUID)],
            ("PATCH", patch_path): [_item(EXISTING_UUID)],
        }
    )
    api, _ = api_with(session)
    saved = _method(api, "save_team_report")(
        "us", report_id=REPORT_2027, current_run_id=RUN_2027, name="GA HB 12"
    )
    assert saved == SAVED_UUID
    (created,) = session.made("POST", "/v2/team-reports")
    assert created["json"] == {
        "country_id": "us",
        "report_id": REPORT_2027,
        "current_run_id": RUN_2027,
        "name": "GA HB 12",
    }
    repointed = _method(api, "repoint_team_report")(
        "us", EXISTING_UUID, report_id=REPORT_2028, current_run_id=RUN_2028
    )
    assert repointed == EXISTING_UUID
    (changed,) = session.made("PATCH", patch_path)
    assert changed["json"] == {"report_id": REPORT_2028, "current_run_id": RUN_2028}


def test_a_team_report_is_read_by_its_id():
    path = f"/v2/team-reports/{EXISTING_UUID}"
    item = {"id": EXISTING_UUID, "report_id": REPORT_2027, "legacy_report_id": 601}
    session = FakeSession({("GET", path): [ok({"item": item})]})
    api, _ = api_with(session)
    team_report = _method(api, "team_report")
    assert team_report("us", EXISTING_UUID) == item
    (read,) = session.made("GET", path)
    assert read["params"] == {"country_id": "us"}

    # Gone, or another client's: None, as API v1 answers 404 for both.
    gone = FakeSession({("GET", path): [Response(404, {"message": "not found"})]})
    api, _ = api_with(gone)
    assert api.team_report("us", EXISTING_UUID) is None

    broken = FakeSession({("GET", path): [Response(500, {"message": "broken"})]})
    api, _ = api_with(broken)
    with pytest.raises(pa.PublicAPIError) as refused:
        api.team_report("us", EXISTING_UUID)
    assert refused.value.status == 500

    with pytest.raises(ValueError):
        api.team_report("us", "x/../y")


@pytest.mark.parametrize(
    "reference",
    [
        {"legacy_report_id": 601, "report_id": REPORT_2027, "current_run_id": RUN_2027},
        {"report_id": REPORT_2027},
        {"current_run_id": RUN_2027},
        {},
    ],
    ids=["both kinds", "no run", "no report", "neither"],
)
def test_a_team_report_names_one_kind_of_report(reference):
    api, _ = api_with(FakeSession())
    save_team_report = _method(api, "save_team_report")
    repoint_team_report = _method(api, "repoint_team_report")
    with pytest.raises(ValueError):
        save_team_report("us", **reference)
    with pytest.raises(ValueError):
        repoint_team_report("us", EXISTING_UUID, **reference)


# ============== scoring through API v2 ==============


class FakeAPI:
    """API v1 and API v2 as score_via_api calls them, by method. Any other
    call fails the test, as an unexpected path does in FakeSession."""

    def __init__(
        self, failed_year=None, repoint_error=None, production=True, linked=None
    ):
        self.calls = []
        self.failed_year = failed_year
        self.repoint_error = repoint_error
        self.production = production
        self.linked = linked  # what the bill's team report names; None: gone
        self.policies = []  # the policy data each create call sent, either API
        self.v2_policies = iter([POLICY_UUID, BASELINE_POLICY_UUID])
        self.v2_reports = {2027: (REPORT_2027, RUN_2027), 2028: (REPORT_2028, RUN_2028)}

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        raise AssertionError(f"unexpected API call: {name}")

    # API v1

    def create_policy(self, country, data, label):
        self.calls.append(("v1 policy", label))
        self.policies.append(data)
        return 98765

    def economy(self, country, policy_id, baseline_id, region, year):
        self.calls.append(("v1 economy", policy_id, baseline_id, region, year))
        return copy.deepcopy(GA_API_V1_RESULT)

    def create_simulation(self, country, region, policy_id):
        self.calls.append(("v1 simulation", region, policy_id))
        return 500 + policy_id % 10

    def create_report(self, country, baseline_sim, reform_sim, year):
        self.calls.append(("v1 report", baseline_sim, reform_sim, year))
        return 601

    def complete_report(self, country, report_id, output):
        self.calls.append(("v1 complete", report_id))

    # API v2

    def create_v2_policy(self, country, data):
        self.calls.append(("v2 policy", data))
        self.policies.append(data)
        return next(self.v2_policies)

    def create_economy_report(
        self, country, *, year, region, reform_policy_id, baseline_policy_id=None
    ):
        self.calls.append(
            ("v2 report", year, region, reform_policy_id, baseline_policy_id)
        )
        return self.v2_reports[year]

    def economy_report(self, country, report_id, run_id):
        self.calls.append(("v2 read", report_id, run_id))
        year = 2027 if report_id == REPORT_2027 else 2028
        if year == self.failed_year:
            raise pa.PublicAPIError(
                f"the API v2 report's run {run_id} failed: the worker ran out of memory"
            )
        return report_item(report_id, run_id, year=year)

    # Team reports

    def save_team_report(
        self,
        country,
        legacy_report_id=None,
        *,
        report_id=None,
        current_run_id=None,
        name=None,
        description=None,
        source_note=None,
    ):
        self.calls.append(("saved", legacy_report_id, report_id, current_run_id))
        return SAVED_UUID

    def repoint_team_report(
        self,
        country,
        report_uuid,
        legacy_report_id=None,
        *,
        report_id=None,
        current_run_id=None,
        name=None,
        description=None,
        source_note=None,
    ):
        self.calls.append(
            ("repointed", report_uuid, legacy_report_id, report_id, current_run_id)
        )
        if self.repoint_error:
            raise pa.PublicAPIError("refused", self.repoint_error)
        return report_uuid

    def delete_team_report(self, country, report_uuid):
        self.calls.append(("deleted", report_uuid))
        return True

    def team_report(self, country, report_uuid):
        self.calls.append(("read team report", report_uuid))
        if self.linked is None:
            return None
        return {"id": report_uuid, "legacy_report_id": None, **self.linked}

    report_url = staticmethod(pa.PublicAPI.report_url)

    def kinds(self):
        return [call[0] for call in self.calls]


def test_api_v2_scoring_creates_a_policy_and_an_economy_report_per_year():
    api = FakeAPI()
    scored = _score_v2(api, REFORM, [2028, 2027])
    assert api.calls == [
        ("v2 policy", sv.policy_data(REFORM["reform"])),
        ("v2 report", 2027, "state/ga", POLICY_UUID, None),
        ("v2 read", REPORT_2027, RUN_2027),
        ("v2 report", 2028, "state/ga", POLICY_UUID, None),
        ("v2 read", REPORT_2028, RUN_2028),
    ]
    assert scored["years"] == [2027, 2028]
    assert scored["report_api"] == "v2"
    assert scored["policy_id"] == POLICY_UUID
    assert scored["baseline_policy_id"] is None
    # The latest year's report and run, which the team report names.
    assert (scored["report_id"], scored["run_id"]) == (REPORT_2028, RUN_2028)
    assert scored["reports_by_year"] == {
        2027: {"report_id": REPORT_2027, "run_id": RUN_2027},
        2028: {"report_id": REPORT_2028, "run_id": RUN_2028},
    }
    assert scored["app_report_id"] is None and scored["app_report_url"] is None
    revenue = {
        year: impacts["budgetaryImpact"]["stateRevenueImpact"]
        for year, impacts in scored["impacts_by_year"].items()
    }
    assert revenue == {2027: -697_000_000.0, 2028: -707_000_000.0}
    assert scored["dataset"]["name"] == TRACKER_DATASET_NAME


def test_api_v2_scoring_over_a_baseline_policy_names_it_in_each_report():
    api = FakeAPI()
    reform = {**REFORM, "baseline": BASELINE}
    scored = _score_v2(api, reform, [2027])
    assert api.calls[:3] == [
        ("v2 policy", sv.policy_data(REFORM["reform"])),
        ("v2 policy", sv.policy_data(BASELINE)),
        ("v2 report", 2027, "state/ga", POLICY_UUID, BASELINE_POLICY_UUID),
    ]
    assert scored["baseline_policy_id"] == BASELINE_POLICY_UUID


def test_api_v2_scores_tag_districts_with_the_dataset_they_were_scored_on():
    # The map reads districtCongress to know which Congress's districts it
    # shows; it comes from the run's dataset, which the result doesn't name.
    scored = _score_v2(FakeAPI(), REFORM, [2027])
    impacts = scored["impacts_by_year"][2027]
    assert impacts["districtImpacts"]
    assert impacts["districtCongress"] == 119
    assert impacts["districtDatasetRevision"] == REVISION


def test_api_v2_scoring_stops_on_a_run_that_succeeds_with_no_result():
    api = FakeAPI()

    def economy_report(country, report_id, run_id):
        api.calls.append(("v2 read", report_id, run_id))
        return {**report_item(report_id, run_id), "result": None}

    api.economy_report = economy_report
    with pytest.raises(pa.PublicAPIError, match="succeeded with no result"):
        _score_v2(api, REFORM, [2027, 2028])
    # The run stops at the first year: no other report is made.
    assert api.kinds() == ["v2 policy", "v2 report", "v2 read"]


def test_policy_data_names_brackets_as_the_models_do(installed_model):
    assert sv.policy_data(BRACKET_REFORM["reform"]) == BRACKET_POLICY_DATA


@pytest.mark.parametrize(
    ("stored", "model"),
    [
        (f"{SINGLE_SCHEDULE}.brackets[1].rate", f"{SINGLE_SCHEDULE}[1].rate"),
        (f"{SINGLE_SCHEDULE}[1].rate", f"{SINGLE_SCHEDULE}[1].rate"),
        # A scale called brackets: the text alone reads like the first case,
        # but the model's name is the stored one.
        (f"{AMT_SCHEDULE}[0].rate", f"{AMT_SCHEDULE}[0].rate"),
        (f"{AMT_SCHEDULE}.brackets[1].threshold", f"{AMT_SCHEDULE}[1].threshold"),
        (FLAT_RATE, FLAT_RATE),
    ],
    ids=["schedule", "model name", "scale called brackets", "its brackets", "plain"],
)
def test_policy_data_reads_each_bracket_name_from_the_model(
    installed_model, stored, model
):
    assert sv.policy_data({stored: {"2027": 0.01}}) == {
        model: {"2027-01-01.2100-12-31": 0.01}
    }


def test_two_stored_names_for_one_parameter_are_refused(installed_model):
    # compute_impacts applies both; one would quietly replace the other.
    with pytest.raises(ValueError, match=r"both name"):
        sv.policy_data(
            {
                f"{SINGLE_SCHEDULE}.brackets[0].rate": {"2027": 0.01},
                f"{SINGLE_SCHEDULE}[0].rate": {"2028": 0.02},
            }
        )


def test_a_bracket_name_the_model_lacks_is_refused(installed_model):
    with pytest.raises(ValueError, match=r"brackets\[5\]"):
        sv.policy_data({f"{SINGLE_SCHEDULE}.brackets[5].rate": {"2027": 0.01}})


def test_a_run_builds_the_model_once(monkeypatch):
    # Building policyengine-us's parameter tree takes seconds; policy_data
    # and baseline_values read the same one.
    built = []

    class CountryTaxBenefitSystem:
        def __init__(self):
            built.append(self)
            self.parameters = _model_tree()

    monkeypatch.setitem(
        sys.modules,
        "policyengine_us",
        types.SimpleNamespace(CountryTaxBenefitSystem=CountryTaxBenefitSystem),
    )
    model_parameters = _method(sv, "_model_parameters")
    model_parameters.cache_clear()
    try:
        assert sv.policy_data(BRACKET_REFORM["reform"]) == BRACKET_POLICY_DATA
        current_law = sv.baseline_values({"reform": BRACKET_REFORM["reform"]})
        assert current_law[f"{SINGLE_SCHEDULE}.brackets[0].rate"] == {"2027": 0.01}
        assert len(built) == 1
    finally:
        model_parameters.cache_clear()


def test_a_policyengine_us_that_fails_to_build_stops_the_run(monkeypatch):
    # Only a missing policyengine-us leaves baseline_params empty; one that
    # is installed but fails to build stops the run before anything is saved.
    class CountryTaxBenefitSystem:
        def __init__(self):
            raise RuntimeError("a parameter file doesn't parse")

    monkeypatch.setitem(
        sys.modules,
        "policyengine_us",
        types.SimpleNamespace(CountryTaxBenefitSystem=CountryTaxBenefitSystem),
    )
    model_parameters = _method(sv, "_model_parameters")
    model_parameters.cache_clear()
    try:
        with pytest.raises(RuntimeError, match="doesn't parse"):
            sv.baseline_values({"reform": REFORM["reform"]})
    finally:
        model_parameters.cache_clear()


@pytest.mark.parametrize("report_api", ["v1", "v2"])
def test_a_baseline_the_model_lacks_stops_before_any_policy_is_made(
    installed_model, report_api
):
    reform = {
        **BRACKET_REFORM,
        "baseline": {f"{SINGLE_SCHEDULE}.brackets[9].rate": {"2027": 0.01}},
    }
    api = FakeAPI()
    with pytest.raises(ValueError, match=r"brackets\[9\]"):
        sv.score(api, reform, [2027], report_api=report_api, **QUIET)
    assert api.policies == []


def test_a_bracket_name_needs_policyengine_us_installed(monkeypatch):
    monkeypatch.setattr(sv, "_model_parameters", lambda: None, raising=False)
    with pytest.raises(ValueError, match="policyengine-us"):
        sv.policy_data(BRACKET_REFORM["reform"])
    # Names with no bracket step are the model's already.
    assert sv.policy_data(REFORM["reform"]) == {
        FLAT_RATE: {"2027-01-01.2100-12-31": 0.0449}
    }


@pytest.mark.parametrize("report_api", ["v1", "v2"])
def test_a_bracket_bill_is_scored_through_either_api(installed_model, report_api):
    parameters = inspect.signature(sv.score).parameters
    assert "report_api" in parameters, "score() has no report_api"
    api = FakeAPI()
    sv.score(api, BRACKET_REFORM, [2027], report_api=report_api, **QUIET)
    assert api.policies == [BRACKET_POLICY_DATA]


def test_map_result_reads_an_api_v2_economy_result():
    item = report_item(REPORT_2027, RUN_2027)
    dataset = _method(sv, "dataset_from_report")(item)
    # The run's revision is a dataset the tracker lists, so it is named as
    # API v1's economy route names it, not by the catalog's name.
    assert dataset == {
        "name": TRACKER_DATASET_NAME,
        "version": TRACKER_DATASET_VERSION,
        "revision": REVISION,
        "sha256": None,
        "model_version": "2.2.2",
        "uri": None,
    }
    through_v2 = sv.map_result(item["result"], "ga", dataset)
    through_v1 = sv.map_result(copy.deepcopy(GA_API_V1_RESULT), "ga")
    # The same numbers and the same district tags.
    for impacts in (through_v1, through_v2):
        impacts.pop("computedAt")
    assert through_v2 == through_v1
    assert through_v2["districtCongress"] == 119
    assert through_v2["districtImpacts"]["GA-5"]["avgBenefit"] == 412.0
    assert through_v2["districtDatasetRevision"] == REVISION

    # A later build of the same file that the tracker doesn't list yet is
    # stored under its release family, as API v1's economy route names it.
    item["result"]["data_version"] = OTHER_REVISION
    dataset = _method(sv, "dataset_from_report")(item)
    assert (dataset["name"], dataset["version"], dataset["revision"]) == (
        TRACKER_DATASET_NAME,
        OTHER_REVISION,
        OTHER_REVISION,
    )
    # A catalog dataset the tracker doesn't know keeps the catalog's name,
    # and no Congress is claimed for it.
    item["dataset_name"] = "populace_us_2030_other"
    dataset = _method(sv, "dataset_from_report")(item)
    assert dataset["name"] == "populace_us_2030_other"
    assert "districtCongress" not in sv.map_result(item["result"], "ga", dataset)


def test_a_rerun_stops_on_an_unlisted_build_through_either_api():
    import compute_impacts

    item = report_item(REPORT_2027, RUN_2027)
    item["result"]["data_version"] = OTHER_REVISION
    through_v2 = _method(sv, "dataset_from_report")(item)
    result = copy.deepcopy(GA_API_V1_RESULT)
    result["policyengine_bundle"]["data_version"] = OTHER_REVISION
    result["policyengine_bundle"]["dataset"] = (
        "hf://policyengine/populace-us/releases/microcosm-us-2024-local/"
        "populace-us-2024-buildo-acs-local-0a1b2c3-20270101T000000Z/"
        f"populace_us_2024_acs_local.h5@{OTHER_REVISION}"
    )
    through_v1 = sv.dataset_from_bundle(result)
    assert through_v2["name"] == through_v1["name"] == TRACKER_DATASET_NAME
    # compute_impacts stops rather than rerun either score on the 2026 files.
    for dataset in (through_v2, through_v1):
        with pytest.raises(ValueError, match="Add that build back"):
            compute_impacts.stored_state_dataset_source(
                dataset["name"], dataset["version"]
            )


def test_an_api_v2_score_reruns_on_the_dataset_it_was_scored_on():
    import compute_impacts

    through_v2 = sv.record_for(
        REFORM, _score_v2(FakeAPI(), REFORM, [2027]), BASELINE, multi_year=False
    )
    api_v1 = FakeAPI()
    through_v1 = sv.record_for(
        REFORM,
        sv.score(api_v1, REFORM, [2027], log=lambda *args: None),
        BASELINE,
        multi_year=False,
    )
    for field in ("dataset_name", "dataset_version"):
        assert through_v2[field] == through_v1[field], field
    # compute_impacts keeps a recompute, or a further year, on the stored
    # score's dataset: the ACS local-area release, not the 2026 files.
    source, how = compute_impacts.stored_state_dataset_source(
        through_v2["dataset_name"], through_v2["dataset_version"]
    )
    assert source == compute_impacts.state_dataset_source("acs-local-766b7c7")
    assert how == "matched on its version"


def test_an_api_v2_record_keeps_its_policy_ids_in_model_notes():
    scored = _score_v2(FakeAPI(), REFORM, [2027, 2028])
    record = sv.record_for(REFORM, scored, BASELINE, multi_year=True)
    # reform_impacts.policy_id is an integer column for API v1 policy numbers.
    assert record["policy_id"] is None
    assert record["dataset_name"] == TRACKER_DATASET_NAME
    assert record["dataset_version"] == TRACKER_DATASET_VERSION
    assert record["policyengine_us_version"] == "2.2.2"
    notes = record["model_notes"]
    assert notes["scored_via"] == "api_v2"
    assert notes["policy_id"] == POLICY_UUID
    assert notes["baseline_policy_id"] is None
    assert (notes["report_id"], notes["run_id"]) == (REPORT_2028, RUN_2028)
    assert notes["dataset_uri"] is None and notes["dataset_sha256"] is None
    assert notes["impacts_by_year"]["2027"]["datasetName"] == TRACKER_DATASET_NAME
    assert notes["impacts_by_year"]["2028"]["datasetVersion"] == TRACKER_DATASET_VERSION


def test_record_for_keeps_a_run_id_only_for_api_v2_scores():
    quiet = QUIET["log"]
    api_v1_notes = {"scored_via": "public_api", "report_id": 601}
    api_v2_notes = {
        "scored_via": "api_v2",
        "report_id": REPORT_2027,
        "run_id": RUN_2027,
    }
    # Multi-year writes, which keep the stored notes' other years.
    api_v1_notes["impacts_by_year"] = {"2027": {"datasetName": "policyengine-us-data"}}
    through_v2 = sv.record_for(
        REFORM, _score_v2(FakeAPI(), REFORM, [2028]), BASELINE, True, api_v1_notes
    )
    notes = through_v2["model_notes"]
    assert (notes["scored_via"], notes["report_id"], notes["run_id"]) == (
        "api_v2",
        REPORT_2028,
        RUN_2028,
    )
    assert set(notes["impacts_by_year"]) == {"2027", "2028"}
    through_v1 = sv.record_for(
        REFORM, sv.score(FakeAPI(), REFORM, [2027], log=quiet), BASELINE, True,
        api_v2_notes,
    )  # fmt: skip
    notes = through_v1["model_notes"]
    assert notes["scored_via"] == "public_api" and "run_id" not in notes
    assert through_v1["policy_id"] == 98765


def test_api_v2_save_report_names_the_report_and_its_run():
    api = FakeAPI()
    scored = _score_v2(api, REFORM, [2027, 2028])
    saved = sv.save_report(api, scored, **QUIET)
    assert api.calls[-1] == ("saved", None, REPORT_2028, RUN_2028)
    assert saved == {
        "report_id": REPORT_2028,
        "app_report_id": SAVED_UUID,
        "app_report_url": f"https://policyengine.org/us/report/{SAVED_UUID}",
    }

    api = FakeAPI()
    scored = _score_v2(api, REFORM, [2027])
    repointed = sv.save_report(api, scored, existing=EXISTING_UUID, **QUIET)
    assert api.calls[-1] == ("repointed", EXISTING_UUID, None, REPORT_2027, RUN_2027)
    assert repointed["app_report_id"] == EXISTING_UUID
    # API v2 reports are made by scoring: no API v1 simulation or report.
    assert "saved" not in api.kinds()

    api = FakeAPI(repoint_error=404)
    scored = _score_v2(api, REFORM, [2027])
    replaced = sv.save_report(api, scored, existing=EXISTING_UUID, **QUIET)
    assert api.calls[-1] == ("saved", None, REPORT_2027, RUN_2027)
    assert replaced["app_report_id"] == SAVED_UUID

    # 400: a team report the move of API v1 report outputs hasn't reached
    # refuses an API v2 report. The run stops: saving a new team report
    # would change the bill's link.
    api = FakeAPI(repoint_error=400)
    scored = _score_v2(api, REFORM, [2027])
    with pytest.raises(pa.PublicAPIError):
        sv.save_report(api, scored, existing=EXISTING_UUID, **QUIET)
    assert "saved" not in api.kinds()


# ============== the TRACKER_REPORT_API setting ==============


@pytest.mark.parametrize(
    "value, expected",
    [(None, "v1"), ("", "v1"), ("v1", "v1"), ("v2", "v2"), ("paused", "paused")],
)
def test_the_report_api_setting_takes_v1_v2_or_paused(value, expected):
    assert _method(sv, "report_api_setting")(value) == expected


@pytest.mark.parametrize("value", ["V2", "v3", "api_v2", " v2"])
def test_any_other_report_api_setting_is_refused(value):
    report_api_setting = _method(sv, "report_api_setting")
    with pytest.raises(ValueError, match="TRACKER_REPORT_API"):
        report_api_setting(value)


class Table:
    """A Supabase table that records every write; a bill has no report link
    yet."""

    def __init__(self, database, name):
        self.database, self.name, self.operation = database, name, None

    def select(self, columns):
        self.operation = "select"
        return self

    def eq(self, column, value):
        return self

    def upsert(self, row, **kwargs):
        self.operation = "upsert"
        return self

    def update(self, data):
        self.operation = "update"
        return self

    def execute(self):
        if self.operation != "select":
            self.database.writes.append((self.name, self.operation))
            return types.SimpleNamespace(data=[])
        return types.SimpleNamespace(data=self.database.rows.get(self.name, []))


class Database:
    def __init__(self, rows=None):
        self.writes = []
        self.rows = rows or {}  # what a select on each table reads

    def table(self, name):
        return Table(self, name)


def _cli(monkeypatch, api, database=None):
    monkeypatch.setattr(sv.PublicAPI, "from_env", classmethod(lambda cls: api))
    if database is not None:
        monkeypatch.setitem(
            sys.modules,
            "supabase",
            types.SimpleNamespace(create_client=lambda *args: database),
        )
        monkeypatch.setenv("SUPABASE_URL", "https://example.invalid")
        monkeypatch.setenv("SUPABASE_KEY", "test")


def _reform_file(tmp_path):
    reform_file = tmp_path / "reform.json"
    reform_file.write_text(json.dumps({**REFORM, "_stored_baseline_params": BASELINE}))
    return reform_file


def _run_with(entry_point, argv):
    """A script's exit code, an argparse refusal included."""
    try:
        return entry_point(argv)
    except SystemExit as stop:
        return stop.code


def _run(argv):
    return _run_with(sv.main, argv)


def test_scoring_uses_api_v1_when_the_setting_is_unset(monkeypatch, tmp_path):
    reform_file = str(_reform_file(tmp_path))
    # (TRACKER_REPORT_API, --report-api, the API that scores)
    cases = [
        (None, None, "v1"),
        ("v1", None, "v1"),
        ("v2", None, "v2"),
        ("v2", "v1", "v1"),
        (None, "v2", "v2"),
    ]
    for setting, option, expected in cases:
        if setting is None:
            monkeypatch.delenv("TRACKER_REPORT_API", raising=False)
        else:
            monkeypatch.setenv("TRACKER_REPORT_API", setting)
        api = FakeAPI()
        _cli(monkeypatch, api)
        argv = ["--reform-json", reform_file, "--year", "2027"]
        if option is not None:
            argv += ["--report-api", option]
        case = f"setting {setting}, option {option}"
        assert _run(argv) == 0, case
        assert {kind.split()[0] for kind in api.kinds()} == {expected}, case


@pytest.mark.parametrize("through", ["setting", "option", "setting over option"])
def test_paused_setting_refuses_runs_that_save_or_write(
    monkeypatch, capsys, tmp_path, through
):
    def no_client(cls):
        raise AssertionError("the API client was made")

    def no_database(*args):
        raise AssertionError("Supabase was opened")

    # (the setting, the option, the API a run that only scores uses)
    setting, option, scores_through = {
        "setting": ("paused", [], "v1"),
        "option": (None, ["--report-api", "paused"], "v1"),
        # --report-api can't lift a paused setting for a run that saves or
        # writes; a run that only scores may choose its API.
        "setting over option": ("paused", ["--report-api", "v2"], "v2"),
    }[through]
    if setting:
        monkeypatch.setenv("TRACKER_REPORT_API", setting)
    monkeypatch.setattr(sv.PublicAPI, "from_env", classmethod(no_client))
    monkeypatch.setitem(
        sys.modules, "supabase", types.SimpleNamespace(create_client=no_database)
    )
    for flag in ("--write", "--save-report", "--delete-report"):
        assert _run(["--reform-id", "ga-hb12-2027", flag, *option]) == 2, flag
        assert "TRACKER_REPORT_API is paused" in capsys.readouterr().err, flag

    # A run that only scores still scores.
    api = FakeAPI()
    _cli(monkeypatch, api)
    argv = ["--reform-json", str(_reform_file(tmp_path)), "--year", "2027", *option]
    assert _run(argv) == 0
    assert {kind.split()[0] for kind in api.kinds()} == {scores_through}


def test_paused_setting_refuses_replacing_temporary_reports(monkeypatch, capsys):
    spec = importlib.util.find_spec("replace_temporary_reports")
    assert spec is not None, "scripts/replace_temporary_reports.py is missing"
    replace = importlib.import_module("replace_temporary_reports")
    monkeypatch.setattr(replace, "load_env", lambda: None)
    monkeypatch.setenv("TRACKER_REPORT_API", "paused")
    made = []
    monkeypatch.setattr(
        replace.PublicAPI, "from_env", classmethod(lambda cls: made.append(1))
    )
    assert _run_with(replace.main, ["--apply"]) == 2
    assert "TRACKER_REPORT_API is paused" in capsys.readouterr().err
    assert made == []
    # A dry run changes nothing, so it still runs (here it stops at the
    # missing credential).
    assert _run_with(replace.main, []) == 2
    assert made == [1]


@pytest.mark.parametrize(
    "option", [[], ["--report-api", "v1"]], ids=["setting", "option"]
)
def test_an_api_v1_write_stops_before_scoring_when_the_team_report_names_api_v2(
    monkeypatch, capsys, tmp_path, option
):
    # API v1 refuses (400) to point a team report that names an API v2 report
    # (one an API v2 --write saved, or one API v1's move of saved records
    # gave an API v2 report) back at an API v1 report. So the run reads the
    # bill's team report first and stops before scoring, leaving no API v1
    # report behind, whatever the bill's stored notes say.
    linked_bill = {"research": [{"app_report_id": EXISTING_UUID}]}
    argv = [
        "--reform-json", str(_reform_file(tmp_path)), "--year", "2027", "--write",
        *option,
    ]  # fmt: skip
    api = FakeAPI(linked={"report_id": REPORT_2027, "legacy_report_id": 601})
    database = Database(rows=linked_bill)
    _cli(monkeypatch, api, database)
    assert _run(argv) == 2
    assert "names an API v2 report" in capsys.readouterr().err
    assert api.calls == [("read team report", EXISTING_UUID)]
    assert database.writes == []

    # A team report naming only an API v1 report is pointed at the new one.
    api = FakeAPI(linked={"report_id": None, "legacy_report_id": 600})
    _cli(monkeypatch, api, Database(rows=linked_bill))
    assert _run(argv) == 0
    assert api.calls[-1] == ("repointed", EXISTING_UUID, 601, None, None)

    # A team report that is gone: a new one is saved.
    api = FakeAPI(linked=None, repoint_error=404)
    _cli(monkeypatch, api, Database(rows=linked_bill))
    assert _run(argv) == 0
    assert api.calls[-1] == ("saved", 601, None, None)


def test_api_v2_scoring_stops_when_a_run_fails(monkeypatch, tmp_path):
    monkeypatch.setenv("TRACKER_REPORT_API", "v2")
    api, database = FakeAPI(failed_year=2028), Database()
    _cli(monkeypatch, api, database)
    argv = [
        "--reform-json", str(_reform_file(tmp_path)), "--year", "2027",
        "--multi-year", "--through", "2028", "--write",
    ]  # fmt: skip
    with pytest.raises(pa.PublicAPIError, match="the worker ran out of memory"):
        _run(argv)
    assert "saved" not in api.kinds() and "repointed" not in api.kinds()
    assert database.writes == []


def test_an_api_v2_write_run_links_the_bill_to_its_team_report(monkeypatch, tmp_path):
    monkeypatch.setenv("TRACKER_REPORT_API", "v2")
    api, database = FakeAPI(), Database()
    _cli(monkeypatch, api, database)
    out_file = tmp_path / "out.json"
    argv = [
        "--reform-json", str(_reform_file(tmp_path)), "--year", "2027", "--write",
        "--output", str(out_file),
    ]  # fmt: skip
    assert _run(argv) == 0
    assert api.calls[-1] == ("saved", None, REPORT_2027, RUN_2027)
    assert ("reform_impacts", "upsert") in database.writes
    assert ("research", "update") in database.writes
    written = json.loads(out_file.read_text())
    assert written["app_report_id"] == SAVED_UUID
    assert written["record"]["model_notes"]["report_id"] == REPORT_2027


# ============== score-via-api.yml ==============


def _run_step():
    assert WORKFLOW.is_file(), f"{WORKFLOW.name} is missing"
    workflow = yaml.safe_load(WORKFLOW.read_text())
    (job,) = workflow["jobs"].values()
    (step,) = [
        step for step in job["steps"] if "PUBLIC_API_CLIENT_ID" in step.get("env", {})
    ]
    return workflow, step


def test_workflow_passes_the_repository_variable_to_production_runs():
    _, step = _run_step()
    # Production runs read the repository variable (unset means API v1);
    # staging runs read the input. Never inline in the shell script.
    assert step["env"]["TRACKER_REPORT_API"] == (
        "${{ inputs.api_environment == 'staging' && inputs.staging_report_api "
        "|| vars.TRACKER_REPORT_API }}"
    )
    assert "vars." not in step["run"] and "--report-api" not in step["run"]


def test_workflow_staging_runs_take_the_report_api_input():
    workflow, _ = _run_step()
    triggers = workflow.get("on", workflow.get(True))
    staging_input = triggers["workflow_dispatch"]["inputs"]["staging_report_api"]
    assert staging_input["type"] == "choice"
    assert staging_input["options"] == ["v1", "v2"]
    assert staging_input["default"] == "v1"
    (job,) = workflow["jobs"].values()
    (check,) = [step for step in job["steps"] if step.get("name") == "Check inputs"]
    assert check["env"]["STAGING_REPORT_API"] == "${{ inputs.staging_report_api }}"
    # A production run names its API through the repository variable only.
    assert "staging_report_api is for staging runs" in check["run"]


def _check_inputs(**inputs):
    """Run the workflow's Check inputs step with a score run's inputs,
    changed by inputs."""
    workflow, _ = _run_step()
    (job,) = workflow["jobs"].values()
    (check,) = [step for step in job["steps"] if step.get("name") == "Check inputs"]
    environment = {
        "PATH": os.environ["PATH"],
        "ACTION": "score",
        "API_ENVIRONMENT": "production",
        "REFORM_ID": REFORM["id"],
        "YEAR": "",
        "MULTI_YEAR": "false",
        "THROUGH": "",
        "SAVE_REPORT": "false",
        "APPLY": "false",
        "STAGING_REPORT_API": "v1",
        **inputs,
    }
    return subprocess.run(
        ["bash", "-c", check["run"]],
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize(
    ("api_environment", "staging_report_api", "refused"),
    [("production", "v2", True), ("production", "v1", False), ("staging", "v2", False)],
)
def test_workflow_refuses_staging_report_api_v2_on_production(
    api_environment, staging_report_api, refused
):
    finished = _check_inputs(
        API_ENVIRONMENT=api_environment, STAGING_REPORT_API=staging_report_api
    )
    assert (finished.returncode != 0) == refused, finished.stdout
    assert ("staging_report_api is for staging runs" in finished.stdout) == refused
