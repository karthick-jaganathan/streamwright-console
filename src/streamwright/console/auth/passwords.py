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
Console users' passwords: scrypt hashes (Python's standard library), kept as `scrypt$N$r$p$SALT$HASH` (base64), so a
stronger cost later leaves the stored ones readable. A check compares in constant time; one for a name that does not
exist runs against a stand-in hash, so its time does not tell that. Each check takes 32 MiB for a tenth of a second:
at most CHECKS_AT_ONCE run at once.
"""

import base64
import functools
import hashlib
import hmac
import secrets
import threading

__all__ = ["CHECKS_AT_ONCE", "MIN_LENGTH", "check_password", "hash_password", "password_problem"]

N, R, P = 2 ** 15, 8, 1                           # scrypt's cost: 128 * R * N bytes (32 MiB) a hash
MIN_LENGTH, MAX_LENGTH = 12, 1024
CHECKS_AT_ONCE = 4
_MAX_MEMORY = 128 * 1024 * 1024
_CHECKS = threading.BoundedSemaphore(CHECKS_AT_ONCE)


def _b64(data):
    return base64.b64encode(data).decode("ascii").rstrip("=")


def _unb64(text):
    return base64.b64decode(text + "=" * (-len(text) % 4), validate=True)


def _scrypt(password, salt, n, r, p):
    return hashlib.scrypt(password.encode("utf-8", "surrogatepass"), salt=salt, n=n, r=r, p=p, maxmem=_MAX_MEMORY,
                          dklen=32)


def password_problem(password):
    """Why `password` cannot be a console user's (too short or too long), or None."""
    if len(password) < MIN_LENGTH:
        return "a password has at least %d characters" % MIN_LENGTH
    return "a password has at most %d characters" % MAX_LENGTH if len(password) > MAX_LENGTH else None


def hash_password(password):
    """The scrypt hash of `password`, with a random salt and its cost."""
    salt = secrets.token_bytes(16)
    return "scrypt$%d$%d$%d$%s$%s" % (N, R, P, _b64(salt), _b64(_scrypt(password, salt, N, R, P)))


@functools.lru_cache(maxsize=1)
def _stand_in():
    return hash_password(secrets.token_urlsafe(24))


def check_password(password, stored):
    """Whether `password` is the one `stored` hashes; `stored` None (no such user): checked against a stand-in."""
    known = stored is not None
    try:
        name, n, r, p, salt, digest = (stored if known else _stand_in()).split("$")
        cost, salt, digest = (int(n), int(r), int(p)), _unb64(salt), _unb64(digest)
    except ValueError:                            # not a hash this module made
        return False
    if name != "scrypt" or len(password) > MAX_LENGTH:
        return False
    with _CHECKS:
        found = _scrypt(password, salt, *cost)
    return hmac.compare_digest(found, digest) and known
