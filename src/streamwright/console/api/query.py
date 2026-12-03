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
The query strings of the console's API: the parameters a route takes, each once (a filter may repeat), as checked text;
limit and offset as numbers, since and until as aware UTC times, filters as conditions on a list's fields. A bad one is
a RequestError (400; a store the client does not have: 404). And the JSON bodies of its few POST routes.
"""

import datetime
import json
import re

from streamwright.core.http_service.errors import RequestError

from streamwright.console.views import filters

__all__ = ["filter_conditions", "json_body", "one_of", "parse_query"]

_TEXT = re.compile(r"^[\x20-\x7e]{1,512}$")
_LIMIT = 500
_OFFSET = 1_000_000
_DATE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
_MAX_BODY = 16 * 1024


def parse_query(request, allowed, client=None):
    """The request's filters: only `allowed` names, each once, as checked text (400 otherwise)."""
    found = {}
    for name, value in request.query_params.multi_items():
        if name not in allowed or (name in found and name != "filter"):
            raise RequestError(400, "bad-query", "query parameters: %s (each once; filter may repeat)" % ", ".join(
                sorted(allowed)))
        if not _TEXT.match(value) and not (name == "scope" and value == ""):       # scope= : the unscoped batches
            raise RequestError(400, "bad-query", "%s: printable text, at most 512 characters" % name)
        if name == "filter":
            found.setdefault(name, []).append(value)
        else:
            found[name] = value
    for name, low, high in (("limit", 1, _LIMIT), ("offset", 0, _OFFSET)):
        if name in found:
            if not found[name].isdigit() or not low <= int(found[name]) <= high:
                raise RequestError(400, "bad-query", "%s: a whole number from %d to %d" % (name, low, high))
            found[name] = int(found[name])
    for name in ("since", "until"):
        if name in found:
            found[name] = _instant(name, found[name])
    if found.get("since") and found.get("until") and found["since"] >= found["until"]:
        raise RequestError(400, "bad-query", "since: before until")
    if "store" in found and client is not None and found["store"] not in client.stores:
        raise RequestError(404, "not-found", "no store %r" % found["store"])
    return found


def filter_conditions(query, fields):
    """The list's filter conditions (filters.parse_filters), 400 when one is not FIELD:OP:VALUE of its fields."""
    try:
        return filters.parse_filters(query.get("filter"), fields)
    except ValueError as exc:
        raise RequestError(400, "bad-query", str(exc)) from None


def _instant(name, text):
    """An aware UTC time from an ISO date (its midnight; for `until`, the next day's) or an ISO time (UTC if bare)."""
    try:
        if _DATE.match(text):
            day = datetime.datetime.combine(datetime.date.fromisoformat(text), datetime.time(), datetime.UTC)
            return day + datetime.timedelta(days=1) if name == "until" else day
        when = datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise RequestError(400, "bad-query", "%s: an ISO date (2026-11-28) or time (2026-11-28T09:30:00Z)" % name) \
            from None
    return when.replace(tzinfo=datetime.UTC) if when.tzinfo is None else when.astimezone(datetime.UTC)


def one_of(query, name, allowed):
    if query.get(name) not in (None, *allowed):
        raise RequestError(400, "bad-query", "%s: one of %s" % (name, ", ".join(allowed)))


async def json_body(request, allowed):
    """
    The request's JSON object: only `allowed` keys (400 otherwise). It is `application/json`, so a page on another
    site cannot send it without the browser asking first (415 otherwise), and at most 16 KiB, read no further (413).
    """
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
        raise RequestError(415, "bad-media-type", "send the body as application/json")
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > _MAX_BODY:
            raise RequestError(413, "too-large", "the body is over 16 KiB")
    try:
        found = json.loads(body)
    except ValueError:
        found = None
    if not isinstance(found, dict) or set(found) - set(allowed):
        raise RequestError(400, "bad-body", "a JSON object of %s (at most 16 KiB)" % ", ".join(sorted(allowed)))
    return found
