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
"""Who calls the console: serve's Authenticator (API keys, JWTs), and the console's own sessions (auth.login), each
console user's checked against their database (streamwright.console.auth.users)."""

from types import MappingProxyType

from streamwright.core.http_service.auth import Authenticator
from streamwright.core.http_service.errors import RequestError

__all__ = ["ConsoleAuthenticator"]


class ConsoleAuthenticator:
    """serve's Authenticator (API keys, JWTs), and the console's own sessions (auth.login)."""

    def __init__(self, console, sessions=None, users=None, base=None):
        self.sessions, self.users = sessions, users
        self.base = base or Authenticator(console)

    def authenticate(self, authorization):
        scheme, _, token = (authorization or "").partition(" ")
        token = token.strip()
        if self.sessions is not None and scheme.lower() == "bearer" and token.count(".") == 2:
            principal = self.sessions.read(token)
            if principal is not None:
                if principal.kind == "user" and (self.users is None or not self.users.current(principal)):
                    raise RequestError(401, "unauthorized", "the session ended: sign in again",
                                       MappingProxyType({"WWW-Authenticate": "Bearer"}))
                return principal
        return self.base.authenticate(authorization)
