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
"""
`streamwright console migrate | users`: the console's own tables (streamwright.console.db.tables) in its database,
named by --url as `streamwright state` names a state database (or read from console.yaml's auth.login.users): create
or upgrade them, and look after the console users. A password is asked twice on a terminal, else read from the first
line of stdin; only its scrypt hash is stored.
"""

import argparse
import getpass
import json
import os
import sys

from streamwright.core.cli.help_format import DescriptionFormatter
from streamwright.core.http_service.config_files import read_yaml
from streamwright.core.http_service.state import StateSpec
from streamwright.core.http_service.state_store import open_state
from streamwright.core.jobs.state.protocol import StateError
from streamwright.core.jobs.state.url import StateDatabaseMissingError

from streamwright.console.auth.passwords import hash_password, password_problem
from streamwright.console.config.console import CONSOLE_FIELD, ConsoleError
from streamwright.console.config.login import users_spec
from streamwright.console.db.users import USER_ID, ConsoleStore

__all__ = ["cmd_migrate", "cmd_users"]

SUCCESS, FAILURE, INVALID_INPUT = 0, 1, 2
_MAX_NAME = 100
_URL = ("the console's database, as a user that may change its tables: sqlite:///PATH (relative to where you run the "
        "command), postgresql://...?schema=NAME or mysql://...")
_WHERE = ("instead of --url: the database console.yaml's auth.login.users names (its secrets from "
          "STREAMWRIGHT_SECRET_<NAME>), when the console's own user may change its tables (a SQLite file, say)")


def _where(parser):
    parser.add_argument("--url", metavar="URL", help=_URL)
    parser.add_argument("console_yaml", nargs="?", metavar="CONSOLE_YAML", help=_WHERE)


def _parser(what):
    parser = argparse.ArgumentParser(prog="streamwright console %s" % what, formatter_class=DescriptionFormatter)
    if what == "migrate":
        parser.description = ("Create the console's tables (sw_console_users, sw_console_migrations), or upgrade them, "
                              "in its database: idempotent, and concurrent runs wait for one another.\n\n"
                              "  streamwright console migrate --url \"postgresql://admin@admin-db/admin?schema=console\"\n"
                              "  streamwright console migrate --url sqlite:///console-users.db")
        _where(parser)
        return parser
    parser.description = ("The console users: the people who sign in on its login page with a name and password. A "
                          "user's id is what console.yaml's principals and ack_principals list. A new password, or "
                          "removing a user, ends their sessions within a minute.\n\n"
                          "  streamwright console users add alice --name \"Alice Smith\" --url sqlite:///console-users.db\n"
                          "  streamwright console users list --url sqlite:///console-users.db")
    actions = parser.add_subparsers(dest="action", required=True, metavar="ACTION")
    listing = actions.add_parser("list", help="the users: id, name, when added and last changed")
    _where(listing)
    listing.add_argument("--json", action="store_true", help="one JSON object per user instead of a table")
    adding = actions.add_parser("add", help="add a user: asks their password")
    adding.add_argument("user", metavar="USER", help="what they sign in with: 1-64 letters, digits and . _ @ -")
    adding.add_argument("--name", required=True, metavar="NAME", help="their name, as the console shows it")
    _where(adding)
    for action, text in (("password", "set a user's password: their sessions end"),
                         ("remove", "remove a user: their sessions end")):
        found = actions.add_parser(action, help=text)
        found.add_argument("user", metavar="USER", help="the user")
        _where(found)
    return parser


def _say(what, text):
    sys.stderr.write("streamwright console %s: %s\n" % (what, text))


def _spec(args, what):
    """The StateSpec of the console's database (--url, else CONSOLE_YAML's auth.login.users), or None after saying
    why."""
    if args.url:
        if args.url.startswith("duckdb:"):
            _say(what, "--url: a DuckDB file has one writer at a time (a job's): keep the users in SQLite or a "
                       "database server")
            return None
        return StateSpec(url=args.url)
    if not args.console_yaml:
        _say(what, "give --url (the console's database), or CONSOLE_YAML (its auth.login.users names it)")
        return None
    try:
        data = read_yaml(args.console_yaml, CONSOLE_FIELD, "", error=ConsoleError)
    except ConsoleError as exc:
        _say(what, "; ".join(exc.problems))
        return None
    block = ((data.get("auth") or {}).get("login") or {}).get("users")
    if not block:
        _say(what, "%s has no auth.login.users: name the console's database there, or give --url" % args.console_yaml)
        return None
    problems = []
    spec, _ = users_spec(block, os.path.dirname(os.path.abspath(args.console_yaml)), os.environ, problems, problems)
    if problems:
        _say(what, "; ".join(problems))
        return None
    return spec


def _store(args, what, *, create=False):
    """The console's tables in its database (`create`: a SQLite file may be created), or None after saying why."""
    spec = _spec(args, what)
    if spec is None:
        return None
    try:
        return open_state(spec, existing=not create).as_family(ConsoleStore)
    except StateDatabaseMissingError:
        _say(what, "the console's database is not there yet: `streamwright console migrate` creates it and its "
                   "tables")
    except (ValueError, ImportError, OSError) as exc:
        _say(what, str(exc))
    return None


def _parse(parser, argv):
    """
    parser.parse_args(argv), also on Pythons whose argparse leaves a CONSOLE_YAML given after an option over
    (3.12.0 to 3.12.6, and 3.13.0).
    """
    args, extra = parser.parse_known_args(argv)
    if len(extra) == 1 and args.console_yaml is None and not extra[0].startswith("-"):
        args.console_yaml = extra.pop()
    if extra:
        parser.error("unrecognized arguments: %s" % " ".join(extra))
    return args


def cmd_migrate(argv) -> int:
    """`console migrate [CONSOLE_YAML] [--url URL]`: create or upgrade the console's tables."""
    store = _store(_parse(_parser("migrate"), argv), "migrate", create=True)
    if store is None:
        return INVALID_INPUT
    try:
        applied = store.migrations().apply()
    except Exception as exc:                      # the database's own error (permissions, connection, ...)
        _say("migrate", str(exc).split("\n", 1)[0])
        return FAILURE
    if not applied:
        sys.stdout.write("The console tables in %s are up to date: no migrations to apply.\n" % store.target)
    for record in applied:
        sys.stdout.write("Applied migration %s to %s (store id %s)\n" % (record["name"], store.target,
                                                                       record["store_id"]))
    return SUCCESS


def _password(user):
    """The new password (asked twice on a terminal, else stdin's first line), or None after saying why not."""
    if sys.stdin.isatty():
        password = getpass.getpass("Password for %s: " % user)
        if getpass.getpass("Again: ") != password:
            _say("users", "the passwords differ")
            return None
    else:
        password = sys.stdin.readline().rstrip("\r\n")
    problem = password_problem(password)
    if problem:
        _say("users", problem)
        return None
    return password


def _change(store, work):
    """(True, work()) once the console's tables are current; (False, None) after saying why not."""
    try:
        store.prepare(migrate=False)
        return True, work()
    except StateError as exc:                     # its migrations are pending
        _say("users", str(exc))
    except Exception as exc:                      # the driver's error: its type varies with the database
        _say("users", "cannot use the console tables in %s: %s" % (store.target, str(exc).split("\n", 1)[0]))
    return False, None


def _list(store, args):
    done, users = _change(store, store.list_users)
    if not done:
        return FAILURE
    if args.json:
        sys.stdout.writelines(json.dumps(user, default=str, sort_keys=True) + "\n" for user in users)
    elif not users:
        sys.stdout.write("no console users in %s\n" % store.target)
    else:
        rows = [["USER", "NAME", "ADDED", "CHANGED"]] + [[user["user_id"], user["name"], str(user["created_at"]),
                                                          str(user["updated_at"])] for user in users]
        widths = [max(len(row[column]) for row in rows) for column in range(4)]
        sys.stdout.writelines("  ".join(cell.ljust(width) for cell, width in zip(row, widths, strict=True)).rstrip()
                              + "\n" for row in rows)
    return SUCCESS


def _add(store, args):
    name = " ".join(args.name.split())
    if not name or len(name) > _MAX_NAME:
        _say("users", "--name: 1-%d characters" % _MAX_NAME)
        return INVALID_INPUT
    done, found = _change(store, lambda: store.get_user(args.user))
    if not done or found is not None:
        if done:
            _say("users", "%s is a user already (`console users password` sets their password)" % args.user)
        return FAILURE
    password = _password(args.user)
    if password is None:
        return INVALID_INPUT
    done, added = _change(store, lambda: store.add_user(args.user, name, hash_password(password)))
    if not done or not added:
        return FAILURE
    sys.stdout.write("added %s (%s): they sign in on the console's login page\n" % (args.user, name))
    return SUCCESS


def _set_password(store, args):
    done, found = _change(store, lambda: store.get_user(args.user))
    if not done or found is None:
        if done:
            _say("users", "no user %s in %s" % (args.user, store.target))
        return FAILURE
    password = _password(args.user)
    if password is None:
        return INVALID_INPUT
    done, changed = _change(store, lambda: store.set_password(args.user, hash_password(password)))
    if not done or not changed:
        return FAILURE
    sys.stdout.write("password of %s changed: their sessions end within a minute\n" % args.user)
    return SUCCESS


def _remove(store, args):
    done, removed = _change(store, lambda: store.remove_user(args.user))
    if not done:
        return FAILURE
    if not removed:
        _say("users", "no user %s in %s" % (args.user, store.target))
        return FAILURE
    sys.stdout.write("removed %s: their sessions end within a minute\n" % args.user)
    return SUCCESS


def cmd_users(argv) -> int:
    """`console users list | add | password | remove`."""
    args = _parse(_parser("users"), argv)
    if args.action != "list" and not USER_ID.match(args.user):
        _say("users", "user %r: 1-64 letters, digits and . _ @ -, starting with a letter or digit" % args.user)
        return INVALID_INPUT
    store = _store(args, "users")
    if store is None:
        return INVALID_INPUT
    return {"list": _list, "add": _add, "password": _set_password, "remove": _remove}[args.action](store, args)
