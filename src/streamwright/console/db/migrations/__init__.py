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
The console's migrations: modules NNNN_name.py, applied by core's migration runner as the job state's are, recorded
in sw_console_migrations. CONSOLE_TABLES is their family (its tables, its ledger, how a person applies them).
"""

from streamwright.core.jobs.state.migrations import TableFamily

from streamwright.console.db.tables import console_tables

__all__ = ["CONSOLE_TABLES"]

CONSOLE_TABLES = TableFamily("console", __name__, console_tables, "sw_console_migrations",
                             "apply them with `streamwright console migrate --url URL`")
