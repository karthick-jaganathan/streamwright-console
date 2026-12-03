#!/usr/bin/env python
# /*************************************************************************
# * Copyright 2026 Karthick Jaganathan
# *
# * Licensed under the Apache License, Version 2.0 (the "License");
# * you may not use this file except in compliance with the License.
# * You may obtain a copy of the License at
# *
# * https://www.apache.org/licenses/LICENSE-2.0
# *
# * Unless required by applicable law or agreed to in writing, software
# * distributed under the License is distributed on an "AS IS" BASIS,
# * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# * See the License for the specific language governing permissions and
# * limitations under the License.
# **************************************************************************/

"""streamwright console: console.yaml, a client's stores (looked up when picked), the read API and its page."""

import datetime
import hashlib
import json
import logging
import sqlite3
import sys

import pytest
import yaml
from starlette import testclient
from streamwright.core.http_service.auth import Principal
from streamwright.core.http_service.state import StateSpec
from streamwright.core.jobs.duckdb.engine import run_job
from streamwright.core.jobs.state import open_sqlite
from streamwright.core.validation.engine import validate_paths

from streamwright.console.api import app
from streamwright.console.auth.access import may_pick
from streamwright.console.config.console import ConsoleError, load_console
from streamwright.console.views import overview, reads
from streamwright.console.views.stores import ERROR_SECONDS, ClientStores, bounded

OPS, ACME_TEAM = "sk-console-ops-0123456789", "sk-console-acme-0123456789"
_LOOKUP = """import json, sys
print(json.dumps({"path": sys.argv[1], "password": "pw-" + sys.argv[2]}))
"""


def _environ():
    return {"SW_KEY_OPS": hashlib.sha256(OPS.encode()).hexdigest(),
            "SW_KEY_ACME": hashlib.sha256(ACME_TEAM.encode()).hexdigest()}


def _job(tmp_path, name, *, fail=False, rows=False):
    job = {"kind": "DuckDBJob", "name": name,
           "connections": {"lake": {"provider": "files", "roots": [str(tmp_path / "lake")]}},
           "steps": [{"name": "data", "sql": "SELECT 1 AS id, 'a' AS v"}],
           "outputs": [{"name": "out", "connection": "lake", "step": "data", "path": "%s.csv" % name,
                        "format": "csv", "mode": "error"}],
           "runtime": {"state": {"sqlite": str(tmp_path / "state.db"), "apply_migrations": True,
                                 "scope": "customer:{{ config.customer }}"}},
           "spec": {"config": {"customer": {"type": "string", "default": "1000000001"}}}}
    if rows:
        job["spec"]["input"] = {"columns": {"gclid": {"type": "string"}}, "max_rows": 10}
        job["steps"][0]["sql"] = "SELECT gclid AS v FROM input"
    if fail:
        (tmp_path / "lake").mkdir(exist_ok=True)
        (tmp_path / "lake" / ("%s.csv" % name)).write_text("taken")    # mode error: the output fails
    return job


@pytest.fixture
def clients(tmp_path):
    """A state database with an ok job and a failed one, and a console.yaml with two clients."""
    run_job(_job(tmp_path, "orders_export"))
    assert run_job(_job(tmp_path, "orders_load", fail=True, rows=True), input_rows=[{"gclid": "secret-gclid"}],
                   failed_job_policy="block").exit_code == 1
    (tmp_path / "lookup.py").write_text(_LOOKUP)
    (tmp_path / "clients").mkdir()
    (tmp_path / "clients" / "globex.yaml").write_text(yaml.safe_dump({"clients": {"globex": {
        "name": "Globex", "principals": ["ops"],
        "stores": {"main": {"state": {"url": "sqlite:///missing.db"}}}}}}))
    data = {"kind": "console", "bind": "127.0.0.1:8090",
            "auth": {"api_keys": [{"id": "ops", "sha256_env": "SW_KEY_OPS"},
                                  {"id": "acme-team", "sha256_env": "SW_KEY_ACME"}]},
            "allow_lookup_exec": True, "links": {"logs": "https://logs.example.com/?q={request_id}"},
            "defaults": {"lookups": {"db": {"type": "command", "command": [
                sys.executable, str(tmp_path / "lookup.py"), str(tmp_path / "state.db"), "{{ client.id }}"]}},
                "secrets": {"path": {"lookup": {"from": "db", "field": "path"}},
                            "password": {"lookup": {"from": "db", "field": "password"}}}},
            "include": ["clients/*.yaml"],
            "clients": {"acme": {"name": "Acme Corp", "principals": ["ops", "acme-team"],
                                 "stores": {"main": {"state": {"url": "sqlite:///state.db"}}}}}}
    path = tmp_path / "console.yaml"
    path.write_text(yaml.safe_dump(data))
    return path


def _client(path):
    console = load_console(str(path), environ=_environ())
    return testclient.TestClient(app.create_app(console, ClientStores(console, environ={}))), console


def _get(client, url, key=OPS):
    return client.get(url, headers={"Authorization": "Bearer %s" % key})


def test_console_yaml_merges_defaults_into_each_client_and_includes_files(clients):
    console = load_console(str(clients), environ=_environ())
    assert list(console.clients) == ["acme", "globex"]                    # by name
    acme = console.clients["acme"]
    assert acme.lookups["db"]["command"][-1] == "acme"                    # {{ client.id }}
    assert set(acme.secrets) == {"path", "password"} and console.clients["globex"].source == "clients/globex.yaml"
    assert validate_paths([str(clients)])[1] == []                        # validate: no lookup runs


def test_a_numeric_client_id_is_its_text_and_an_include_only_file_is_a_console(clients):
    (clients.parent / "clients" / "numbered.yaml").write_text(
        "clients:\n  1000000001:\n    principals: [ops]\n    stores: {main: {state: {url: 'sqlite:///n.db'}}}\n")
    assert "1000000001" in load_console(str(clients), environ=_environ()).clients    # was a TypeError
    only = clients.parent / "only.yaml"
    only.write_text(yaml.safe_dump({"kind": "console", "bind": "127.0.0.1:8091", "include": ["clients/*.yaml"]}))
    assert validate_paths([str(only)])[1] == []                                    # its kind says what it is


@pytest.mark.parametrize("change,text", [
    ({"clients": {"globex": {"principals": ["ops"], "stores": {"m": {"state": {"url": "sqlite:///x.db"}}}}}},
     "clients.globex: declared in both console.yaml and clients/globex.yaml"),
    ({"clients": {"acme": {"principals": ["nobody"], "stores": {"m": {"state": {"url": "sqlite:///x.db"}}}}}},
     "clients.acme.principals: 'nobody' is not an api_keys id"),
    ({"clients": {"acme": {"principals": ["ops"], "stores": {"m": {"state": {}}}}}},
     "clients.acme.stores.m.state: give exactly one of url or connection"),
    ({"clients": {"acme": {"principals": ["ops"], "stores": {"m": {"state": {"url": "sqlite:///x.db"}}},
                           "secrets": {"pw": {"lookup": {"from": "nope"}}}}}},
     "clients.acme.secrets.pw.lookup.from: no lookup 'nope'"),
    ({"clients": {"acme": {"principals": ["ops"], "stores": {"m": {"state": {"url": "sqlite:///x.db"}}},
                           "lookups": {"reg": {"type": "database", "connection": "c", "query": "SELECT 1"}}}}},
     "clients.acme.lookups.reg.type: 'database' is not one of command, function, aws_secretsmanager; a database "
     "lookup needs a job's connections"),
    ({"bind": "0.0.0.0:8090", "auth": None}, "not a loopback address, and console.yaml has no `auth` section"),
    ({"cors": {"allow_origins": ["*"]}}, "cors: unknown key 'cors' (keys: allow_lookup_exec, auth, bind, cache, "
                                         "clients, defaults, include, kind, links); the console serves its page and "
                                         "its API from one origin"),
    ({"clients": {"acme": {"principals": ["ops"], "stores": {"m": {"state": {"sqlite": "x.db"}}}}}},
     "clients.acme.stores.m.state.sqlite: unknown key 'sqlite' (keys: connection, schema, url); a SQLite database is "
     "a url here: `url: sqlite:///PATH`"),
])
def test_console_yaml_problems_are_named(clients, change, text):
    data = yaml.safe_load(clients.read_text())
    data.update(change)
    data = {key: value for key, value in data.items() if value is not None}
    clients.write_text(yaml.safe_dump(data))
    with pytest.raises(ConsoleError) as raised:
        load_console(str(clients), environ=_environ())
    assert text in str(raised.value)


def test_a_problem_with_the_whole_file_names_the_file(tmp_path):
    path = tmp_path / "console.yaml"
    path.write_text("- not a mapping\n")
    with pytest.raises(ConsoleError, match=r"^console\.yaml: expected "):
        load_console(str(path), environ=_environ())


def test_a_client_is_opened_when_picked_and_its_secrets_looked_up_again_at_most_every_error_seconds(clients):
    data = yaml.safe_load(clients.read_text())
    data["clients"]["acme"]["stores"]["main"]["state"] = {
        "url": "postgresql://console_ro:{{ secrets.password }}@db.example.com/sw"}
    clients.write_text(yaml.safe_dump(data))
    console = load_console(str(clients), environ=_environ())
    calls, now = [], [0.0]
    stores = ClientStores(console, environ={}, clock=lambda: now[0],
                          opener=lambda spec: calls.append(spec.url) or object())
    first = stores.get("acme")
    assert first.stores and calls == ["postgresql://console_ro:pw-acme@db.example.com/sw"]
    assert stores.get("acme") is first and len(calls) == 1                # kept for cache.ttl
    assert stores.reopen("acme", first) is None and len(calls) == 1       # a read failed at once: no new lookup
    now[0] = ERROR_SECONDS
    again = stores.reopen("acme", first)                                   # later: a rotated password, looked up
    assert again is not first and len(calls) == 2
    assert stores.reopen("acme", first) is again and len(calls) == 2      # a concurrent failure: reopened once


def test_a_store_password_from_the_environment_is_masked_in_the_console_logs(clients):
    data = yaml.safe_load(clients.read_text())
    data["clients"]["acme"]["stores"]["main"]["state"] = {"url": "postgresql://ro:{{ secrets.db_pw }}@db/sw"}
    clients.write_text(yaml.safe_dump(data))
    console = load_console(str(clients), environ={**_environ(), "STREAMWRIGHT_SECRET_DB_PW": "p@ss word"})
    stores = ClientStores(console, environ={"STREAMWRIGHT_SECRET_DB_PW": "p@ss word"}, opener=lambda spec: object())
    opened = stores.get("acme")
    assert opened.redact("cannot connect to postgresql://ro:p%40ss%20word@db/sw (p@ss word)") == (
        "cannot connect to postgresql://ro:***@db/sw (***)")


def test_users_see_only_the_clients_they_may_pick(clients):
    client, _ = _client(clients)
    assert [c["id"] for c in _get(client, "/v1/clients").json()["clients"]] == ["acme", "globex"]
    assert [c["id"] for c in _get(client, "/v1/clients", ACME_TEAM).json()["clients"]] == ["acme"]
    assert _get(client, "/v1/clients/globex/jobs", ACME_TEAM).status_code == 404        # as if it did not exist
    assert client.get("/v1/clients").status_code == 401
    assert _get(client, "/v1/clients?x=1").status_code == 400


def test_jobs_overview_and_attention_tell_what_needs_a_person(clients, caplog):
    client, _ = _client(clients)
    with caplog.at_level(logging.DEBUG):
        jobs = _get(client, "/v1/clients/acme/jobs").json()
    assert [(job["job"], job["health"]) for job in jobs["jobs"]] == [("orders_load", "failed"),
                                                                     ("orders_export", "ok")]
    failing = jobs["jobs"][0]
    assert failing["scope"] == "customer:1000000001" and "output exists already" in failing["issue"]
    assert failing["last"]["status"] == "failed" and failing["day"] == {"failed": 1}
    overview = _get(client, "/v1/clients/acme/overview").json()
    assert overview["counts"] == dict(dict.fromkeys(reads.HEALTHS, 0), failed=1, ok=1, jobs=2, scopes=2, failed_runs=0,
                                      attention=1, acknowledged=dict.fromkeys(("failed", "held", "rejected",
                                                                               "failed_runs"), 0))
    assert overview["stores"] == [{"name": "main", "reachable": True, "error": None, "migrations_pending": []}]
    later = _get(client, "/v1/clients/acme/overview?since=2999-01-01").json()["counts"]   # the cards count the period
    assert ({health: later[health] for health in reads.HEALTHS}, later["failed_runs"], later["attention"],
            later["scopes"]) == (dict.fromkeys(reads.HEALTHS, 0), 0, 1, 2)    # what needs a person, the jobs: any time
    body = _get(client, "/v1/clients/acme/attention").json()
    items, job_id = body["items"], failing["last"]["job_id"]
    assert [(item["kind"], item["job"], item["status"]) for item in items] == [("failed", "orders_load", "failed")]
    assert (body["total"], body["needs_attention"], body["acknowledged"], body["jobs"]) == (1, 1, 0, [])
    assert items[0]["commands"] == ['streamwright state retry --url "$STATE_URL" %s' % job_id,
                                    'streamwright state ack --url "$STATE_URL" %s --note "..."' % job_id]
    assert items[0]["detail"] == failing["issue"] and items[0]["ack"] is None and items[0]["attempts"] == 1
    text = json.dumps([jobs, overview, body]) + caplog.text
    assert "pw-acme" not in text and str(clients.parent / "state.db") not in text   # secrets stay in the console


def test_a_run_that_failed_before_a_batch_needs_a_person_until_a_later_run_of_its_job(clients):
    store, now = open_sqlite(str(clients.parent / "state.db")), datetime.datetime.now(datetime.UTC)
    store.record_run("feeds", "sw_1", {"started_at": now - datetime.timedelta(seconds=76), "finished_at": now,
                                       "status": "failed", "unbatched_failures": 1,
                                       "error": "LookupFailedError: lookup 'accounts': cannot connect\nmore"})
    client, _ = _client(clients)
    assert _get(client, "/v1/clients/acme/overview").json()["counts"]["failed_runs"] == 1
    items = _get(client, "/v1/clients/acme/attention?kind=run").json()["items"]
    assert items == [{"kind": "run", "store": "main", "job": "feeds", "run_id": "sw_1", "since": items[0]["since"],
                      "detail": "the run failed before a batch: LookupFailedError: lookup 'accounts': cannot connect",
                      "ack": None, "commands": ['streamwright state runs --url "$STATE_URL" --run-id sw_1 --job feeds',
                                               'streamwright state ack --url "$STATE_URL" sw_1 --note "..."']}]
    store.record_run("feeds", "sw_2", {"started_at": now + datetime.timedelta(seconds=1),
                                       "finished_at": now + datetime.timedelta(seconds=2), "status": "succeeded"})
    assert run_job(_job(clients.parent, "orders_load", fail=True, rows=True), input_rows=[{"gclid": "x"}],
                   failed_job_policy="block").exit_code == 1             # its failed batch blocks it
    assert store.list_runs("orders_load", limit=1)[0]["unbatched_failures"] == 0
    assert _get(client, "/v1/clients/acme/attention?kind=run").json()["total"] == 0


def test_job_runs_list_every_run_by_status_and_a_run_shows_what_failed_in_it(clients):
    store, now = open_sqlite(str(clients.parent / "state.db")), datetime.datetime.now(datetime.UTC)
    store.record_run("feeds", "sw_1", {"started_at": now, "finished_at": now + datetime.timedelta(seconds=30),
                                       "status": "failed", "passes": 2, "failed_passes": 1, "unbatched_failures": 1,
                                       "error": "1 of 2 account(s) failed or did not run: x",
                                       "failures": [{"item": "account=x", "error": "LookupFailedError: no feeds"}]})
    client, _ = _client(clients)
    body = _get(client, "/v1/clients/acme/job-runs?since=2000-01-01").json()
    assert body["counts"] == {"failed": 2, "succeeded": 1, "skipped": 0, "busy": 0} and body["total"] == 3
    assert (body["runs"][0]["job"], body["runs"][0]["status"]) == ("feeds", "failed")      # the newest
    failed = _get(client, "/v1/clients/acme/job-runs?status=failed&sort=duration&order=asc").json()
    assert {run["job"] for run in failed["runs"]} == {"feeds", "orders_load"} and failed["total"] == 2
    run = _get(client, "/v1/clients/acme/job-runs/sw_1?store=main&job=feeds").json()
    assert (run["passes"], run["unbatched_failures"], run["error"]) == (2, 1, "1 of 2 account(s) failed or did not "
                                                                               "run: x")
    assert run["failures"] == [{"item": "account=x", "job_ids": [], "error_message": "LookupFailedError: no feeds",
                                "status": "failed"}]
    assert _get(client, "/v1/clients/acme/job-runs/sw_2?store=main").status_code == 404
    store.record_run("other", "sw_1", {"started_at": now, "finished_at": now, "status": "succeeded"})
    refused = _get(client, "/v1/clients/acme/job-runs/sw_1?store=main")
    assert refused.status_code == 400 and refused.json()["code"] == "job-required"
    assert _get(client, "/v1/clients/acme/job-runs?status=done").status_code == 400
    filtered = "/v1/clients/acme/job-runs?since=2000-01-01&filter=job:equals:FEEDS&filter=error:contains:account(s)"
    assert [run["run_id"] for run in _get(client, filtered).json()["runs"]] == ["sw_1"]
    assert _get(client, "/v1/clients/acme/job-runs?since=2000-01-01&filter=store:equals:other").json()["total"] == 0
    paths = _get(client, "/openapi.json").json()["paths"]
    assert "/v1/clients/{client}/job-runs" in paths and "/v1/clients/{client}/job-runs/{run_id}" in paths


def test_a_run_page_shows_the_batches_it_made_or_resumed_with_their_outputs_and_how_to_settle_them(clients):
    client, _ = _client(clients)
    failed = _get(client, "/v1/clients/acme/job-runs?q=LOAD&since=2000-01-01").json()["runs"]
    assert [run["job"] for run in failed] == ["orders_load"]                          # part of the name, any case
    run = _get(client, "/v1/clients/acme/job-runs/%s?job=orders_load" % failed[0]["run_id"]).json()
    batch_id = run["commands"][0].split()[-1]
    assert run["totals"]["statuses"] == {"failed": 1} and run["totals"]["batches"] == 1
    assert run["commands"] == ['streamwright state retry --url "$STATE_URL" %s' % batch_id,
                               'streamwright state ack --url "$STATE_URL" %s --note "..."' % failed[0]["run_id"]]
    (clients.parent / "lake" / "orders_load.csv").unlink()        # the next run retries it, then its own batch fails
    assert run_job(_job(clients.parent, "orders_load", rows=True), input_rows=[{"gclid": "secret-gclid"}],
                   failed_job_policy="retry").exit_code == 1
    retried = _get(client, "/v1/clients/acme/job-runs?job=orders_load&since=2000-01-01").json()["runs"][0]["run_id"]
    page = _get(client, "/v1/clients/acme/job-runs/%s/batches" % retried).json()
    made = page["batches"][0]["job_id"]                                # the run's own batch, newest first
    assert [(batch["job_id"], batch["status"], batch["resumed"]) for batch in page["batches"]] == [
        (made, "failed", False), (batch_id, "completed", True)] and page["total"] == 2 and made != batch_id
    assert page["batches"][0]["scope"] == "customer:1000000001" and page["counts"] == {"completed": 1, "failed": 1}
    resumed = _get(client, "/v1/clients/acme/batches/%s?job=orders_load" % batch_id).json()
    assert (resumed["request_id"], resumed["resumed_by"]) == (failed[0]["run_id"], retried)   # made, then resumed
    only = _get(client, "/v1/clients/acme/job-runs/%s/batches?status=completed" % retried).json()
    assert [batch["job_id"] for batch in only["batches"]] == [batch_id] and only["total"] == 1
    again = _get(client, "/v1/clients/acme/job-runs/%s" % retried).json()
    assert again["outputs"] == [{"name": "out", "rows": 1, "files": 1, "outbox": {}}]
    assert again["commands"] == ['streamwright state retry --url "$STATE_URL" %s' % made,
                                 'streamwright state ack --url "$STATE_URL" %s --note "..."' % retried]
    assert again["totals"]["rows_written"] == 1 and again["totals"]["batches"] == 2
    rows = _get(client, "/v1/clients/acme/job-runs/%s/rows" % retried).json()
    assert rows["rows"] == [] and rows["rejections"] == [] and rows["job"] == "orders_load"
    assert _get(client, "/v1/clients/acme/job-runs/%s/batches?status=done" % retried).status_code == 400
    assert _get(client, "/v1/clients/acme/job-runs/sw_none/rows").status_code == 404
    job = _get(client, "/v1/clients/acme/jobs/orders_load?since=2000-01-01").json()
    assert job["runs"]["statuses"] == {"failed": 2} and job["runs"]["success_rate"] == 0.0
    assert job["runs"]["median_ms"] is not None and len(job["recent_runs"]) == 2
    assert [(scope["scope"], scope["health"]) for scope in job["scopes"]] == [("customer:1000000001", "failed")]
    assert job["totals"]["statuses"] == {"completed": 1, "failed": 1} and job["outputs"][0]["name"] == "out"
    assert "secret-gclid" not in json.dumps([run, again, rows, job])                 # no row values
    empty = _get(client, "/v1/clients/acme/jobs/orders_load").json()                 # any time by default
    assert empty["runs"]["total"] == 2


def test_a_store_without_the_run_history_yet_is_pending_migrations_not_unreachable(clients):
    connection = sqlite3.connect(clients.parent / "state.db")
    connection.executescript("DROP TABLE sw_run_failures; DROP TABLE sw_runs;")       # a store of an earlier release
    connection.close()
    client, _ = _client(clients)
    runs = _get(client, "/v1/clients/acme/job-runs?since=2000-01-01").json()
    assert (runs["total"], runs["errors"]) == (0, {"main": "migrations-pending"})
    job = _get(client, "/v1/clients/acme/jobs/orders_load").json()
    assert job["errors"] == {"main": "migrations-pending"} and job["scopes"][0]["health"] == "failed"
    assert job["runs"]["total"] == 0 and job["totals"]["statuses"] == {"failed": 1}        # its batches still show
    assert _get(client, "/v1/clients/acme/job-runs/sw_1?store=main").status_code == 404
    overview = _get(client, "/v1/clients/acme/overview").json()
    assert overview["stores"][0]["reachable"] and overview["stores"][0]["migrations_pending"]


def test_a_batch_shows_its_story_without_row_values(clients):
    client, _ = _client(clients)
    job_id = _get(client, "/v1/clients/acme/jobs").json()["jobs"][0]["last"]["job_id"]
    batch = _get(client, "/v1/clients/acme/batches/%s" % job_id).json()
    assert batch["job"] == "orders_load" and batch["status"] == "failed" and batch["manifest"]["input"]["rows"] == 1
    assert "secret-gclid" not in json.dumps(batch)                       # the pinned input rows are never shown
    listed = _get(client, "/v1/clients/acme/jobs/orders_load/batches?status=failed&limit=5").json()
    assert [b["job_id"] for b in listed["batches"]] == [job_id]
    by_scope = "/v1/clients/acme/jobs/orders_load/batches?scope=%s"   # the batch page's list; scope= : unscoped
    assert [b["job_id"] for b in _get(client, by_scope % batch["scope"]).json()["batches"]] == [job_id]
    assert _get(client, by_scope % ("x" if batch["scope"] == "" else "")).json()["batches"] == []
    assert _get(client, "/v1/clients/acme/batches/nope").status_code == 404
    assert _get(client, "/v1/clients/acme/jobs/orders_load/batches?status=weird").status_code == 400
    assert _get(client, "/v1/clients/acme/batches/%s?store=other" % job_id).status_code == 404


def test_a_database_no_run_has_created_yet_is_empty_not_down(clients):
    client, _ = _client(clients)
    overview = _get(client, "/v1/clients/globex/overview").json()             # sqlite:///missing.db: not there
    assert overview["stores"] == [{"name": "main", "reachable": False, "error": "not-created",
                                   "migrations_pending": []}]
    assert overview["counts"]["attention"] == 0 and overview["counts"]["jobs"] == 0     # nothing for a person
    assert not (clients.parent / "clients" / "missing.db").exists()             # and reading it made no file


def test_a_store_that_fails_is_read_once_a_request_and_once_more_with_secrets_looked_up_after_a_while(clients):
    console, calls, now = load_console(str(clients), environ=_environ()), [], [0.0]

    class Down:
        def __getattr__(self, name):
            def read(*args, **kwargs):
                calls.append(name)
                raise OSError("connection timed out")
            return read

    stores = ClientStores(console, environ={}, clock=lambda: now[0], opener=lambda s: Down())
    client = testclient.TestClient(app.create_app(console, stores))
    overview = _get(client, "/v1/clients/acme/overview").json()
    assert overview["counts"]["attention"] == 1                                       # a store down needs a person
    assert overview["stores"][0]["error"] == "unreachable"
    assert len(calls) == 1                       # not once per read, nor its secrets looked up again at once
    now[0] = ERROR_SECONDS
    _get(client, "/v1/clients/acme/overview")
    assert len(calls) == 3                       # a while later: read, then once more with fresh secrets
    batch = _get(client, "/v1/clients/acme/batches/orders_load-1")
    assert (batch.status_code, batch.json()["code"]) == (503, "unreachable")        # not "no such batch"


def test_a_store_that_could_not_be_opened_is_tried_again_after_a_short_while(clients):
    console, now, opened = load_console(str(clients), environ=_environ()), [0.0], []

    def opener(spec):
        opened.append(spec)
        raise ValueError("throttled")

    stores = ClientStores(console, environ={}, clock=lambda: now[0], opener=opener)
    assert stores.get("acme").errors == {"main": "unreachable"}
    now[0] = 29
    stores.get("acme")
    now[0] = 31                                  # 30 seconds, not cache.ttl (10 minutes)
    stores.get("acme")
    assert len(opened) == 2


def test_api_key_ids_grant_only_that_key(clients):
    data = yaml.safe_load(clients.read_text())
    data["auth"]["jwt"] = {"issuer": "https://idp.example.com", "audience": "sw", "jwks_url": "https://idp/jwks"}
    data["clients"]["acme"]["principals"] = ["ops", "admins"]
    clients.write_text(yaml.safe_dump(data))
    console = load_console(str(clients), environ=_environ())
    acme = console.clients["acme"]
    assert may_pick(console, Principal("key", "ops"), acme)
    assert may_pick(console, Principal("jwt", "someone", {"groups": ["admins"]}), acme)
    assert not may_pick(console, Principal("jwt", "ops"), acme)                  # a subject named like a key
    assert not may_pick(console, Principal("jwt", "someone", {"groups": ["ops"]}), acme)
    assert not may_pick(console, Principal("key", "admins"), acme)               # not a key id


def test_held_rows_belong_to_their_scope_and_their_batch(clients, tmp_path):
    store = open_sqlite(str(tmp_path / "scopes.db"))
    store.initialize()

    def batch(lease, batch_id, scope, *, in_flight=False, end=None):
        store.record_batch(lease, batch_id, "received", {}, scope=scope,
                           batch_sequence=store.next_batch_sequence(lease, scope))
        store.record_batch(lease, batch_id, "processing", {})
        store.commit_batch(lease, batch_id, {}, {"rows": ("topic", [{"n": 1}])})
        if in_flight:
            store.mark_events_in_flight(lease, batch_id, "rows", [0])
        for status in end or ():
            store.record_batch(lease, batch_id, status, {}, error="boom" if status == "failed" else None)

    running = store.acquire_lease("upload", "w-a", 300, tokens=["scope:a"])
    store.record_batch(running, "a1", "received", {}, scope="a", batch_sequence=1)    # under way, lease held
    account = store.acquire_lease("upload", "w-d", 300, tokens=["scope:acct:1"])
    store.record_batch(account, "d1", "received", {}, scope="acct:1:feed:x",       # under way, its account's lease
                       batch_sequence=store.next_batch_sequence(account, "acct:1:feed:x"))
    crashed = store.acquire_lease("upload", "w-b", 300, tokens=["scope:b"])
    batch(crashed, "b1", "b", in_flight=True)                                         # crashed while sending
    store.release_lease(crashed)
    old = store.acquire_lease("upload", "w-c", 300, tokens=["scope:c"])
    batch(old, "c1", "c", in_flight=True, end=["failed", "abandoned"])                # its rows are moot
    batch(old, "c2", "c", end=["acked", "completed"])
    batch(old, "c3", "c", in_flight=True, end=["failed"])
    batch(old, "c4", "c", end=["acked", "completed"])
    store.release_lease(old)
    console = load_console(str(clients), environ=_environ())
    opened = ClientStores(console, environ={}, opener=lambda spec: store).get("acme")
    health = {job["scope"]: (job["health"], job["held_batch"]) for job in reads.jobs(opened)[0]["jobs"]}
    assert health == {"a": ("running", None), "acct:1:feed:x": ("running", None), "b": ("held", "b1"),
                      "c": ("held", "c3")}
    held = [item for item in overview.attention(opened)[0]["items"] if item["kind"] == "held"]
    assert {item["scope"]: item["commands"][0].split()[-1] for item in held} == {"b": "b1", "c": "c3"}


def test_a_completed_batch_with_rejected_rows_is_rejected_not_ok(clients, tmp_path):
    store = open_sqlite(str(tmp_path / "rejected.db"))
    store.initialize()
    lease = store.acquire_lease("upload", "w", 300, tokens=["scope:a", "scope:b", "scope:c", "scope:d", "scope:e"])
    old, known, other = {"tag": "too_old", "then": "ignore"}, {"tag": "too_old", "then": "ignore"}, None
    for batch_id, scope, outcomes in (("a1", "a", ["failed", "failed", "failed"]), ("b1", "b", ["failed"] * 3),
                                      ("b2", "b", ["applied"] * 3), ("c1", "c", ["applied", "applied"]),
                                      ("d1", "d", ["applied", old, known]), ("e1", "e", [old, other, "applied"])):
        store.record_batch(lease, batch_id, "received", {}, scope=scope,
                           batch_sequence=store.next_batch_sequence(lease, scope))
        store.record_batch(lease, batch_id, "processing", {})
        store.commit_batch(lease, batch_id, {}, {"rows": ("topic", [{"n": n} for n in range(3)])})
        store.record_event_outcomes(lease, batch_id, "rows", [            # a mapping: the rule's tag and then
            (n, "failed" if isinstance(status, dict) or status in ("failed", None) else status,
             status if isinstance(status, dict) else None, "REJECTED", "no") for n, status in enumerate(outcomes)])
        if scope == "c":                                    # an unknown outcome the operator skipped: not a rejection
            store.mark_events_in_flight(lease, batch_id, "rows", [2])
            store.settle_in_flight_events(lease, batch_id, "rows", resend=False)
        for status in ("acked", "completed"):                # on_row_error: continue: the batch completes
            store.record_batch(lease, batch_id, status, {})
    store.release_lease(lease)
    console = load_console(str(clients), environ=_environ())
    opened = ClientStores(console, environ={}, opener=lambda spec: store).get("acme")
    body = reads.jobs(opened)[0]
    assert {job["scope"]: (job["health"], job["rejected_rows"]) for job in body["jobs"]} == {
        "a": ("rejected", 3), "b": ("ok", 0), "c": ("ok", 0), "d": ("ok", 0), "e": ("rejected", 1)}
    assert body["counts"] == dict(dict.fromkeys(reads.HEALTHS, 0), rejected=2, ok=3)
    rejected = reads.jobs(opened, health="rejected", sort="job")[0]["jobs"]
    assert [(job["scope"], job["issue"]) for job in rejected] == [
        ("a", "3 of 3 row(s) rejected (3 unclassified)"),
        ("e", "1 of 3 row(s) rejected (1 unclassified); 1 ignored (1 too_old)")]
    assert {job["scope"]: job["issue"] for job in body["jobs"]}["d"] == "2 ignored (2 too_old)"   # ok, known errors
    items = overview.attention(opened)[0]["items"]
    assert sorted((item["kind"], item["scope"], item["commands"][0].split()[-1]) for item in items) == [
        ("rejected", "a", "a1"), ("rejected", "e", "e1")]


def test_jobs_are_filtered_sorted_and_paged_by_the_server(clients):
    client, _ = _client(clients)
    jobs = "/v1/clients/acme/jobs"

    def listed(query):
        body = _get(client, jobs + query).json()
        return [job["job"] for job in body["jobs"]], body["total"], body["counts"]

    none = dict.fromkeys(reads.HEALTHS, 0)
    assert listed("?limit=1") == (["orders_load"], 2, dict(none, failed=1, ok=1))  # newest
    assert listed("?limit=1&offset=1")[0] == ["orders_export"]
    assert listed("?health=ok") == (["orders_export"], 1, dict(none, failed=1, ok=1))
    assert listed("?q=LOAD")[1:] == (1, dict(none, failed=1))   # counts follow the text
    assert listed("?filter=job:contains:LOAD")[1:] == (1, dict(none, failed=1))          # and the filters
    assert listed("?filter=job:starts_with:orders&filter=job:not_equals:ORDERS_LOAD")[0] == ["orders_export"]
    assert listed("?filter=store:equals:main")[1] == 2 and listed("?filter=store:contains:eu")[1] == 0
    assert listed("?sort=job")[0] == ["orders_export", "orders_load"]
    assert listed("?sort=last&order=asc")[0] == ["orders_export", "orders_load"]
    assert listed("?since=2000-01-01&until=2999-12-31")[1] == 2
    assert listed("?until=2000-01-01")[1] == 0 and listed("?since=2999-01-01T00:00:00Z")[1] == 0
    outside = {query: _get(client, jobs + query).json()["outside"] for query in ("", "?until=2000-01-01",
                                                                                 "?until=2000-01-01&q=load")}
    assert outside == {"": 0, "?until=2000-01-01": 2, "?until=2000-01-01&q=load": 1}   # the text still narrows it


@pytest.mark.parametrize("query", ["since=yesterday", "until=2026-13-01", "since=2026-01-02&until=2026-01-01",
                                   "sort=name", "order=up", "offset=-1", "health=bad", "filter=job",
                                   "filter=job:like:x", "filter=caller:equals:x", "filter=job:contains:",
                                   "&".join(["filter=job:contains:x"] * 11), "health=ok&health=ok"])
def test_a_bad_page_or_filter_is_refused(clients, query):
    client, _ = _client(clients)
    response = _get(client, "/v1/clients/acme/jobs?" + query)
    assert response.status_code == 400 and response.json()["code"] == "bad-query"


def test_an_acknowledged_problem_leaves_needs_attention_and_keeps_its_health(clients):
    store = open_sqlite(str(clients.parent / "state.db"))
    client, _ = _client(clients)
    job_id = _get(client, "/v1/clients/acme/jobs?health=failed").json()["jobs"][0]["last"]["job_id"]
    store.ack("orders_load", [(job_id, "rejected", "customer:1000000001")], note="old", acked_by="ops@host")
    assert _get(client, "/v1/clients/acme/attention").json()["total"] == 1    # not the problem it acknowledged
    store.ack("orders_load", [(job_id, "failed", "customer:1000000001")], note="known", acked_by="ops@host")
    counts = _get(client, "/v1/clients/acme/overview").json()["counts"]
    assert (counts["failed"], counts["attention"], counts["acknowledged"]["failed"]) == (1, 0, 1)
    needed = _get(client, "/v1/clients/acme/attention").json()
    assert (needed["items"], needed["needs_attention"], needed["acknowledged"]) == ([], 0, 1)
    acked = _get(client, "/v1/clients/acme/attention?acked=yes").json()["items"]
    assert [(item["job_id"], item["ack"]["by"], item["ack"]["note"]) for item in acked] == [(job_id, "ops@host",
                                                                                             "known")]
    assert acked[0]["commands"] == ['streamwright state unack --url "$STATE_URL" %s' % job_id]
    row = _get(client, "/v1/clients/acme/jobs?health=failed").json()["jobs"][0]
    assert row["health"] == "failed" and row["ack"]["note"] == "known"           # its health stays
    batch = _get(client, "/v1/clients/acme/batches/%s" % job_id).json()
    assert (batch["problem"], batch["ack"]["by"]) == ("failed", "ops@host") and batch["commands"] == [
        'streamwright state %s --url "$STATE_URL" %s' % (action, job_id) for action in ("retry", "abandon", "unack")]
    assert _get(client, "/v1/clients/acme/attention?acked=all").json()["total"] == 1


def test_attention_is_filtered_counted_and_paged_by_the_server(clients):
    store, now = open_sqlite(str(clients.parent / "state.db")), datetime.datetime.now(datetime.UTC)
    for seconds, run_id in ((10, "sw_1"), (0, "sw_2")):
        started = now - datetime.timedelta(seconds=seconds)
        store.record_run("feeds", run_id, {"started_at": started, "finished_at": started, "status": "failed",
                                           "unbatched_failures": 1, "error": "lookup 'accounts': cannot connect"})
    client, _ = _client(clients)

    def listed(query):
        body = _get(client, "/v1/clients/acme/attention" + query).json()
        return [item["kind"] for item in body["items"]], body["total"], body["counts"]

    counts = {"failed": 1, "held": 0, "rejected": 0, "run": 1, "other": 0}     # feeds' latest run, sw_2
    assert listed("") == (["failed", "run"], 2, counts)
    assert listed("?kind=run") == (["run"], 1, counts) and listed("?limit=1&offset=1")[0] == ["run"]
    assert listed("?filter=scope:contains:1000000001") == (["failed"], 1, dict(counts, run=0))
    assert listed("?filter=error:contains:CANNOT%20CONNECT")[0] == ["run"]        # its detail, any case
    assert listed("?filter=store:equals:other")[1] == 0 and listed("?since=2999-01-01")[1] == 0
    store.ack("feeds", [("sw_2", "run", "")], note=None, acked_by="ops@host")
    body = _get(client, "/v1/clients/acme/attention").json()
    assert (body["total"], body["needs_attention"], body["acknowledged"]) == (1, 1, 1)
    for query in ("kind=batch", "acked=maybe", "filter=caller:equals:x", "kind=run&kind=run"):
        response = _get(client, "/v1/clients/acme/attention?" + query)
        assert response.status_code == 400 and response.json()["code"] == "bad-query"


def test_an_abandoned_batch_that_still_claims_its_job_key_suggests_forget_key(clients, tmp_path):
    store = open_sqlite(str(tmp_path / "keys.db"))
    store.initialize()
    lease = store.acquire_lease("feeds", "w", 300, tokens=["scope:f 1", "scope:f2"])
    for batch_id, scope in (("f1-1", "f 1"), ("f2-1", "f2")):
        store.record_batch(lease, batch_id, "processing", {}, scope=scope, job_key="k-" + scope.replace(" ", ""),
                           batch_sequence=store.next_batch_sequence(lease, scope))
        store.commit_batch(lease, batch_id, {}, {"rows": ("topic", [{"n": 1}])})
        if scope == "f 1":
            store.mark_events_sent(lease, batch_id, "rows", [0])      # it sent something: its key stays
        store.record_batch(lease, batch_id, "abandoned", {})          # f2 sent nothing: its key went by itself
    store.release_lease(lease)
    opened = ClientStores(load_console(str(clients), environ=_environ()), environ={},
                          opener=lambda spec: store).get("acme")
    body = overview.attention(opened)[0]
    assert {item["scope"]: (item["status"], item["commands"]) for item in body["items"]} == {
        "f 1": ("abandoned", ['streamwright state forget-key --url "$STATE_URL" --job feeds --scope \'f 1\' k-f1',
                              'streamwright state ack --url "$STATE_URL" f1-1 --note "..."']),
        "f2": ("abandoned", ['streamwright state ack --url "$STATE_URL" f2-1 --note "..."'])}
    assert body["jobs"] == [{"store": "main", "job": "feeds", "items": 2,
                             "command": 'streamwright state ack --url "$STATE_URL" --job feeds --note "..."'}]


def test_jobs_are_listed_once_each_with_their_scopes_runs_and_rows(clients):
    store, now = open_sqlite(str(clients.parent / "state.db")), datetime.datetime.now(datetime.UTC)
    store.record_run("feeds", "sw_1", {"started_at": now, "finished_at": now, "status": "failed",
                                       "unbatched_failures": 1})                   # a job with runs alone
    client, _ = _client(clients)
    summaries = "/v1/clients/acme/job-summaries"

    def listed(query):
        body = _get(client, summaries + query).json()
        return [job["job"] for job in body["jobs"]], body["total"], body["counts"]

    none = dict.fromkeys(reads.HEALTHS, 0)
    assert listed("") == (["feeds", "orders_load", "orders_export"], 3, dict(none, failed=2, ok=1))   # worst, newest
    jobs = {job["job"]: job for job in _get(client, summaries).json()["jobs"]}
    assert (jobs["orders_export"]["scopes"], jobs["orders_export"]["rows"]["written"]) == ({"ok": 1}, 1)
    assert jobs["orders_export"]["last_run"]["status"] == "succeeded" and jobs["orders_export"]["stores"] == ["main"]
    assert jobs["orders_load"]["runs"] == {"total": 1, "statuses": {"failed": 1}}
    assert (jobs["feeds"]["scopes"], jobs["feeds"]["last_run"]["run_id"]) == ({}, "sw_1")   # failed: its last run
    assert listed("?health=ok")[0] == ["orders_export"] and listed("?job=feeds")[1] == 1
    assert listed("?filter=job:contains:orders&sort=job")[0] == ["orders_export", "orders_load"]
    assert listed("?filter=store:equals:other")[1] == 0
    later = _get(client, summaries + "?since=2999-01-01").json()
    assert (later["jobs"], later["total"], later["counts"], later["outside"]) == ([], 0, none, 3)   # none ran then
    hour = (now - datetime.timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    recent = _get(client, summaries + "?since=" + hour).json()     # feeds by its run alone, the others by run and batch
    assert ([job["job"] for job in recent["jobs"]], recent["outside"]) == (["feeds", "orders_load", "orders_export"], 0)
    assert _get(client, summaries).json()["outside"] == 0                                  # no period: every job
    job_id = _get(client, "/v1/clients/acme/jobs?health=failed").json()["jobs"][0]["last"]["job_id"]
    store.ack("orders_load", [(job_id, "failed", "customer:1000000001")], note=None, acked_by="ops@host")
    assert _get(client, summaries + "?job=orders_load").json()["jobs"][0]["acknowledged"] == 1
    assert _get(client, summaries + "?sort=name").status_code == 400
    assert "/v1/clients/{client}/job-summaries" in _get(client, "/openapi.json").json()["paths"]


def test_serve_runs_and_leases_of_a_store(clients):
    store = open_sqlite(str(clients.parent / "state.db"))
    run, _ = store.enqueue_request(job_name="orders.export", principal="key:crm", body_sha256="x", inputs={"a": 1},
                                   request_id="sw_1", payload=[{"gclid": "secret-gclid"}])
    store.claim_request("w", 60)
    store.finish_request(run["run_id"], "w", succeeded=True, result={"status": "ok", "outputs": [], "responses": {
        "rows": {"rows": [{"gclid": "secret-gclid"}], "total": 1, "complete": True, "truncated": False}}})
    client, _ = _client(clients)
    runs = _get(client, "/v1/clients/acme/runs").json()["runs"]
    assert [(r["job"], r["caller"], r["status"]) for r in runs] == [("orders.export", "key:crm", "succeeded")]
    assert runs[0]["result"]["responses"] == {"rows": {"total": 1, "complete": True, "truncated": False,
                                                       "expired": None}}
    assert "secret-gclid" not in json.dumps(runs)
    paged = _get(client, "/v1/clients/acme/runs?offset=1&since=2000-01-01").json()
    assert (paged["runs"], paged["total"]) == ([], 1)
    store.enqueue_request(job_name="audiences.sync", principal="key:ops", body_sha256="y", inputs={}, request_id="sw_2")

    def listed(query):
        return [(run["job"], run["caller"]) for run in _get(client, "/v1/clients/acme/runs" + query).json()["runs"]]

    assert listed("") == [("audiences.sync", "key:ops"), ("orders.export", "key:crm")]           # newest first
    assert listed("?sort=job") == [("audiences.sync", "key:ops"), ("orders.export", "key:crm")]
    assert listed("?sort=caller&order=desc") == [("audiences.sync", "key:ops"), ("orders.export", "key:crm")]
    assert listed("?sort=queued&order=asc&limit=1") == [("orders.export", "key:crm")]
    assert _get(client, "/v1/clients/acme/runs?sort=inputs").status_code == 400
    assert listed("?filter=caller:equals:KEY:OPS") == [("audiences.sync", "key:ops")]       # a value may hold ':'
    assert listed("?filter=job:not_contains:sync&filter=store:equals:main") == [("orders.export", "key:crm")]
    assert _get(client, "/v1/clients/acme/runs?until=2000-01-01").json()["total"] == 0
    for job, owner in (("orders_export", "run-of-orders_export"), ("orders_load", "sw_load/etl-1:42:ab")):
        store.acquire_lease(job, owner, 300)                          # held by runs under way (run_owner's form)
    leases = _get(client, "/v1/clients/acme/leases").json()["leases"]
    assert {lease["job"]: lease["holder_run"] for lease in leases} == {"orders_export": None, "orders_load": "sw_load"}
    filtered = _get(client, "/v1/clients/acme/leases?filter=job:ends:x")
    assert filtered.status_code == 400 and "OP one of" in filtered.json()["message"]
    picked = _get(client, "/v1/clients/acme/leases?filter=job:contains:EXPORT&filter=store:equals:main").json()
    assert [lease["job"] for lease in picked["leases"]] == ["orders_export"]
    assert _get(client, "/v1/clients/acme/leases?filter=store:equals:eu").json()["leases"] == []


def test_the_page_is_static_and_locked_down(clients):
    client, _ = _client(clients)
    page = client.get("/")
    assert page.status_code == 200 and "script-src 'self'" in page.headers["content-security-policy"]
    assert '<script type="module" src="/static/app.js">' in page.text
    assert client.get("/static/app.js").headers["content-type"].startswith("text/javascript")
    assert '<link rel="icon" type="image/svg+xml" href="/static/favicon.svg">' in page.text
    favicon = client.get("/static/favicon.png")                # binary, served as it is
    assert favicon.headers["content-type"] == "image/png" and favicon.content.startswith(b"\x89PNG")
    assert client.get("/static/streamwright-logo-dark.svg").headers["content-type"].startswith("image/svg+xml")
    assert client.get("/static/../config.py").status_code == 404
    assert client.get("/v1/config").json() == {"auth": True, "login": None}  # the logs link only once signed in
    assert _get(client, "/v1/clients").json()["logs_link"] == "https://logs.example.com/?q={request_id}"
    assert client.get("/openapi.json").status_code == 401
    document = _get(client, "/openapi.json").json()
    assert document["security"] == [{"bearer": []}] and "/v1/clients/{client}/batches/{job_id}" in document["paths"]


@pytest.mark.parametrize(("url", "opened"), [
    ("postgresql://ro:p%40ss@db/sw?options=-c%20statement_timeout%3D9",
     "postgresql://ro:p%40ss@db/sw?options=-c%20statement_timeout%3D9&connect_timeout=5"),
    ("postgresql://ro@db/sw?connect_timeout=2", "postgresql://ro@db/sw?connect_timeout=2"),   # the URL's own wins
    ("mysql://ro@db/sw", "mysql://ro@db/sw"),
])
def test_a_postgres_store_gets_a_short_connect_timeout(url, opened):
    assert bounded(StateSpec(url=url)).url == opened
