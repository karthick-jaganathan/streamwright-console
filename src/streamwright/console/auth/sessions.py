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
Console sessions: what the page sends back (`Authorization: Bearer`) once a person signed in on the login page, a
token the console signs (HS256 with auth.login.session_secret_env) naming them, that ends at its expiry
(auth.login.session_ttl). Nothing is stored: a new secret signs everyone out. A console user's session carries a
fingerprint of their password's hash, so a new password or their removal ends it (streamwright.console.auth.users).
The token is a JWT of the console's own: a provider's JWT (asymmetric keys) is never one, nor the other way round.
"""

import datetime
import time
from types import MappingProxyType

import jwt
from streamwright.core.http_service.auth import Principal

__all__ = ["KINDS", "Sessions"]

KINDS = ("user", "sso")                           # a console user's session, a single sign-on's
_AUDIENCE = "streamwright-console"
_CLAIMS = ("name", "email", "groups", "pw")       # the person's: what the console shows, records and matches


class Sessions:
    """Issues and reads the sessions of auth.login (`clock`: the time a session starts, in seconds)."""

    def __init__(self, login, clock=time.time):
        self._secret, self.seconds, self._clock = login.session_secret, login.session_seconds, clock

    def issue(self, principal):
        """{token, expires_at} of a session of `principal` (a Principal of kind user or sso)."""
        now = int(self._clock())
        claims = {"iss": _AUDIENCE, "aud": _AUDIENCE, "iat": now, "exp": now + self.seconds, "kind": principal.kind,
                  "sub": principal.name}
        claims.update((key, principal.claims[key]) for key in _CLAIMS if principal.claims.get(key) is not None)
        expires = datetime.datetime.fromtimestamp(claims["exp"], datetime.UTC)
        return {"token": jwt.encode(claims, self._secret, algorithm="HS256"),
                "expires_at": expires.isoformat().replace("+00:00", "Z")}

    def read(self, token):
        """The Principal a session token names, or None (not one of this console's, changed, or expired)."""
        try:
            claims = jwt.decode(token, self._secret, algorithms=["HS256"], audience=_AUDIENCE, issuer=_AUDIENCE,
                                options={"require": ["exp", "iat", "iss", "aud", "sub"]})
        except jwt.PyJWTError:
            return None
        if claims.get("kind") not in KINDS or not isinstance(claims.get("sub"), str) or not claims["sub"]:
            return None
        return Principal(claims["kind"], claims["sub"], MappingProxyType({key: claims[key] for key in _CLAIMS
                                                                          if key in claims}))
