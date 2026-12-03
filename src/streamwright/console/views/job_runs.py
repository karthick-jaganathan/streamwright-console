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
The console's run history of the client's stores (sw_runs): each run of a job, how it ended, and what failed in it -
also what failed before it had a batch (a lookup, a database the run could not reach), which no batch shows. A run's
batches are those it made or resumed (by its request id): their outputs, outbox and rows not applied, as a batch page
shows one batch's. As in reads, each function takes an OpenClient and returns (result, failed store names).
"""

from types import MappingProxyType

from streamwright.core.jobs.state.runs import RUN_SORTS

from streamwright.console.views.attention import ack_command, unack_command
from streamwright.console.views.filters import by_store
from streamwright.console.views.reads import ack_of, batch_row, each_store, only_store, store_errors

__all__ = ["FIX_COMMANDS", "JOB_RUN_SORTS", "LOG_FIELDS", "PENDING", "RUN_STATUSES", "history", "history_errors",
           "job_run", "job_run_batches", "job_run_rows", "job_runs", "outputs_of", "totals_of"]

FIX_COMMANDS = 5                               # retry and resend commands a run page lists (then state list)
JOB_RUN_SORTS = tuple(RUN_SORTS)
RUN_STATUSES = ("failed", "succeeded", "skipped", "busy")
PENDING = "migrations-pending"                 # a store whose tables lack the run history: `state migrate` adds it
# a run's log file as the console shows it (its sw_run_logs row: no blocks)
LOG_FIELDS = ("host", "path", "status", "bytes", "stored_bytes", "line_count", "error_count", "warning_count",
              "started_at", "finished_at")
_KEYS = MappingProxyType({"started": lambda run: run["started_at"] or "", "job": lambda run: run["job"],
                          "status": lambda run: run["status"], "duration": lambda run: run["duration_ms"] or 0})


def history(read):
    """read(store), or PENDING for a store that has no run history yet (reachable: its migrations are pending)."""
    return lambda store: PENDING if store.migrations().pending() else read(store)


def history_errors(opened, found, failed):
    """(the stores' values without the pending ones, their errors: unreachable, not created, migrations pending)."""
    pending = [name for name, value in found.items() if isinstance(value, str) and value == PENDING]
    return ({name: value for name, value in found.items() if name not in pending},
            dict(store_errors(opened, failed), **dict.fromkeys(pending, PENDING)))


def _shown(run, store):
    return {"store": store, "job": run["job_name"], "run_id": run["run_id"], "status": run["status"],
            "started_at": run["started_at"], "finished_at": run["finished_at"], "duration_ms": run["duration_ms"],
            "batches": run["batches"], "passes": run["passes"], "failed_passes": run["failed_passes"],
            "unbatched_failures": run["unbatched_failures"], "error": run["error_message"]}


def _log_shown(row):
    return None if row is None else {key: row.get(key) for key in LOG_FIELDS}


def _with_logs(opened, runs, logs):
    """Each run's `log` (LOG_FIELDS; None: no log file, or a store not in `logs`), read after the page is known."""
    wanted = {}
    for run in runs:
        run["log"] = None
        if run["store"] in logs:
            wanted.setdefault(run["store"], []).append(run["run_id"])
    if not wanted:
        return
    found, _ = each_store(opened, lambda store, run_ids: store.list_run_logs(run_ids), only=wanted)
    rows = {(name, row["job_name"], row["run_id"]): row for name, part in found.items() for row in part}
    for run in runs:                              # a store that failed meanwhile: its runs show no log
        run["log"] = _log_shown(rows.get((run["store"], run["job"], run["run_id"])))


def job_runs(opened, *, job=None, text=None, statuses=(), since=None, until=None, sort="started", descending=None,
             limit=50, offset=0, conditions=(), logs=()):
    """
    A page of the runs of the client's stores (of one `job`, or of jobs whose name holds `text`; meeting the filter
    `conditions`, filters.JOB_RUN_FIELDS) started in [since, until) (aware datetimes), sorted by `sort`
    (JOB_RUN_SORTS; newest first by default), with their `total` and each status's count. A run of a store in `logs`
    (those whose logs the caller sees) has its log file's `log` (LOG_FIELDS), the others None.
    """
    descending = sort in ("started", "duration") if descending is None else descending
    opened, conditions = by_store(opened, conditions)
    found, failed = each_store(opened, history(lambda store: (
        store.list_runs(job, statuses=statuses, since=since, until=until, text=text, sort=sort,
                        descending=descending, limit=offset + limit, conditions=conditions),
        {status: store.count_runs(job, statuses=(status,), since=since, until=until, text=text, conditions=conditions)
         for status in RUN_STATUSES})))
    found, errors = history_errors(opened, found, failed)
    shown = [_shown(run, name) for name, (runs, _) in found.items() for run in runs]
    shown.sort(key=lambda run: (run["started_at"] or "", run["run_id"]), reverse=True)       # equals: newest first
    shown.sort(key=_KEYS[sort], reverse=descending)
    counts = {status: sum(part[status] for _, part in found.values()) for status in RUN_STATUSES}
    page = shown[offset:offset + limit]
    _with_logs(opened, page, logs)
    return {"client": opened.client.id, "runs": page, "counts": counts,
            "total": sum(counts[status] for status in (statuses or RUN_STATUSES)), "limit": limit, "offset": offset,
            "errors": errors}, failed


def totals_of(counts, outbox):
    """A set of batches' totals: batches by status, rows written, and their outbox rows applied, rejected, held."""
    rows = {}
    for by_status in outbox.values():
        for status, count in by_status.items():
            rows[status] = rows.get(status, 0) + count
    return {"batches": sum(counts["statuses"].values()), "statuses": counts["statuses"],
            "rows_written": counts["rows_written"], "applied": rows.get("applied", 0) + rows.get("sent", 0),
            "rejected": rows.get("failed", 0), "in_flight": rows.get("in_flight", 0), "pending": rows.get("pending", 0)}


def outputs_of(receipts, outbox):
    """Each output of a set of batches: the rows and files its receipts hold (tables, files), its outbox by status."""
    return [{"name": name, "rows": (receipts.get(name) or {}).get("rows"),
             "files": (receipts.get(name) or {}).get("files", 0), "outbox": outbox.get(name, {})}
            for name in sorted(set(receipts) | set(outbox))]


def _run_of(store, run_id, job):
    """The run (its job's name found when not given) or {"several": why} or None."""
    try:
        return store.get_run(job, run_id)
    except ValueError as exc:
        return {"several": str(exc)}


def _fix(store, run, failed):
    """The commands that settle the run's batches: retry the first failed ones, resend held ones, then list them."""
    job, run_id = run["job_name"], run["run_id"]
    retry = store.insight_batches(job, run_id=run_id, status="failed", limit=FIX_COMMANDS) if failed else []
    commands = ["streamwright state retry --url \"$STATE_URL\" %s" % batch["batch_id"] for batch in retry]
    commands += ["streamwright state resend --url \"$STATE_URL\" %s" % batch_id
                 for batch_id in store.insight_held(job, run_id=run_id, limit=FIX_COMMANDS)]
    if failed > FIX_COMMANDS:
        commands.append("streamwright state list --url \"$STATE_URL\" --job %s --request-id %s --status failed "
                        "--limit %d" % (job, run_id, failed))
    return commands


def job_run(opened, store_name, run_id, job=None, *, log=False):
    """
    One run of a store: how it ended, what failed in it (`failures`: item, job ids, error), its batches' totals and
    outputs, its acknowledgement (a failed run's) and the commands that settle them; None when there is none. Without
    `job`, a run id that several jobs have is {"several": why}. `log`: with its log file's `log` (LOG_FIELDS; None
    without one, or without `log`).
    """
    def read(store):
        run = _run_of(store, run_id, job)
        if run is None or "several" in run:
            return run
        name = run["job_name"]
        counts, outbox = store.insight_counts(name, run_id=run_id), store.insight_outbox(name, run_id=run_id)
        ack = ack_of(store, name, run_id, "run" if run["status"] == "failed" else None)
        commands = _fix(store, run, counts["statuses"].get("failed", 0))
        if run["status"] == "failed":
            commands.append(unack_command(run_id) if ack else ack_command(run_id))
        return dict(run, totals=totals_of(counts, outbox),
                    outputs=outputs_of(store.insight_receipts(name, run_id=run_id), outbox), ack=ack,
                    commands=commands, log=_log_shown(store.get_run_log(name, run_id)) if log else None)

    found, failed = each_store(only_store(opened, store_name), history(read))
    found, _ = history_errors(opened, found, failed)
    run = found.get(store_name)
    if run is None or "several" in run:
        return run, failed
    return dict(_shown(run, store_name), owner_id=run["owner_id"], failures=run["failures"], totals=run["totals"],
                outputs=run["outputs"], ack=run["ack"], commands=run["commands"], log=run["log"]), failed


def job_run_batches(opened, store_name, run_id, job=None, *, status=None, limit=50, offset=0):
    """
    A page of the batches a run made or resumed (in one `status`), newest first, as a batch list shows them, each
    with its scope and whether the run resumed it; with their `total`. None when there is no such run.
    """
    def read(store):
        run = _run_of(store, run_id, job)
        if run is None or "several" in run:
            return run
        name = run["job_name"]
        batches = store.insight_batches(name, run_id=run_id, status=status, limit=limit, offset=offset)
        outbox = store.count_events(name, [batch["batch_id"] for batch in batches])
        statuses = store.insight_counts(name, run_id=run_id)["statuses"]
        return {"job": name, "counts": statuses, "total": statuses.get(status, 0) if status else sum(statuses.values()),
                "batches": [dict(batch_row(batch, outbox.get(batch["batch_id"])), scope=batch["scope"],
                                 resumed=(batch.get("engine_metadata") or {}).get("request_id") != run_id)
                            for batch in batches]}

    found, failed = each_store(only_store(opened, store_name), history(read))
    found, _ = history_errors(opened, found, failed)
    page = found.get(store_name)
    return (page if page is None or "several" in page else dict(page, run_id=run_id, store=store_name, limit=limit,
                                                               offset=offset)), failed


def job_run_rows(opened, store_name, run_id, job=None, *, limit=500):
    """
    The rows a run's batches did not apply (failed, in flight, pending; no values), at most `limit`, and its rejected
    rows grouped by output, tag and error code (`rejections`). None when there is no such run.
    """
    def read(store):
        run = _run_of(store, run_id, job)
        if run is None or "several" in run:
            return run
        name = run["job_name"]
        return {"job": name, "rejections": store.insight_errors(name, run_id=run_id),
                "rows": store.insight_rows(name, run_id=run_id, limit=limit)}

    found, failed = each_store(only_store(opened, store_name), history(read))
    found, _ = history_errors(opened, found, failed)
    page = found.get(store_name)
    return (page if page is None or "several" in page else dict(page, run_id=run_id, store=store_name,
                                                               limit=limit)), failed
