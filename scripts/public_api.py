"""A small client for the Public API calls App v3 makes for a state report.

/encode-bill scores a bill through these calls (p451), so the tracker's
numbers are the numbers App v3 shows: the same dataset, model version and
cache. Since 2026-11-17 the Public API refuses requests without a server
credential, so every call carries an Auth0 client-credentials token.

Shapes, from PolicyEngine/policyengine-api (master, December 2026):

- Token: POST https://{tenant}/oauth/token with grant_type
  client_credentials, client_id, client_secret and audience, the way the
  API's own .github/scripts/request_ci_server_token.sh asks. Production:
  tenant policyengine-api.uk.auth0.com, audience https://api.policyengine.org/
  (docs/migration/cloud-run-operations.md). The client's grant in Auth0
  must hold the internal_api:access permission, so that its token carries
  it: API v1 refuses (401) a server token without it, on every route
  (libs/server_credentials.py).
- POST /{country}/policy {"label", "data"} -> result.policy_id; 201 new,
  200 when an identical policy exists (routes/policy_routes.py).
- GET /{country}/economy/{policy}/over/{baseline}?region=&time_period= ->
  status "computing" until "ok" with the result; a failed run is 502 with
  retry_after_seconds (routes/economy_routes.py, query_parameters.py).
- POST /{country}/simulation {"population_id", "population_type":
  "geography", "policy_id"} and POST /{country}/report {"simulation_1_id",
  "simulation_2_id", "year"} -> result.id; PATCH /{country}/report {"id",
  "status": "complete", "output": <JSON string>}, as App v3 marks a report
  complete (app-v2 ReportAdapter.toCompletedReportPayload).
- POST /{country}/household {"data": <situation>, "label"} ->
  result.household_id; GET /{country}/household/{id}/policy/{policy_id} ->
  result, the situation with every yearly variable computed for the year of
  people.you.age (routes/household_routes.py,
  services/household_calculation_service.py). These are the calls App v3's
  household builder makes (app-v2 api/household.ts createHousehold, then
  api/householdCalculation.ts fetchHouseholdCalculationWithBundle).
- GET /{country}/metadata -> result: variables (label, unit, entity,
  definitionPeriod, adds, subtracts), current_law_id and version, the
  country package version the API runs (routes/metadata_routes.py,
  country.py build_metadata).
- POST /v2/team-reports?country_id= {"country_id", "legacy_report_id", ...}
  or {"country_id", "report_id", "current_run_id", ...} -> result.item.id,
  a UUID anyone can open at /{country}/report/{uuid} (/v2/shared-reports).
  A team report is a user-report association with no user: API v1 holds it
  for the server client that created it, whose token must carry the
  team_reports:write permission as well as internal_api:access, so the
  tracker's credential is the only one it needs. It names an API v1
  report (legacy_report_id) or an API v2 report and the run its page shows
  (report_id, current_run_id). PATCH
  /v2/team-reports/{uuid}?country_id= with either kind points it at
  another report and keeps its UUID, except that API v1 refuses (400) an
  API v1 report for a team report that names an API v2 report, and an API
  v2 report for one that names only an API v1 report the move of API v1
  report outputs hasn't reached; DELETE
  /v2/team-reports/{uuid}?country_id= deletes it (204). Any other client
  gets 404 for it (fastapi_routes/v2/user_reports/routes.py).
- GET /v2/user-reports?country_id=&offset=&limit= -> result.items, a page
  of one owner's user-report associations, with has_more; DELETE
  /v2/user-reports/{uuid}?country_id= deletes one (204). A server names the
  owner with the PolicyEngine-Unauthenticated-User header, a canonical UUID
  (fastapi_routes/v2/user_auth_support.py). The tracker saved each bill's
  report that way, under a private owner per bill, before team reports
  existed; replace_temporary_reports.py uses these two calls once, to
  delete those temporary associations.

Environment: PUBLIC_API_CLIENT_ID and PUBLIC_API_CLIENT_SECRET (required),
PUBLIC_API_URL, PUBLIC_API_AUTH0_DOMAIN and PUBLIC_API_AUDIENCE (production
by default; staging is staging-api.policyengine.org with
policyengine-api-staging.uk.auth0.com). The scripts read .env.local and .env
too (load_env).

API v2's economy reports, which score_via_api.py's API v2 path uses, are
API v1's /v2/ routes (same master):

- GET /v2/model-catalog?country_id= -> result: the catalog of the
  PolicyEngine.py version API v1 runs: policyengine_version, and model.id,
  the tax-benefit model's UUID (fastapi_routes/v2/metadata/catalog_routes.py).
- GET /v2/model-catalog/parameters?country_id=&policyengine_version=&name=
  (the key repeated, at most 100 names) -> result.parameters, each with its
  catalog UUID (id) and name, and missing_names, the names that version
  has no parameter for.
- POST /v2/policies?country_id=&policyengine_version= {"country_id",
  "tax_benefit_model_id", "parameter_values": [{"parameter_id", "value",
  "start_date", "end_date"}]} -> result.item.id, the policy's UUID; 201
  new, 200 when the same content is stored. A policy may not set a model
  assumption (gov.simulation): that answers 422 with code
  dynamic_parameters (fastapi_routes/v2/policies/routes.py).
- POST /v2/reports?country_id= {"kind": "economy", "country_id", "year",
  "region_code", "baseline", "reform"}, each simulation {"policy_id"}, or
  {} for current law -> 201, result.item: the report (id) and the run it
  started or joined (run.id). A 502 naming report_id and run_id means the
  report was created but couldn't be read back. A server credential with
  no user is enough (fastapi_routes/v2/reports/routes.py).
- GET /v2/reports/{id}?country_id=&run_id= -> result.item: the run's status
  (pending, running, succeeded, or failed with error_message), the
  versions it runs on (run.country_package_version and
  run.policyengine_version), the dataset (dataset_name) and, once the run
  has succeeded, its economy result (result: the fields and nesting of API
  v1's economy result, without policyengine_bundle;
  services/v2/stored_reports/economy_results/types.py).
"""

from __future__ import annotations

import json
import os
import re
import time
import uuid
from datetime import date
from pathlib import Path
from urllib.parse import quote

DEFAULT_API_URL = "https://api.policyengine.org"
DEFAULT_AUTH0_DOMAIN = "policyengine-api.uk.auth0.com"
DEFAULT_AUDIENCE = "https://api.policyengine.org/"
APP_URL = "https://policyengine.org"
COUNTRIES = {"us"}
REGION = re.compile(r"^(us|state/[a-z]{2}|congressional_district/[a-z]{2}-\d{2})$")
UNAUTHENTICATED_USER_HEADER = "PolicyEngine-Unauthenticated-User"
# The page size the tracker asks for when it lists an owner's user-report
# associations (API v1 allows 1 to 500).
USER_REPORT_PAGE_SIZE = 100
# Renew a token this long before Auth0 says it expires.
TOKEN_MARGIN_SECONDS = 60
# A household calculation or the metadata on a cold API worker can take
# minutes; App v3 waits 4 for a household.
HOUSEHOLD_TIMEOUT_SECONDS = 300
# An economy poll that gets no usable answer is retried after 15s, 30s,
# 60s, ... (at most 240s each), within the run's deadline.
RETRY_WAIT_SECONDS = 15
RETRY_MAX_WAIT_SECONDS = 240
# Gateway answers that say nothing about the run itself.
RETRY_STATUSES = (502, 503, 504)
# The most parameter names API v1 reads from its catalog in one request.
CATALOG_PARAMETER_NAMES_PER_READ = 100


class PublicAPIError(RuntimeError):
    def __init__(self, message: str, status: int | None = None, body=None):
        super().__init__(message)
        self.status = status
        self.body = body


def _country(country: str) -> str:
    if country not in COUNTRIES:
        raise ValueError(f"country must be one of {sorted(COUNTRIES)}, not {country!r}")
    return quote(country, safe="")


def _int_id(value, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a non-negative integer, not {value!r}")
    return value


def _owner(owner) -> str:
    """A temporary user-report association's owner as a canonical UUID. The
    error never repeats the value: it is the owner's only credential."""
    try:
        return str(uuid.UUID(str(owner)))
    except ValueError:
        raise ValueError("the owner must be a UUID") from None


def _association_id(value) -> str:
    """A user-report association's ID (a team report's too) as a canonical
    UUID, so it can only ever name one path segment."""
    try:
        return str(uuid.UUID(str(value)))
    except ValueError:
        raise ValueError("a report's ID must be a UUID") from None


def _seconds(value) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def load_env() -> None:
    """Read .env.local, then .env, from the repository root, as
    compute_impacts.py reads .env.local. Variables already set win. Skipped
    when python-dotenv isn't installed."""
    try:
        from dotenv import load_dotenv
    except ImportError:
        return
    root = Path(__file__).resolve().parent.parent
    for name in (".env.local", ".env"):
        if (root / name).exists():
            load_dotenv(root / name)


def _resource_id(value, name: str) -> str:
    """An API v2 record's ID (a policy, report or run) as a canonical UUID,
    so it can only ever name one path segment."""
    try:
        return str(uuid.UUID(str(value)))
    except ValueError:
        raise ValueError(f"{name} must be a UUID, not {value!r}") from None


def _period_dates(period: str) -> tuple[str, str]:
    """A "start.end" policy period (policy_data's keys) as the UTC-midnight
    start and end dates API v2 stores. API v1 reads an API v1 policy's
    periods the same way when it moves the policy to API v2
    (services/v2/policies/transformations.py parse_legacy_period), so a
    bill's policy has the content of its moved one."""
    parts = str(period).split(".")
    if len(parts) != 2:
        raise ValueError(f"the policy period {period!r} must be start.end")
    try:
        start, end = (date.fromisoformat(part) for part in parts)
    except ValueError:
        raise ValueError(f"the policy period {period!r} isn't two dates") from None
    if end < start:
        raise ValueError(f"the policy period {period!r} ends before it starts")
    return f"{start.isoformat()}T00:00:00Z", f"{end.isoformat()}T00:00:00Z"


class PublicAPI:
    def __init__(
        self,
        client_id: str,
        client_secret: str,
        *,
        base_url: str = DEFAULT_API_URL,
        auth0_domain: str = DEFAULT_AUTH0_DOMAIN,
        audience: str = DEFAULT_AUDIENCE,
        session=None,
        clock=time.time,
        sleep=time.sleep,
    ):
        import requests

        self.client_id = client_id
        self.client_secret = client_secret
        self.base_url = base_url.rstrip("/")
        self.token_url = (
            f"https://{auth0_domain.removeprefix('https://').rstrip('/')}/oauth/token"
        )
        self.audience = audience
        self.session = session or requests.Session()
        self.clock = clock
        self.sleep = sleep
        self._token: str | None = None
        self._token_expires = 0.0

    @property
    def production(self) -> bool:
        """Whether this is API v1 production, the only API whose reports
        App v3 at policyengine.org opens."""
        return self.base_url == DEFAULT_API_URL

    @classmethod
    def from_env(cls, **kwargs) -> PublicAPI | None:
        """The client, or None while the credential isn't set."""
        client_id = os.environ.get("PUBLIC_API_CLIENT_ID")
        client_secret = os.environ.get("PUBLIC_API_CLIENT_SECRET")
        if not client_id or not client_secret:
            return None
        return cls(
            client_id,
            client_secret,
            base_url=os.environ.get("PUBLIC_API_URL") or DEFAULT_API_URL,
            auth0_domain=os.environ.get("PUBLIC_API_AUTH0_DOMAIN")
            or DEFAULT_AUTH0_DOMAIN,
            audience=os.environ.get("PUBLIC_API_AUDIENCE") or DEFAULT_AUDIENCE,
            **kwargs,
        )

    # ---------- auth ----------

    def token(self) -> str:
        """A server token, reused until shortly before it expires."""
        if self._token and self.clock() < self._token_expires:
            return self._token
        response = self.session.post(
            self.token_url,
            json={
                "grant_type": "client_credentials",
                "client_id": self.client_id,
                "client_secret": self.client_secret,
                "audience": self.audience,
            },
            timeout=30,
        )
        try:
            body = response.json()
        except ValueError:
            body = {}
        if response.status_code != 200 or not body.get("access_token"):
            reason = ": ".join(
                str(body[k]) for k in ("error", "error_description") if body.get(k)
            )
            raise PublicAPIError(
                f"Auth0 refused the token request ({response.status_code}{', ' + reason if reason else ''})",
                response.status_code,
            )
        self._token = body["access_token"]
        expires_in = float(body.get("expires_in") or 3600)
        self._token_expires = self.clock() + max(0.0, expires_in - TOKEN_MARGIN_SECONDS)
        return self._token

    # ---------- transport ----------

    def _request(
        self,
        method: str,
        path: str,
        *,
        params=None,
        body=None,
        headers=None,
        timeout=120,
    ):
        all_headers = {"Authorization": f"Bearer {self.token()}", **(headers or {})}
        response = self.session.request(
            method,
            f"{self.base_url}{path}",
            params=params,
            json=body,
            headers=all_headers,
            timeout=timeout,
        )
        try:
            payload = response.json()
        except ValueError:
            payload = {"message": response.text[:300]}
        return response.status_code, payload

    def _ok(self, method: str, path: str, ok=(200, 201), **kwargs):
        status, payload = self._request(method, path, **kwargs)
        if status not in ok:
            message = payload.get("message") if isinstance(payload, dict) else payload
            raise PublicAPIError(
                f"{method} {path} gave {status}: {message}", status, payload
            )
        return payload

    # ---------- v1 ----------

    def create_policy(self, country: str, data: dict, label: str | None = None) -> int:
        """Store a reform (or a baseline) and return its policy ID."""
        payload = self._ok(
            "POST", f"/{_country(country)}/policy", body={"label": label, "data": data}
        )
        return int(payload["result"]["policy_id"])

    def economy(
        self,
        country: str,
        policy_id: int,
        baseline_policy_id: int,
        region: str,
        year: int,
        *,
        poll_seconds: float = 10,
        timeout_seconds: float = 3600,
        max_failure_wait: float = 180,
        max_failure_retries: int = 2,
        max_retries: int = 5,
    ) -> dict:
        """The economy result, polling while it computes.

        A failed run answers 502 with retry_after_seconds, how long the API
        keeps returning that failure before a request starts a new run. A
        wait no longer than max_failure_wait is waited out and retried, up to
        max_failure_retries times; a longer one raises.

        A poll that gets no usable answer is retried with backoff
        (RETRY_WAIT_SECONDS, doubling), up to max_retries times in a row: no
        response (a connection error or a timeout), a 502 with a null
        retry_after_seconds (the API got no answer from the simulation
        service and stored nothing, so the next request tries again), a 503
        or 504, or a body that isn't a JSON object. No wait runs past the
        deadline, timeout_seconds from the first poll; a poll that still has
        no result there raises."""
        import requests

        if not REGION.match(region):
            raise ValueError(
                f"region {region!r} is not a US national, state or district region"
            )
        path = (
            f"/{_country(country)}/economy/{_int_id(policy_id, 'policy_id')}"
            f"/over/{_int_id(baseline_policy_id, 'baseline_policy_id')}"
        )
        params = {"region": region, "time_period": str(int(year))}
        no_response = (
            requests.exceptions.ConnectionError,
            requests.exceptions.Timeout,
            requests.exceptions.ChunkedEncodingError,
        )
        deadline = self.clock() + timeout_seconds
        failures = retries = 0
        while True:
            status = payload = problem = None
            try:
                status, payload = self._request("GET", path, params=params)
            except no_response as error:
                problem = f"no response ({type(error).__name__})"
            if problem is None and not isinstance(payload, dict):
                problem = f"a {status} answer that isn't a JSON object"
                payload = None
            if problem is None:
                message = payload.get("message")
                if status == 200 and payload.get("status") == "ok":
                    return payload["result"]
                if status == 200 and payload.get("status") == "computing":
                    retries = 0
                    self._wait(
                        deadline,
                        poll_seconds,
                        "the economy run was still computing after "
                        f"{timeout_seconds:.0f}s",
                    )
                    continue
                wait = _seconds(payload.get("retry_after_seconds"))
                if status == 502 and wait is not None:
                    if wait > max_failure_wait or failures >= max_failure_retries:
                        raise PublicAPIError(
                            f"the economy run failed: {message}"
                            f" (a new run can start in {wait:.0f}s)",
                            status,
                            payload,
                        )
                    failures += 1
                    self._wait(
                        deadline,
                        max(1.0, wait),
                        "the economy run failed and the deadline "
                        f"({timeout_seconds:.0f}s) came before a new run could "
                        f"start: {message}",
                        status,
                        payload,
                    )
                    continue
                if status not in RETRY_STATUSES:
                    raise PublicAPIError(
                        f"GET {path} gave {status}: {message}", status, payload
                    )
                problem = f"{status}: {message}"
            retries += 1
            if retries > max_retries:
                raise PublicAPIError(
                    f"the economy poll got no usable answer {retries} times in a row; "
                    f"the last was {problem}",
                    status,
                    payload,
                )
            self._wait(
                deadline,
                min(RETRY_MAX_WAIT_SECONDS, RETRY_WAIT_SECONDS * 2 ** (retries - 1)),
                f"gave up on the economy run after {timeout_seconds:.0f}s; "
                f"the last poll got {problem}",
                status,
                payload,
            )

    def _wait(
        self, deadline: float, seconds: float, message: str, status=None, body=None
    ):
        """Sleep before the next poll, never past the deadline; at the
        deadline, raise with message."""
        remaining = deadline - self.clock()
        if remaining <= 0:
            raise PublicAPIError(message, status, body)
        self.sleep(min(seconds, remaining))

    def create_simulation(self, country: str, region: str, policy_id: int) -> int:
        payload = self._ok(
            "POST",
            f"/{_country(country)}/simulation",
            body={
                "population_id": region,
                "population_type": "geography",
                "policy_id": _int_id(policy_id, "policy_id"),
            },
        )
        return int(payload["result"]["id"])

    def create_report(
        self, country: str, baseline_sim: int, reform_sim: int, year: int
    ) -> int:
        payload = self._ok(
            "POST",
            f"/{_country(country)}/report",
            body={
                "simulation_1_id": _int_id(baseline_sim, "simulation_1_id"),
                "simulation_2_id": _int_id(reform_sim, "simulation_2_id"),
                "year": str(int(year)),
            },
        )
        return int(payload["result"]["id"])

    def complete_report(self, country: str, report_id: int, output: dict) -> None:
        """Store the result on the report, as App v3 does after its run."""
        self._ok(
            "PATCH",
            f"/{_country(country)}/report",
            body={
                "id": _int_id(report_id, "report_id"),
                "status": "complete",
                "output": json.dumps(output),
            },
        )

    def create_household(
        self, country: str, situation: dict, label: str | None = None
    ) -> int:
        """Store a household's inputs, as App v3's household builder does;
        returns its household ID."""
        if not isinstance(situation, dict):
            raise ValueError("the household situation must be a dict")
        payload = self._ok(
            "POST",
            f"/{_country(country)}/household",
            body={"data": situation, "label": label},
        )
        return int(payload["result"]["household_id"])

    def household_under_policy(
        self, country: str, household_id: int, policy_id: int
    ) -> dict:
        """A stored household computed under a stored policy: the situation
        with every yearly variable filled in for the household's year.

        The first calculation on a fresh API worker can take minutes (App v3
        waits up to 4), hence the long timeout."""
        path = (
            f"/{_country(country)}/household/{_int_id(household_id, 'household_id')}"
            f"/policy/{_int_id(policy_id, 'policy_id')}"
        )
        return self._ok("GET", path, timeout=HOUSEHOLD_TIMEOUT_SECONDS)["result"]

    def metadata(self, country: str) -> dict:
        """The country model's metadata: variable labels and units, and the
        package version the API runs."""
        return self._ok(
            "GET", f"/{_country(country)}/metadata", timeout=HOUSEHOLD_TIMEOUT_SECONDS
        )["result"]

    # ---------- v2 ----------

    def _as_owner(
        self, owner, method: str, path: str, *, ok=(200, 201), params, body=None
    ):
        """A request made as a temporary user-report association's owner. The
        owner never reaches an error: it is scrubbed from the message, and
        the body is dropped."""
        owner = _owner(owner)
        try:
            return self._ok(
                method,
                path,
                ok=ok,
                params=params,
                body=body,
                headers={UNAUTHENTICATED_USER_HEADER: owner},
            )
        except PublicAPIError as error:
            raise PublicAPIError(
                str(error).replace(owner, "<owner>"), error.status
            ) from None

    @staticmethod
    def _presentation(name, description, source_note) -> dict:
        return {
            key: value
            for key, value in (
                ("name", name),
                ("description", description),
                ("source_note", source_note),
            )
            if value
        }

    @staticmethod
    def _team_report_reference(legacy_report_id, report_id, current_run_id) -> dict:
        """The report a team report names: an API v1 report (legacy_report_id)
        or an API v2 report and the run it shows (report_id with
        current_run_id), never both and never neither. Checked before any
        request."""
        if legacy_report_id is not None:
            if report_id is not None or current_run_id is not None:
                raise ValueError(
                    "a team report names an API v1 report or an API v2 report, not both"
                )
            return {"legacy_report_id": _int_id(legacy_report_id, "legacy_report_id")}
        if report_id is None or current_run_id is None:
            raise ValueError(
                "a team report names an API v1 report (legacy_report_id) or an "
                "API v2 report with its run (report_id and current_run_id)"
            )
        return {
            "report_id": _resource_id(report_id, "report_id"),
            "current_run_id": _resource_id(current_run_id, "current_run_id"),
        }

    def save_team_report(
        self,
        country: str,
        legacy_report_id: int | None = None,
        *,
        report_id: str | None = None,
        current_run_id: str | None = None,
        name: str | None = None,
        description: str | None = None,
        source_note: str | None = None,
    ) -> str:
        """Save a team report naming an API v1 report (legacy_report_id) or
        an API v2 report and its run (report_id, current_run_id); returns its
        UUID, the ID in its link. Only this client (its client ID) can change
        or delete it later."""
        reference = self._team_report_reference(
            legacy_report_id, report_id, current_run_id
        )
        country_id = _country(country)
        body = {
            "country_id": country_id,
            **reference,
            **self._presentation(name, description, source_note),
        }
        payload = self._ok(
            "POST",
            "/v2/team-reports",
            params={"country_id": country_id},
            body=body,
        )
        return str(uuid.UUID(payload["result"]["item"]["id"]))

    def repoint_team_report(
        self,
        country: str,
        report_uuid: str,
        legacy_report_id: int | None = None,
        *,
        report_id: str | None = None,
        current_run_id: str | None = None,
        name: str | None = None,
        description: str | None = None,
        source_note: str | None = None,
    ) -> str:
        """Point a team report at another API v1 report, or at an API v2
        report and its run, keeping its UUID and so its link; returns the
        UUID. A team report that is gone, or that another client created,
        answers 404 (PublicAPIError.status). API v1 answers 400 to an API v1
        report for a team report that names an API v2 report, and to an API
        v2 report for one that still names only an API v1 report the move of
        API v1 report outputs hasn't reached."""
        reference = self._team_report_reference(
            legacy_report_id, report_id, current_run_id
        )
        country_id = _country(country)
        report_uuid = _association_id(report_uuid)
        body = {
            **reference,
            **self._presentation(name, description, source_note),
        }
        payload = self._ok(
            "PATCH",
            f"/v2/team-reports/{report_uuid}",
            params={"country_id": country_id},
            body=body,
        )
        return str(uuid.UUID(payload["result"]["item"]["id"]))

    def delete_team_report(self, country: str, report_uuid: str) -> bool:
        """Delete a team report: True when it was deleted, False when API v1
        has no team report of this client with that ID (404). The v1 report
        it names stays."""
        country_id = _country(country)
        path = f"/v2/team-reports/{_association_id(report_uuid)}"
        status, payload = self._request(
            "DELETE", path, params={"country_id": country_id}
        )
        if status == 204:
            return True
        if status == 404:
            return False
        message = payload.get("message") if isinstance(payload, dict) else payload
        raise PublicAPIError(f"DELETE {path} gave {status}: {message}", status, payload)

    def list_user_reports(self, country: str, *, owner: str) -> list[dict]:
        """Every user-report association of an owner, oldest first, read a
        page at a time."""
        country_id = _country(country)
        items: list[dict] = []
        offset = 0
        while True:
            payload = self._as_owner(
                owner,
                "GET",
                "/v2/user-reports",
                params={
                    "country_id": country_id,
                    "offset": offset,
                    "limit": USER_REPORT_PAGE_SIZE,
                },
            )
            page = payload["result"]
            items.extend(page["items"])
            if not page.get("has_more") or not page["items"]:
                return items
            # API v1 asks for the next page at offset + limit.
            offset += USER_REPORT_PAGE_SIZE

    def delete_user_report(self, country: str, report_uuid: str, *, owner: str) -> bool:
        """Delete one of an owner's user-report associations: True when it
        was deleted, False when it is already gone (404)."""
        country_id = _country(country)
        path = f"/v2/user-reports/{_association_id(report_uuid)}"
        try:
            self._as_owner(
                owner, "DELETE", path, ok=(204,), params={"country_id": country_id}
            )
        except PublicAPIError as error:
            if error.status == 404:
                return False
            raise
        return True

    @staticmethod
    def report_url(country: str, report_uuid: str) -> str:
        return f"{APP_URL}/{_country(country)}/report/{uuid.UUID(report_uuid)}"

    # ---------- API v2 reports ----------

    def model_catalog(self, country: str) -> dict:
        """The catalog of the PolicyEngine.py version API v1 runs: its
        policyengine_version, and model, whose id is the tax-benefit
        model's UUID."""
        return self._ok(
            "GET", "/v2/model-catalog", params={"country_id": _country(country)}
        )["result"]

    def catalog_parameter_ids(
        self, country: str, policyengine_version: str, names
    ) -> dict[str, str]:
        """Each named parameter's UUID in that catalog version, read
        CATALOG_PARAMETER_NAMES_PER_READ names at a time. Raises ValueError
        naming any parameter the version lacks."""
        country_id = _country(country)
        names = list(dict.fromkeys(names))
        ids: dict[str, str] = {}
        for first in range(0, len(names), CATALOG_PARAMETER_NAMES_PER_READ):
            result = self._ok(
                "GET",
                "/v2/model-catalog/parameters",
                params={
                    "country_id": country_id,
                    "policyengine_version": policyengine_version,
                    "name": names[first : first + CATALOG_PARAMETER_NAMES_PER_READ],
                },
            )["result"]
            ids.update(
                {
                    parameter["name"]: str(parameter["id"])
                    for parameter in result["parameters"]
                }
            )
        missing = [name for name in names if name not in ids]
        if missing:
            raise ValueError(
                f"API v2's catalog (PolicyEngine.py {policyengine_version}) has no "
                f"parameter {', '.join(missing)}"
            )
        return ids

    def create_v2_policy(self, country: str, data: dict) -> str:
        """Store policy data (policy_data's shape: {parameter: {"start.end":
        value}}) as an API v2 policy bound to the catalog of the
        PolicyEngine.py version API v1 runs; returns the policy's UUID. The
        same content gives the stored policy's UUID."""
        country_id = _country(country)
        catalog = self.model_catalog(country)
        version = catalog["policyengine_version"]
        parameter_ids = self.catalog_parameter_ids(country, version, sorted(data))
        values = []
        for name in sorted(data):
            for period, value in sorted(data[name].items()):
                start_date, end_date = _period_dates(period)
                values.append(
                    {
                        "parameter_id": parameter_ids[name],
                        "value": value,
                        "start_date": start_date,
                        "end_date": end_date,
                    }
                )
        payload = self._ok(
            "POST",
            "/v2/policies",
            params={"country_id": country_id, "policyengine_version": version},
            body={
                "country_id": country_id,
                "tax_benefit_model_id": catalog["model"]["id"],
                "parameter_values": values,
            },
        )
        return _resource_id(payload["result"]["item"]["id"], "the policy's ID")

    def create_economy_report(
        self,
        country: str,
        *,
        year: int,
        region: str,
        reform_policy_id: str,
        baseline_policy_id: str | None = None,
    ) -> tuple[str, str]:
        """Create an API v2 economy report of the reform policy over the
        baseline policy (None: current law) in one year and region, and
        start its run, or join that report's run already under way or done
        on the same versions. Returns (report ID, run ID)."""
        country_id = _country(country)
        if not REGION.match(region):
            raise ValueError(
                f"region {region!r} is not a US national, state or district region"
            )
        baseline = (
            {}
            if baseline_policy_id is None
            else {"policy_id": _resource_id(baseline_policy_id, "baseline_policy_id")}
        )
        body = {
            "kind": "economy",
            "country_id": country_id,
            "year": int(year),
            "region_code": region,
            "baseline": baseline,
            "reform": {"policy_id": _resource_id(reform_policy_id, "reform_policy_id")},
        }
        status, payload = self._request(
            "POST", "/v2/reports", params={"country_id": country_id}, body=body
        )
        if not isinstance(payload, dict):
            payload = {"message": payload}
        if status in (200, 201):
            item = payload["result"]["item"]
            return (
                _resource_id(item["id"], "the report's ID"),
                _resource_id(item["run"]["id"], "the run's ID"),
            )
        if status == 502 and payload.get("report_id") and payload.get("run_id"):
            # Created, but not read back: the report and run exist.
            return (
                _resource_id(payload["report_id"], "the report's ID"),
                _resource_id(payload["run_id"], "the run's ID"),
            )
        raise PublicAPIError(
            f"POST /v2/reports gave {status}: {payload.get('message')}", status, payload
        )

    def economy_report(
        self,
        country: str,
        report_id: str,
        run_id: str,
        *,
        poll_seconds: float = 10,
        timeout_seconds: float = 3600,
        max_retries: int = 5,
    ) -> dict:
        """The API v2 economy report read at its run run_id, once that run
        has ended: the report's item, with the result.

        A pending or running run is read again every poll_seconds; a failed
        one raises with its error message. A read that gets no usable answer
        (no response, a 502, 503 or 504, or a 200 whose body names no run,
        such as one that isn't JSON) is retried with backoff (RETRY_WAIT_SECONDS, doubling), up to
        max_retries times in a row; any other refusal raises. No wait runs
        past the deadline, timeout_seconds from the first read."""
        import requests

        path = f"/v2/reports/{_resource_id(report_id, 'report_id')}"
        params = {
            "country_id": _country(country),
            "run_id": _resource_id(run_id, "run_id"),
        }
        no_response = (
            requests.exceptions.ConnectionError,
            requests.exceptions.Timeout,
            requests.exceptions.ChunkedEncodingError,
        )
        deadline = self.clock() + timeout_seconds
        retries = 0
        while True:
            status = payload = problem = None
            try:
                status, payload = self._request("GET", path, params=params)
            except no_response as error:
                problem = f"no response ({type(error).__name__})"
            if problem is None and not isinstance(payload, dict):
                problem = f"a {status} answer that isn't a JSON object"
                payload = None
            if problem is None and status == 200:
                result = payload.get("result")
                item = result.get("item") if isinstance(result, dict) else None
                run = item.get("run") if isinstance(item, dict) else None
                if not isinstance(run, dict):
                    # A body that isn't JSON reaches here as {"message": ...}.
                    problem = "a 200 answer that names no run"
            if problem is None and status == 200:
                run_status = run.get("status")
                if run_status == "succeeded":
                    return item
                if run_status == "failed":
                    raise PublicAPIError(
                        f"the API v2 report's run {params['run_id']} failed: "
                        f"{run.get('error_message') or 'no reason given'}",
                        status,
                        payload,
                    )
                if run_status not in ("pending", "running"):
                    raise PublicAPIError(
                        f"GET {path} gave a run status of {run_status!r}",
                        status,
                        payload,
                    )
                retries = 0
                self._wait(
                    deadline,
                    poll_seconds,
                    f"the API v2 report's run {params['run_id']} was still "
                    f"{run_status} after {timeout_seconds:.0f}s",
                )
                continue
            if problem is None:
                message = payload.get("message")
                if status not in RETRY_STATUSES:
                    raise PublicAPIError(
                        f"GET {path} gave {status}: {message}", status, payload
                    )
                problem = f"{status}: {message}"
            retries += 1
            if retries > max_retries:
                raise PublicAPIError(
                    f"the API v2 report read got no usable answer {retries} times "
                    f"in a row; the last was {problem}",
                    status,
                    payload,
                )
            self._wait(
                deadline,
                min(RETRY_MAX_WAIT_SECONDS, RETRY_WAIT_SECONDS * 2 ** (retries - 1)),
                f"gave up on the API v2 report's run {params['run_id']} after "
                f"{timeout_seconds:.0f}s; the last read got {problem}",
                status,
                payload,
            )

    def team_report(self, country: str, report_uuid: str) -> dict | None:
        """A team report this client created (GET /v2/team-reports/{uuid}):
        the association, naming an API v1 report (legacy_report_id), an API
        v2 report (report_id, with current_run_id) or, once API v1's move of
        saved records has reached it, both. None when API v1 has no team
        report of this client with that ID (404: it is gone, or another
        client's); any other refusal raises."""
        country_id = _country(country)
        path = f"/v2/team-reports/{_resource_id(report_uuid, 'report_uuid')}"
        try:
            payload = self._ok(
                "GET", path, ok=(200,), params={"country_id": country_id}
            )
        except PublicAPIError as error:
            if error.status == 404:
                return None
            raise
        return payload["result"]["item"]
