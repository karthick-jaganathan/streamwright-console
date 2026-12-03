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
`streamwright validate` of a console.yaml: its structure, its clients (stores, lookups, secrets, principals) and its
included files, without the environment: no lookup runs and no store opens.
"""

import yaml
from streamwright.core.http_service.config_files import unread_includes

from streamwright.console.config.console import ConsoleError, load_console

__all__ = ["validate_console", "validate_console_text"]


def validate_console(path, text=None):
    """The problems of console.yaml at `path` (`text`: its content, when read): [message]."""
    try:
        load_console(path, environ={}, static=True, text=text)
    except ConsoleError as exc:
        return list(exc.problems)
    return []


def validate_console_text(text):
    """
    The problems of console.yaml's `text`, and what it names but no text can read (it has no folder: the files it
    includes): ([message], [message]).
    """
    try:
        load_console(None, environ={}, static=True, text=text)
    except ConsoleError as exc:
        return list(exc.problems), []
    return [], unread_includes(yaml.safe_load(text))
