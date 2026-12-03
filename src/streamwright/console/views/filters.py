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

"""
The lists' filters, `filter=FIELD:OP:VALUE` (repeatable, all must hold; OP: contains, not_contains, equals, not_equals,
starts_with; case aside): checked against a list's fields (ValueError otherwise), then split: the `store` conditions
pick the stores read, the others go to the list's own read (streamwright.core.jobs.state.conditions).
"""

import dataclasses

from streamwright.core.jobs.state.conditions import OPS, meets

__all__ = ["ATTENTION_FIELDS", "JOB_FIELDS", "JOB_RUN_FIELDS", "JOB_SUMMARY_FIELDS", "LEASE_FIELDS", "MAX_FILTERS",
           "SERVE_RUN_FIELDS", "by_store", "parse_filters"]

MAX_FILTERS = 10
JOB_FIELDS = ("job", "scope", "store")
JOB_SUMMARY_FIELDS = ("job", "store")
JOB_RUN_FIELDS = ("job", "run", "store", "error")
SERVE_RUN_FIELDS = ("job", "run", "caller", "store", "error")
LEASE_FIELDS = ("job", "token", "holder", "store")
ATTENTION_FIELDS = ("job", "scope", "store", "error")


def parse_filters(values, fields):
    """The (field, op, value) conditions of `values` (FIELD:OP:VALUE texts; the value may hold `:`)."""
    found = []
    for text in values or ():
        field, _, rest = str(text).partition(":")
        op, colon, value = rest.partition(":")
        if not colon or field not in fields or op not in OPS or not value:
            raise ValueError("filter: FIELD:OP:VALUE, FIELD one of %s, OP one of %s (got %r)" % (
                ", ".join(fields), ", ".join(OPS), text))
        found.append((field, op, value))
    if len(found) > MAX_FILTERS:
        raise ValueError("filter: at most %d" % MAX_FILTERS)
    return tuple(found)


def by_store(opened, conditions):
    """(the OpenClient narrowed to the stores whose names meet the `store` conditions, the other conditions)."""
    mine = [condition for condition in conditions if condition[0] == "store"]
    rest = tuple(condition for condition in conditions if condition[0] != "store")
    if not mine:
        return opened, rest
    kept = {name for name in opened.client.stores if meets(mine, {"store": name})}
    return dataclasses.replace(opened, stores={name: store for name, store in opened.stores.items() if name in kept},
                               errors={name: error for name, error in opened.errors.items() if name in kept}), rest
