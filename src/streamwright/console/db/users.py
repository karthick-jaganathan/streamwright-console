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
The console's store: its own tables (streamwright.console.db.tables) in the database console.yaml's auth.login.users
names (SQLite, PostgreSQL or MySQL; an admin database of their own, say), and the console users kept there. A user is
an id (what principals and ack_principals name), a name (shown, and recorded with what they acknowledge) and a
password's scrypt hash (streamwright.console.auth.passwords). The tables are a family of their own (CONSOLE_TABLES):
a client's state database holds none of them, and the console's database no job table.
"""

import re
from collections.abc import Sequence
from typing import Any

from streamwright.core.jobs.state.sql import SqlBase

from streamwright.console.db.migrations import CONSOLE_TABLES

__all__ = ["USER_ID", "ConsoleStore"]

USER_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@-]{0,63}$")     # what a console user signs in with
_COLUMNS = ("user_id", "name", "password_hash", "created_at", "updated_at")


class ConsoleStore(SqlBase):
    """The console's tables in a database (open a state store, then `as_family(ConsoleStore)`): its users."""

    FAMILY = CONSOLE_TABLES

    def _user_row(self, row: Sequence[Any]) -> dict[str, Any]:
        found = dict(zip(_COLUMNS, row, strict=True))
        for column in ("created_at", "updated_at"):
            found[column] = self._dialect.read_timestamp(found[column])
        return found

    def get_user(self, user_id: str) -> dict[str, Any] | None:
        """The user (id, name, password hash, when added and last changed), or None."""
        row = self._run(lambda conn: self._x(conn, "SELECT %s FROM {sw_console_users} WHERE user_id = ?" % ", ".join(
            _COLUMNS), (user_id,)).fetchone())
        return None if row is None else self._user_row(row)

    def list_users(self) -> list[dict[str, Any]]:
        """Every user by id: id, name, when added and last changed (no password hash)."""
        rows = self._run(lambda conn: self._x(conn, "SELECT %s FROM {sw_console_users} ORDER BY user_id" % ", ".join(
            _COLUMNS)).fetchall())
        return [{key: value for key, value in self._user_row(row).items() if key != "password_hash"} for row in rows]

    def _exists(self, conn: Any, user_id: str) -> bool:
        return self._x(conn, "SELECT 1 FROM {sw_console_users} WHERE user_id = ?", (user_id,)).fetchone() is not None

    def add_user(self, user_id: str, name: str, password_hash: str) -> bool:
        """Adds a user; False when the id is taken (nothing changes)."""
        def work(conn):
            if self._exists(conn, user_id):
                return False
            self._x(conn, "INSERT INTO {sw_console_users} (user_id, name, password_hash, created_at, updated_at) "
                          "VALUES (?, ?, ?, {now}, {now})", (user_id, name, password_hash))
            return True

        return self._run(work)

    def set_password(self, user_id: str, password_hash: str) -> bool:
        """Sets a user's password hash; False when there is no such user."""
        def work(conn):
            if not self._exists(conn, user_id):
                return False
            self._x(conn, "UPDATE {sw_console_users} SET password_hash = ?, updated_at = {now} WHERE user_id = ?",
                    (password_hash, user_id))
            return True

        return self._run(work)

    def remove_user(self, user_id: str) -> bool:
        """Removes a user; False when there is no such user."""
        def work(conn):
            if not self._exists(conn, user_id):
                return False
            self._x(conn, "DELETE FROM {sw_console_users} WHERE user_id = ?", (user_id,))
            return True

        return self._run(work)
