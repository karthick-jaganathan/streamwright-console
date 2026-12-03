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
"""A run's own log file in the console (store logs.dir, client log_principals): a page at a time, and the file."""

import datetime
import gzip
import hashlib
import logging
import os

import pytest
import yaml
from starlette import testclient
from streamwright.core.jobs.duckdb.engine import run_job
from streamwright.core.jobs.state import open_sqlite
from streamwright.core.runtime.logs.run_file import RunLogSettings

from streamwright.console.api import app
from streamwright.console.config.console import ConsoleError, load_console
from streamwright.console.views import attention
from streamwright.console.views.job_runs import LOG_FIELDS
from streamwright.console.views.stores import ClientStores

OPS, TEAM = "sk-console-ops-0123456789", "sk-console-team-0123456789"


def _environ():
    return {"SW_KEY_OPS": hashlib.sha256(OPS.encode()).hexdigest(),
            "SW_KEY_TEAM": hashlib.sha256(TEAM.encode()).hexdigest()}


def _job(tmp_path, name, *, fail=False):
    job = {"kind": "DuckDBJob", "name": name,
           "connections": {"lake": {"provider": "files", "roots": [str(tmp_path / "lake")]}},
           "steps": [{"name": "data", "sql": "SELECT 1 AS id"}],
           "outputs": [{"name": "out", "connection": "lake", "step": "data", "path": "%s.csv" % name,
                        "format": "csv", "mode": "error"}],
           "runtime": {"state": {"sqlite": str(tmp_path / "state.db"), "apply_migrations": True}}}
    if fail:
        (tmp_path / "lake").mkdir(exist_ok=True)
        (tmp_path / "lake" / ("%s.csv" % name)).write_text("taken")    # mode error: the output fails
    return job


@pytest.fixture(autouse=True)
def _info():
    """streamwright's INFO lines reach the handlers, as under a command's LogSetup."""
    logger = logging.getLogger("streamwright")
    level = logger.level
    logger.setLevel(logging.INFO)
    yield
    logger.setLevel(level)


@pytest.fixture
def console_yaml(tmp_path):
    """Two runs that kept their logs in logs/ (one failed), and a console.yaml whose acme store shows them."""
    settings = RunLogSettings(str(tmp_path / "logs"))
    assert run_job(_job(tmp_path, "orders_export"), run_logs=settings).exit_code == 0
    assert run_job(_job(tmp_path, "orders_load", fail=True), run_logs=settings).exit_code == 1
    data = {"kind": "console", "auth": {"api_keys": [{"id": "ops", "sha256_env": "SW_KEY_OPS"},
                                                     {"id": "team", "sha256_env": "SW_KEY_TEAM"}]},
            "clients": {"acme": {"principals": ["ops", "team"], "log_principals": ["ops"],
                                 "stores": {"main": {"state": {"url": "sqlite:///state.db"}, "logs": {"dir": "logs"}},
                                            "eu": {"state": {"url": "sqlite:///state.db"}}}}}}
    path = tmp_path / "console.yaml"
    path.write_text(yaml.safe_dump(data))
    return path


def _client(path):
    console = load_console(str(path), environ=_environ())
    return testclient.TestClient(app.create_app(console, ClientStores(console, environ={}))), console


def _get(client, url, key=OPS):
    return client.get(url, headers={"Authorization": "Bearer %s" % key})


def _runs(tmp_path):
    store = open_sqlite(str(tmp_path / "state.db"))
    return {run["job_name"]: run["run_id"] for run in store.list_runs()}, store


def test_a_runs_log_shows_a_page_at_a_time_to_who_may_read_the_clients_logs(console_yaml, tmp_path):
    client, console = _client(console_yaml)
    runs, _ = _runs(tmp_path)
    assert console.clients["acme"].log_dirs == {"main": str(tmp_path / "logs")}
    listed = {found["id"]: found["logs"] for found in _get(client, "/v1/clients").json()["clients"]}
    assert listed == {"acme": ["main"]} and _get(client, "/v1/clients", TEAM).json()["clients"][0]["logs"] == []
    base = "/v1/clients/acme/job-runs/%s/log?store=main" % runs["orders_load"]
    page = _get(client, base).json()
    log = page["log"]
    assert (page["readable"], log["status"], page["job"], page["run_id"]) == (True, "complete", "orders_load",
                                                                            runs["orders_load"])
    assert len(page["lines"]) == log["line_count"] and log["warning_count"] >= 1 and log["path"].endswith(".log.gz")
    assert page["lines"][0]["message"].startswith("Starting at ") and page["before"] is None
    assert page["lines"][-1]["message"].startswith("Execution time was ") and page["lines"][-3]["message"] == "Failed."
    assert {line["request_id"] for line in page["lines"]} == {runs["orders_load"]}
    warnings = _get(client, base + "&level=warning,error").json()["lines"]
    assert len(warnings) == log["warning_count"] + log["error_count"] and "batch_failed" in warnings[0]["message"]
    assert [line["message"] for line in _get(client, base + "&q=STOPPED").json()["lines"]] == [
        line["message"] for line in warnings if "stopped" in line["message"]]
    later = _get(client, base + "&after=%s" % page["after"]).json()
    assert later["lines"] == [] and later["after"] == page["after"]
    assert _get(client, base, TEAM).json()["code"] == "forbidden"
    assert _get(client, base + "&level=loud").json()["code"] == "bad-query"
    assert _get(client, base + "&before=b0.1&after=b0.1").json()["code"] == "bad-query"
    assert _get(client, base.replace("store=main", "store=eu")).json()["code"] == "logs-not-set"
    assert _get(client, "/v1/clients/acme/job-runs/sw_none/log?store=main").json()["code"] == "no-log"
    download = _get(client, base.replace("/log?", "/log/download?"))
    assert download.status_code == 200 and download.headers["content-type"] == "application/gzip"
    assert download.headers["content-disposition"].startswith('attachment; filename="orders_load.')
    assert gzip.decompress(download.content).decode().count("\n") == len(page["lines"])
    assert download.headers["cache-control"] == "no-store" and download.headers["x-request-id"].startswith("sw_")
    paths = {operation for path in client.get("/openapi.json", headers={"Authorization": "Bearer %s" % OPS}).json()[
        "paths"] if path.endswith(("/log", "/log/download")) for operation in [path]}
    assert len(paths) == 2


def test_a_log_this_host_cannot_open_says_where_it_is_and_a_row_naming_another_file_is_refused(console_yaml,
                                                                                               tmp_path, caplog):
    client, _ = _client(console_yaml)
    runs, store = _runs(tmp_path)
    load, export = (store.get_run_log(job, runs[job]) for job in ("orders_load", "orders_export"))
    os.remove(export["path"])
    gone = _get(client, "/v1/clients/acme/job-runs/%s/log?store=main" % runs["orders_export"]).json()
    assert (gone["readable"], gone["reason"], gone["lines"]) == (False, "missing", [])
    assert gone["log"]["host"] in gone["message"]
    assert _get(client, "/v1/clients/acme/job-runs/%s/log/download?store=main" % runs["orders_export"]).json()[
        "code"] == "log-missing"
    times = {key: datetime.datetime.fromisoformat(export[key].replace("Z", "+00:00")) for key in ("started_at",
                                                                                                "finished_at")}
    store.record_run_log("orders_export", runs["orders_export"], dict(export, path=load["path"], **times))
    with caplog.at_level(logging.WARNING, logger="streamwright.console"):
        refused = _get(client, "/v1/clients/acme/job-runs/%s/log?store=main" % runs["orders_export"]).json()
    assert (refused["readable"], refused["reason"]) == (False, "refused")
    assert any("its log's path is refused" in record.getMessage() for record in caplog.records)


def test_log_principals_are_among_the_principals_and_logs_dir_starts_at_the_declaring_file(console_yaml):
    data = yaml.safe_load(console_yaml.read_text())
    data["clients"]["acme"]["log_principals"] = ["someone-else"]
    console_yaml.write_text(yaml.safe_dump(data))
    with pytest.raises(ConsoleError, match=r"clients.acme.log_principals: 'someone-else' is not one of its principals"):
        load_console(str(console_yaml), environ=_environ())


def test_the_runs_list_and_a_runs_page_show_its_log_where_the_store_and_the_caller_see_logs(console_yaml, tmp_path):
    client, _ = _client(console_yaml)
    runs, store = _runs(tmp_path)
    load = store.get_run_log("orders_load", runs["orders_load"])
    shown = {key: load[key] for key in LOG_FIELDS}
    found = _get(client, "/v1/clients/acme/job-runs").json()["runs"]
    listed = {(run["store"], run["job"]): run["log"] for run in found}
    assert listed[("main", "orders_load")] == shown and listed[("main", "orders_export")]["status"] == "complete"
    assert listed[("eu", "orders_load")] is None                    # the same runs, in a store without logs.dir
    assert all(run["log"] is None for run in _get(client, "/v1/clients/acme/job-runs", TEAM).json()["runs"])
    page = "/v1/clients/acme/job-runs/%s?store=%%s" % runs["orders_load"]
    assert _get(client, page % "main").json()["log"] == shown
    assert _get(client, page % "eu").json()["log"] is None and _get(client, page % "main", TEAM).json()["log"] is None


def test_an_expired_lease_names_the_run_that_held_it():
    lease = {"job_name": "orders_load", "token": None, "expires_at": "2026-01-01T00:00:00Z",
             "owner_id": "sw_held/etl-1:42:ab"}
    (item,) = attention.other_items({"main": [lease]}, [])
    assert (item["kind"], item["holder_run"]) == ("lease", "sw_held")
    assert attention.holder_run("etl-1:42:ab") is None and attention.holder_run(None) is None
