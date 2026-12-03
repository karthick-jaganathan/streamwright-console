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
`streamwright console`: a console over the state databases of many clients' jobs (pip install streamwright-console;
it plugs into the streamwright CLI). An operator picks a client and sees its jobs and scopes (health, latest batch,
last success), a batch's story, what needs a person, the leases and the serve runs; the people a client lets
acknowledge its problems do so from the page.

    config/   console.yaml: clients, stores, the login page; its checks and ServiceConfig
    views/    what the pages show of each client's stores (opened when the client is picked)
    api/      the HTTP API and the page (static/), sign-in and acknowledge routes
    auth/     who calls and what they may do: sessions, console users, single sign-on
    db/       the console's own database: its tables (tables/), its store and users, their migrations
    cli/      `streamwright console CONSOLE_YAML`, `console migrate`, `console users`
"""
