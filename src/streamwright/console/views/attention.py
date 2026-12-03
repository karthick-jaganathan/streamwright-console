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
What needs a person, on the console's Overview, as the page shows it: the chips (KINDS), the items no one acknowledges
(leases past their expiry, pending migrations, stores the console cannot reach), a light item in full, and the
`streamwright state` commands that settle each. Which jobs, scopes and runs need a person, and their
acknowledgements, are core's (streamwright.core.jobs.state.attention).
"""

import shlex
from types import MappingProxyType

from streamwright.core.jobs.state.attention import ACK_GROUPS, JOB_ACKS

__all__ = ["KINDS", "ack_command", "batch_commands", "group_of", "holder_run", "item_commands", "job_commands",
           "other_items", "unack_command", "with_details"]

# the overview's chips: held takes the interrupted batches, other the leases, migrations and stores down
KINDS = ("failed", "held", "rejected", "run", "other")
_STATE = 'streamwright state %s --url "$STATE_URL" %s'
_WHY = MappingProxyType({"unreachable": "could not connect: check the state url, the network and the database user",
                         "secrets-missing": "a secret has no value: check the client's lookups and secrets",
                         "secrets-failed": "a secret lookup failed: see the console log",
                         "not-created": "no database yet: the first run of its job creates it"})


def group_of(item):
    """The chip of KINDS an item counts under."""
    return ACK_GROUPS.get(item["kind"], "other")


def holder_run(owner):
    """The run id of a lease's holder (`<run id>/<host>:<pid>:<random>`, core's run_owner), or None."""
    run_id, slash, _ = (owner or "").partition("/")
    return run_id if slash and run_id else None


def other_items(expired, stores):
    """The items no one acknowledges: leases past their expiry ({store: leases}), pending migrations, stores down."""
    items = []
    for name, leases in expired.items():
        items.extend({"kind": "lease", "store": name, "job": lease["job_name"], "token": lease["token"],
                      "since": lease["expires_at"], "detail": "held by %s past its expiry: the next run takes it over"
                      % lease["owner_id"], "holder_run": holder_run(lease["owner_id"]), "ack": None, "commands": []}
                     for lease in leases)
    for store in stores:
        if store["migrations_pending"]:
            items.append({"kind": "migrations", "store": store["name"], "detail": "pending: %s" % ", ".join(
                store["migrations_pending"]), "ack": None, "commands": [(_STATE % ("migrate", "")).rstrip()]})
        if not store["reachable"] and store["error"] != "not-created":     # an empty store needs nobody
            items.append({"kind": "unreachable", "store": store["name"], "ack": None, "commands": [],
                          "detail": _WHY.get(store["error"], store["error"])})
    return items


def with_details(item, row):
    """A light batch item in full, from its job and scope's row (reads: its latest batch, issue, job key)."""
    last = row["last"]
    return dict(item, since=last["finished_at"] or last["created_at"], detail=row["issue"],
                attempts=last["attempts"], key=row.get("key"))


def ack_command(target):
    return _STATE % ("ack", target) + ' --note "..."'


def unack_command(target):
    return _STATE % ("unack", target)


def _forget_key(job, key):
    scope = " --scope %s" % shlex.quote(key["scope"]) if key["scope"] else ""
    return _STATE % ("forget-key", "--job %s%s %s" % (shlex.quote(job), scope, shlex.quote(key["job_key"])))


def item_commands(item):
    """
    What to run for an item: settle it (retry a failed batch, or let an abandoned one's job key go so its work runs
    again; resend or skip held rows; list rejected rows; see a run's failures), then acknowledge it; acknowledged, undo
    that. Leases, migrations and stores: as they were made.
    """
    if item["kind"] not in ACK_GROUPS:
        return item["commands"]
    target = item.get("job_id") or item.get("run_id")
    if item["ack"]:
        return [unack_command(target)]
    if item["kind"] == "failed" and item.get("status") == "abandoned":
        found = [_forget_key(item["job"], item["key"])] if item.get("key") else []
    else:
        found = {"failed": [_STATE % ("retry", target)],
                 "held": [_STATE % ("resend", target), _STATE % ("skip", target)],
                 "rejected": [_STATE % ("show", target)],                   # lists the rows
                 "interrupted": [],
                 "run": [_STATE % ("runs", "--run-id %s --job %s" % (target, shlex.quote(item["job"])))]}[item["kind"]]
    return [*found, ack_command(target)]


def batch_commands(job, batch_id, status, *, held, problem, ack, key):
    """
    A batch page's commands: retry or abandon it (failed), let its job key go (abandoned, a key it claims), resend or
    skip its rows in flight (`held`); acknowledge its `problem`, or undo the `ack`.
    """
    found = []
    if status == "failed":
        found += [_STATE % ("retry", batch_id), _STATE % ("abandon", batch_id)]
    if status == "abandoned" and key:
        found.append(_forget_key(job, key))
    if held:
        found += [_STATE % ("resend", batch_id), _STATE % ("skip", batch_id)]
    if ack:
        found.append(unack_command(batch_id))
    elif problem:
        found.append(ack_command(batch_id))
    return found


def job_commands(items, acked, shown):
    """
    Per store and job of `shown` ({(store, job)}), the command that acknowledges in one go what `state ack --job`
    takes of its `items` (every item of the tab, unfiltered) - or, `acked`, that undoes every acknowledgement of it;
    only for two or more.
    """
    counts = {}
    for item in items:
        if item["kind"] in (ACK_GROUPS if acked else JOB_ACKS):
            counts[(item["store"], item["job"])] = counts.get((item["store"], item["job"]), 0) + 1
    return [{"store": store, "job": job, "items": count,
             "command": unack_command("--job %s" % shlex.quote(job)) if acked
             else ack_command("--job %s" % shlex.quote(job))}
            for (store, job), count in sorted(counts.items()) if count > 1 and (store, job) in shown]
