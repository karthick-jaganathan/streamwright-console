<div align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://docs.streamwright.net/img/readme/logo-dark-mode.svg">
    <source media="(prefers-color-scheme: light)" srcset="https://docs.streamwright.net/img/readme/logo.svg">
    <img alt="StreamWright" src="https://docs.streamwright.net/img/readme/logo-tile.svg" height="92">
  </picture>
</div>
<p align="center">
  <a href="https://pypi.org/project/streamwright-console/"><img src="https://img.shields.io/pypi/v/streamwright-console.svg" alt="PyPI"></a>
  <a href="https://pypi.org/project/streamwright-console/"><img src="https://img.shields.io/pypi/pyversions/streamwright-console.svg" alt="Python"></a>
  <a href="https://github.com/karthick-jaganathan/streamwright-console/blob/main/LICENSE"><img src="https://img.shields.io/pypi/l/streamwright-console.svg" alt="License"></a>
  <a href="https://docs.streamwright.net/console/"><img src="https://img.shields.io/badge/docs-streamwright.net-brightgreen.svg" alt="Docs"></a>
</p>
<p align="center">
  <a href="https://streamwright.net">streamwright.net</a>
  ·
  <a href="https://docs.streamwright.net/console/">Console documentation</a>
  ·
  <a href="https://github.com/karthick-jaganathan/streamwright-console">GitHub</a>
</p>

# StreamWright console

A web console over the job state of many clients, each with its own state database: pick a client, see its jobs and
scopes by health, a batch's story (never row values), what needs a person, its runs, serve requests and leases. It
changes no batch; the people console.yaml allows acknowledge a problem from the page. It plugs into the
[StreamWright](https://pypi.org/project/streamwright/) CLI as `streamwright console` (`sw console`).

## Install

```bash
pip install streamwright-console
```

## Quick start

```bash
streamwright validate examples/console.yaml
streamwright console examples/console.yaml          # http://127.0.0.1:8090
```

[`examples/console.yaml`](examples/console.yaml) shows one client whose jobs keep their state in `state.db`; on a
loopback address nobody signs in.

## People sign in

With `auth.login` people sign in on a login page: console users (a name and password) and/or single sign-on (OpenID
Connect). Console users live in the console's own database, `auth.login.users` (SQLite, PostgreSQL or MySQL: an
admin database, say), which holds only the console's tables; the clients' state databases hold only job state.

```bash
URL="postgresql://admin@admin-db/admin?schema=console"                  # the console's database, as its admin
streamwright console migrate --url "$URL"                               # the console's tables
streamwright console users add alice --name "Alice Smith" --url "$URL"  # asks the password twice
streamwright console console.yaml
```

`--url` names the database as `streamwright state` does; console.yaml in its place uses `auth.login.users`, when the
console's own user may change its tables (a SQLite file, say).

The full reference (console.yaml, single sign-on, who may acknowledge, the database grants, the API) is in the
[console documentation](https://docs.streamwright.net/console/).

## Development

```bash
make install MODE=dev        # pip install -e ".[test]"
make test                    # ruff, the code standards, pytest
```

`STREAMWRIGHT_TEST_PG_URL` and `STREAMWRIGHT_TEST_MYSQL_URL` add the PostgreSQL and MySQL tests (see
`.github/workflows/ci.yml`).

## License

Apache-2.0
