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
The console users of auth.login.users, as the console signs them in: read from the console's own database
(streamwright.console.db.users) on sign-in, and again at most every CHECK_SECONDS for each session, so a new password,
or their removal, ends it. While the database cannot be read, a session stands.
"""

import hashlib
import logging
import threading
import time
from collections import OrderedDict
from types import MappingProxyType

from streamwright.core.http_service.auth import Principal
from streamwright.core.http_service.state_store import open_state
from streamwright.core.runtime.redact import Redactor

from streamwright.console.auth.passwords import check_password
from streamwright.console.db.users import ConsoleStore
from streamwright.console.views.stores import bounded

__all__ = ["CHECK_SECONDS", "Users", "UsersUnreachableError"]

LOG = logging.getLogger("streamwright.console")
CHECK_SECONDS = 60
_KEPT = 10000                                     # sessions remembered as checked at most


class UsersUnreachableError(Exception):
    """The console users' database cannot be read (the console's log says why)."""


def _fingerprint(password_hash):
    return hashlib.sha256(password_hash.encode("utf-8")).hexdigest()[:16]


class Users:
    """The console users of auth.login.users (a StateSpec): sign-ins, and whether a session's user is still current."""

    def __init__(self, spec, *, secrets=(), opener=None, clock=time.monotonic):
        """`secrets`: the values put in `spec` (masked in log lines)."""
        self._spec, self._clock, self._redact = spec, clock, Redactor()
        self._opener = opener or (lambda found: open_state(bounded(found), existing=True, read_only=True).as_family(
            ConsoleStore))
        self._store, self._lock, self._current = None, threading.Lock(), OrderedDict()
        for value in secrets:
            self._redact.add(value)

    def _get(self, user_id):
        try:
            with self._lock:
                if self._store is None:
                    self._store = self._opener(self._spec)
                store = self._store
            return store.get_user(user_id)
        except Exception as exc:                  # the driver's error, a file missing, no sw_console_users yet
            with self._lock:
                self._store = None
            LOG.warning("%s", self._redact("the console users cannot be read: %s: %s (their tables come from "
                                           "`streamwright console migrate --url URL`)" % (
                                               type(exc).__name__, str(exc).split("\n", 1)[0])))
            raise UsersUnreachableError(type(exc).__name__) from exc

    def sign_in(self, user_id, password):
        """The Principal of a console user whose password this is, or None; UsersUnreachableError."""
        found = self._get(user_id)
        if not check_password(password, found["password_hash"] if found else None):
            return None
        self._checked((user_id, _fingerprint(found["password_hash"])))
        return Principal("user", user_id, MappingProxyType({"name": found["name"],
                                                            "pw": _fingerprint(found["password_hash"])}))

    def _checked(self, key):
        """The user and password hash `key` were current just now."""
        with self._lock:
            self._current[key] = self._clock()
            self._current.move_to_end(key)
            while len(self._current) > _KEPT:
                self._current.popitem(last=False)

    def current(self, principal):
        """Whether a session's user still exists with the password it signed in with (asked at most every
        CHECK_SECONDS; while the database cannot be read, the session stands)."""
        key = (principal.name, principal.claims.get("pw"))
        with self._lock:
            if self._clock() - self._current.get(key, float("-inf")) < CHECK_SECONDS:
                return True
        try:
            found = self._get(principal.name)
        except UsersUnreachableError:
            return True
        if found is None or _fingerprint(found["password_hash"]) != key[1]:
            return False
        self._checked(key)
        return True
