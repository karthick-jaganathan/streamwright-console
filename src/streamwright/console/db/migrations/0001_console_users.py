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
"""Console migration 0001: sw_console_users and the ledger sw_console_migrations, with their comments."""

import uuid

from streamwright.core.jobs.state.migrations import ddl

from streamwright.console.db.tables import console_tables

VERSION = 1
NAME = "0001_console_users"
DESCRIPTION = "Create the console's tables (sw_console_users, sw_console_migrations)"
TABLE_ORDER = ("sw_console_migrations", "sw_console_users")


def get_statements(dialect_name, schema=None):
    """The ordered DDL statements of this migration."""
    tables = console_tables(schema)
    return [statement for name in TABLE_ORDER for statement in ddl.create_statements(dialect_name, tables[name])]


def apply(conn, dialect, schema=None):
    """Creates the tables; returns the database's identity (as the console's)."""
    ddl.execute(conn, dialect, get_statements(dialect.name, schema=schema))
    return str(uuid.uuid4())
