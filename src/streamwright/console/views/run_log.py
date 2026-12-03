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
A run's own log file (sw_run_logs, written with --log-dir), as the console shows it: where it is, and a page of its
lines read from the store's logs.dir (core's run_log_read); or why this host cannot read it: the file is on another
host, retention deleted it, or its path is not that run's (refused).
"""

from streamwright.core.runtime.logs.run_log_read import LogPathError, RunLogReader, resolve

from streamwright.console.views.job_runs import LOG_FIELDS, PENDING, history
from streamwright.console.views.reads import each_store, only_store

__all__ = ["is_pending", "log_entry", "log_page", "log_reader"]


def log_entry(opened, store_name, run_id, job=None):
    """
    (the run's sw_run_logs row, failed stores): None when it has none; PENDING when the store's tables need a
    migration; {"several": why} for a run id several jobs have (without `job`).
    """
    def read(store):
        try:
            return store.get_run_log(job, run_id)
        except ValueError as exc:                 # the run id is several jobs'
            return {"several": str(exc)}

    found, failed = each_store(only_store(opened, store_name), history(read))
    return found.get(store_name), failed


def log_reader(directory, entry, run_id):
    """(the reader of the run's file under `directory`, None) or (None, (reason, why)): refused, missing, unreadable."""
    try:
        return RunLogReader(resolve(directory, entry, entry["job_name"], run_id), entry.get("blocks")), None
    except LogPathError as exc:
        return None, ("refused", str(exc))
    except FileNotFoundError:
        return None, ("missing", "not in this host's log folder: the run wrote it on %s, or it is past its "
                                 "retention" % (entry.get("host") or "another host"))
    except OSError as exc:
        return None, ("unreadable", "this host cannot read it: %s" % (exc.strerror or exc))


def log_page(directory, entry, run_id, **page):
    """
    {log: where the run's log is (its sw_run_logs row: host, path, status, sizes, counts, times), readable, and a page
    of its lines (RunLogReader.page's: lines, before, after, more, reset); or reason (refused, missing, unreadable) and
    message: why this host cannot read it}.
    """
    shown = {"log": {key: entry.get(key) for key in LOG_FIELDS}}
    reader, problem = log_reader(directory, entry, run_id)
    if reader is not None:
        try:
            return dict(shown, readable=True, reason=None, message=None, **reader.page(**page))
        except OSError as exc:                    # deleted (retention) or compressed while it was read
            problem = ("missing", "it went while it was read: %s" % (exc.strerror or exc))
    return dict(shown, readable=False, reason=problem[0], message=problem[1], lines=[], before=None, after=None,
                more=False, reset=False)


def is_pending(found):
    return isinstance(found, str) and found == PENDING
