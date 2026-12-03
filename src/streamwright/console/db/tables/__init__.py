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
The console's own tables, one module each (as core's state tables): sw_console_users (users) and the ledger
sw_console_migrations (migrations). They live in the database console.yaml's auth.login.users names, apart from the
clients' job state.
"""

from streamwright.core.jobs.state.tables import tables_of

from streamwright.console.db.tables.base import metadata
from streamwright.console.db.tables.migrations import sw_console_migrations
from streamwright.console.db.tables.users import sw_console_users

__all__ = ["console_tables", "metadata", "sw_console_migrations", "sw_console_users"]


def console_tables(schema=None):
    """The console's tables by name, bound to the optional schema."""
    return tables_of(metadata, schema)
