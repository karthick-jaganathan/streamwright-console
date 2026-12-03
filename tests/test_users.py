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
"""The console's own tables in its database (sw_console_users, sw_console_migrations) and `streamwright console migrate
| users`: a family of their own, so a client's state database holds none of them and the console's no job table."""

import io
import sqlite3
import sys

import pytest
import yaml
from streamwright.core.cli import main
from streamwright.core.jobs.state import MigrationsPendingError, open_sqlite, open_url

from streamwright.console.auth import passwords
from streamwright.console.db.users import ConsoleStore


@pytest.fixture(params=["sqlite", "postgres", "mysql"])
def url(request, tmp_path):
    if request.param == "sqlite":
        return "sqlite:///%s" % (tmp_path / "admin.db")
    return request.getfixturevalue("pg_url" if request.param == "postgres" else "mysql_url")


def test_the_console_tables_hold_its_users_apart_from_job_state(url):
    store = open_url(url).as_family(ConsoleStore)
    with pytest.raises(MigrationsPendingError, match="streamwright console migrate"):
        store.prepare(migrate=False)
    assert [record["name"] for record in store.migrations().apply()] == ["0001_console_users"]
    assert store.check_schema() and open_url(url).migrations().pending() == ["0001_initial_schema"]   # no job table
    assert store.add_user("alice", "Alice Smith", "scrypt$1") and not store.add_user("alice", "Someone", "scrypt$2")
    assert store.add_user("bob", "Bob Lee", "scrypt$3")
    found = store.get_user("alice")
    assert (found["name"], found["password_hash"]) == ("Alice Smith", "scrypt$1") and found["created_at"]
    assert store.set_password("alice", "scrypt$4") and not store.set_password("nobody", "scrypt$5")
    assert store.get_user("alice")["password_hash"] == "scrypt$4" and store.get_user("nobody") is None
    assert [(user["user_id"], user["name"]) for user in store.list_users()] == [("alice", "Alice Smith"),
                                                                                ("bob", "Bob Lee")]
    assert "password_hash" not in store.list_users()[0]
    assert store.remove_user("bob") and not store.remove_user("bob") and len(store.list_users()) == 1


def test_a_client_state_database_has_no_console_table(tmp_path):
    open_sqlite(str(tmp_path / "state.db")).initialize()
    with sqlite3.connect(tmp_path / "state.db") as conn:
        names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert names and not {name for name in names if name.startswith("sw_console")}


def test_console_migrate_and_users_look_after_the_console_database(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(passwords, "N", 2 ** 12)
    (tmp_path / "console.yaml").write_text(yaml.safe_dump({"kind": "console", "auth": {
        "login": {"users": {"url": "sqlite:///admin.db"}, "session_secret_env": "SW_SESSION"}},
        "clients": {"acme": {"principals": ["alice"], "stores": {"main": {"state": {"url": "sqlite:///s.db"}}}}}}))
    yaml_path = str(tmp_path / "console.yaml")

    def console(*args, password=""):                               # not a terminal: the password is stdin's line
        monkeypatch.setattr(sys, "stdin", io.StringIO(password + "\n"))
        return main(["console", *args])

    assert console("users", "list", yaml_path) == 2
    assert "`streamwright console migrate` creates it" in capsys.readouterr().err
    assert console("migrate", yaml_path) == 0 and "Applied migration 0001_console_users" in capsys.readouterr().out
    assert console("migrate", "--url", "sqlite:///%s" % (tmp_path / "admin.db")) == 0
    assert "up to date" in capsys.readouterr().out
    good = "correct horse battery"
    assert console("users", "add", "alice", "--name", " Alice  Smith ", yaml_path, password=good) == 0
    assert capsys.readouterr().out == "added alice (Alice Smith): they sign in on the console's login page\n"
    assert console("users", "add", "alice", "--name", "Alice", yaml_path, password=good) == 1
    assert console("users", "add", "bob", "--name", "Bob", yaml_path, password="too short") == 2
    assert console("users", "add", "bob smith", "--name", "Bob", yaml_path) == 2
    assert "at least 12 characters" in capsys.readouterr().err
    assert console("users", "list", yaml_path) == 0
    assert capsys.readouterr().out.splitlines()[1].split()[:3] == ["alice", "Alice", "Smith"]
    assert console("users", "password", "alice", yaml_path, password="another good password") == 0
    hashed = open_url("sqlite:///%s" % (tmp_path / "admin.db")).as_family(ConsoleStore).get_user("alice")
    assert passwords.check_password("another good password", hashed["password_hash"])
    assert console("users", "remove", "alice", yaml_path) == 0 and console("users", "remove", "alice", yaml_path) == 1
    assert "no user alice in" in capsys.readouterr().err
    assert console("migrate", "--url", "duckdb:///admin.duckdb") == 2
    assert "one writer at a time" in capsys.readouterr().err


def test_serving_reads_the_options_after_the_file(tmp_path, capsys):
    (tmp_path / "console.yaml").write_text("kind: console\nbind: 0.0.0.0:8090\nclients: {}\n")
    assert main(["console", str(tmp_path / "console.yaml"), "--log-format", "json"]) == 2
    assert '"event": "console_invalid"' in capsys.readouterr().err        # a JSON log line: the option was read
