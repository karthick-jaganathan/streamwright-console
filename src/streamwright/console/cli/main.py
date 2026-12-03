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
`streamwright console`, plugged into the streamwright CLI (the `streamwright.commands` entry point):

    streamwright console CONSOLE_YAML [logging options]    serve the console (its page and API) for the clients
                                                           console.yaml lists: a long-running process, like serve
    streamwright console migrate --url URL                 create or upgrade the console's tables in its database
                                                           (or CONSOLE_YAML for its auth.login.users)
    streamwright console users ACTION ...                  its users: list, add, password, remove (admin.py)
"""

import argparse
import importlib
import logging

from streamwright.core.cli.help_format import DescriptionFormatter
from streamwright.core.cli.log_options import add_log_options, log_setup
from streamwright.core.runtime.logs.sql import sql_values

from streamwright.console.cli import admin
from streamwright.console.config.console import ConsoleError, load_console

__all__ = ["register_console"]

LOG = logging.getLogger("streamwright.console")
SUCCESS, INVALID_INPUT = 0, 2
_EXTRA = "the console's web server is not installed: pip install streamwright-console"
_USAGE = """streamwright console CONSOLE_YAML [logging options]
       streamwright console migrate [--url URL] [CONSOLE_YAML]
       streamwright console users {list,add,password,remove} ... (streamwright console users -h)"""
_HELP = """\
Serve a console over the state databases of the clients CONSOLE_YAML lists: pick a client, see each job's health and
latest batch, a batch's story (no row values), what needs a person, the leases and the serve runs. It changes no batch:
the people a client's ack_principals list may acknowledge its problems from the page. A client's credentials are
looked up (its lookups: Secrets Manager, a command, ...) when it is picked, and kept for cache.ttl. People sign in on
the login page (console users, single sign-on: auth.login), scripts with an API key or a JWT; each client lists who
may pick it. A non-loopback `bind` needs an `auth` section. Console users live in the console's own database
(auth.login.users): `migrate` creates its tables there, `users` looks after them; both take --url, as `state` does.

  streamwright validate console.yaml
  streamwright console migrate --url sqlite:///console-users.db
  streamwright console users add alice --name "Alice Smith" --url sqlite:///console-users.db
  streamwright console console.yaml          # http://127.0.0.1:8090"""


def register_console(subparsers):
    parser = subparsers.add_parser("console", help="a console over many clients' job state (it changes no batch)",
                                   description=_HELP, usage=_USAGE, formatter_class=DescriptionFormatter)
    parser.add_argument("what", metavar="CONSOLE_YAML", help="the clients, their stores and who may see them (or "
                                                             "migrate, users)")
    parser.add_argument("rest", nargs=argparse.REMAINDER, help=argparse.SUPPRESS)
    parser.set_defaults(command_handler=cmd_console)


def _serve_parser():
    parser = argparse.ArgumentParser(prog="streamwright console", usage="streamwright console CONSOLE_YAML [logging "
                                                                        "options]", description=_HELP,
                                     formatter_class=DescriptionFormatter)
    parser.add_argument("console_yaml", metavar="CONSOLE_YAML", help="the clients, their stores and who may see them")
    add_log_options(parser.add_argument_group("logging options"))
    return parser


def _console(args):
    try:
        console = load_console(args.console_yaml)
    except ConsoleError as exc:
        for problem in exc.problems:
            LOG.error("%s", problem, extra={"event": "console_invalid"})
        return INVALID_INPUT
    try:
        uvicorn = importlib.import_module("uvicorn")
        app = importlib.import_module("streamwright.console.api.app").create_app(console)
    except ImportError:
        LOG.error("%s", _EXTRA)
        return INVALID_INPUT
    LOG.info("console for %d client(s) on http://%s:%d", len(console.clients), console.host, console.port)
    with sql_values(False):                       # no row value in a log line: SQL lines keep their placeholders
        uvicorn.run(app, host=console.host, port=console.port, log_config=None, access_log=False,
                    server_header=False, date_header=False)
    return SUCCESS


def cmd_console(args):
    """Serves CONSOLE_YAML, or runs `migrate` or `users` with the arguments after it."""
    if args.what in ("migrate", "users"):
        return (admin.cmd_migrate if args.what == "migrate" else admin.cmd_users)(args.rest)
    served = _serve_parser().parse_args([args.what, *args.rest])
    setup = log_setup(served)
    if setup is None:
        return INVALID_INPUT
    try:
        return _console(served)
    finally:
        setup.close()
