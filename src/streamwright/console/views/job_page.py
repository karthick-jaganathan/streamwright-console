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
The console's page of one job, every store's (or one's): its runs in a period (how many ended how, the median and p95
duration, the newest), its batches in that period (by status, rows written, outputs, rows applied and rejected, the
rejected rows grouped by error), and its scopes' health now. Takes an OpenClient; returns (result, failed store names).
"""

import math

from streamwright.console.views import reads
from streamwright.console.views.job_runs import PENDING, outputs_of, totals_of
from streamwright.console.views.reads import each_store, only_store, store_errors

__all__ = ["job_page"]

_RECENT = 20


def _percentile(durations, share):
    return durations[max(0, math.ceil(share * len(durations)) - 1)] if durations else None


def _merged(parts, key):
    """{name: {status: n}} of every store's part summed."""
    total = {}
    for part in parts:
        for name, by_status in part[key].items():
            entry = total.setdefault(name, {})
            for status, count in by_status.items():
                entry[status] = entry.get(status, 0) + count
    return total


def job_page(opened, job, *, since=None, until=None, store=None, now=None):
    """One job's page: runs and batches started in [since, until) (aware datetimes), its scopes' health now."""
    narrowed = only_store(opened, store) if store else opened

    def read(state):
        period, pending = {"since": since, "until": until}, state.migrations().pending()
        return {"pending": bool(pending), "counts": state.insight_counts(job, **period),
                "runs": {"statuses": {}, "durations": []} if pending else state.run_stats(job, **period),
                "recent": [] if pending else state.list_runs(job, limit=_RECENT, **period),
                "outbox": state.insight_outbox(job, **period), "receipts": state.insight_receipts(job, **period),
                "rejections": state.insight_errors(job, limit=20, **period)}

    found, failed = each_store(narrowed, read)
    parts = list(found.values())
    statuses = {}
    for part in parts:
        for status, count in part["runs"]["statuses"].items():
            statuses[status] = statuses.get(status, 0) + count
    durations = sorted(duration for part in parts for duration in part["runs"]["durations"])
    ended = statuses.get("succeeded", 0) + statuses.get("failed", 0)
    counts = {"statuses": {}, "rows_written": sum(part["counts"]["rows_written"] for part in parts)}
    for part in parts:
        for status, count in part["counts"]["statuses"].items():
            counts["statuses"][status] = counts["statuses"].get(status, 0) + count
    receipts = {}
    for part in parts:
        for name, entry in part["receipts"].items():
            total = receipts.setdefault(name, {"rows": 0, "files": 0, "batches": 0})
            for key in total:
                total[key] += entry[key]
    outbox = _merged(parts, "outbox")
    recent = sorted(({"store": name, "job": run["job_name"], "run_id": run["run_id"], "status": run["status"],
                      "started_at": run["started_at"], "duration_ms": run["duration_ms"], "batches": run["batches"],
                      "passes": run["passes"], "failed_passes": run["failed_passes"],
                      "unbatched_failures": run["unbatched_failures"], "error": run["error_message"]}
                     for name, part in found.items() for run in part["recent"]),
                    key=lambda run: run["started_at"] or "", reverse=True)[:_RECENT]
    rejections = sorted((dict(entry, store=name) for name, part in found.items() for entry in part["rejections"]),
                        key=lambda entry: -entry["rows"])[:20]
    scopes, also_failed = reads.jobs(narrowed, job=job, limit=200, now=now)
    failed = failed + also_failed
    return {"client": opened.client.id, "job": job,
            "runs": {"statuses": statuses, "total": sum(statuses.values()),
                     "success_rate": round(100.0 * statuses.get("succeeded", 0) / ended, 1) if ended else None,
                     "median_ms": _percentile(durations, 0.5), "p95_ms": _percentile(durations, 0.95)},
            "totals": totals_of(counts, outbox), "outputs": outputs_of(receipts, outbox), "rejections": rejections,
            "recent_runs": recent, "scopes": scopes["jobs"], "scope_counts": scopes["counts"],
            "errors": dict(store_errors(narrowed, failed),
                           **{name: PENDING for name, part in found.items() if part["pending"]})}, failed
