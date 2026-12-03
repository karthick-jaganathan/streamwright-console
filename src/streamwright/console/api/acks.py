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
Acknowledging from the page, a part of the console's API (streamwright.console.api.app), for those a client's
ack_principals list (anyone, without auth). The rules are `streamwright state ack`'s (core's acknowledge); the
console writes sw_job_acks alone, never a batch, and records who as the person signed in (auth.access).

    POST   /v1/clients/C/acks               {store, job, target, note} or {store, job, all: true, note}
    DELETE /v1/clients/C/acks/TARGET        ?store=&job=   one acknowledgement
    DELETE /v1/clients/C/acks               ?store=&job=&all=1   every acknowledgement of the job

403 for a caller who may see the client but not acknowledge; 409 for an item that needs no one (or is not
acknowledged); 501 for a DuckDB store (a job holds the file: `streamwright state ack` there); 503 when the store
cannot be written.
"""

import ipaddress
import logging
from types import MappingProxyType

from starlette.concurrency import run_in_threadpool
from streamwright.core.http_service.errors import RequestError
from streamwright.core.jobs.state import acknowledge
from streamwright.core.jobs.state.protocol import StateError

from streamwright.console.api.query import json_body, parse_query
from streamwright.console.auth.access import may_ack, recorded_as

__all__ = ["AckRoutes"]

LOG = logging.getLogger("streamwright.console")
_REFUSED = MappingProxyType({
    "not-found": (404, "not-found"), "several-jobs": (400, "job-required"), "bad-note": (400, "bad-body"),
    "nothing-to-acknowledge": (409, "nothing-to-acknowledge"), "not-acknowledged": (409, "not-acknowledged")})


def _one(writer, target, job, note, by):
    """(the item the id names, whether it was not acknowledged before), once it is."""
    item = acknowledge.named(writer, target, job)
    if item.problem is None:
        raise acknowledge.AckRefusedError("nothing-to-acknowledge", "%s %s is %s: nothing needs a person" % (
            item.what, target, item.status))
    return item, bool(writer.ack(item.job, [(target, item.problem, item.scope)], note=note, acked_by=by))


def _undone(writer, target, job):
    item = acknowledge.named(writer, target, job)
    if not writer.unack(item.job, [target]):
        raise acknowledge.AckRefusedError("not-acknowledged", "%s %s is not acknowledged" % (item.what, target))
    return item


def _loopback(host):
    """Whether the address the page was asked at is loopback (a page another site serves by rebinding its own name to
    127.0.0.1 is not)."""
    try:
        return ipaddress.ip_address((host or "").strip("[]")).is_loopback
    except ValueError:
        return host == "localhost"


def _text(body, name, required=True):
    value = body.get(name)
    if (value is None and not required) or (isinstance(value, str) and value.strip()):
        return value
    raise RequestError(400, "bad-body", "%s: text" % name)


class AckRoutes:
    """The acknowledge routes of the console's API (self.console, self.stores, and _client, _store of app._Api)."""

    def _acker(self, request, principal):
        if not self.console.has_auth and not _loopback(request.url.hostname):
            raise RequestError(403, "not-allowed", "without auth, acknowledge on a loopback address only")
        client = self._client(request, principal)
        if not may_ack(self.console, principal, client):
            raise RequestError(403, "not-allowed", "you may see %s, not acknowledge its problems (console.yaml: "
                                                   "the client's ack_principals)" % client.name)
        return client

    async def _write(self, client, store, work):
        """work(writer) on the client's store opened to write; the refusals said as HTTP errors."""
        def run():
            writer, why = self.stores.writer(client.id, store)
            if why == "duckdb":
                raise RequestError(501, "read-only-store", "store %s is a DuckDB file a job holds: acknowledge with "
                                                           "`streamwright state ack` there" % store)
            if writer is None:
                raise RequestError(503, why, "store %s: %s" % (store, why))
            try:
                writer.prepare(migrate=False)
                return work(writer)
            except acknowledge.AckRefusedError as exc:
                status, code = _REFUSED[exc.code]
                raise RequestError(status, code, str(exc)) from None
            except StateError as exc:                 # its migrations are pending
                raise RequestError(409, "migrations-pending", str(exc)) from None
            except RequestError:
                raise
            except Exception as exc:                  # the driver's error: its type varies with the database
                LOG.warning("%s", self.stores.get(client.id).redact("client %s, store %s: cannot record an "
                                                                    "acknowledgement: %s" % (client.id, store, exc)))
                raise RequestError(503, "unreachable", "store %s: unreachable" % store) from None

        return await run_in_threadpool(run)

    async def ack(self, request, principal):
        client = self._acker(request, principal)
        body = await json_body(request, ("store", "job", "target", "all", "note"))
        store = self._store(client, {"store": _text(body, "store")} if "store" in body else {})
        if store not in client.stores:
            raise RequestError(404, "not-found", "no store %r" % store)
        job, every = _text(body, "job", required=False), body.get("all", False)
        if every not in (True, False) or every == ("target" in body) or (every and job is None):
            raise RequestError(400, "bad-body", "give target (a batch's job id or a run's id), or all: true and job")
        try:
            note = acknowledge.clean_note(body.get("note"))
        except acknowledge.AckRefusedError as exc:
            raise RequestError(400, "bad-body", str(exc)) from None
        by = recorded_as(principal)
        if every:
            chosen, left = await self._write(client, store, lambda writer: acknowledge.ack_job(writer, job, note, by))
            LOG.info("client %s, store %s: %s acknowledged %d item(s) of %s", client.id, store, by, len(chosen), job)
            return {"job": job, "acknowledged": [item.get("job_id") or item["run_id"] for item in chosen],
                    "kinds": acknowledge.counted(chosen), "left": acknowledge.counted(left), "acked_by": by}
        target = _text(body, "target")
        item, new = await self._write(client, store, lambda writer: _one(writer, target, job, note, by))
        LOG.info("client %s, store %s: %s acknowledged %s %s of %s (%s)", client.id, store, by, item.what, target,
                 item.job, item.problem)
        return {"job": item.job, "target": target, "kind": item.problem, "new": new, "acked_by": by}

    async def unack(self, request, principal):
        client = self._acker(request, principal)
        target = request.path_params.get("target")
        query = parse_query(request, ("store", "job") if target else ("store", "job", "all"), client)
        store = self._store(client, query)
        if target:
            item = await self._write(client, store, lambda writer: _undone(writer, target, query.get("job")))
            LOG.info("client %s, store %s: %s undid the acknowledgement of %s %s of %s", client.id, store,
                     recorded_as(principal), item.what, target, item.job)
            return {"job": item.job, "target": target, "removed": 1}
        if query.get("all") != "1" or not query.get("job"):
            raise RequestError(400, "bad-query", "every acknowledgement of a job: give job and all=1")
        job = query["job"]
        removed = await self._write(client, store, lambda writer: writer.unack(job))
        LOG.info("client %s, store %s: %s undid %d acknowledgement(s) of %s", client.id, store,
                 recorded_as(principal), removed, job)
        return {"job": job, "removed": removed}
