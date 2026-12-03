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
Single sign-on with OpenID Connect (auth.login.sso): the authorization code flow, with PKCE, state and nonce.

1. GET /login/sso: the console makes a state, a nonce and a PKCE verifier (kept here PENDING_SECONDS) and sends the
   person to the provider's authorization endpoint (from ISSUER/.well-known/openid-configuration).
2. The provider sends them back to /login/callback with a code and the state: the console swaps the code (with the
   verifier, and the client secret when there is one) for tokens at the token endpoint, then checks the ID token: its
   signature (the provider's JWKS), issuer, audience (client_id), expiry and nonce.
3. The ID token names the person: subject, email (unless the provider says it is not verified), name, and the groups
   console.yaml lists (its `groups` claim). The page gets a one-time code (CODE_SECONDS, once) in its address, and
   swaps it for the console's session: no token travels in an address.
What is in flight lives in this process: run one console process (a restart loses the sign-ins under way).
"""

import base64
import hashlib
import secrets
import threading
import time
import urllib.parse
from collections import OrderedDict
from types import MappingProxyType

import jwt
import requests
from streamwright.core.http_service.auth import LEEWAY_SECONDS, Principal, key_algorithms

__all__ = ["CODE_SECONDS", "PENDING_SECONDS", "Sso", "SsoError"]

PENDING_SECONDS, CODE_SECONDS, DISCOVERY_SECONDS = 600, 60, 3600
SCOPES = "openid email profile"
_TIMEOUT = 10
_MOST_PENDING = 1000


class SsoError(Exception):
    """A sign-in the console cannot finish: a state it did not make, the provider's error, an ID token that fails."""


def _b64(data):
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


class Sso:
    """The single sign-on of auth.login.sso (`groups`: the names console.yaml lists; others are left out)."""

    def __init__(self, settings, *, groups=(), http=None, jwks=None, clock=time.monotonic):
        self.settings, self.groups, self._clock = settings, frozenset(groups), clock
        self._http, self._given_keys, self._keys = http or requests.Session(), jwks, None
        self._lock, self._pending, self._codes = threading.Lock(), OrderedDict(), OrderedDict()
        self._discovered, self._discovered_at = None, None

    def _get(self, url):
        try:
            response = self._http.get(url, timeout=_TIMEOUT)
            found = response.json() if response.status_code == 200 else None
        except (requests.RequestException, ValueError) as exc:
            raise SsoError("%s: %s" % (url, exc)) from exc
        if not isinstance(found, dict):
            raise SsoError("%s: HTTP %s, not a JSON object" % (url, response.status_code))
        return found

    def _discovery(self):
        """The provider's discovery document (read again after DISCOVERY_SECONDS)."""
        if self._discovered is None or self._clock() - self._discovered_at > DISCOVERY_SECONDS:
            issuer = self.settings.issuer
            found = self._get(issuer.rstrip("/") + "/.well-known/openid-configuration")
            if str(found.get("issuer", "")).rstrip("/") != issuer.rstrip("/"):
                raise SsoError("the provider's issuer is %r, not %r" % (found.get("issuer"), issuer))
            missing = [key for key in ("authorization_endpoint", "token_endpoint", "jwks_uri") if not found.get(key)]
            if missing:
                raise SsoError("the provider's discovery document has no %s" % ", ".join(missing))
            self._discovered, self._discovered_at = found, self._clock()
        return self._discovered

    def _signing_keys(self):
        """The provider's keys (its JWKS, read again when the discovery document names another)."""
        uri = self._discovery()["jwks_uri"]
        with self._lock:
            if self._given_keys is not None:
                return self._given_keys
            if self._keys is None or self._keys.uri != uri:
                self._keys = jwt.PyJWKClient(uri, cache_keys=True, lifespan=300, timeout=_TIMEOUT)
            return self._keys

    def _keep(self, kept, key, value):
        """Keeps `value` under `key`, dropping what expired and, past _MOST_PENDING, the oldest."""
        with self._lock:
            now = self._clock()
            for old in [old for old, (_, at) in kept.items() if now - at > PENDING_SECONDS]:
                kept.pop(old)
            kept[key] = (value, now)
            while len(kept) > _MOST_PENDING:
                kept.popitem(last=False)

    def _take(self, kept, key, seconds):
        with self._lock:
            found = kept.pop(key, None) if isinstance(key, str) else None
        return found[0] if found is not None and self._clock() - found[1] <= seconds else None

    def start(self, callback_url):
        """The provider's authorization address for a new sign-in returning to `callback_url`."""
        endpoint = self._discovery()["authorization_endpoint"]
        state, nonce, verifier = (secrets.token_urlsafe(32) for _ in range(3))
        self._keep(self._pending, state, (nonce, verifier, callback_url))
        query = urllib.parse.urlencode({
            "response_type": "code", "client_id": self.settings.client_id, "redirect_uri": callback_url,
            "scope": SCOPES, "state": state, "nonce": nonce, "code_challenge_method": "S256",
            "code_challenge": _b64(hashlib.sha256(verifier.encode("ascii")).digest())})
        return endpoint + ("&" if "?" in endpoint else "?") + query

    def finish(self, state, code, error=None):
        """A one-time code for the person the provider signed in (the callback's state and code); SsoError."""
        pending = self._take(self._pending, state, PENDING_SECONDS)
        if pending is None:
            raise SsoError("a sign-in this console did not start, or older than %d minutes" % (PENDING_SECONDS // 60))
        if error or not code:
            raise SsoError("the provider says: %s" % (error or "no code"))
        nonce, verifier, callback_url = pending
        claims = self._checked(self._tokens(code, verifier, callback_url), nonce)
        groups = claims.get("groups")
        person = {"name": claims.get("name") if isinstance(claims.get("name"), str) else None,
                  "email": claims.get("email") if isinstance(claims.get("email"), str) and
                  claims.get("email_verified") is not False else None,
                  "groups": sorted({group for group in (groups if isinstance(groups, list) else ())
                                    if isinstance(group, str) and group in self.groups})}
        one_time = secrets.token_urlsafe(32)
        self._keep(self._codes, one_time, Principal("sso", claims["sub"], MappingProxyType(person)))
        return one_time

    def exchange(self, code):
        """The person a one-time code stands for (once, within CODE_SECONDS), or None."""
        return self._take(self._codes, code, CODE_SECONDS)

    def _tokens(self, code, verifier, callback_url):
        settings = self.settings
        data = {"grant_type": "authorization_code", "code": code, "redirect_uri": callback_url,
                "code_verifier": verifier}
        auth = (settings.client_id, settings.client_secret) if settings.client_secret else None
        if auth is None:
            data["client_id"] = settings.client_id   # a public client names itself
        url = self._discovery()["token_endpoint"]
        try:
            response = self._http.post(url, data=data, auth=auth, timeout=_TIMEOUT)
            found = response.json()
        except (requests.RequestException, ValueError) as exc:
            raise SsoError("the token endpoint: %s" % exc) from exc
        if response.status_code != 200 or not isinstance(found, dict) or not found.get("id_token"):
            error = found.get("error") if isinstance(found, dict) else None
            raise SsoError("the token endpoint answered HTTP %s%s" % (response.status_code,
                                                                      ": %s" % error if error else ""))
        return found["id_token"]

    def _checked(self, id_token, nonce):
        discovery = self._discovery()
        try:
            key = self._signing_keys().get_signing_key_from_jwt(id_token)
            claims = jwt.decode(id_token, key.key, algorithms=key_algorithms(key), audience=self.settings.client_id,
                                issuer=discovery["issuer"], leeway=LEEWAY_SECONDS,
                                options={"require": ["exp", "iat", "iss", "aud", "sub"]})
        except Exception as exc:                  # a bad token, a key it does not fit, an unreachable JWKS
            raise SsoError("the ID token: %s" % exc) from exc
        audiences = claims["aud"] if isinstance(claims["aud"], list) else [claims["aud"]]
        if len(audiences) > 1 and claims.get("azp") != self.settings.client_id:
            raise SsoError("the ID token is for several audiences, and not authorized for this console (azp)")
        if not secrets.compare_digest(str(claims.get("nonce", "")), nonce):
            raise SsoError("the ID token's nonce is not this sign-in's")
        if not isinstance(claims["sub"], str) or not claims["sub"]:
            raise SsoError("the ID token names no subject")
        return claims
