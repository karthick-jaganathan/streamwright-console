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
Who may do what in the console, and how a caller is named: pick a client (its `principals`), acknowledge its problems
(its `ack_principals`), read its runs' log files (its `log_principals`, else all its principals), the name the page
shows, and who an acknowledgement records.

- A caller is an API key (`key:ops`), a JWT's subject, a console user (`user:alice`, auth.login.users) or a person
  single sign-on named (`sso:<subject>`, with their email and groups). Without auth there is one: the local user.
- A client lists names: an API key's id grants that key alone; any other name is a console user's id, an SSO email,
  a JWT's subject, or a group of an SSO sign-in or a JWT (its `groups` claim).
"""

from streamwright.core.jobs.state.tables import KEY_LEN
from streamwright.core.runtime.whoami import whoami

from streamwright.console.auth.sessions import KINDS

__all__ = ["display_name", "may_ack", "may_pick", "may_read_logs", "recorded_as"]


def _names(principal):
    """The names a client may list for a person: their id, SSO email, groups."""
    groups = principal.claims.get("groups")
    names = {principal.name, principal.claims.get("email") if principal.kind == "sso" else None}
    names.update(group for group in (groups if isinstance(groups, list) else ()) if isinstance(group, str))
    return names - {None}


def _listed(console, principal, listed):
    if not console.has_auth:
        return True                               # the one local user
    keys = {key.id for key in console.api_keys}
    if principal.kind == "key":
        return principal.name in keys and principal.name in listed
    if principal.kind not in ("jwt", *KINDS):
        return False
    names = _names(principal)
    return any(name in names for name in listed if name not in keys)    # a key's id is no person's name


def may_pick(console, principal, client):
    """Whether the caller may pick the client: no auth (the one local user), or listed in its principals."""
    return _listed(console, principal, client.principals)


def may_ack(console, principal, client):
    """Whether the caller may acknowledge the client's problems from the page: no auth, or in its ack_principals."""
    return not console.has_auth or (may_pick(console, principal, client) and
                                    _listed(console, principal, client.ack_principals))


def may_read_logs(console, principal, client):
    """Whether the caller may read the client's runs' log files: who may pick it, narrowed by its log_principals."""
    return not console.has_auth or (may_pick(console, principal, client) and (
        not client.log_principals or _listed(console, principal, client.log_principals)))


def display_name(principal):
    """How the page names the caller: a person's name (or email), an API key's id, the local user."""
    claims = principal.claims
    if principal.kind == "anonymous":
        return whoami()
    if principal.kind == "key":
        return "API key %s" % principal.name
    return claims.get("name") or claims.get("email") or claims.get("preferred_username") or principal.name


def recorded_as(principal):
    """What an acknowledgement records as who: `Alice Smith (user:alice)`, `Alice Smith (alice@corp.com)`, `key:ops`,
    `alice@corp.com (jwt:00u1ab)`, or the local user (`alice@host`)."""
    claims = principal.claims
    if principal.kind == "anonymous":
        text = whoami()
    elif principal.kind == "key":
        text = principal.id
    elif principal.kind == "user":
        text = "%s (%s)" % (claims["name"], principal.id) if claims.get("name") else principal.id
    elif principal.kind == "sso":
        known = claims.get("email") or principal.id
        text = "%s (%s)" % (claims["name"], known) if claims.get("name") else known
    else:
        label = claims.get("email") or claims.get("preferred_username") or claims.get("name")
        text = "%s (%s)" % (label, principal.id) if label else principal.id
    return text[:KEY_LEN]
