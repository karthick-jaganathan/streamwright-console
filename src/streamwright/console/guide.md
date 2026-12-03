# console guide

## console.yaml
`streamwright console CONSOLE_YAML` (`pip install streamwright-console`) serves a page and API over the state
databases of many clients, read-only but for acknowledgements: pick a client, see each job and scope's health (`ok`, `running`, `failed`, `held`,
`rejected`: rows the vendor rejected in a completed batch), its latest batch and last 24 hours, a batch's timeline and
rows not applied (never row values; a vendor's error message may quote the value it rejected), what needs a person (with
the `streamwright state` command that fixes it), leases and serve runs. A long-running process like serve, without
workers. Each client lists its stores (serve.yaml's `state` block) and who may pick it; its credentials come from
lookups when it is picked (`defaults` apply to every client; `{{ client.id }}` is filled in).

```yaml
# console.yaml
kind: console                               # what the file is (required)
bind: 127.0.0.1:8090                        # a non-loopback address needs `auth` (serve's api_keys / jwt)
auth:                                       # as serve.yaml's: API keys (digests only) and/or a JWT issuer
  api_keys: [{id: ops, sha256_env: SW_CONSOLE_OPS_SHA256}]
  jwt: {issuer: https://idp.example.com, audience: sw-console, jwks_url: https://idp.example.com/jwks}
  login:                                    # the login page: console users and/or single sign-on
    users: {url: "sqlite:///console-users.db"}   # the console's own database (`streamwright console migrate`)
    sso: {label: Okta, issuer: https://example.okta.com/oauth2/default, client_id: 0oa1b2c3d4,
          client_secret_env: SW_CONSOLE_SSO_SECRET}
    session_secret_env: SW_CONSOLE_SESSION_SECRET  # signs sessions (32+ characters); session_ttl: 8h
links: {logs: "https://logs.example.com/search?q={request_id}"}   # a batch's logs ({request_id}, {job_id})
cache: {clients: 20, ttl: 10m}              # clients kept open; their looked-up secrets live as long
defaults:
  lookups: {db: {type: aws_secretsmanager, secret_id: "sw/clients/{{ client.id }}/state", region: us-east-1}}
  secrets: {password: {lookup: {from: db, field: password}}}
include: [clients/*.yaml]                   # files holding only `clients:`
clients:
  acme:                                     # its URL segment: /v1/clients/acme
    name: Acme Corp
    principals: [ops, acme-team, alice]     # an api_keys id grants that key only; others: a console user, an SSO
                                            # email, a JWT sub, or a group (SSO's or a JWT's `groups`)
    ack_principals: [alice]                 # who of them may acknowledge from the page (default: nobody)
    log_principals: [ops, alice]            # who of them may read its runs' log files (default: all of them)
    stores:
      main: {state: {url: "postgresql://console_ro:{{ secrets.password }}@acme-db/sw?schema=sw"},
             logs: {dir: /mnt/sw-logs/acme}}      # its runs' --log-dir, as this host sees it (a shared mount, say)
```

`kind: console` says what the file is; an included file holds only `clients:`, and `kind: console` if you like
(then it validates on its own too). `streamwright validate console.yaml` checks it and its included files (no lookup
runs, no store opens).

## Users, clients and stores
- Without `auth` (only on a loopback `bind`, the default) there is no login and no `principals`: the local user sees
  every client, and may acknowledge (recorded as the console's OS user and host). With `auth`, every client needs
  `principals`.
- `auth.login` adds a login page: console users (`users`: the console's own database, an admin database say, holding
  only its tables sw_console_users and sw_console_migrations: `streamwright console migrate --url URL` creates them,
  `streamwright console users add|list|password|remove --url URL` looks after the users, URL being a user that may
  change them; CONSOLE_YAML in place of --url uses `users`' database; scrypt hashes) and/or single sign-on (`sso`:
  OpenID Connect, code flow with PKCE; register `https://CONSOLE/login/callback` at the provider). A session is a token
  the console signs (`session_secret_env`), kept in the browser tab for `session_ttl` (8h); a new password or a removed
  user ends it within a minute. After 5 failed sign-ins a name waits a minute.
- A store's `logs.dir` is the folder its runs write their own log files to (`--log-dir`), as this host sees it
  (relative to the file declaring the client): a run's page gets a Log tab, Runs a Log column (each run's `log` in
  `job-runs`), a batch page its lines; `GET .../job-runs/RUN_ID/log` reads a page of one, `/log/download` the file.
  `log_principals` (a subset of `principals`) narrows who may read them: logs may hold row values.
- `ack_principals` (a subset of `principals`) may acknowledge from the page: the console writes sw_job_acks alone,
  recording who (`Alice Smith (user:alice)`, `Alice Smith (alice@corp.com)`, `key:ops`). Not for DuckDB stores.
- A store's `state` is serve.yaml's block, not a job's `runtime.state`: `url` (`sqlite:///PATH`, a relative PATH
  starting at the file that declares the client; `postgresql://...`), or `connection` with `schema`.
- The page and its API come from one origin, so console.yaml takes no `cors` (serve.yaml's `cors` is for pages on
  other origins calling serve).

## Credentials and unreachable stores
- A secret without a `lookup` comes from `STREAMWRIGHT_SECRET_<NAME>`; `command` and `function` lookups need
  `allow_lookup_exec: true`; `database` lookups are refused. Nothing is looked up by `streamwright validate`.
- A store that cannot be read is tried again once with its secrets looked up again (at most every 30 s), then shown
  by code only (`unreachable`, `secrets-missing`, `secrets-failed`; a store that failed to open is retried after
  30 s). PostgreSQL URLs get `connect_timeout=5` unless they set one. Reads take no write lock (SQLite); DuckDB files
  open read-only.

## Routes
- Signing in: `POST /v1/login` `{user, password}`, `GET /login/sso` (to the provider, back at `/login/callback`),
  `POST /v1/login/exchange` `{code}`; `GET /v1/me` (who, what is recorded, the clients they may acknowledge in).
  Acknowledging: `POST /v1/clients/C/acks` `{store, job, target, note}` or `{store, job, all: true, note}`, `DELETE
  /v1/clients/C/acks/TARGET?store=&job=`, `DELETE /v1/clients/C/acks?store=&job=&all=1` (403 not in ack_principals,
  409 nothing to acknowledge, 501 DuckDB).
- A client the caller may not pick is 404. Routes: `GET /v1/clients`, `/v1/clients/C/overview|leases`,
  `/v1/clients/C/attention?kind=&acked=&filter=&since=&until=&limit=&offset=` (what needs a person, or `acked=yes`
  what a person acknowledged with `state ack`, a page with each kind's `counts`),
  `/v1/clients/C/job-summaries?job=&health=&filter=&since=&until=&sort=&order=&limit=&offset=` (each job once),
  `/v1/clients/C/jobs?job=&health=&q=&filter=&store=&since=&until=&sort=&order=&limit=&offset=` (its scopes: a page,
  newest batch first, with `total` and each health's `counts`),
  `/v1/clients/C/runs?job=&filter=&status=&since=&until=&sort=&order=&limit=&offset=`,
  `/v1/clients/C/jobs/JOB/batches?store=&scope=&status=&limit=`, `/v1/clients/C/batches/JOB_ID?store=&job=`,
  `/openapi.json`, `/healthz`, `/readyz`. `since`/`until`: an ISO date (`until` takes in that day) or time, UTC. A
  read-only database user is enough; to acknowledge from the page, also INSERT, UPDATE, DELETE on sw_job_acks.
- Lists take `filter=FIELD:OP:VALUE`, repeatable (at most 10, all must hold, case aside): FIELD job, scope or store
  (jobs); job or store (job-summaries); job, scope, store or error (attention); job, run, store or error (job-runs);
  job, run, caller, store or error (runs); job, token, holder or store (leases); OP contains, not_contains, equals,
  not_equals or starts_with. The UI's Filter panel sends them on Apply.
- Pages: Overview (cards; Needs attention and Acknowledged tabs), Jobs (each job once), a job (Summary, Scopes, Runs
  tabs), a batch, Runs (every job's runs), a run, Serve requests, Leases. An acknowledgement (`streamwright state ack`
  or the page's Acknowledge…, sw_job_acks) changes no health: it moves an item to Acknowledged while its problem is the
  same.
