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
The run log routes of the console's API (streamwright.console.views.run_log): a page of a run's own log file, and the
file itself. Only for a store whose console.yaml entry sets logs.dir, and for who may read the client's logs (its
log_principals, else all its principals).

    GET /v1/clients/C/job-runs/RUN_ID/log           ?store=&job=&before=|after=&limit=&level=&q=&job_id=
    GET /v1/clients/C/job-runs/RUN_ID/log/download  ?store=&job=
"""

import logging
import os

from starlette.concurrency import run_in_threadpool
from starlette.responses import StreamingResponse
from streamwright.core.http_service.errors import RequestError
from streamwright.core.runtime.logs.run_log_read import LEVELS

from streamwright.console.api.query import parse_query
from streamwright.console.auth.access import may_read_logs
from streamwright.console.views import run_log

__all__ = ["LogRoutes"]

LOG = logging.getLogger("streamwright.console")
_PAGE = ("store", "job", "before", "after", "limit", "level", "q", "job_id")


def _levels(text):
    levels = tuple(level for level in (text or "").split(",") if level)
    if any(level not in LEVELS for level in levels):
        raise RequestError(400, "bad-query", "level: one or more of %s, comma-separated" % ", ".join(LEVELS))
    return levels


class LogRoutes:
    """The log routes (a mixin of the console's _Api: _client, _store and _read)."""

    def _log_stores(self, client, principal):
        """The client's stores whose runs' logs `principal` sees (those with a logs.dir; none if they may not)."""
        return tuple(client.log_dirs) if may_read_logs(self.console, principal, client) else ()

    def _log_folder(self, client, principal, store):
        if not may_read_logs(self.console, principal, client):
            raise RequestError(403, "forbidden", "you may not read this client's logs (its log_principals)")
        folder = client.log_dirs.get(store)
        if folder is None:
            raise RequestError(404, "logs-not-set", "store %s shows no logs: its console.yaml entry sets no "
                                                    "logs.dir" % store)
        return folder

    async def _log_entry(self, client, store, run_id, job):
        def work(opened):
            found, failed = run_log.log_entry(opened, store, run_id, job)
            return (found, "unreachable" if store in failed else opened.errors.get(store)), failed

        found, error = await self._read(client, work)
        if run_log.is_pending(found):
            raise RequestError(503, "migrations-pending", "store %s: its state tables need `streamwright state "
                                                          "migrate` before runs' logs show" % store)
        if found is not None and "several" in found:
            raise RequestError(400, "job-required", found["several"])
        if found is None:
            raise RequestError(503, error, "store %s: %s" % (store, error)) if error else RequestError(
                404, "no-log", "run %r has no log file in store %s (it ran without --log-dir)" % (run_id, store))
        return found

    def _refused(self, client, store, run_id, reason, why):
        if reason == "refused":                   # a row that names another file: say so in the operator's log
            LOG.warning("client %s, store %s, run %s: its log's path is refused: %s", client.id, store, run_id, why)

    async def run_log(self, request, principal):
        client = self._client(request, principal)
        query = parse_query(request, _PAGE, client)
        if "before" in query and "after" in query:
            raise RequestError(400, "bad-query", "give before or after, not both")
        levels = _levels(query.get("level"))
        store, run_id = self._store(client, query), request.path_params["run_id"]
        folder = self._log_folder(client, principal, store)
        entry = await self._log_entry(client, store, run_id, query.get("job"))
        page = await run_in_threadpool(run_log.log_page, folder, entry, run_id, before=query.get("before"),
                                       after=query.get("after"), limit=query.get("limit", 200), levels=levels,
                                       text=query.get("q"), job_id=query.get("job_id"))
        self._refused(client, store, run_id, page["reason"], page["message"])
        return dict(page, client=client.id, store=store, job=entry["job_name"], run_id=run_id)

    async def run_log_download(self, request, principal):
        client = self._client(request, principal)
        query = parse_query(request, ("store", "job"), client)
        store, run_id = self._store(client, query), request.path_params["run_id"]
        folder = self._log_folder(client, principal, store)
        entry = await self._log_entry(client, store, run_id, query.get("job"))
        reader, problem = await run_in_threadpool(run_log.log_reader, folder, entry, run_id)
        if reader is None:
            self._refused(client, store, run_id, *problem)
            raise RequestError(404, "log-%s" % problem[0], problem[1])
        return StreamingResponse(reader.chunks(), media_type=reader.media_type, headers={
            "Content-Disposition": 'attachment; filename="%s"' % os.path.basename(reader.path)})
