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
The clients a console has open. When a client is picked its lookups run (the jobs' Lookups resolve its secrets), its
state blocks are rendered with them and its stores opened as they are: nothing is created or migrated, a SQLite or
DuckDB file must exist. A client stays open for cache.ttl, at most cache.clients of them (the least recently used is
dropped first). The resolved values live only here; log lines pass through the client's redactor, and a store that
cannot be opened is an error code to the caller (`secrets-failed`, `secrets-missing`, `unreachable`). A store is
opened to write only to record an acknowledgement (writer), never a DuckDB file (a job holds it).
"""

import logging
import os
import threading
import time
import urllib.parse
from collections import OrderedDict
from dataclasses import dataclass, field, replace
from typing import Any

from streamwright.core.http_service.state import state_spec
from streamwright.core.http_service.state_store import open_state
from streamwright.core.jobs.lookups import LookupExecNotAllowedError, LookupFailedError, Lookups, LookupValueError
from streamwright.core.jobs.state.url import StateDatabaseMissingError
from streamwright.core.runtime.redact import Redactor

__all__ = ["ERROR_SECONDS", "ClientStores", "OpenClient", "bounded", "duckdb_store"]

ERROR_SECONDS = 30                                # a lookup that failed (a throttled secrets API) is tried again

LOG = logging.getLogger("streamwright.console")
_LOOKUP_ERRORS = (LookupFailedError, LookupExecNotAllowedError, LookupValueError, OSError, ValueError, KeyError)


@dataclass
class OpenClient:
    """A picked client: its open stores by name, and the stores that could not be opened (name -> error code)."""
    client: Any
    stores: dict = field(default_factory=dict)
    errors: dict = field(default_factory=dict)
    specs: dict = field(default_factory=dict)     # name -> its StateSpec, secrets rendered (to open a writer)
    opened_at: float = 0.0
    redact: Any = None


class ClientStores:
    def __init__(self, console, *, environ=None, clock=time.monotonic, opener=None, writer=None):
        """`opener(spec)`: a StateStore from a StateSpec (default: the serve queue's, for existing databases only);
        `writer(spec)`: the same, opened to write."""
        self.console, self.environ, self.clock = console, environ, clock
        self.opener = opener or (lambda spec: open_state(bounded(spec), existing=True, read_only=True))
        self.write_opener = writer or (lambda spec: open_state(bounded(spec), existing=True))
        self._open = OrderedDict()                # client id -> OpenClient, least recently used first
        self._lock = threading.Lock()
        self._locks = {}                          # client id -> the lock its opening holds

    def _fresh(self, found):
        """A client stays open for cache.ttl; one whose stores could not be opened, ERROR_SECONDS at most."""
        kept = min(self.console.cache_seconds, ERROR_SECONDS) if found.errors else self.console.cache_seconds
        return self.clock() - found.opened_at < kept

    def get(self, client_id):
        """The OpenClient of `client_id` (opened when it is not, or no longer is, open)."""
        with self._lock:
            found = self._open.get(client_id)
            if found is not None and self._fresh(found):
                self._open.move_to_end(client_id)
                return found
            opening = self._locks.setdefault(client_id, threading.Lock())
        with opening:                             # one opening per client; others wait for it
            with self._lock:
                found = self._open.get(client_id)
                if found is not None and self._fresh(found):
                    return found
            opened = self._opened(self.console.clients[client_id])
            with self._lock:
                self._open[client_id] = opened
                self._open.move_to_end(client_id)
                while len(self._open) > self.console.cache_clients:
                    self._open.popitem(last=False)
            return opened

    def reopen(self, client_id, failed):
        """
        The client opened again, its secrets looked up afresh (a rotated password), after a read of `failed` (the
        OpenClient it used) failed; None while `failed` was opened less than ERROR_SECONDS ago (a store that is down
        is not looked up again on every call). Concurrent failures reopen it once.
        """
        if self.clock() - failed.opened_at < ERROR_SECONDS:
            return None
        with self._lock:
            if self._open.get(client_id) is failed:
                self._open.pop(client_id)
        return self.get(client_id)

    def _opened(self, client):
        redact = Redactor()
        opened = OpenClient(client, opened_at=self.clock(), redact=redact)
        try:
            secrets = self._secrets(client, redact)
        except _LOOKUP_ERRORS as exc:
            LOG.warning("%s", redact("client %s: its secrets cannot be looked up: %s: %s" % (
                client.id, type(exc).__name__, exc)))
            opened.errors = dict.fromkeys(client.stores, "secrets-failed")
            return opened
        for name, block in client.stores.items():
            problems = []
            environ = os.environ if self.environ is None else self.environ
            spec = state_spec(block["state"], client.folder, environ, problems, known=secrets, queue=False,
                              enrol=redact.add)
            if problems:
                LOG.warning("%s", redact("client %s, store %s: %s" % (client.id, name, "; ".join(problems))))
                opened.errors[name] = "secrets-missing"
                continue
            try:
                opened.stores[name] = self.opener(spec)
                opened.specs[name] = spec
            except StateDatabaseMissingError as exc:       # a SQLite or DuckDB file no run has created yet
                LOG.info("%s", redact("client %s, store %s: %s" % (client.id, name, exc)))
                opened.errors[name] = "not-created"
            except (ValueError, ImportError, OSError) as exc:
                LOG.warning("%s", redact("client %s, store %s: cannot be opened: %s" % (client.id, name, exc)))
                opened.errors[name] = "unreachable"
        return opened

    def writer(self, client_id, name):
        """(the client's store `name` opened to write, None), or (None, why: its error code, or `duckdb`)."""
        opened = self.get(client_id)
        if duckdb_store(opened.client.stores[name]):
            return None, "duckdb"
        if name not in opened.specs:
            return None, opened.errors.get(name, "unreachable")
        try:
            return self.write_opener(opened.specs[name]), None
        except (StateDatabaseMissingError, ValueError, ImportError, OSError) as exc:
            LOG.warning("%s", opened.redact("client %s, store %s: cannot be opened to write: %s" % (
                client_id, name, exc)))
            return None, "unreachable"

    def _secrets(self, client, redact):
        """The client's secrets by name: its lookups' values (STREAMWRIGHT_SECRET_* fill the others)."""
        if not client.secrets:
            return {}
        definitions = {name: {"type": "string", **dict(definition or {})}
                       for name, definition in client.secrets.items()}
        job = {"spec": {"lookups": dict(client.lookups), "secrets": definitions}}
        lookups = Lookups(job, allow_exec=self.console.allow_lookup_exec, enrol=redact.add, base_dir=client.folder)
        _, found = lookups.inputs()
        for value in found.values():
            if isinstance(value, str) and value:
                redact.add(value)
        return {name: value for name, value in found.items() if value is not None}


def bounded(spec):
    """
    The StateSpec with a 5-second connect timeout for a PostgreSQL URL that sets none: a store down does not hold a
    page for the operating system's TCP timeout. (libpq applies it client-side, so PgBouncer is unaffected; MySQL's
    driver already stops after 10 seconds.)
    """
    if spec.url is None:
        return spec
    parsed = urllib.parse.urlsplit(spec.url)
    query = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    if parsed.scheme.lower() not in ("postgresql", "postgres") or any(key == "connect_timeout" for key, _ in query):
        return spec
    query.append(("connect_timeout", "5"))
    return replace(spec, url=urllib.parse.urlunsplit(parsed._replace(
        query=urllib.parse.urlencode(query, quote_via=urllib.parse.quote))))


def duckdb_store(block):
    """Whether a client's store (its `state` block) is a DuckDB file: one process writes it at a time (a job)."""
    state = block.get("state") or {}
    return str(state.get("url") or "").startswith("duckdb:") or str(
        (state.get("connection") or {}).get("provider") or "") == "duckdb"
