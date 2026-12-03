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
"""console.yaml as `streamwright validate` and the MCP tools see it: its schema, guide and checks, as core's
ServiceConfig (the `streamwright.service_configs` entry point names CONSOLE)."""

from streamwright.core.service_configs import ServiceConfig

from streamwright.console.config.check import validate_console, validate_console_text
from streamwright.console.config.console import CONSOLE_FIELD, INCLUDED_FIELD, KIND

__all__ = ["CONSOLE"]

CONSOLE = ServiceConfig(
    name=KIND, file="console.yaml", code="console-config",
    title="console.yaml: the clients `streamwright console` shows, their state stores and who may pick each",
    field=CONSOLE_FIELD, included=INCLUDED_FIELD,
    check=lambda path, text: (validate_console(path, text), []), check_text=validate_console_text,
    package="streamwright.console")
