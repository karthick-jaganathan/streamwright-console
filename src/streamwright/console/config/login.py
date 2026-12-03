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
console.yaml's auth.login: how people sign in on the console's login page, beside the API keys and JWTs of scripts.

    auth:
      login:
        users: {url: "sqlite:///console-users.db"}    # console users: the console's own database (`streamwright console
                                                      # migrate`, `console users add`): url, or connection and schema
        sso:                                          # OpenID Connect: Okta, Entra ID, Google, Keycloak, ...
          label: Okta                                 # "Sign in with Okta"
          issuer: https://example.okta.com/oauth2/default
          client_id: 0oa1b2c3d4
          client_secret_env: SW_CONSOLE_SSO_SECRET    # optional: a public client uses PKCE alone
        session_secret_env: SW_CONSOLE_SESSION_SECRET # signs the sessions: at least 32 characters
        session_ttl: 8h                               # how long a sign-in lasts (default 8h)
"""

from dataclasses import dataclass, field
from typing import Any

from streamwright.core.config.inputs import InputError, parse_duration
from streamwright.core.http_service.config_files import DURATION_FIELD
from streamwright.core.http_service.state import STATE_CONNECTION_FIELD, STATE_HINTS, STATE_SCHEMA_FIELD, state_spec
from streamwright.core.jobs.fields import Field

__all__ = ["LOGIN_FIELD", "Login", "Sso", "login_of", "users_spec"]

MIN_SECRET = 32
_SESSION_SECONDS = (300, 7 * 86400)               # 5 minutes to 7 days
LOGIN_FIELD = Field("object", fields={
    "users": Field("object", fields={
        "url": Field("string", description="a state database URL, as `state --url` takes one (a relative "
                                           "sqlite:///PATH starts at console.yaml's folder); {{ secrets.NAME }} for "
                                           "credentials (STREAMWRIGHT_SECRET_NAME)"),
        "connection": STATE_CONNECTION_FIELD,
        "schema": STATE_SCHEMA_FIELD,
    }, hints=STATE_HINTS, description="console users: the console's own database (sw_console_users; `streamwright "
                                      "console migrate` creates its tables, `console users add` adds them): url, or "
                                      "connection and schema"),
    "sso": Field("object", fields={
        "label": Field("string", description="the button says \"Sign in with LABEL\" (default: SSO)"),
        "issuer": Field("string", required=True, pattern=r"^https://",
                        description="the provider's issuer URL: its /.well-known/openid-configuration is read"),
        "client_id": Field("string", required=True, description="the console's client id at the provider"),
        "client_secret_env": Field("string", description="the variable holding its client secret (none: a public "
                                                         "client, PKCE alone)"),
    }, description="single sign-on (OpenID Connect): the provider names the person (name, email, groups)"),
    "session_secret_env": Field("string", required=True,
                                description="the variable holding the secret that signs the sessions (at least %d "
                                            "characters; a new one signs everyone out)" % MIN_SECRET),
    "session_ttl": Field("string", pattern=DURATION_FIELD.pattern, description="how long a sign-in lasts (default 8h; "
                                                                               "5m to 7d)"),
}, description="people sign in on the console's login page: console users (a database) and/or single sign-on")


@dataclass(frozen=True)
class Sso:
    label: str
    issuer: str
    client_id: str
    client_secret: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class Login:
    """How people sign in: console users (a StateSpec), SSO, and their sessions' secret and length."""
    users: Any = field(default=None, repr=False)   # a StateSpec: its URL may hold a password
    sso: Sso | None = None
    session_secret: str = field(default="", repr=False)
    session_seconds: int = 8 * 3600
    users_secrets: tuple = field(default=(), repr=False)   # the secret values in `users`, masked in log lines


def users_spec(block, folder, environ, problems, env_problems, *, where="auth.login.users"):
    """(the StateSpec of auth.login.users (`block`), the secret values put in it); its problems named by `where`."""
    if ("url" in block) == ("connection" in block):
        problems.append("%s: give exactly one of url or connection" % where)
        return None, ()
    if str(block.get("url", "")).startswith("duckdb:"):
        problems.append("%s.url: a DuckDB file has one writer at a time (a job's): keep the users in SQLite or a "
                        "database server" % where)
        return None, ()
    found, missing, secrets = [], [], []
    spec = state_spec(block, folder, environ, found, missing, queue=False, enrol=secrets.append)
    problems.extend(problem.replace("state.", where + ".", 1) for problem in found)
    env_problems.extend(problem.replace("state.", where + ".", 1) for problem in missing)
    return spec, tuple(secrets)


def _session_seconds(login, problems):
    try:
        seconds = int(parse_duration(login.get("session_ttl", "8h")).total_seconds())
    except InputError as exc:
        problems.append("auth.login.session_ttl: %s" % exc)
        return 8 * 3600
    if not _SESSION_SECONDS[0] <= seconds <= _SESSION_SECONDS[1]:
        problems.append("auth.login.session_ttl: from 5m to 7d")
    return seconds


def login_of(login, folder, environ, problems, env_problems):
    """The Login of an auth.login section (None without one); what the environment gives is checked into
    `env_problems`."""
    if login is None:
        return None
    if not login.get("users") and not login.get("sso"):
        problems.append("auth.login: give users (console users) and/or sso (single sign-on)")
    secret = environ.get(login["session_secret_env"]) or ""
    if not secret:
        env_problems.append("auth.login.session_secret_env: the environment variable %s is not set" %
                            login["session_secret_env"])
    elif len(secret) < MIN_SECRET:
        env_problems.append("auth.login.session_secret_env: %s has %d characters: at least %d (e.g. `openssl rand "
                            "-hex 32`)" % (login["session_secret_env"], len(secret), MIN_SECRET))
    sso = login.get("sso")
    client_secret = None
    if sso and sso.get("client_secret_env"):
        client_secret = environ.get(sso["client_secret_env"]) or None
        if client_secret is None:
            env_problems.append("auth.login.sso.client_secret_env: the environment variable %s is not set" %
                                sso["client_secret_env"])
    users, secrets = users_spec(login["users"], folder, environ, problems, env_problems) if login.get("users") else (
        None, ())
    return Login(users=users, sso=Sso(sso.get("label") or "SSO", sso["issuer"], sso["client_id"], client_secret)
                 if sso else None, session_secret=secret, session_seconds=_session_seconds(login, problems),
                 users_secrets=secrets)
