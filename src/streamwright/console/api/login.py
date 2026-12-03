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
The login page's routes, a part of the console's API (streamwright.console.api.app): what the page offers, a console
user's sign-in, single sign-on (streamwright.console.auth.sso), and who the caller is.

    GET  /v1/config           whether the page asks to sign in, and how (login: {users, sso})
    POST /v1/login            {user, password} -> {token, expires_at, name}: a session (401 for any failure; 429
                              while the name or address waits)
    GET  /login/sso           to the provider; it sends the person back to /login/callback
    GET  /login/callback      back to the page with a one-time code (#/signed-in?code=...)
    POST /v1/login/exchange   {code} -> {token, expires_at, name}: the session the code stands for (once, 60 s)
    GET  /v1/me               {id, kind, name, recorded_as, acknowledges: [client ids]}

A session is sent as `Authorization: Bearer`; signing out is the page forgetting it.
"""

import ipaddress
import logging
from types import MappingProxyType

from starlette.concurrency import run_in_threadpool
from starlette.responses import RedirectResponse
from streamwright.core.http_service.errors import RequestError

from streamwright.console.api.query import json_body, parse_query
from streamwright.console.auth.access import display_name, may_ack, may_pick, recorded_as
from streamwright.console.auth.sso import SsoError
from streamwright.console.auth.throttle import WAIT_SECONDS
from streamwright.console.auth.users import UsersUnreachableError
from streamwright.console.db.users import USER_ID

__all__ = ["LoginRoutes"]

LOG = logging.getLogger("streamwright.console")
_NO_STORE = MappingProxyType({"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})


def _address(request):
    return request.client.host if request.client else "-"


def _callback_url(request):
    """Where the provider sends the person back: https (the proxy's TLS), but on a loopback address."""
    url = request.url_for("sso_callback")
    try:
        loopback = ipaddress.ip_address((url.hostname or "").strip("[]")).is_loopback
    except ValueError:
        loopback = url.hostname == "localhost"
    return str(url if loopback else url.replace(scheme="https"))


class LoginRoutes:
    """The login routes of the console's API (self.console, self.sessions, self.users, self.sso, self.throttle)."""

    async def config(self, request, principal):
        login = self.console.login
        return {"auth": self.console.has_auth,
                "login": None if login is None else {"users": login.users is not None,
                                                     "sso": login.sso.label if login.sso else None}}

    async def login(self, request, principal):
        if self.users is None:
            raise RequestError(404, "not-found", "console.yaml's auth.login has no users")
        body = await json_body(request, ("user", "password"))
        user, password = body.get("user"), body.get("password")
        if not isinstance(user, str) or not isinstance(password, str) or not user.strip() or not password:
            raise RequestError(400, "bad-body", "give user and password")
        user, address = user.strip(), _address(request)
        if self.throttle.waiting(user, address):
            LOG.warning("sign-in of %r from %s refused: too many failures, it waits a minute", user, address)
            raise RequestError(429, "wait", "too many failed sign-ins: try again in a minute",
                               {"Retry-After": str(WAIT_SECONDS)})
        try:
            found = await run_in_threadpool(self.users.sign_in, user if USER_ID.match(user) else "", password)
        except UsersUnreachableError:
            raise RequestError(503, "users-unreachable", "the console users cannot be read: the console's log says "
                                                         "why") from None
        if found is None:
            self.throttle.failed(user, address)
            LOG.warning("sign-in of %r from %s failed", user, address)
            raise RequestError(401, "sign-in-failed", "the user name or password is not right")
        self.throttle.succeeded(user)
        LOG.info("%s signed in from %s", found.id, address)
        return {**self.sessions.issue(found), "name": display_name(found)}

    async def me(self, request, principal):
        parse_query(request, ())
        visible = [client for client in self.console.clients.values() if may_pick(self.console, principal, client)]
        return {"id": principal.id, "kind": principal.kind, "name": display_name(principal),
                "recorded_as": recorded_as(principal),
                "acknowledges": [client.id for client in visible if may_ack(self.console, principal, client)]}

    # --- single sign-on --------------------------------------------------------------------------------------

    def _sso(self):
        if self.sso is None:
            raise RequestError(404, "not-found", "console.yaml's auth.login has no sso")
        return self.sso

    async def sso_start(self, request, principal):
        sso = self._sso()
        try:
            target = await run_in_threadpool(sso.start, _callback_url(request))
        except SsoError as exc:                   # the provider cannot be reached: back to the login page
            LOG.warning("single sign-on cannot start: %s", exc)
            target = "/#/signed-out?error=sso"
        return RedirectResponse(target, status_code=302, headers=_NO_STORE)

    async def sso_callback(self, request, principal):
        sso, query = self._sso(), request.query_params
        try:
            code = await run_in_threadpool(sso.finish, query.get("state"), query.get("code"), query.get("error"))
        except SsoError as exc:
            LOG.warning("single sign-on from %s failed: %s", _address(request), exc)
            return RedirectResponse("/#/signed-out?error=sso", status_code=302, headers=_NO_STORE)
        return RedirectResponse("/#/signed-in?code=%s" % code, status_code=302, headers=_NO_STORE)

    async def sso_exchange(self, request, principal):
        body = await json_body(request, ("code",))
        found = self._sso().exchange(body.get("code")) if isinstance(body.get("code"), str) else None
        if found is None:
            raise RequestError(401, "sign-in-failed", "the sign-in code is not valid (it lasts a minute, once)")
        LOG.info("%s signed in with single sign-on from %s", found.id, _address(request))
        return {**self.sessions.issue(found), "name": display_name(found)}
