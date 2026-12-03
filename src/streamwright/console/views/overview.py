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
What the console's Overview shows of an open client: each store read once - its jobs' health, its pending migrations,
its leases past their expiry, each job's latest run, and what of them needs a person, light, with its acknowledgement
(`state ack`) - then the overview's counts, and the attention list (attention.py) filtered, counted and paged, the
items of a page read in full. As in reads, each function takes an OpenClient and returns (result, failed store names).
"""

import datetime

from streamwright.core.jobs.state.attention import NEEDS, batch_items, run_items, store_index, with_acks
from streamwright.core.jobs.state.conditions import meets

from streamwright.console.views import attention as needs
from streamwright.console.views.filters import by_store
from streamwright.console.views.reads import HEALTHS, each_store, in_full, store_errors

__all__ = ["ACKED", "attention", "overview"]

ACKED = ("no", "yes", "all")                    # the attention list: needs a person, acknowledged, both


def _time(text):
    return datetime.datetime.fromisoformat(str(text).replace("Z", "+00:00")) if text else None


def _store_summary(store):
    """A store's jobs, its pending migrations, its leases past their expiry, each job's latest run (none until the
    store has its tables) and what of them needs a person, light, with its acknowledgement."""
    pending = store.migrations().pending()
    index = store_index(store)
    runs = [] if pending else store.latest_runs()
    items = batch_items(index) + run_items(runs)
    with_acks(store, items, pending)
    return {"index": index, "pending": pending, "runs": runs, "items": items,
            "expired": [lease for lease in store.all_leases() if not lease["held"] and lease["expires_at"]]}


def _summaries(opened):
    """
    Each store read once (a store that fails is not tried again in the pass): (its summary by store name, failed store
    names, the stores as the overview lists them, every item that needs a person, light: the batches' by health -
    failed, held, rejected - newest first, then the runs', the expired leases', the migrations' and the stores').
    """
    found, failed = each_store(opened, _store_summary)
    errors = store_errors(opened, failed)
    stores = [{"name": name, "reachable": name not in errors, "error": errors.get(name),
               "migrations_pending": found[name]["pending"] if name in found else []} for name in opened.client.stores]
    batch, runs = [], []
    for name, part in found.items():
        for item in part["items"]:
            item["store"] = name
            if "entry" in item:
                item["entry"] = dict(item["entry"], store=name)
                batch.append(item)
            else:
                runs.append(item)
    batch.sort(key=lambda item: (item["job"], item["scope"], item["store"]))
    batch.sort(key=lambda item: item["entry"]["batch"]["created_at"] or "", reverse=True)     # equals: newest first
    batch.sort(key=lambda item: NEEDS.index(item["entry"]["health"]))
    expired = {name: part["expired"] for name, part in found.items()}
    return found, failed, stores, batch + runs + needs.other_items(expired, stores)


def overview(opened, *, since=None, until=None, now=None):
    """
    The client's stores (reachable, pending migrations), its jobs and scopes, and of what happened in [since, until)
    (aware datetimes; with neither, any time) as the attention list places it: its scopes counted by health (each by
    its newest batch's end, or start while it runs), its failed runs (jobs whose latest run failed where no batch shows
    it) and, of the cards' items, how many a person acknowledged. `attention`: how many items need a person, any time
    (the menu's badge); the items are `attention`'s.
    """
    now = now or datetime.datetime.now(datetime.UTC)
    found, failed, stores, items = _summaries(opened)
    indexed = [entry for part in found.values() for entry in part["index"]]
    shown = [entry for entry in indexed
             if _within(entry["batch"].get("finished_at") or entry["batch"]["created_at"], since, until, now)]
    happened = [item for item in items if _happened(item, since, until, now)]
    counts = {health: sum(1 for entry in shown if entry["health"] == health) for health in HEALTHS}
    acked = [needs.group_of(item) for item in happened if item["ack"]]
    names = {entry["batch"]["job_name"] for entry in indexed} | {run["job_name"] for part in found.values()
                                                                for run in part["runs"]}
    counts.update(failed_runs=sum(1 for item in happened if item["kind"] == "run"),     # failures no batch shows
                  attention=sum(1 for item in items if not item["ack"]), jobs=len(names), scopes=len(indexed),
                  acknowledged={"failed": acked.count("failed"), "held": acked.count("held"),
                                "rejected": acked.count("rejected"), "failed_runs": acked.count("run")})
    return {"client": opened.client.id, "name": opened.client.name, "stores": stores, "counts": counts}, failed


def _within(text, since, until, now):
    """Whether a time (ISO text; none: now) is in [since, until)."""
    when = _time(text) or now
    return (since is None or when >= since) and (until is None or when < until)


def _happened(item, since, until, now):
    """Whether an item happened in [since, until): one with no time (a store down) happens now."""
    return _within(item.get("since"), since, until, now)


def _fill(opened, items, now):
    """Reads the batch items of `items` not read yet in full (in place); the stores that failed."""
    todo = [item for item in items if "entry" in item and "attempts" not in item]
    if not todo:
        return []
    rows, failed = in_full(opened, [item["entry"] for item in todo], now, acks=False, keys=True)
    found = {(row["store"], row["job"], row["scope"]): row for row in rows}
    for item in todo:
        row = found.get((item["store"], item["job"], item["scope"]))
        if row is not None:                       # else purged since the index was read
            item.update(needs.with_details(item, row))
    return failed


def _shown(item):
    shown = {key: value for key, value in item.items() if key not in ("entry", "key")}
    shown.setdefault("detail", None)
    return dict(shown, commands=needs.item_commands(item))


def attention(opened, *, kind=None, acked="no", since=None, until=None, conditions=(), limit=50, offset=0, now=None):
    """
    A page of what needs a person (`acked` no, the default), of what a person acknowledged (yes) or both (all), in
    the overview's order: the items that meet the filter `conditions` (filters.ATTENTION_FIELDS; error: the item's
    detail), that happened in [since, until) (aware datetimes) and, of those, of one `kind` (attention.KINDS). With
    `total` (after every filter), `counts` (each kind's) and `needs_attention` and `acknowledged` (each tab's), before
    the kind filter, and `jobs`: per store and job listed, the command that acknowledges (or undoes) its items in one
    go. Only the page is read in full.
    """
    now = now or datetime.datetime.now(datetime.UTC)
    opened, conditions = by_store(opened, conditions)
    _, failed, _, items = _summaries(opened)
    where = tuple(condition for condition in conditions if condition[0] != "error")
    errors = tuple(condition for condition in conditions if condition[0] == "error")
    shown = [item for item in items if _happened(item, since, until, now) and meets(where, {
        "job": item.get("job"), "scope": item.get("scope"), "store": item["store"]})]
    if errors:                                    # the details of every item shown, to meet them
        failed = failed + _fill(opened, shown, now)
        shown = [item for item in shown if meets(errors, {"error": item.get("detail")})]
    tabs = {"no": [item for item in shown if not item["ack"]], "yes": [item for item in shown if item["ack"]]}
    chosen = shown if acked == "all" else tabs[acked]
    counts = {name: sum(1 for item in chosen if needs.group_of(item) == name) for name in needs.KINDS}
    listed = [item for item in chosen if kind is None or needs.group_of(item) == kind]
    page = listed[offset:offset + limit]
    failed = failed + _fill(opened, page, now)
    jobs = [] if acked == "all" else needs.job_commands(
        [item for item in items if bool(item["ack"]) == (acked == "yes")], acked == "yes",
        {(item["store"], item.get("job")) for item in listed})
    return {"client": opened.client.id, "items": [_shown(item) for item in page], "total": len(listed),
            "counts": counts, "needs_attention": len(tabs["no"]), "acknowledged": len(tabs["yes"]), "jobs": jobs,
            "limit": limit, "offset": offset, "errors": store_errors(opened, failed)}, failed
