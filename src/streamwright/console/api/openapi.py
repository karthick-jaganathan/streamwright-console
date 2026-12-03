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
"""The console API's OpenAPI 3.1 document (`GET /openapi.json`): its routes, their filters and bodies."""

from types import MappingProxyType

from streamwright.core.jobs.state.acks import MAX_NOTE
from streamwright.core.jobs.state.conditions import OPS

from streamwright.console.views.attention import KINDS
from streamwright.console.views.filters import (
    ATTENTION_FIELDS,
    JOB_FIELDS,
    JOB_RUN_FIELDS,
    JOB_SUMMARY_FIELDS,
    LEASE_FIELDS,
    MAX_FILTERS,
    SERVE_RUN_FIELDS,
)
from streamwright.console.views.job_runs import JOB_RUN_SORTS, RUN_STATUSES
from streamwright.console.views.job_summaries import JOB_SUMMARY_SORTS
from streamwright.console.views.overview import ACKED
from streamwright.console.views.reads import HEALTHS, RUN_SORTS, SORTS

__all__ = ["openapi"]

_ERROR = MappingProxyType({"type": "object", "required": ["status", "code", "message", "request_id"],
                           "properties": {key: {"type": "string"} for key in ("status", "code", "message",
                                                                              "request_id")}})


def _filter(fields):
    return {"type": "array", "items": {"type": "string"}, "maxItems": MAX_FILTERS,
            "description": "FIELD:OP:VALUE, repeatable, all must hold (case aside): FIELD %s; OP %s" % (
                ", ".join(fields), ", ".join(OPS))}


_ROUTES = MappingProxyType({
    "/v1/clients": ("list_clients", "the clients the caller may pick (no store is opened), and the logs link", ()),
    "/v1/clients/{client}/overview": ("get_overview", "stores, and in the period (any time without one) scopes counted "
                                      "by health and failed runs; how many items need a person (any time) or were "
                                      "acknowledged", ("since", "until")),
    "/v1/clients/{client}/jobs": ("list_jobs", "a page of the jobs and scopes (of one job), newest batch first: "
                                  "health, latest batch, last success, 24 hours, acknowledgement; with the total and "
                                  "each health's count",
                                  ("job", "health", "q", ("filter", "job_filter"), "store", "since", "until", "sort",
                                   "order", "limit", "offset")),
    "/v1/clients/{client}/job-summaries": ("list_job_summaries", "a page of the jobs that ran in the period (all "
                                           "without one), each once: health, scopes by health now, latest run, runs "
                                           "and rows in the period; with the total, each health's count and how many "
                                           "others did not run in the period (outside)",
                                           ("job", "health", ("filter", "job_summary_filter"), "since", "until",
                                            ("sort", "job_summary_sort"), "order", "limit", "offset")),
    "/v1/clients/{client}/jobs/{job}/batches": ("list_batches", "a job's batches, newest first",
                                                ("store", "scope", "status", "limit")),
    "/v1/clients/{client}/batches/{job_id}": ("get_batch", "one batch: timeline, pinned config, outputs, the rows "
                                              "not applied (no row values), its acknowledgement and commands",
                                              ("store", "job")),
    "/v1/clients/{client}/attention": ("list_attention", "a page of what needs a person (or was acknowledged), each "
                                       "with the commands that settle it; with each kind's and each tab's count",
                                       ("kind", "acked", ("filter", "attention_filter"), "since", "until", "limit",
                                        "offset")),
    "/v1/clients/{client}/leases": ("list_leases", "each lease, its holder and expiry", (("filter", "lease_filter"),)),
    "/v1/clients/{client}/runs": ("list_runs", "a page of the serve runs of stores that are serve queues, newest "
                                  "first, with the total (no inputs, no rows)",
                                  ("job", ("filter", "run_filter"), "status", "since", "until", ("sort", "run_sort"),
                                   "order", "limit", "offset")),
    "/v1/clients/{client}/job-runs": ("list_job_runs", "a page of the jobs' runs (sw_runs), newest first: how each "
                                      "ended, its passes and the failures no batch shows; with the total and each "
                                      "status's count", ("job", "q", ("filter", "job_run_filter"),
                                                         ("status", "run_status"), "since", "until",
                                                         ("sort", "job_run_sort"), "order", "limit", "offset")),
    "/v1/clients/{client}/job-runs/{run_id}": ("get_job_run", "one run of a job: what failed in it (each pass or "
                                               "item, its batches, its error), its batches' totals and outputs, and "
                                               "the commands that settle them", ("store", "job")),
    "/v1/clients/{client}/job-runs/{run_id}/batches": ("list_job_run_batches", "a page of the batches a run made or "
                                                       "resumed, newest first, with the total and each status's count",
                                                       ("store", "job", "status", "limit", "offset")),
    "/v1/clients/{client}/job-runs/{run_id}/rows": ("list_job_run_rows", "the rows a run's batches did not apply (no "
                                                    "values) and its rejected rows grouped by output, tag and error "
                                                    "code", ("store", "job", "limit")),
    "/v1/clients/{client}/job-runs/{run_id}/log": ("get_job_run_log", "a page of a run's own log file (--log-dir; "
                                                   "a store with logs.dir): its last lines, or those before or after "
                                                   "a cursor, filtered; where it is, or why this host cannot read it",
                                                   ("store", "job", ("before", "log_cursor"), ("after", "log_cursor"),
                                                    "limit", ("level", "log_level"), ("q", "log_text"),
                                                    ("job_id", "log_job_id"))),
    "/v1/clients/{client}/job-runs/{run_id}/log/download": ("download_job_run_log", "a run's own log file: "
                                                            "<name>.log.gz once the run ended, else its JSON lines",
                                                            ("store", "job")),
    "/v1/clients/{client}/jobs/{job}": ("get_job", "one job: its runs and batches in a period (counts, durations, "
                                        "outputs, rows applied and rejected, rejections grouped), its scopes' health "
                                        "now", ("store", "since", "until")),
})
_FILTERS = MappingProxyType({
    "store": {"type": "string", "description": "the store's name (needed when the client has several)"},
    "scope": {"type": "string", "description": "a scope; empty: the unscoped batches"}, "job": {"type": "string"},
    "status": {"type": "string", "description": "a batch or run status"},
    "limit": {"type": "integer", "minimum": 1, "maximum": 500},
    "offset": {"type": "integer", "minimum": 0, "description": "the rows to skip (default 0)"},
    "health": {"type": "string", "enum": list(HEALTHS)},
    "q": {"type": "string", "description": "text in the job, the scope or the store (any case)"},
    "since": {"type": "string", "description": "made at or after: an ISO date (UTC midnight) or time"},
    "until": {"type": "string", "description": "made before: an ISO date (that whole day is in) or time"},
    "sort": {"type": "string", "enum": list(SORTS), "description": "default: last (the newest batch's time)"},
    "run_sort": {"type": "string", "enum": list(RUN_SORTS), "description": "default: queued (newest first)"},
    "run_status": {"type": "string", "enum": list(RUN_STATUSES)},
    "job_run_sort": {"type": "string", "enum": list(JOB_RUN_SORTS), "description": "default: started (newest first)"},
    "job_summary_sort": {"type": "string", "enum": list(JOB_SUMMARY_SORTS),
                         "description": "default: health (the worst first, then the newest)"},
    "kind": {"type": "string", "enum": list(KINDS), "description": "held takes interrupted batches; other: expired "
                                                                   "leases, pending migrations, stores down"},
    "acked": {"type": "string", "enum": list(ACKED), "description": "no (default): what needs a person; yes: what a "
                                                                    "person acknowledged (state ack); all"},
    "order": {"type": "string", "enum": ["asc", "desc"],
              "description": "default: desc for times, durations and rows, else asc"},
    "all": {"type": "string", "enum": ["1"], "description": "every acknowledgement of the job"},
    "log_cursor": {"type": "string", "description": "a page's before or after cursor"},
    "log_level": {"type": "string", "description": "levels, comma-separated: error, warning, info, debug"},
    "log_text": {"type": "string", "description": "text in a line's message or exception (any case)"},
    "log_job_id": {"type": "string", "description": "one batch's lines (its job id)"},
    **{name: _filter(fields) for name, fields in (("job_filter", JOB_FIELDS), ("job_run_filter", JOB_RUN_FIELDS),
                                                  ("run_filter", SERVE_RUN_FIELDS), ("lease_filter", LEASE_FIELDS),
                                                  ("attention_filter", ATTENTION_FIELDS),
                                                  ("job_summary_filter", JOB_SUMMARY_FIELDS))},
})


_TEXT = MappingProxyType({"type": "string"})
_BODIES = MappingProxyType({
    "login": {"type": "object", "required": ["user", "password"],
              "properties": {"user": dict(_TEXT), "password": {"type": "string", "format": "password"}}},
    "exchange": {"type": "object", "required": ["code"], "properties": {"code": dict(_TEXT)}},
    "ack": {"type": "object", "properties": {
        "store": {"type": "string", "description": "the store's name (needed when the client has several)"},
        "job": {"type": "string", "description": "the job (needed with all, or for a job id several jobs have)"},
        "target": {"type": "string", "description": "a batch's job id or a run's id"},
        "all": {"type": "boolean", "description": "the job's failed and rejected scopes and failed run, held ones "
                                                  "aside (as `state ack --job`)"},
        "note": {"type": "string", "maxLength": MAX_NOTE}}},
})
# (path, method, operationId, summary, query parameters, body, open to anyone)
_ACTIONS = (
    ("/v1/me", "get", "get_me", "who the caller is: id, name, what an acknowledgement records as them, the clients "
                                "they may acknowledge in", (), None, False),
    ("/v1/login", "post", "sign_in", "a console user's sign-in: a session {token, expires_at, name}; 401 for any "
                                     "failure, 429 while the name or address waits", (), "login", True),
    ("/v1/login/exchange", "post", "exchange_sign_in_code", "the session a single sign-on's one-time code stands for "
                                                            "(once, within a minute)", (), "exchange", True),
    ("/v1/clients/{client}/acks", "post", "acknowledge", "acknowledge an item (target) or a job's items (all: true): "
                                                         "403 for a caller the client's ack_principals do not list, "
                                                         "409 for an item that needs no one, 501 for a DuckDB store",
     (), "ack", False),
    ("/v1/clients/{client}/acks", "delete", "undo_job_acknowledgements", "undo every acknowledgement of a job",
     ("store", "job", "all"), None, False),
    ("/v1/clients/{client}/acks/{target}", "delete", "undo_acknowledgement", "undo an item's acknowledgement (409: "
                                                                             "it has none)", ("store", "job"), None,
     False),
)


def _operation(path, operation, summary, filters, body=None):
    parameters = [{"name": name, "in": "path", "required": True, "schema": {"type": "string"}}
                  for name in ("client", "job", "job_id", "run_id", "target") if "{%s}" % name in path]
    parameters += [{"name": name, "in": "query", "required": False, "schema": dict(_FILTERS[schema])}
                   for name, schema in (item if isinstance(item, tuple) else (item, item) for item in filters)]
    found = {"operationId": operation, "summary": summary, "parameters": parameters, "responses": {
        "200": {"description": summary, "content": {"application/json": {"schema": {"type": "object"}}}},
        "404": {"description": "no such client, or one the caller may not pick"},
        "default": {"description": "an error", "content": {"application/json": {"schema": dict(_ERROR)}}}}}
    if body:
        found["requestBody"] = {"required": True, "content": {"application/json": {"schema": dict(_BODIES[body])}}}
    return found


def openapi(authenticated):
    """OpenAPI 3.1 of the console's API (`authenticated`: callers send a bearer token)."""
    paths = {path: {"get": _operation(path, operation, summary, filters)}
             for path, (operation, summary, filters) in _ROUTES.items()}
    paths["/v1/clients/{client}/job-runs/{run_id}/log/download"]["get"]["responses"]["200"]["content"] = {
        "application/gzip": {}, "application/x-ndjson": {}}
    for path, method, operation, summary, filters, body, anyone in _ACTIONS:
        paths.setdefault(path, {})[method] = _operation(path, operation, summary, filters, body)
        if anyone and authenticated:
            paths[path][method]["security"] = []
    document = {"openapi": "3.1.0", "info": {"title": "StreamWright console", "version": "1",
                                             "description": "Read-only, but for acknowledgements. Job health: %s." %
                                                            ", ".join(HEALTHS)},
                "paths": paths}
    if authenticated:
        document["components"] = {"securitySchemes": {"bearer": {"type": "http", "scheme": "bearer"}}}
        document["security"] = [{"bearer": []}]
    return document
