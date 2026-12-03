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
The HTTP API and page of `streamwright console`: pick a client, see its jobs, acknowledge its problems (when its
ack_principals let the caller; the console writes nothing else).

    GET /                                         the console (a static page; its data comes from the API)
    GET /static/app.js, /static/style.css         its script and styles, and its logo and favicons (/static/NAME)
    GET /v1/config                                what the page needs before sign-in: whether and how it signs in
    POST /v1/login, GET /login/sso, ...           signing in on the login page; GET /v1/me: who the caller is
                                                  (streamwright.console.api.login)
    GET /v1/clients                               the clients the caller may pick (no store is opened), the stores
                                                  the caller may acknowledge in, the logs link
    GET /v1/clients/C/overview                    ?since=&until=   stores (reachable, pending migrations), and in
                                                  the period scopes by health and failed runs; how many items need
                                                  a person (any time) and how many were acknowledged
    GET /v1/clients/C/jobs                        ?job=&health=&q=&filter=&store=&since=&until=&sort=&order=&limit=
                                                  &offset=   a page of the jobs and scopes (a job's scopes), newest
                                                  batch first: health, latest batch, last success, 24 hours, its
                                                  acknowledgement; with the total and each health's count
    GET /v1/clients/C/job-summaries               ?job=&health=&filter=&since=&until=&sort=&order=&limit=&offset=
                                                  a page of the jobs, each once: health, scopes by health, latest run,
                                                  runs and rows in the period; with the total and each health's count
    GET /v1/clients/C/jobs/JOB/batches            ?store=&scope=&status=&limit=   a job's batches
    GET /v1/clients/C/batches/JOB_ID              ?store=&job=   one batch (no row values)
    GET /v1/clients/C/attention                   ?kind=&acked=&filter=&since=&until=&limit=&offset=   a page of what
                                                  needs a person (or was acknowledged), with the `streamwright state`
                                                  commands
    GET /v1/clients/C/leases                      ?filter=   leases and their holders
    GET /v1/clients/C/runs                        ?job=&filter=&status=&since=&until=&sort=&order=&limit=&offset=
                                                  a page of serve runs, newest first, with the total (no inputs or rows)
    GET /v1/clients/C/job-runs                    ?job=&q=&filter=&status=&since=&until=&sort=&order=&limit=&offset=
                                                  a page of the jobs' runs (sw_runs), newest first, with the total and
                                                  each status's count
    GET /v1/clients/C/job-runs/RUN_ID             ?store=&job=   one run: what failed, its batches' totals, outputs
    GET /v1/clients/C/job-runs/RUN_ID/batches     ?store=&job=&status=&limit=&offset=   the batches it made or resumed
    GET /v1/clients/C/job-runs/RUN_ID/rows        ?store=&job=&limit=   its rows not applied, its rejections grouped
    GET /v1/clients/C/job-runs/RUN_ID/log[/download]   its own log file (--log-dir): a page, or the file (logs.py)
    GET /v1/clients/C/jobs/JOB                    ?store=&since=&until=   one job: runs, batches, outputs, scopes
    POST, DELETE /v1/clients/C/acks[/TARGET]      acknowledge, or undo (streamwright.console.api.acks)
    GET /healthz, /readyz                         liveness, readiness
    GET /openapi.json                             this API (OpenAPI 3.1)

A client the caller may not pick is 404, as one that does not exist. Query strings carry only the filters listed
(400 otherwise). `since` and `until` are an ISO date (2026-11-28: `until` takes in that whole day) or a UTC time
(2026-11-28T09:30:00Z, or with an offset); a list is newest first unless `sort`/`order` say otherwise. A store
that cannot be read is retried once with the client's secrets looked up again, then shown by its error code
(`unreachable`, `secrets-failed`, `secrets-missing`).
"""

import logging
import os
import time
from types import MappingProxyType

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse, Response
from starlette.routing import Route
from streamwright.core.http_service.errors import RequestError
from streamwright.core.jobs.state.protocol import STATUSES
from streamwright.core.jobs.state.requests import REQUEST_STATUSES
from streamwright.core.runtime.logs import log_context
from streamwright.core.runtime.logs.context import new_request_id

from streamwright.console.api.acks import AckRoutes
from streamwright.console.api.login import LoginRoutes
from streamwright.console.api.logs import LogRoutes
from streamwright.console.api.openapi import openapi
from streamwright.console.api.query import filter_conditions, one_of, parse_query
from streamwright.console.auth.access import may_ack, may_pick
from streamwright.console.auth.authenticator import ConsoleAuthenticator
from streamwright.console.auth.sessions import Sessions
from streamwright.console.auth.sso import Sso
from streamwright.console.auth.throttle import Throttle
from streamwright.console.auth.users import Users
from streamwright.console.views import attention, filters, job_page, job_runs, job_summaries, overview, reads
from streamwright.console.views.stores import ClientStores, duckdb_store

__all__ = ["create_app"]

LOG = logging.getLogger("streamwright.console")
ACCESS = logging.getLogger("streamwright.console.access")
_HEADERS = MappingProxyType({"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                             "Referrer-Policy": "no-referrer"})
_POLICY = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; "
           "frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
_STATIC = os.path.join(os.path.dirname(os.path.dirname(__file__)), "static")   # streamwright/console/static
_FILES = MappingProxyType({"app.js": "text/javascript", "style.css": "text/css", "favicon.svg": "image/svg+xml",
                           "favicon.png": "image/png", "streamwright-logo-dark.svg": "image/svg+xml"})


def _json(status, body, request_id):
    return JSONResponse(body, status_code=status, headers={**_HEADERS, "X-Request-ID": request_id})


class _Api(LoginRoutes, AckRoutes, LogRoutes):
    def __init__(self, console, stores, authenticator, *, sessions=None, users=None, sso=None):
        self.console, self.stores, self.auth = console, stores, authenticator
        self.sessions, self.users, self.sso, self.throttle = sessions, users, sso, Throttle()

    async def handle(self, request, operation, *, authenticate=True):
        started, request_id, principal_id, status = time.monotonic(), new_request_id(), "-", 500
        with log_context(request_id=request_id):
            try:
                principal = None
                if authenticate:
                    principal = await run_in_threadpool(self.auth.authenticate, request.headers.get("authorization"))
                    principal_id = principal.id
                result = await operation(request, principal)
                response = result if isinstance(result, Response) else _json(200, result, request_id)
            except RequestError as exc:
                response = JSONResponse({"status": "error", "code": exc.code, "message": exc.message,
                                         "request_id": request_id}, status_code=exc.status,
                                        headers={**_HEADERS, **(exc.headers or {}), "X-Request-ID": request_id})
            except Exception:
                LOG.exception("request %s failed", request_id)
                response = _json(500, {"status": "error", "code": "internal", "message": "the request failed; the "
                                       "operator's log has the details", "request_id": request_id}, request_id)
            for name, value in {**_HEADERS, "X-Request-ID": request_id}.items():   # a file's too
                response.headers.setdefault(name, value)
            status = response.status_code
            ACCESS.info("%s %s %s %d %.0fms", request.method, request.url.path, principal_id, status,
                        (time.monotonic() - started) * 1000, extra={"principal": principal_id, "status": status})
        return response

    def _client(self, request, principal):
        client = self.console.clients.get(request.path_params["client"])
        if client is None or not may_pick(self.console, principal, client):
            raise RequestError(404, "not-found", "no client %r" % request.path_params["client"])
        return client

    def _store(self, client, query):
        if "store" in query:
            return query["store"]
        if len(client.stores) == 1:
            return next(iter(client.stores))
        raise RequestError(400, "store-required", "the client has several stores: give ?store= (%s)" % ", ".join(
            client.stores))

    async def _read(self, client, read):
        """read(opened) on the client's open stores; a store that failed is retried once with fresh secrets (at most
        every ERROR_SECONDS)."""
        def work():
            opened = self.stores.get(client.id)
            result, failed = read(opened)
            again = self.stores.reopen(client.id, opened) if failed else None
            if again is not None:
                result, failed = read(again)
            return result
        return await run_in_threadpool(work)

    # --- pages ------------------------------------------------------------------------------------------------

    async def page(self, request, principal):
        with open(os.path.join(_STATIC, "index.html"), encoding="utf-8") as stream:
            body = stream.read()
        return Response(body, media_type="text/html", headers={**_HEADERS, "Content-Security-Policy": _POLICY})

    async def static(self, request, principal):
        name = request.path_params["name"]
        if name not in _FILES:
            raise RequestError(404, "not-found", "no such file")
        with open(os.path.join(_STATIC, name), "rb") as stream:
            return Response(stream.read(), media_type=_FILES[name], headers=dict(_HEADERS))

    async def healthz(self, request, principal):
        return {"status": "ok"}

    async def openapi(self, request, principal):
        return openapi(self.console.has_auth)

    # --- the API ----------------------------------------------------------------------------------------------

    async def clients(self, request, principal):
        parse_query(request, ())
        return {"clients": [{"id": client.id, "name": client.name, "stores": list(client.stores),
                             "acknowledge": [name for name, block in client.stores.items() if not duckdb_store(block)]
                             if may_ack(self.console, principal, client) else [],
                             "logs": list(self._log_stores(client, principal))}
                            for client in self.console.clients.values()
                            if may_pick(self.console, principal, client)], "logs_link": self.console.logs_link}

    async def overview(self, request, principal):
        client = self._client(request, principal)
        query = parse_query(request, ("since", "until"), client)
        return await self._read(client, lambda opened: overview.overview(
            opened, since=query.get("since"), until=query.get("until")))

    async def jobs(self, request, principal):
        client = self._client(request, principal)
        query = parse_query(request, ("job", "health", "q", "filter", "store", "since", "until", "sort", "order",
                                      "limit", "offset"), client)
        for name, allowed in (("health", reads.HEALTHS), ("sort", reads.SORTS), ("order", ("asc", "desc"))):
            one_of(query, name, allowed)
        order, conditions = query.get("order"), filter_conditions(query, filters.JOB_FIELDS)
        return await self._read(client, lambda opened: reads.jobs(
            opened, job=query.get("job"), health=query.get("health"), text=query.get("q"), since=query.get("since"),
            until=query.get("until"), sort=query.get("sort", "last"), descending=order and order == "desc",
            store=query.get("store"), limit=query.get("limit", 50), offset=query.get("offset", 0),
            conditions=conditions))

    async def batches(self, request, principal):
        client = self._client(request, principal)
        query = parse_query(request, ("store", "scope", "status", "limit"), client)
        one_of(query, "status", STATUSES)
        store, job = self._store(client, query), request.path_params["job"]
        return await self._read(client, lambda opened: reads.batches(
            opened, store, job, scope=query.get("scope"), status=query.get("status"), limit=query.get("limit", 50)))

    async def batch(self, request, principal):
        client = self._client(request, principal)
        query = parse_query(request, ("store", "job"), client)
        store, job_id = self._store(client, query), request.path_params["job_id"]

        def read(opened):
            found, failed = reads.batch(opened, store, job_id, query.get("job"))
            return (found, "unreachable" if store in failed else opened.errors.get(store)), failed

        found, error = await self._read(client, read)
        if found is None:
            raise RequestError(503, error, "store %s: %s" % (store, error)) if error else RequestError(
                404, "not-found", "no batch %r in store %s" % (job_id, store))
        return dict(found, client=client.id, store=store)

    async def attention(self, request, principal):
        client = self._client(request, principal)
        query = parse_query(request, ("kind", "acked", "filter", "since", "until", "limit", "offset"), client)
        for name, allowed in (("kind", attention.KINDS), ("acked", overview.ACKED)):
            one_of(query, name, allowed)
        conditions = filter_conditions(query, filters.ATTENTION_FIELDS)
        return await self._read(client, lambda opened: overview.attention(
            opened, kind=query.get("kind"), acked=query.get("acked", "no"), since=query.get("since"),
            until=query.get("until"), conditions=conditions, limit=query.get("limit", 50),
            offset=query.get("offset", 0)))

    async def job_summaries(self, request, principal):
        client = self._client(request, principal)
        query = parse_query(request, ("job", "health", "filter", "since", "until", "sort", "order", "limit",
                                      "offset"), client)
        for name, allowed in (("health", reads.HEALTHS), ("sort", job_summaries.JOB_SUMMARY_SORTS),
                              ("order", ("asc", "desc"))):
            one_of(query, name, allowed)
        order, conditions = query.get("order"), filter_conditions(query, filters.JOB_SUMMARY_FIELDS)
        return await self._read(client, lambda opened: job_summaries.job_summaries(
            opened, job=query.get("job"), health=query.get("health"), since=query.get("since"),
            until=query.get("until"), sort=query.get("sort", "health"), descending=order and order == "desc",
            limit=query.get("limit", 50), offset=query.get("offset", 0), conditions=conditions))

    async def leases(self, request, principal):
        client = self._client(request, principal)
        conditions = filter_conditions(parse_query(request, ("filter",)), filters.LEASE_FIELDS)
        return await self._read(client, lambda opened: reads.leases(opened, conditions=conditions))

    async def job_runs(self, request, principal):
        client = self._client(request, principal)
        query = parse_query(request, ("job", "q", "filter", "status", "since", "until", "sort", "order", "limit",
                                      "offset"), client)
        for name, allowed in (("status", job_runs.RUN_STATUSES), ("sort", job_runs.JOB_RUN_SORTS),
                              ("order", ("asc", "desc"))):
            one_of(query, name, allowed)
        statuses, order = (query["status"],) if "status" in query else (), query.get("order")
        conditions = filter_conditions(query, filters.JOB_RUN_FIELDS)
        logs = self._log_stores(client, principal)
        return await self._read(client, lambda opened: job_runs.job_runs(
            opened, job=query.get("job"), text=query.get("q"), statuses=statuses, since=query.get("since"),
            until=query.get("until"), sort=query.get("sort", "started"), descending=order and order == "desc",
            limit=query.get("limit", 50), offset=query.get("offset", 0), conditions=conditions, logs=logs))

    async def _run_part(self, client, store, run_id, read):
        """read(opened) -> (a part of a run, failed stores): 400 for a run id several jobs have, 404 for none."""
        def work(opened):
            found, failed = read(opened)
            return (found, "unreachable" if store in failed else opened.errors.get(store)), failed

        found, error = await self._read(client, work)
        if found is not None and "several" in found:
            raise RequestError(400, "job-required", found["several"])
        if found is None:
            raise RequestError(503, error, "store %s: %s" % (store, error)) if error else RequestError(
                404, "not-found", "no run %r in store %s" % (run_id, store))
        return dict(found, client=client.id)

    async def job_run(self, request, principal):
        client = self._client(request, principal)
        query = parse_query(request, ("store", "job"), client)
        store, run_id = self._store(client, query), request.path_params["run_id"]
        log = store in self._log_stores(client, principal)
        return await self._run_part(client, store, run_id,
                                    lambda opened: job_runs.job_run(opened, store, run_id, query.get("job"), log=log))

    async def job_run_batches(self, request, principal):
        client = self._client(request, principal)
        query = parse_query(request, ("store", "job", "status", "limit", "offset"), client)
        one_of(query, "status", STATUSES)
        store, run_id = self._store(client, query), request.path_params["run_id"]
        return await self._run_part(client, store, run_id, lambda opened: job_runs.job_run_batches(
            opened, store, run_id, query.get("job"), status=query.get("status"), limit=query.get("limit", 50),
            offset=query.get("offset", 0)))

    async def job_run_rows(self, request, principal):
        client = self._client(request, principal)
        query = parse_query(request, ("store", "job", "limit"), client)
        store, run_id = self._store(client, query), request.path_params["run_id"]
        return await self._run_part(client, store, run_id, lambda opened: job_runs.job_run_rows(
            opened, store, run_id, query.get("job"), limit=query.get("limit", 500)))

    async def job(self, request, principal):
        client = self._client(request, principal)
        query = parse_query(request, ("store", "since", "until"), client)
        return await self._read(client, lambda opened: job_page.job_page(
            opened, request.path_params["job"], since=query.get("since"), until=query.get("until"),
            store=query.get("store")))

    async def runs(self, request, principal):
        client = self._client(request, principal)
        query = parse_query(request, ("job", "filter", "status", "since", "until", "sort", "order", "limit",
                                      "offset"), client)
        for name, allowed in (("status", REQUEST_STATUSES), ("sort", reads.RUN_SORTS), ("order", ("asc", "desc"))):
            one_of(query, name, allowed)
        statuses, order = (query["status"],) if "status" in query else (), query.get("order")
        conditions = filter_conditions(query, filters.SERVE_RUN_FIELDS)
        return await self._read(client, lambda opened: reads.runs(
            opened, job=query.get("job"), statuses=statuses, since=query.get("since"), until=query.get("until"),
            sort=query.get("sort", "queued"), descending=order and order == "desc", limit=query.get("limit", 50),
            offset=query.get("offset", 0), conditions=conditions))


def _people(console, users, sso):
    """(sessions, console users, single sign-on) of auth.login (None where it sets none up)."""
    login = console.login
    if login is None:
        return None, None, None
    named = {name for client in console.clients.values() for name in (*client.principals, *client.ack_principals)}
    return (Sessions(login), users or (Users(login.users, secrets=login.users_secrets) if login.users else None),
            sso or (Sso(login.sso, groups=named) if login.sso else None))


def create_app(console, stores=None, authenticator=None, *, users=None, sso=None):
    """The Starlette app of a Console (`stores`: its ClientStores; `authenticator`: API keys, JWTs and its sessions;
    `users`, `sso`: auth.login's, by default)."""
    sessions, users, sso = _people(console, users, sso)
    authenticator = authenticator or ConsoleAuthenticator(console, sessions, users)
    api = _Api(console, stores or ClientStores(console), authenticator, sessions=sessions, users=users, sso=sso)

    def route(path, operation, authenticate=True, methods=("GET",), name=None):
        async def endpoint(request):
            return await api.handle(request, operation, authenticate=authenticate)
        return Route(path, endpoint, methods=list(methods), name=name)

    async def not_found(request, exc):
        request_id = new_request_id()
        status = getattr(exc, "status_code", 404)
        return _json(status, {"status": "error", "code": "not-found" if status == 404 else "method-not-allowed",
                              "message": "no such endpoint" if status == 404 else "method not allowed",
                              "request_id": request_id}, request_id)

    return Starlette(exception_handlers={404: not_found, 405: not_found}, routes=[
        route("/", api.page, authenticate=False),
        route("/static/{name}", api.static, authenticate=False),
        route("/healthz", api.healthz, authenticate=False),
        route("/readyz", api.healthz, authenticate=False),
        route("/openapi.json", api.openapi),
        route("/v1/config", api.config, authenticate=False),
        route("/v1/login", api.login, authenticate=False, methods=("POST",)),
        route("/login/sso", api.sso_start, authenticate=False),
        route("/login/callback", api.sso_callback, authenticate=False, name="sso_callback"),
        route("/v1/login/exchange", api.sso_exchange, authenticate=False, methods=("POST",)),
        route("/v1/me", api.me),
        route("/v1/clients", api.clients),
        route("/v1/clients/{client}/overview", api.overview),
        route("/v1/clients/{client}/jobs", api.jobs),
        route("/v1/clients/{client}/job-summaries", api.job_summaries),
        route("/v1/clients/{client}/jobs/{job}/batches", api.batches),
        route("/v1/clients/{client}/batches/{job_id}", api.batch),
        route("/v1/clients/{client}/attention", api.attention),
        route("/v1/clients/{client}/leases", api.leases),
        route("/v1/clients/{client}/runs", api.runs),
        route("/v1/clients/{client}/job-runs", api.job_runs),
        route("/v1/clients/{client}/job-runs/{run_id}", api.job_run),
        route("/v1/clients/{client}/job-runs/{run_id}/batches", api.job_run_batches),
        route("/v1/clients/{client}/job-runs/{run_id}/rows", api.job_run_rows),
        route("/v1/clients/{client}/job-runs/{run_id}/log", api.run_log),
        route("/v1/clients/{client}/job-runs/{run_id}/log/download", api.run_log_download),
        route("/v1/clients/{client}/jobs/{job}", api.job),
        route("/v1/clients/{client}/acks", api.ack, methods=("POST",)),
        route("/v1/clients/{client}/acks", api.unack, methods=("DELETE",)),
        route("/v1/clients/{client}/acks/{target}", api.unack, methods=("DELETE",)),
    ])
