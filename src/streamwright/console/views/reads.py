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
What the console shows of an open client, read from its stores: each job and scope's health and latest batch, a job's
batches, one batch, the leases and the serve runs (the overview's: `overview`). Every function takes an OpenClient and
returns (result, failed): `failed` names the stores a read could not reach (their error code goes in the result).
Outbox payloads and results, input rows, serve request bodies and response rows are never read here; error messages
are shown as the vendor or database wrote them, and may quote a value it rejected.

Health of a job and scope, from its latest batch:
  running   a batch in received, processing, committed or acked, and the job's lease is held
  held      rows whose outcome is unknown wait for `state resend` or `skip`; or a batch was interrupted (the next run
            resumes it)
  failed    the latest batch failed or was abandoned
  ok        the latest batch completed (or was skipped)
An acknowledgement (`state ack`) changes no health: it moves an item from Needs attention to Acknowledged.
"""

import datetime
import logging
from types import MappingProxyType

from streamwright.core.jobs.state.attention import batch_items, store_index, with_acks
from streamwright.core.jobs.state.conditions import meets

from streamwright.console.views import attention as needs
from streamwright.console.views.filters import by_store

__all__ = ["HEALTHS", "RUN_SORTS", "SORTS", "ack_of", "batch", "batch_row", "batches", "each_store", "in_full", "jobs",
           "leases", "only_store", "runs", "store_errors"]

LOG = logging.getLogger("streamwright.console")
HEALTHS = ("failed", "held", "rejected", "running", "ok")     # what needs a person first
SORTS = ("last", "job", "health", "duration", "rows", "store")
RUN_SORTS = ("queued", "job", "caller", "status", "run")
_DAY = datetime.timedelta(hours=24)
_ROW_LIMIT = 500


def each_store(opened, read, only=None):
    """
    {store: read(store)} of the reachable stores, the others in errors; (found, failed store names). With `only`
    ({store: value}): read(store, value) of those stores alone.
    """
    found, failed = {}, []
    for name, store in opened.stores.items():
        if only is not None and name not in only:
            continue
        try:
            found[name] = read(store) if only is None else read(store, only[name])
        except Exception as exc:                  # a driver's own error: the store is unreachable for now
            LOG.warning("%s", opened.redact("client %s, store %s: %s: %s" % (
                opened.client.id, name, type(exc).__name__, str(exc).splitlines()[0] if str(exc) else "")))
            failed.append(name)
    return found, failed


def store_errors(opened, failed):
    return {**opened.errors, **dict.fromkeys(failed, "unreachable")}


def batch_row(batch, outbox):
    """A batch as the console lists it (no manifest): status, times, rows written, its outbox by status, its error."""
    return {"job_id": batch["batch_id"], "status": batch["status"], "attempts": batch["attempts"],
            "failed_from": batch["failed_from"], "created_at": batch["created_at"], "started_at": batch["started_at"],
            "finished_at": batch["finished_at"], "updated_at": batch["updated_at"], "duration_ms": batch["duration_ms"],
            "rows_written": batch["rows_written"], "outbox": outbox or {},
            "request_id": (batch.get("engine_metadata") or {}).get("request_id"),
            "resumed_by": (batch.get("engine_metadata") or {}).get("resumed_by"), "error": batch["error"]}


def _tagged(tags, ignored):
    """"3 unclassified, 2 bad_email": rows by tag ({(tag, then): rows}), the ignored ones or the others, most first."""
    picked = sorted(((rows, tag) for (tag, then), rows in (tags or {}).items() if (then == "ignore") == ignored),
                    key=lambda item: (-item[0], item[1]))
    return ", ".join("%d %s" % item for item in picked)


def _issue(health, batch, unknown, *, rejected=0, outbox=None, tags=None):
    if health == "held":
        return ("%d row(s) with an unknown outcome: check the vendor, then resend or skip" % unknown if unknown
                else "interrupted while %s: the next run resumes it" % batch["status"])
    if health == "failed":
        return batch["error"] or batch["status"]
    ignored = sum(rows for (_, then), rows in (tags or {}).items() if then == "ignore")
    known = "%d ignored (%s)" % (ignored, _tagged(tags, True)) if ignored else None
    if health == "rejected":
        named = _tagged(tags, False)
        return "%d of %d row(s) rejected%s%s" % (rejected, max(rejected, sum((outbox or {}).values())),
                                                 " (%s)" % named if named else "", "; " + known if known else "")
    return known if health == "ok" else None


def _details(store, entries, now, *, acks=True, keys=False):
    """
    The rows shown of a store's index `entries`: each newest batch in full, its outbox and rejected rows by tag, last
    success, last 24 h, and (`acks`) the acknowledgement of what it needs; `keys`: the job key an abandoned one still
    claims (forget-key lets it go).
    """
    ids = {}
    for entry in entries:
        ids.setdefault(entry["batch"]["job_name"], []).append(entry["batch"]["batch_id"])
    batches, outbox, tags, claimed = {}, {}, {}, {}
    for job_name, batch_ids in ids.items():
        batches.update(((job_name, batch["batch_id"]), batch) for batch in store.batches_by_id(job_name, batch_ids))
        outbox.update(store.count_events(job_name, batch_ids))
        tags.update(store.rejected_tags(job_name, batch_ids))
        abandoned = [entry["batch"]["batch_id"] for entry in entries
                     if entry["batch"]["job_name"] == job_name and entry["batch"]["status"] == "abandoned"]
        if keys and abandoned:
            claimed.update(((job_name, batch_id), key) for batch_id, key in store.job_keys_of(job_name,
                                                                                            abandoned).items())
    counts, succeeded = store.batch_counts(now - _DAY, sorted(ids)), store.last_completed(sorted(ids))
    light = batch_items(entries) if acks else []
    with_acks(store, light)
    acked = {(item["job"], item["scope"]): item["ack"] for item in light}
    rows = []
    for entry in entries:
        key = (entry["batch"]["job_name"], entry["batch"]["scope"])
        batch, held, lease = batches.get((key[0], entry["batch"]["batch_id"])), entry["held"], entry["lease"]
        if batch is None:                         # purged since the index was read
            continue
        row = {"job": key[0], "scope": key[1], "health": entry["health"],
               "issue": _issue(entry["health"], batch, entry["unknown"], rejected=entry["rejected"],
                               outbox=outbox.get(batch["batch_id"]), tags=tags.get(batch["batch_id"])),
               "last": batch_row(batch, outbox.get(batch["batch_id"])), "last_success": succeeded.get(key),
               "day": counts.get(key, {}), "unknown_rows": entry["unknown"], "rejected_rows": entry["rejected"],
               "held_batch": (batch["batch_id"] if batch["batch_id"] in held else held[0]) if held else None,
               "lease": {"holder": lease["owner_id"], "expires_at": lease["expires_at"]} if lease else None,
               "ack": acked.get(key)}
        if keys:
            row["key"] = claimed.get((key[0], batch["batch_id"]))
        rows.append(row)
    return rows


def _when(text):
    return datetime.datetime.fromisoformat(str(text).replace("Z", "+00:00")) if text else None


_SORT_KEYS = MappingProxyType({
    "last": lambda entry: _when(entry["batch"]["created_at"]),
    "job": lambda entry: (entry["batch"]["job_name"].lower(), entry["batch"]["scope"].lower()),
    "health": lambda entry: HEALTHS.index(entry["health"]),
    "duration": lambda entry: entry["batch"]["duration_ms"],
    "rows": lambda entry: entry["batch"]["rows_written"],
    "store": lambda entry: entry["store"].lower(),
})


def _ordered(entries, sort, descending):
    """`entries` by `sort` (equal ones newest first; a missing value last, either way)."""
    entries = sorted(entries, key=lambda entry: (entry["batch"]["job_name"], entry["batch"]["scope"], entry["store"]))
    entries.sort(key=_SORT_KEYS["last"], reverse=True)
    key = _SORT_KEYS[sort]
    present = sorted((entry for entry in entries if key(entry) is not None), key=key, reverse=descending)
    return present + [entry for entry in entries if key(entry) is None]


def _matches(entry, text, since, until):
    created = _when(entry["batch"]["created_at"])
    found = " ".join((entry["batch"]["job_name"], entry["batch"]["scope"], entry["store"])).lower()
    return ((not text or text.lower() in found) and (since is None or (created and created >= since))
            and (until is None or (created and created < until)))


def jobs(opened, *, health=None, text=None, since=None, until=None, sort="last", descending=None, store=None,
         limit=50, offset=0, now=None, job=None, conditions=()):
    """
    A page of the client's jobs and scopes, every store's (or `store`'s), of one `job` or all: those whose job, scope or
    store holds `text` and that meet the filter `conditions` (on job, scope and store), whose newest batch was made in
    [since, until) (aware datetimes) and, of those, whose health is `health`; sorted by `sort` (SORTS: newest first by
    default; `descending` defaults to True for last, duration and rows). With `total`
    (after every filter), `counts`: each health's number before the health filter, and `outside`: the jobs and scopes
    the text would show whose newest batch is outside [since, until). Only the page is read in full.
    """
    now = now or datetime.datetime.now(datetime.UTC)
    opened = only_store(opened, store) if store else opened
    found, failed = each_store(opened, store_index)
    named = [entry for entry in (dict(entry, store=name) for name, entries in found.items() for entry in entries)
             if _matches(entry, text, None, None) and job in (None, entry["batch"]["job_name"])
             and meets(conditions, {"job": entry["batch"]["job_name"], "scope": entry["batch"]["scope"],
                                    "store": entry["store"]})]
    listed = [entry for entry in named if _matches(entry, None, since, until)]
    counts = {name: sum(1 for entry in listed if entry["health"] == name) for name in HEALTHS}
    listed = [entry for entry in listed if health is None or entry["health"] == health]
    descending = sort in ("last", "duration", "rows") if descending is None else descending
    page = _ordered(listed, sort, descending)[offset:offset + limit]
    rows, also_failed = in_full(opened, page, now)
    failed = failed + also_failed
    return {"client": opened.client.id, "jobs": rows, "total": len(listed), "counts": counts,
            "outside": len(named) - sum(counts.values()), "limit": limit, "offset": offset,
            "errors": store_errors(opened, failed)}, failed


def in_full(opened, entries, now, **options):
    """The rows of index `entries` (of several stores) in full, in their order (`options`: _details'); (rows, failed
    store names)."""
    per_store = {}
    for entry in entries:
        per_store.setdefault(entry["store"], []).append(entry)
    found, failed = each_store(opened, lambda store, mine: _details(store, mine, now, **options), per_store)
    rows = {(name, row["job"], row["scope"]): dict(row, store=name) for name, items in found.items() for row in items}
    keys = ((entry["store"], entry["batch"]["job_name"], entry["batch"]["scope"]) for entry in entries)
    return [rows[key] for key in keys if key in rows], failed


def batches(opened, store_name, job, *, scope=None, status=None, limit=50):
    """A job's batches in one store, newest first, as `streamwright state list --json` lists them."""
    def read(store):
        found = store.find_batches(job_name=job, scope=scope, status=status, limit=limit)
        outbox = store.count_events(job, [batch["batch_id"] for batch in found])
        return [dict(batch_row(batch, outbox.get(batch["batch_id"])), scope=batch["scope"]) for batch in found]

    found, failed = each_store(only_store(opened, store_name), read)
    return {"client": opened.client.id, "store": store_name, "job": job, "batches": found.get(store_name, []),
            "errors": store_errors(only_store(opened, store_name), failed)}, failed


def batch(opened, store_name, job_id, job=None):
    """
    One batch: its record, a summary of its manifest (no row), its receipts and its outbox (no payload), its problem
    (failed, held, interrupted, rejected or none), its acknowledgement and the commands that settle it.
    """
    def read(store):
        matches = store.find_batches(job_name=job, batch_id=job_id, limit=2)
        if len(matches) != 1:
            return None
        found = matches[0]
        name, status = found["job_name"], found["status"]
        receipts = {output: {key: receipt.get(key) for key in ("destination", "rows", "files", "version",
                                                                "already_committed")}
                    for output, receipt in store.get_receipts(name, job_id).items()}
        problem = store.batch_problem(name, job_id, status)
        ack = ack_of(store, name, job_id, problem)
        key = store.job_keys_of(name, [job_id]).get(job_id) if status == "abandoned" else None
        return dict(batch_row(found, None), job=name, scope=found["scope"], job_key=found["job_key"],
                    manifest=_manifest(found["manifest"]), receipts=receipts,
                    outbox=store.outbox_counts(name, job_id),
                    outbox_rows=store.batch_outbox(name, job_id, ("failed", "in_flight", "pending"), _ROW_LIMIT),
                    problem=problem, ack=ack, commands=needs.batch_commands(
                        name, job_id, status, held=problem == "held", problem=problem, ack=ack, key=key))

    found, failed = each_store(only_store(opened, store_name), read)
    return found.get(store_name), failed


def ack_of(store, job_name, target, kind):
    """The acknowledgement ({by, at, note}) of a batch's or run's problem `kind` (none: None)."""
    item = {"kind": kind, "job": job_name, "job_id": target, "ack": None}
    if kind:
        with_acks(store, [item])
    return item["ack"]


def _manifest(manifest):
    """What a batch pinned, without its rows: its time and run, lock inputs, input rows' count and fingerprint."""
    manifest = manifest or {}
    shown = {"batch_ts": manifest.get("batch_ts"), "run_id": manifest.get("run_id")}
    if isinstance(manifest.get("inputs"), dict):
        inputs = manifest["inputs"]
        shown["inputs"] = {key: inputs.get(key) for key in ("config", "tokens") if key in inputs}
    if isinstance(manifest.get("input"), dict):
        shown["input"] = {key: manifest["input"].get(key) for key in ("rows", "sha256")}
    if manifest.get("messages"):
        shown["messages"] = len(manifest["messages"])
    for key in ("pinned", "carry"):                # their values come from data: only their names
        if manifest.get(key):
            shown[key] = sorted(manifest[key])
    return shown


def leases(opened, now=None, conditions=()):
    """Every lease of the client's stores (meeting the filter `conditions`): job, token, holder, epoch, expiry, held."""
    opened, conditions = by_store(opened, conditions)
    found, failed = each_store(opened, lambda store: store.all_leases(conditions))
    return {"client": opened.client.id, "leases": [
        {"store": name, "job": lease["job_name"], "token": lease["token"], "holder": lease["owner_id"],
         "holder_run": needs.holder_run(lease["owner_id"]), "epoch": lease["epoch"], "expires_at": lease["expires_at"],
         "held": lease["held"]}
        for name, items in found.items() for lease in items], "errors": store_errors(opened, failed)}, failed


# a run sort: (the store's column, the shown run's key, in the order the store gives)
_RUN_KEYS = MappingProxyType({
    "queued": ("created_at", lambda run: _when(run["created_at"])),
    "job": ("job_name", lambda run: run["job"].lower()),
    "caller": ("principal", lambda run: run["caller"].lower()),
    "status": ("status", lambda run: run["status"].lower()),
    "run": ("run_id", lambda run: run["run_id"].lower()),
})


def runs(opened, *, job=None, statuses=(), since=None, until=None, sort="queued", descending=None, limit=50,
         offset=0, conditions=()):
    """
    A page of the serve runs of the client's stores that are serve queues, made in [since, until) (aware datetimes)
    and meeting the filter `conditions` (filters.SERVE_RUN_FIELDS), sorted by `sort` (RUN_SORTS: newest first by
    default; `descending` defaults to True for queued), with their `total`: who asked, how it went; never inputs or
    rows.
    """
    column, key = _RUN_KEYS[sort]
    descending = sort == "queued" if descending is None else descending
    opened, conditions = by_store(opened, conditions)
    found, failed = each_store(opened, lambda store: (
        store.list_requests(job_name=job, statuses=statuses, since=since, until=until, sort=column,
                            descending=descending, limit=offset + limit, conditions=conditions),
        store.count_requests(statuses, job, since=since, until=until, conditions=conditions)))
    shown = [dict(_run(run), store=name) for name, (items, _) in found.items() for run in items]
    shown.sort(key=lambda run: (_when(run["created_at"]), run["run_id"]), reverse=True)      # equals: newest first
    shown.sort(key=key, reverse=descending)
    return {"client": opened.client.id, "runs": shown[offset:offset + limit],
            "total": sum(total for _, total in found.values()), "limit": limit, "offset": offset,
            "errors": store_errors(opened, failed)}, failed


def _run(run):
    result = run["result"] if isinstance(run["result"], dict) else {}
    summary = {"outputs": result.get("outputs") or [],
               "responses": {name: {key: entry.get(key) for key in ("total", "complete", "truncated", "expired")}
                             for name, entry in (result.get("responses") or {}).items()},
               "downloads": {name: len(entry.get("files") or ())
                             for name, entry in (result.get("downloads") or {}).items()}}
    return {"run_id": run["run_id"], "job": run["job_name"], "caller": run["principal"], "status": run["status"],
            "attempts": run["attempts"], "request_id": run["request_id"], "created_at": run["created_at"],
            "started_at": run["started_at"], "finished_at": run["finished_at"], "error_code": run["error_code"],
            "error_message": run["error_message"], "result": summary}


def only_store(opened, store_name):
    """The OpenClient narrowed to one store (KeyError for a store the client does not have)."""
    if store_name not in opened.client.stores:
        raise KeyError(store_name)
    narrowed = type(opened)(opened.client, opened_at=opened.opened_at, redact=opened.redact)
    if store_name in opened.stores:
        narrowed.stores = {store_name: opened.stores[store_name]}
    if store_name in opened.errors:
        narrowed.errors = {store_name: opened.errors[store_name]}
    return narrowed

