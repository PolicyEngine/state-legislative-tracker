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
  (docs/migration/cloud-run-operations.md). The client's ID must be on the
  API's PUBLIC_API_SERVER_CLIENT_IDS (libs/server_credentials.py).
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
- POST /v2/user-reports?country_id= {"country_id", "legacy_report_id", ...}
  -> result.item.id, a UUID anyone can open at /{country}/report/{uuid}
  (/v2/shared-reports). A server names the owner with the
  PolicyEngine-Unauthenticated-User header, a canonical UUID
  (fastapi_routes/v2/user_auth_support.py). That UUID is the owner's only
  credential, so the tracker keeps each bill's owner secret (see
  save_user_report).

Environment: PUBLIC_API_CLIENT_ID and PUBLIC_API_CLIENT_SECRET (required),
PUBLIC_API_URL, PUBLIC_API_AUTH0_DOMAIN and PUBLIC_API_AUDIENCE (production
by default; staging is staging-api.policyengine.org with
policyengine-api-staging.uk.auth0.com).
"""

from __future__ import annotations

import json
import os
import re
import time
import uuid
from urllib.parse import quote

DEFAULT_API_URL = "https://api.policyengine.org"
DEFAULT_AUTH0_DOMAIN = "policyengine-api.uk.auth0.com"
DEFAULT_AUDIENCE = "https://api.policyengine.org/"
APP_URL = "https://policyengine.org"
COUNTRIES = {"us"}
REGION = re.compile(r"^(us|state/[a-z]{2}|congressional_district/[a-z]{2}-\d{2})$")
UNAUTHENTICATED_USER_HEADER = "PolicyEngine-Unauthenticated-User"
# Renew a token this long before Auth0 says it expires.
TOKEN_MARGIN_SECONDS = 60
# A household calculation or the metadata on a cold API worker can take
# minutes; App v3 waits 4 for a household.
HOUSEHOLD_TIMEOUT_SECONDS = 300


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
    ) -> dict:
        """The economy result, polling while it computes.

        A failed run answers 502 with retry_after_seconds, how long the API
        keeps returning that failure before a request starts a new run. A
        wait no longer than max_failure_wait is waited out and retried, up to
        max_failure_retries times; anything else raises."""
        if not REGION.match(region):
            raise ValueError(
                f"region {region!r} is not a US national, state or district region"
            )
        path = (
            f"/{_country(country)}/economy/{_int_id(policy_id, 'policy_id')}"
            f"/over/{_int_id(baseline_policy_id, 'baseline_policy_id')}"
        )
        params = {"region": region, "time_period": str(int(year))}
        deadline = self.clock() + timeout_seconds
        failures = 0
        while True:
            status, payload = self._request("GET", path, params=params)
            if status == 200 and payload.get("status") == "ok":
                return payload["result"]
            if status == 200 and payload.get("status") == "computing":
                pass
            elif status == 502:
                wait = payload.get("retry_after_seconds")
                if (
                    wait is None
                    or wait > max_failure_wait
                    or failures >= max_failure_retries
                ):
                    raise PublicAPIError(
                        f"the economy run failed: {payload.get('message')}"
                        + (
                            f" (a new run can start in {wait:.0f}s)"
                            if wait is not None
                            else ""
                        ),
                        status,
                        payload,
                    )
                failures += 1
                self.sleep(max(1.0, float(wait)))
                continue
            else:
                raise PublicAPIError(
                    f"GET {path} gave {status}: {payload.get('message')}",
                    status,
                    payload,
                )
            if self.clock() >= deadline:
                raise PublicAPIError(
                    f"the economy run was still computing after {timeout_seconds:.0f}s"
                )
            self.sleep(poll_seconds)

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

    def save_user_report(
        self,
        country: str,
        legacy_report_id: int,
        *,
        name: str | None = None,
        description: str | None = None,
        source_note: str | None = None,
        owner: str | None = None,
    ) -> str:
        """Save the report for an unauthenticated owner; returns its UUID.

        owner is the canonical UUID sent as PolicyEngine-Unauthenticated-User.
        It is the only credential a signed-out owner has: API v1 accepts any
        well-formed UUID there, so whoever sends it can rename, repoint or
        delete the saved report, or sign in and keep it. Pass the bill's
        private owner (score_via_api.report_owner), never one derived from
        anything public; with none, a random owner is used and not kept."""
        owner = str(uuid.UUID(owner)) if owner else str(uuid.uuid4())
        body = {
            "country_id": country,
            "legacy_report_id": _int_id(legacy_report_id, "legacy_report_id"),
        }
        for key, value in (
            ("name", name),
            ("description", description),
            ("source_note", source_note),
        ):
            if value:
                body[key] = value
        payload = self._ok(
            "POST",
            "/v2/user-reports",
            params={"country_id": country},
            body=body,
            headers={UNAUTHENTICATED_USER_HEADER: owner},
        )
        return str(uuid.UUID(payload["result"]["item"]["id"]))

    @staticmethod
    def report_url(country: str, report_uuid: str) -> str:
        return f"{APP_URL}/{_country(country)}/report/{uuid.UUID(report_uuid)}"
