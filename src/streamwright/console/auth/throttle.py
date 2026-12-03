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
"""Failed sign-ins slow down: a name waits WAIT_SECONDS after NAME_FAILURES of them, an address after
ADDRESS_FAILURES (behind a proxy the address is the proxy's: it allows more)."""

import threading
import time
from collections import OrderedDict

__all__ = ["ADDRESS_FAILURES", "NAME_FAILURES", "WAIT_SECONDS", "Throttle"]

NAME_FAILURES, ADDRESS_FAILURES, WAIT_SECONDS = 5, 20, 60
_KEPT = 10000                                     # names and addresses remembered at most


class Throttle:
    """Failed sign-ins: a name waits WAIT_SECONDS after NAME_FAILURES of them, an address after ADDRESS_FAILURES."""

    def __init__(self, clock=time.monotonic):
        self._clock, self._failed, self._lock = clock, OrderedDict(), threading.Lock()

    def _recent(self, key):
        now = self._clock()
        times = [at for at in self._failed.get(key, ()) if now - at < WAIT_SECONDS]
        if times:
            self._failed[key] = times
        else:
            self._failed.pop(key, None)
        return times

    def waiting(self, name, address):
        with self._lock:
            return (len(self._recent(("name", name.lower()))) >= NAME_FAILURES or
                    len(self._recent(("address", address))) >= ADDRESS_FAILURES)

    def failed(self, name, address):
        with self._lock:
            for key in (("name", name.lower()), ("address", address)):
                self._failed[key] = [*self._recent(key), self._clock()]
                self._failed.move_to_end(key)
            while len(self._failed) > _KEPT:
                self._failed.popitem(last=False)

    def succeeded(self, name):
        with self._lock:
            self._failed.pop(("name", name.lower()), None)
