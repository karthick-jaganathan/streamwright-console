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
The console's Jobs list: each job once, every store's - its scopes' health now (the worst is the job's, and a job whose
latest run failed is failed), how many of its scopes' problems a person acknowledged, its latest run, and its runs and
the rows its batches wrote, applied, rejected and hold in a period. As in reads, a function takes an OpenClient and
returns (result, failed store names).
"""

from types import MappingProxyType

from streamwright.core.jobs.state.attention import batch_items, store_index, with_acks
from streamwright.core.jobs.state.conditions import meets

from streamwright.console.views.filters import by_store
from streamwright.console.views.job_runs import PENDING
from streamwright.console.views.reads import HEALTHS, each_store, store_errors

__all__ = ["JOB_SUMMARY_SORTS", "job_summaries"]

JOB_SUMMARY_SORTS = ("health", "job", "last", "runs")
_KEYS = MappingProxyType({"health": lambda job: HEALTHS.index(job["health"]), "job": lambda job: job["job"].lower(),
                          "last": lambda job: job["last"] or "", "runs": lambda job: job["runs"]["total"]})


def _store_jobs(store, since, until):
    """A store's part: its index, the jobs of its acknowledged scopes, its latest runs, runs and rows in the period."""
    pending = store.migrations().pending()
    index = store_index(store)
    items = batch_items(index)
    with_acks(store, items, pending)
    return {"index": index, "acked": [item["job"] for item in items if item["ack"]], "pending": bool(pending),
            "latest": [] if pending else store.latest_runs(),
            "runs": {} if pending else store.run_counts(since=since, until=until),
            "totals": store.job_totals(since=since, until=until)}


def _latest(*times):
    return max((time for time in times if time), default=None)          # ISO texts in UTC: they sort as times


def _merged(found):
    """
    Each job once, from every store's part (`found`: {store: part}), and the names of the jobs that ran in the period
    (a run started or a batch made in it).
    """
    jobs, ran = {}, set()

    def job_of(name, store):
        entry = jobs.setdefault(name, {"job": name, "health": "ok", "scopes": {}, "acknowledged": 0, "last_run": None,
                                       "runs": {"total": 0, "statuses": {}}, "stores": [], "last": None,
                                       "rows": {"written": 0, "applied": 0, "rejected": 0, "held": 0}})
        if store not in entry["stores"]:
            entry["stores"].append(store)
        return entry

    for store, part in found.items():
        for indexed in part["index"]:
            entry = job_of(indexed["batch"]["job_name"], store)
            entry["scopes"][indexed["health"]] = entry["scopes"].get(indexed["health"], 0) + 1
            entry["last"] = _latest(entry["last"], indexed["batch"]["created_at"])
        for name in part["acked"]:
            job_of(name, store)["acknowledged"] += 1
        for run in part["latest"]:
            entry = job_of(run["job_name"], store)
            if entry["last_run"] is None or (run["started_at"] or "") > (entry["last_run"]["started_at"] or ""):
                entry["last_run"] = {"store": store, "run_id": run["run_id"], "status": run["status"],
                                     "started_at": run["started_at"], "duration_ms": run["duration_ms"],
                                     "batches": run["batches"]}
            entry["last"] = _latest(entry["last"], run["started_at"])
        for name, statuses in part["runs"].items():
            ran.add(name)
            runs = job_of(name, store)["runs"]
            for status, count in statuses.items():
                runs["statuses"][status] = runs["statuses"].get(status, 0) + count
                runs["total"] += count
        for name, totals in part["totals"].items():
            ran.add(name)
            rows, outbox = job_of(name, store)["rows"], totals["outbox"]
            rows["written"] += totals["rows_written"]
            rows["applied"] += outbox.get("applied", 0) + outbox.get("sent", 0)
            rows["rejected"] += outbox.get("failed", 0)
            rows["held"] += outbox.get("in_flight", 0) + outbox.get("pending", 0)
    for entry in jobs.values():
        worst = next((health for health in HEALTHS if entry["scopes"].get(health)), "ok")
        entry["health"] = "failed" if (entry["last_run"] or {}).get("status") == "failed" else worst
        entry["stores"].sort()
    return list(jobs.values()), ran


def job_summaries(opened, *, job=None, health=None, since=None, until=None, sort="health", descending=None, limit=50,
                  offset=0, conditions=()):
    """
    A page of the client's jobs, each once, every store's (of one `job`, or those meeting the filter `conditions`,
    filters.JOB_SUMMARY_FIELDS) that ran in [since, until) (aware datetimes: a run started or a batch made in it; with
    neither, every job) and, of those, whose health is `health`: its scopes by health now, how many of them a person
    acknowledged, its latest run (any time), its runs started and the rows of its batches made in the period, its
    stores; sorted by `sort` (JOB_SUMMARY_SORTS: the worst health first by default, then the newest; `descending`
    defaults to True for last and runs). With `total` (after every filter), `counts`: each health's number of jobs
    before the health filter, and `outside`: the jobs the other filters would show that did not run in the period.
    """
    opened, conditions = by_store(opened, conditions)
    found, failed = each_store(opened, lambda store: _store_jobs(store, since, until))
    merged, ran = _merged(found)
    named = [entry for entry in merged if job in (None, entry["job"]) and meets(conditions, {"job": entry["job"]})]
    jobs = named if since is None and until is None else [entry for entry in named if entry["job"] in ran]
    counts = {name: sum(1 for entry in jobs if entry["health"] == name) for name in HEALTHS}
    listed = [entry for entry in jobs if health is None or entry["health"] == health]
    descending = sort in ("last", "runs") if descending is None else descending
    listed.sort(key=lambda entry: entry["job"].lower())
    listed.sort(key=_KEYS["last"], reverse=True)                        # equals: the newest first
    listed.sort(key=_KEYS[sort], reverse=descending)
    errors = dict(store_errors(opened, failed), **{name: PENDING for name, part in found.items() if part["pending"]})
    return {"client": opened.client.id, "jobs": listed[offset:offset + limit], "total": len(listed), "counts": counts,
            "outside": len(named) - len(jobs), "limit": limit, "offset": offset, "errors": errors}, failed
