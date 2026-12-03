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
console.yaml: the clients a console shows, where each one's state databases are, how their credentials are found, and
who may pick each client. Nothing connects at start: a client's lookups run, and its stores open, when it is picked.

    kind: console                              # what the file is (required)
    bind: 127.0.0.1:8090                       # a non-loopback address needs `auth`
    auth: {api_keys: [...], jwt: {...}}        # as serve.yaml's; and login: {users, sso, ...}, the login page's
    allow_lookup_exec: false                   # command and function lookups (as --allow-lookup-exec)
    cache: {clients: 20, ttl: 10m}             # clients kept open, and how long their resolved secrets are kept
    links: {logs: "https://splunk.example.com/...q=req%3D{request_id}"}   # a batch's logs, by its request id
    defaults:                                  # merged into every client ({{ client.id }} is the client's id)
      lookups: {db: {type: aws_secretsmanager, secret_id: "sw/clients/{{ client.id }}/state"}}
      secrets: {password: {lookup: {from: db, field: password}}}
    include: [clients/*.yaml]                  # files holding only `clients:`
    clients:
      acme:                                    # the client's id: its URL segment (/v1/clients/acme)
        name: Acme Corp
        principals: [ops, acme-team]           # API key ids, console users, SSO emails, JWT subjects, or groups
        ack_principals: [ops]                  # who of them may also acknowledge from the page (default: nobody)
        stores:                                # each a serve.yaml `state` block: url, or connection and schema
          main: {state: {connection: {provider: postgres, host: acme-db, database: sw, user: console_ro,
                                      password: "{{ secrets.password }}"}, schema: sw}}
        lookups: {...}                         # the client's own, beside the defaults' (the jobs' spec.lookups)
        secrets: {...}                         # name: {lookup: {from, field}}; a secret without one comes from
                                               # STREAMWRIGHT_SECRET_<NAME>
"""

import copy
import os
import re
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

from streamwright.core.config.inputs import InputError, parse_duration
from streamwright.core.http_service.access import AUTH_FIELD, Access, Jwt, access_problems, api_keys_of, bind_address
from streamwright.core.http_service.config_files import DURATION_FIELD, declared_entries, read_yaml
from streamwright.core.http_service.errors import ConfigError
from streamwright.core.http_service.state import STATE_CONNECTION_FIELD, STATE_HINTS, STATE_SCHEMA_FIELD
from streamwright.core.jobs.fields import Field
from streamwright.core.jobs.lookups.rules import INPUT_LOOKUP_FIELD, LOOKUPS_FIELD

from streamwright.console.config.login import LOGIN_FIELD, login_of

__all__ = ["CONSOLE_FIELD", "KIND", "Client", "Console", "ConsoleError", "load_console"]

KIND = "console"                                 # console.yaml's `kind:`
DEFAULT_BIND = "127.0.0.1:8090"
CLIENT_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_CLIENT_REF = re.compile(r"\{\{\s*client\.(id|name)\s*\}\}")
_FILLED_IN = "{{ client.id }} and {{ client.name }} are filled in"
_JOB_LOOKUP = LOOKUPS_FIELD.values                # a console's lookups are a job's, but for database ones
_LOOKUP_KINDS = ("command", "function", "aws_secretsmanager")
_LOOKUPS_FIELD = Field("object", values=Field("object", fields={
    "type": Field("string", required=True, enum=_LOOKUP_KINDS, hints={
        "database": "a database lookup needs a job's connections, and a console has none"}),
    "format": _JOB_LOOKUP.fields["format"],
}, discriminator="type", variants={
    "command": {**_JOB_LOOKUP.variants["command"], "command": Field(
        "array", min_items=1, items=Field("string"), description="the program and its arguments (no shell); %s; pass "
                                                                  "sensitive values on stdin, not here" % _FILLED_IN)},
    "function": _JOB_LOOKUP.variants["function"],
    "aws_secretsmanager": _JOB_LOOKUP.variants["aws_secretsmanager"],
}), description="values fetched when the client is picked, to resolve its secrets (%s); command and function lookups "
                "need `allow_lookup_exec: true`" % _FILLED_IN)
_SECRET_FIELD = Field("object", fields={
    "lookup": Field("object", fields={
        "from": Field("string", required=True, description="one of the client's lookups (its own or the defaults')"),
        "field": INPUT_LOOKUP_FIELD.fields["field"]}, description="the lookup whose value (or a field of it) it is"),
    "description": Field("string")}, description="a secret: its lookup (else STREAMWRIGHT_SECRET_<NAME>)")
_SECRETS_FIELD = Field("object", values=_SECRET_FIELD,
                       description="the secrets its stores' state blocks use ({{ secrets.NAME }}), by name")
_STORE_FIELD = Field("object", fields={"state": Field("object", required=True, fields={
    "url": Field("string", description="a state database URL, as `state --url` takes one (a relative sqlite:///PATH "
                                       "starts at the folder of the file declaring the client); {{ secrets.NAME }} "
                                       "for credentials"),
    "connection": STATE_CONNECTION_FIELD,
    "schema": STATE_SCHEMA_FIELD,
}, hints=STATE_HINTS, description="a state database of the client's jobs, read only: url, or connection and "
                                          "schema (as serve.yaml's `state`; not a job's runtime.state)"),
    "logs": Field("object", fields={"dir": Field("string", required=True, description=(
        "the folder its runs write their log files to (their --log-dir), as this host sees it: a local path or a "
        "shared mount; relative to the file declaring the client"))},
        description="its runs' own log files, shown on the page (default: none)")})
CLIENT_FIELD = Field("object", fields={
    "name": Field("string", description="shown in the client picker (default: the id)"),
    "principals": Field("array", min_items=1, items=Field("string"),
                        description="who may pick the client: API key ids, console users, SSO emails, JWT subjects "
                                    "or groups (required with auth)"),
    "ack_principals": Field("array", min_items=1, items=Field("string"),
                            description="who of its principals may also acknowledge its problems from the page "
                                        "(default: nobody; with no auth, the one local user may)"),
    "log_principals": Field("array", min_items=1, items=Field("string"),
                            description="who of its principals may read its runs' log files (default: all of them; "
                                        "logs may hold row values a step logs)"),
    "stores": Field("object", required=True, min_items=1, values=_STORE_FIELD,
                    description="the state databases of the client's jobs, by name"),
    "lookups": _LOOKUPS_FIELD,
    "secrets": _SECRETS_FIELD,
})
_DEFAULTS_FIELD = Field("object", fields={"lookups": _LOOKUPS_FIELD, "secrets": _SECRETS_FIELD},
                        description="lookups and secrets every client has (its own of the same name win); %s per "
                                    "client" % _FILLED_IN)
CONSOLE_FIELD = Field("object", fields={
    "kind": Field("string", required=True, enum=(KIND,), description="always %s: the file is a console.yaml" % KIND,
                  hints={"serve": "a serve.yaml: `streamwright serve` serves it"}),
    "bind": Field("string", description="host:port (default %s)" % DEFAULT_BIND),
    "auth": Field("object", fields={**AUTH_FIELD.fields, "login": LOGIN_FIELD},
                  description="who may sign in: API keys and/or JWTs, as serve.yaml's, and people on the login page "
                              "(login); required off loopback"),
    "allow_lookup_exec": Field("boolean", description="command and function lookups may run (default false)"),
    "cache": Field("object", fields={
        "clients": Field("integer", minimum=1, description="clients kept open at once (default 20)"),
        "ttl": DURATION_FIELD}, description="clients kept open, and how long their looked-up secrets are kept"),
    "links": Field("object", fields={
        "logs": Field("string", pattern=r"^https?://", description="a batch's logs: {request_id} and {job_id} are "
                                                                 "filled in")},
                   description="links to other tools"),
    "defaults": _DEFAULTS_FIELD,
    "include": Field("array", min_items=1, items=Field("string"),
                     description="files of more clients: paths or globs relative to console.yaml, each holding only "
                                 "`clients:`"),
    "clients": Field("object", values=CLIENT_FIELD,
                     description="the clients by id (their URL segment); more in files `include` names"),
}, discriminator="kind", hints={
    "cors": "the console serves its page and its API from one origin, so it takes no CORS settings (serve.yaml's "
            "`cors` lets pages on other origins call serve)"})
INCLUDED_FIELD = Field("object", fields={
    "kind": Field("string", enum=(KIND,), description="optional: with it, the file is a console.yaml of its own too"),
    "clients": Field("object", required=True, min_items=1, values=CLIENT_FIELD)},
    description="a file console.yaml's `include` names: only `clients:`, its paths relative to it")


class ConsoleError(ConfigError):
    """console.yaml cannot be used: every problem, one per line."""


@dataclass(frozen=True)
class Client:
    """One client: its stores (state blocks), and the lookups and secrets that resolve their credentials."""
    id: str
    name: str
    principals: tuple
    stores: Any                                   # {name: state block}, {{ client.* }} rendered
    lookups: Any                                  # the jobs' spec.lookups, defaults merged in
    secrets: Any                                  # {name: {lookup: {from, field}}}, defaults merged in
    folder: str                                   # relative sqlite:/// paths start here
    source: str = ""                              # the included file declaring it (relative), or ""
    ack_principals: tuple = ()                    # who may acknowledge from the page
    log_principals: tuple = ()                    # who may read its runs' logs (default: all its principals)
    log_dirs: Any = field(default_factory=lambda: MappingProxyType({}))    # {store: its runs' log folder}


@dataclass(frozen=True)
class Console(Access):
    path: str
    host: str
    port: int
    api_keys: tuple = ()
    jwt: Any = None
    clients: Any = field(default_factory=lambda: MappingProxyType({}))
    allow_lookup_exec: bool = False
    cache_clients: int = 20
    cache_seconds: int = 600
    logs_link: str | None = None
    login: Any = None                             # a config.login.Login: the login page's users, SSO and sessions

    @property
    def has_auth(self):
        return bool(self.api_keys) or self.jwt is not None or self.login is not None

    @property
    def keys_only(self):
        return bool(self.api_keys) and self.jwt is None and self.login is None


def _rendered(value, client_id, name):
    """`value` with {{ client.id }} and {{ client.name }} filled in (other references are left as they are)."""
    if isinstance(value, dict):
        return {key: _rendered(item, client_id, name) for key, item in value.items()}
    if isinstance(value, list):
        return [_rendered(item, client_id, name) for item in value]
    if isinstance(value, str):
        return _CLIENT_REF.sub(lambda match: client_id if match.group(1) == "id" else name, value)
    return value


def _client(client_id, entry, defaults, folder, *, source, problems):
    where = "%sclients.%s" % ("%s: " % source if source else "", client_id)
    if not CLIENT_ID.match(str(client_id)):
        problems.append("%s: a client id is its URL segment (/v1/clients/ID): 1-64 of letters, digits and _ . -, "
                        "starting with a letter or digit" % where)
    name = entry.get("name") or client_id
    lookups = _rendered({**copy.deepcopy(dict(defaults.get("lookups") or {})), **(entry.get("lookups") or {})},
                        client_id, name)
    secrets = _rendered({**copy.deepcopy(dict(defaults.get("secrets") or {})), **(entry.get("secrets") or {})},
                        client_id, name)
    stores = _rendered(copy.deepcopy(dict(entry["stores"])), client_id, name)
    for secret, definition in secrets.items():
        source_name = ((definition or {}).get("lookup") or {}).get("from")
        if source_name is not None and source_name not in lookups:
            problems.append("%s.secrets.%s.lookup.from: no lookup %r (lookups: %s)" % (
                where, secret, source_name, ", ".join(sorted(lookups)) or "none"))
    for store, block in stores.items():
        state = block.get("state") or {}
        if ("url" in state) == ("connection" in state):
            problems.append("%s.stores.%s.state: give exactly one of url or connection" % (where, store))
        elif "connection" in state and not (state["connection"] or {}).get("provider"):
            problems.append("%s.stores.%s.state.connection.provider: required" % (where, store))
    log_dirs = {store: os.path.abspath(os.path.join(folder or ".", os.path.expanduser(block["logs"]["dir"])))
                for store, block in stores.items() if (block.get("logs") or {}).get("dir")}
    return Client(client_id, name, tuple(entry.get("principals") or ()), MappingProxyType(stores),
                  MappingProxyType(lookups), MappingProxyType(secrets), folder, source,
                  tuple(entry.get("ack_principals") or ()), tuple(entry.get("log_principals") or ()),
                  MappingProxyType(log_dirs))


def _clients(data, path, problems):
    clients, defaults = {}, data.get("defaults") or {}
    for client_id, entry, folder, label in declared_entries(data, "clients", path, INCLUDED_FIELD, problems,
                                                            file_name="console.yaml"):
        clients[client_id] = _client(client_id, entry, defaults, folder, source=label, problems=problems)
    if not clients and not problems and not data.get("include"):     # the included files hold them (or a problem)
        problems.append("clients: no client: list them under `clients` or in files named by `include`")
    return MappingProxyType(dict(sorted(clients.items(), key=lambda item: item[1].name.lower())))


def _subset_problems(console):
    """With auth, a client's ack_principals and log_principals are among its principals: who cannot see a client
    cannot acknowledge its problems or read its logs."""
    if not console.has_auth:
        return []
    return ["%sclients.%s.%s: %r is not one of its principals" % (
        "%s: " % client.source if client.source else "", client.id, key, name)
        for client in console.clients.values() for key in ("ack_principals", "log_principals")
        for name in getattr(client, key) if name not in client.principals]


def load_console(path, environ=None, *, static=False, text=None):
    """
    The Console of console.yaml at `path`; raises ConsoleError. `static` (streamwright validate): what the environment
    gives (API key digests) is not required. No lookup runs and no store opens here. `text`: console.yaml's YAML, read
    as the file at `path`; with no `path`, nothing it names (included files) is read.
    """
    environ = os.environ if environ is None else environ
    path = os.path.abspath(path) if path else None
    data = read_yaml(path or "console.yaml", CONSOLE_FIELD, "", text=text, error=ConsoleError)
    problems, ignored = [], []
    host, port = bind_address(data.get("bind", DEFAULT_BIND), problems)
    auth = data.get("auth") or {}
    jwt = auth.get("jwt")
    cache = data.get("cache") or {}
    try:
        ttl = int(parse_duration(cache.get("ttl", "10m")).total_seconds())
    except InputError as exc:
        problems.append("cache.ttl: %s" % exc)
        ttl = 600
    console = Console(path=path, host=host, port=port,
                      api_keys=api_keys_of(auth, environ, problems, ignored if static else problems),
                      jwt=Jwt(**jwt) if jwt else None, clients=_clients(data, path, problems),
                      allow_lookup_exec=bool(data.get("allow_lookup_exec", False)),
                      cache_clients=int(cache.get("clients", 20)), cache_seconds=ttl,
                      logs_link=(data.get("links") or {}).get("logs"),
                      login=login_of(auth.get("login"), os.path.dirname(path or os.path.abspath("console.yaml")),
                                     environ, problems, ignored if static else problems))
    problems.extend(access_problems(
        console, [("%sclients.%s" % ("%s: " % client.source if client.source else "", client.id), client.principals)
                  for client in console.clients.values()], file_name="console.yaml", kind="console", what="client",
        who="users"))
    problems.extend(_subset_problems(console))
    if problems:
        raise ConsoleError(problems)
    return console
