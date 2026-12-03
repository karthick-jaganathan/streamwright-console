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
"""Table sw_console_users: the people who sign in to the console with a name and password (`streamwright console
users`)."""

from sqlalchemy import Column, PrimaryKeyConstraint, String, Table
from streamwright.core.jobs.state.tables.base import KEY_LEN, TIMESTAMP_TYPE

from streamwright.console.db.tables.base import metadata

__all__ = ["sw_console_users"]

sw_console_users = Table(
    "sw_console_users",
    metadata,
    Column("user_id", String(KEY_LEN), nullable=False,
           comment="What the person signs in with, and what console.yaml's principals and ack_principals name."),
    Column("name", String(KEY_LEN), nullable=False, comment="The person's name: the console shows it, and records it "
                                                            "with what the person acknowledges."),
    Column("password_hash", String(KEY_LEN), nullable=False,
           comment="The password's scrypt hash, with its salt and cost (never the password)."),
    Column("created_at", TIMESTAMP_TYPE, nullable=False, comment="When the user was added (the database's clock)."),
    Column("updated_at", TIMESTAMP_TYPE, nullable=False,
           comment="When the password last changed: a session signed in before a password change ends."),
    PrimaryKeyConstraint("user_id", name="pk_sw_console_users"),
    comment="Console users: the people who sign in to `streamwright console` with a name and password "
            "(`streamwright console users`).",
)
