"""Tests for replace_temporary_reports.py, the one-off move of each bill from
its temporary user-report association to a team report. Everything is
mocked: no network, no credential, no database.

    uv run --with pytest --with requests pytest scripts/test_replace_temporary_reports.py
"""

import importlib
import importlib.util
import sys
import types
from pathlib import Path

import pytest


sys.path.insert(0, str(Path(__file__).parent))
sys.modules.setdefault("supabase", types.SimpleNamespace(create_client=None))

import public_api as pa  # noqa: E402

OWNERS = "app_report_owners"
OWNER_A = "5d1c9e7a-3b2f-4c6d-9e8f-7a6b5c4d3e2f"
OWNER_B = "6e2d0f8b-4c3a-4d7e-8f9a-8b7c6d5e4f3a"
TEMPORARY_A = "11111111-1111-4111-8111-111111111111"
OLDER_A = "22222222-2222-4222-8222-222222222222"
TEMPORARY_B = "33333333-3333-4333-8333-333333333333"
TEAM_B = "44444444-4444-4444-8444-444444444444"
NEW_TEAM = "55555555-5555-4555-8555-555555555555"


@pytest.fixture(autouse=True)
def no_report_api_setting(monkeypatch):
    """--apply is refused while TRACKER_REPORT_API is paused; these tests run
    whatever the shell sets it to."""
    monkeypatch.delenv("TRACKER_REPORT_API", raising=False)


def _replace_module():
    """The script under test. Before it exists, each test fails on this
    assertion."""
    spec = importlib.util.find_spec("replace_temporary_reports")
    assert spec is not None, "scripts/replace_temporary_reports.py is missing"
    module = importlib.import_module("replace_temporary_reports")
    module.load_env = lambda: None
    return module


def _association(association_id, legacy_report_id, **fields):
    return {
        "id": association_id,
        "country_id": "us",
        "report_id": None,
        "legacy_report_id": legacy_report_id,
        "name": None,
        "description": None,
        "source_note": None,
        **fields,
    }


class TemporaryAPI:
    """API v1 as the replacement calls it: each owner's temporary user-report
    associations, and team reports. Any other call fails the test."""

    production = True

    def __init__(self, associations, gone=(), fail=None):
        self.associations = {
            owner: [dict(item) for item in items]
            for owner, items in associations.items()
        }
        self.gone = set(gone)  # listed, but deleted by the time the run asks
        self.fail = fail
        self.calls = []

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        raise AssertionError(f"unexpected API call: {name}")

    def list_user_reports(self, country, *, owner):
        self.calls.append(("list", owner))
        if self.fail and self.fail[0] == owner:
            raise self.fail[1]
        return [dict(item) for item in self.associations.get(owner, [])]

    def delete_user_report(self, country, report_uuid, *, owner):
        self.calls.append(("delete", report_uuid, owner))
        items = self.associations.get(owner, [])
        self.associations[owner] = [item for item in items if item["id"] != report_uuid]
        return report_uuid not in self.gone and len(items) != len(
            self.associations[owner]
        )

    def save_team_report(
        self,
        country,
        legacy_report_id,
        *,
        name=None,
        description=None,
        source_note=None,
    ):
        self.calls.append(("team", legacy_report_id, name, description, source_note))
        return NEW_TEAM

    def delete_team_report(self, country, report_uuid):
        self.calls.append(("delete team", report_uuid))
        return True

    report_url = staticmethod(pa.PublicAPI.report_url)


class Query:
    def __init__(self, db, table):
        self.db, self.table, self.op, self.filters = db, table, None, {}

    def select(self, columns):
        self.op = ("select", columns)
        return self

    def update(self, data):
        self.op = ("update", data)
        return self

    def delete(self):
        self.op = ("delete",)
        return self

    def eq(self, column, value):
        self.filters[column] = value
        return self

    def execute(self):
        db = self.db
        db.log.append((self.table, self.op[0], self.op[1:], dict(self.filters)))
        failure = db.error(self.table, self.op) if db.error else None
        if failure:
            raise failure
        if self.table == OWNERS and self.op[0] == "select":
            rows = [
                {"reform_id": reform_id, "owner_uuid": owner}
                for reform_id, owner in db.owners.items()
            ]
            return types.SimpleNamespace(data=rows)
        if self.table == OWNERS and self.op[0] == "delete":
            db.owners.pop(self.filters["reform_id"], None)
        if self.table == "research":
            reform_id = self.filters["id"]
            if self.op[0] == "select":
                return types.SimpleNamespace(
                    data=[{"app_report_id": db.links.get(reform_id)}]
                )
            if self.op[0] == "update":
                db.links[reform_id] = self.op[1]["app_report_id"]
                db.urls[reform_id] = self.op[1]["app_report_url"]
        if self.table == "reform_impacts" and self.op[0] == "select":
            return types.SimpleNamespace(data=[{"model_notes": {}}])
        return types.SimpleNamespace(data=[])


class Database:
    def __init__(self, owners, links, error=None):
        self.owners, self.links, self.error = dict(owners), dict(links), error
        self.urls, self.log = {}, []

    def table(self, name):
        return Query(self, name)


def _two_bills():
    """Bill A's link is its temporary association, and an older one from a
    refused repoint is left too; bill B was rescored since, so its link is
    already a team report and only its temporary association remains."""
    api = TemporaryAPI(
        {
            OWNER_A: [
                _association(TEMPORARY_A, 601, name="GA HB 12", source_note="note"),
                _association(OLDER_A, 590, name="GA HB 12"),
            ],
            OWNER_B: [_association(TEMPORARY_B, 702, name="OK SB 2156")],
        }
    )
    database = Database(
        {"ga-hb12-2027": OWNER_A, "ok-sb2156": OWNER_B},
        {"ga-hb12-2027": TEMPORARY_A, "ok-sb2156": TEAM_B},
    )
    return api, database


def _run(replace, monkeypatch, api, database, argv):
    monkeypatch.setattr(replace.PublicAPI, "from_env", classmethod(lambda cls: api))
    monkeypatch.setitem(
        sys.modules,
        "supabase",
        types.SimpleNamespace(create_client=lambda *args: database),
    )
    monkeypatch.setenv("SUPABASE_URL", "https://example.invalid")
    monkeypatch.setenv("SUPABASE_KEY", "test")
    try:
        return replace.main(argv)
    except SystemExit as stop:
        return stop.code


def _never_shows_an_owner(capsys):
    printed = capsys.readouterr()
    for owner in (OWNER_A, OWNER_B):
        assert owner not in printed.out + printed.err
    return printed.out


def test_a_dry_run_lists_each_bill_and_changes_nothing(monkeypatch, capsys):
    replace = _replace_module()
    api, database = _two_bills()
    assert _run(replace, monkeypatch, api, database, []) == 0
    assert {call[0] for call in api.calls} == {"list"}
    assert {op for _, op, _, _ in database.log} == {"select"}
    printed = _never_shows_an_owner(capsys)
    assert "ga-hb12-2027: would save a team report for API v1 report 601" in printed
    assert "ok-sb2156: would delete 1 temporary user-report association" in printed
    assert "--apply" in printed


def test_apply_moves_each_bill_to_a_team_report_and_deletes_its_temporary_ones(
    monkeypatch, capsys
):
    replace = _replace_module()
    api, database = _two_bills()
    assert _run(replace, monkeypatch, api, database, ["--apply"]) == 0
    # Bill A: a team report naming the same API v1 report, with its name and
    # source note, linked before anything is deleted.
    team_calls = [call for call in api.calls if call[0] == "team"]
    assert team_calls == [("team", 601, "GA HB 12", None, "note")]
    assert database.links["ga-hb12-2027"] == NEW_TEAM
    assert (
        database.urls["ga-hb12-2027"]
        == f"https://policyengine.org/us/report/{NEW_TEAM}"
    )
    first_delete = next(
        index for index, call in enumerate(api.calls) if call[0] == "delete"
    )
    assert api.calls.index(team_calls[0]) < first_delete
    # Bill B keeps the team report its rescore saved.
    assert database.links["ok-sb2156"] == TEAM_B
    # Every temporary association goes, as its owner, then every owner row.
    deleted = {(call[1], call[2]) for call in api.calls if call[0] == "delete"}
    assert deleted == {
        (TEMPORARY_A, OWNER_A),
        (OLDER_A, OWNER_A),
        (TEMPORARY_B, OWNER_B),
    }
    assert api.associations == {OWNER_A: [], OWNER_B: []}
    assert database.owners == {}
    printed = _never_shows_an_owner(capsys)
    assert f"ga-hb12-2027: team report {NEW_TEAM}" in printed


def test_a_second_apply_finishes_what_a_stopped_one_left(monkeypatch, capsys):
    replace = _replace_module()
    # The first run linked bill A's team report, then stopped: one temporary
    # association is listed but already deleted, and the owner row remains.
    api = TemporaryAPI(
        {OWNER_A: [_association(OLDER_A, 590)]},
        gone={OLDER_A},
    )
    database = Database({"ga-hb12-2027": OWNER_A}, {"ga-hb12-2027": NEW_TEAM})
    assert _run(replace, monkeypatch, api, database, ["--apply"]) == 0
    assert not any(call[0] == "team" for call in api.calls)
    assert database.links["ga-hb12-2027"] == NEW_TEAM
    assert database.owners == {}
    _never_shows_an_owner(capsys)


def test_a_bill_whose_link_names_no_api_v1_report_is_left_as_it_is(monkeypatch, capsys):
    replace = _replace_module()
    other = _association(
        TEMPORARY_A, None, report_id="66666666-6666-4666-8666-666666666666"
    )
    api = TemporaryAPI({OWNER_A: [other]})
    database = Database({"ga-hb12-2027": OWNER_A}, {"ga-hb12-2027": TEMPORARY_A})
    assert _run(replace, monkeypatch, api, database, ["--apply"]) == 1
    assert {call[0] for call in api.calls} == {"list"}
    assert database.owners == {"ga-hb12-2027": OWNER_A}
    assert database.links["ga-hb12-2027"] == TEMPORARY_A
    printed = _never_shows_an_owner(capsys)
    assert "ga-hb12-2027: left as it is" in printed


def test_a_failing_bill_never_shows_its_owner_and_the_others_still_move(
    monkeypatch, capsys
):
    replace = _replace_module()
    api, database = _two_bills()
    # An error that repeats the owner it was sent as.
    api.fail = (OWNER_B, pa.PublicAPIError(f"refused for user {OWNER_B}", 502))
    assert _run(replace, monkeypatch, api, database, ["--apply"]) == 1
    assert database.owners == {"ok-sb2156": OWNER_B}
    assert database.links["ga-hb12-2027"] == NEW_TEAM
    printed = _never_shows_an_owner(capsys)
    assert "ok-sb2156: failed" in printed and "<owner>" in printed


def test_a_team_report_whose_link_isnt_stored_is_deleted(monkeypatch, capsys):
    replace = _replace_module()
    api, database = _two_bills()

    def refuse_the_link(table, op):
        if table == "research" and op[0] == "update":
            return Exception("{'code': '57014', 'message': 'canceling statement'}")
        return None

    database.error = refuse_the_link
    assert _run(replace, monkeypatch, api, database, ["--apply"]) == 1
    # A second run would save another: API v1 lists no client's team reports.
    assert ("delete team", NEW_TEAM) in api.calls
    assert database.links["ga-hb12-2027"] == TEMPORARY_A
    assert database.owners["ga-hb12-2027"] == OWNER_A
    assert not any(call[0] == "delete" and call[2] == OWNER_A for call in api.calls)
    printed = _never_shows_an_owner(capsys)
    assert "ga-hb12-2027: failed" in printed
    assert f"deleted team report {NEW_TEAM}" in printed


def test_an_interrupted_link_deletes_the_new_team_report(monkeypatch, capsys):
    replace = _replace_module()
    api, database = _two_bills()

    def interrupt_the_link(table, op):
        if table == "research" and op[0] == "update":
            return KeyboardInterrupt()
        return None

    database.error = interrupt_the_link
    try:
        _run(replace, monkeypatch, api, database, ["--apply"])
    except KeyboardInterrupt:
        pass
    else:
        raise AssertionError("the interrupt should stop the run")
    # Otherwise the next --apply saves a second team report for the bill.
    assert ("delete team", NEW_TEAM) in api.calls
    assert database.owners["ga-hb12-2027"] == OWNER_A
    _never_shows_an_owner(capsys)


class LinkCommitsThenRaises(Database):
    """The research update commits, then the client raises."""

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
    replace = _replace_module()
    api, two_bills = _two_bills()
    database = LinkCommitsThenRaises(two_bills.owners, two_bills.links)
    assert _run(replace, monkeypatch, api, database, ["--apply"]) == 1
    # The bill links to the new team report, so deleting it would leave the
    # link opening nothing.
    assert database.links["ga-hb12-2027"] == NEW_TEAM
    assert ("delete team", NEW_TEAM) not in api.calls
    printed = _never_shows_an_owner(capsys)
    assert f"kept team report {NEW_TEAM}" in printed


def test_a_database_error_never_shows_the_owner(monkeypatch, capsys):
    replace = _replace_module()
    api, database = _two_bills()

    deletes = []

    def refuse_the_owner_row(table, op):
        # Bill A's owner row goes; bill B's is refused, naming its owner.
        if table == OWNERS and op[0] == "delete":
            deletes.append(op)
            if len(deletes) == 2:
                return Exception(f"row (ok-sb2156, {OWNER_B}) is locked")
        return None

    database.error = refuse_the_owner_row
    assert _run(replace, monkeypatch, api, database, ["--apply"]) == 1
    assert database.owners == {"ok-sb2156": OWNER_B}
    printed = _never_shows_an_owner(capsys)
    assert "ok-sb2156: failed" in printed and "<owner>" in printed


def test_no_owners_table_means_nothing_to_replace(monkeypatch, capsys):
    replace = _replace_module()

    def missing(table, op):
        if table == OWNERS:
            return Exception(
                "{'code': 'PGRST205', 'message': \"Could not find the table "
                "'public.app_report_owners' in the schema cache\"}"
            )
        return None

    api = TemporaryAPI({})
    database = Database({}, {}, error=missing)
    assert _run(replace, monkeypatch, api, database, ["--apply"]) == 0
    assert api.calls == []
    assert "nothing to replace" in capsys.readouterr().out


def test_it_needs_api_v1_production(monkeypatch, capsys):
    replace = _replace_module()
    api, database = _two_bills()
    api.production = False
    assert _run(replace, monkeypatch, api, database, ["--apply"]) == 2
    assert "API v1 production" in capsys.readouterr().err
    assert api.calls == [] and database.log == []


def test_it_needs_the_credential(monkeypatch, capsys):
    replace = _replace_module()
    _, database = _two_bills()
    assert _run(replace, monkeypatch, None, database, ["--apply"]) == 2
    assert "PUBLIC_API_CLIENT_ID" in capsys.readouterr().out
    assert database.log == []
