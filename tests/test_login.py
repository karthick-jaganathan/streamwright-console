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

"""The console's login page (console users, single sign-on, sessions) and acknowledging from the page."""

import base64
import datetime
import hashlib
import json
import time
import urllib.parse
from types import MappingProxyType, SimpleNamespace

import jwt
import pytest
import yaml
from cryptography.hazmat.primitives.asymmetric import rsa
from starlette import testclient
from streamwright.core.http_service.auth import Principal
from streamwright.core.jobs.state import open_sqlite, open_url

from streamwright.console.api import app
from streamwright.console.auth import access, passwords, throttle
from streamwright.console.auth import sso as sso_module
from streamwright.console.auth import users as signing_in
from streamwright.console.auth.passwords import hash_password
from streamwright.console.auth.sessions import Sessions
from streamwright.console.config.console import ConsoleError, load_console
from streamwright.console.db.users import ConsoleStore
from streamwright.console.views.stores import ClientStores

OPS = "sk-console-ops-0123456789"
SECRET = "a-session-secret-of-at-least-32-characters"
ALICE, BOB = "alice-password-1", "bob-password-12"
ISSUER, CLIENT_ID, CLIENT_SECRET = "https://idp.example.com", "console-app", "sso-client-secret"
_ENVIRON = MappingProxyType({"SW_KEY_OPS": hashlib.sha256(OPS.encode()).hexdigest(), "SW_SESSION": SECRET,
                             "SW_SSO_SECRET": CLIENT_SECRET})


def _batch(state, job, batch_id, *, held=False):
    lease = state.acquire_lease(job, "w", 300)
    state.record_batch(lease, batch_id, "processing", {"pinned": {}}, batch_sequence=state.next_batch_sequence(lease))
    if held:
        state.commit_batch(lease, batch_id, {}, {"push": ("dest", [{"n": 1}])})
        state.mark_events_in_flight(lease, batch_id, "push", [0])
    else:
        state.record_batch(lease, batch_id, "failed", {"pinned": {}}, error="boom")
    state.release_lease(lease)


class _Site:
    """A state database (orders failed, feeds held, a run that succeeded), console users alice and bob, and a
    console.yaml whose client acme lets alice and the group sre acknowledge."""

    def __init__(self, folder):
        self.folder, self.state = folder, open_sqlite(str(folder / "state.db"))
        self.state.initialize()
        _batch(self.state, "orders", "orders-00000001")
        _batch(self.state, "feeds", "feeds-00000001", held=True)
        now = datetime.datetime.now(datetime.UTC)
        self.state.record_run("orders", "sw_ok", {"started_at": now, "finished_at": now, "status": "succeeded"})
        self.users = open_url("sqlite:///%s" % (folder / "users.db")).as_family(ConsoleStore)
        self.users.migrations().apply()
        self.users.add_user("alice", "Alice Smith", hash_password(ALICE))
        self.users.add_user("bob", "Bob Lee", hash_password(BOB))
        self.data = {"kind": "console", "auth": {
            "api_keys": [{"id": "ops", "sha256_env": "SW_KEY_OPS"}],
            "login": {"users": {"url": "sqlite:///users.db"}, "session_secret_env": "SW_SESSION",
                      "sso": {"label": "Okta", "issuer": ISSUER, "client_id": CLIENT_ID,
                              "client_secret_env": "SW_SSO_SECRET"}}},
            "clients": {"acme": {"name": "Acme Corp", "principals": ["ops", "alice", "bob", "sre"],
                                 "ack_principals": ["alice", "sre"],
                                 "stores": {"main": {"state": {"url": "sqlite:///state.db"}},
                                            "lake": {"state": {"url": "duckdb:///lake.duckdb"}}}}}}

    def console(self, change=None):
        data = yaml.safe_load(yaml.safe_dump(self.data))
        (change or (lambda found: None))(data)
        (self.folder / "console.yaml").write_text(yaml.safe_dump(data))
        return load_console(str(self.folder / "console.yaml"), environ=dict(_ENVIRON))

    def client(self, change=None, base_url="http://testserver", **kwargs):
        console = self.console(change)
        return testclient.TestClient(app.create_app(console, ClientStores(console, environ={}), **kwargs),
                                     base_url=base_url), console


@pytest.fixture
def site(tmp_path, monkeypatch):
    monkeypatch.setattr(passwords, "N", 2 ** 12)                  # quick hashes: each keeps its cost
    return _Site(tmp_path)


def _login(client, user, password):
    return client.post("/v1/login", json={"user": user, "password": password})


def _as(token):
    return {"Authorization": "Bearer %s" % token}


def _post(client, who, **body):
    return client.post("/v1/clients/acme/acks", headers=who, json=body)


def test_a_console_user_signs_in_and_acknowledges_as_themselves(site):
    client, _ = site.client()
    assert client.get("/v1/config").json() == {"auth": True, "login": {"users": True, "sso": "Okta"}}
    assert _login(client, "alice", "not-her-password").json()["code"] == "sign-in-failed"
    session = _login(client, "alice", ALICE).json()
    assert session["name"] == "Alice Smith" and session["expires_at"].endswith("Z")
    alice = _as(session["token"])
    assert client.get("/v1/me", headers=alice).json() == {
        "id": "user:alice", "kind": "user", "name": "Alice Smith", "recorded_as": "Alice Smith (user:alice)",
        "acknowledges": ["acme"]}
    assert client.get("/v1/clients", headers=alice).json()["clients"][0]["acknowledge"] == ["main"]   # no DuckDB
    assert _post(client, alice, store="main", target="orders-00000001", note=" vendor outage ").json() == {
        "job": "orders", "target": "orders-00000001", "kind": "failed", "new": True,
        "acked_by": "Alice Smith (user:alice)"}
    items = client.get("/v1/clients/acme/attention?acked=yes", headers=alice).json()["items"]
    assert [(item["job_id"], item["ack"]["by"], item["ack"]["note"]) for item in items] == [
        ("orders-00000001", "Alice Smith (user:alice)", "vendor outage")]
    for body, status, code in (({"store": "main", "target": "sw_ok"}, 409, "nothing-to-acknowledge"),
                               ({"store": "lake", "target": "x"}, 501, "read-only-store"),
                               ({"store": "main", "target": "nope"}, 404, "not-found"),
                               ({"store": "main"}, 400, "bad-body"),
                               ({"store": "main", "target": "orders-00000001", "note": "x" * 501}, 400, "bad-body")):
        response = _post(client, alice, **body)
        assert (response.status_code, response.json()["code"]) == (status, code)
    every = _post(client, alice, store="main", job="feeds", all=True).json()
    assert (every["acknowledged"], every["left"]) == ([], "1 held")          # held rows: resend or skip each
    undo = "/v1/clients/acme/acks/orders-00000001?store=main"
    assert client.delete(undo, headers=alice).json() == {"job": "orders", "target": "orders-00000001", "removed": 1}
    assert client.delete(undo, headers=alice).json()["code"] == "not-acknowledged"
    bob = _as(_login(client, "bob", BOB).json()["token"])
    assert client.get("/v1/me", headers=bob).json()["acknowledges"] == []
    for who in (bob, _as(OPS)):                                    # bob and the ops key may see Acme, not acknowledge
        assert _post(client, who, store="main", target="orders-00000001").json()["code"] == "not-allowed"
    assert site.state.list_acks() == []


def test_sign_ins_slow_down_and_a_session_ends_with_its_password_or_its_time(site):
    client, console = site.client()
    for _ in range(throttle.NAME_FAILURES):
        assert _login(client, "Alice", "not-her-password").status_code == 401
    waiting = _login(client, "alice", ALICE)
    assert (waiting.status_code, waiting.headers["retry-after"]) == (429, "60")
    now = [1000.0]
    client, _ = site.client(users=signing_in.Users(console.login.users, clock=lambda: now[0]))
    bob = _as(_login(client, "bob", BOB).json()["token"])
    site.users.set_password("bob", hash_password("a-new-password-1"))
    assert client.get("/v1/me", headers=bob).status_code == 200            # asked again after CHECK_SECONDS
    now[0] += signing_in.CHECK_SECONDS
    assert client.get("/v1/me", headers=bob).json()["message"] == "the session ended: sign in again"
    person = Principal("user", "alice", {"name": "Alice Smith"})
    late = Sessions(console.login, clock=lambda: time.time() - console.login.session_seconds - 1).issue(person)
    claims = jwt.decode(Sessions(console.login).issue(person)["token"], options={"verify_signature": False})
    forged = jwt.encode(claims, "another-secret-of-at-least-32-characters", algorithm="HS256")
    for token in (late["token"], forged):
        assert client.get("/v1/me", headers=_as(token)).status_code == 401


@pytest.mark.parametrize(("change", "problem"), [
    (lambda data: data["auth"]["login"].pop("users") and data["auth"]["login"].pop("sso"),
     "auth.login: give users (console users) and/or sso"),
    (lambda data: data["auth"]["login"].update(users={"url": "duckdb:///users.duckdb"}),
     "auth.login.users.url: a DuckDB file has one writer"),
    (lambda data: data["auth"]["login"].update(session_ttl="8d"), "auth.login.session_ttl: from 5m to 7d"),
    (lambda data: data["auth"]["login"].update(session_secret_env="SW_KEY_MISSING"),
     "auth.login.session_secret_env: the environment variable SW_KEY_MISSING is not set"),
    (lambda data: data["clients"]["acme"]["ack_principals"].append("carol"),
     "clients.acme.ack_principals: 'carol' is not one of its principals"),
])
def test_login_and_ack_principals_problems_are_named(site, change, problem):
    with pytest.raises(ConsoleError) as raised:
        site.console(change)
    assert any(found.startswith(problem) for found in raised.value.problems), raised.value.problems


def test_without_auth_the_local_user_acknowledges_on_a_loopback_address(site, monkeypatch):
    monkeypatch.setattr(access, "whoami", lambda: "alice (as release)@etl-1")
    client, _ = site.client(lambda data: data.pop("auth"), base_url="http://127.0.0.1:8090")
    assert client.get("/v1/me").json()["acknowledges"] == ["acme"]
    body = {"store": "main", "target": "orders-00000001"}
    plain = client.post("/v1/clients/acme/acks", content=json.dumps(body), headers={"Content-Type": "text/plain"})
    assert plain.status_code == 415                     # a page on another site cannot send it without asking first
    assert _post(client, {}, **body).json()["acked_by"] == "alice (as release)@etl-1"
    rebound, _ = site.client(lambda data: data.pop("auth"), base_url="http://attacker.example")
    assert _post(rebound, {}, **body).json()["code"] == "not-allowed"    # a name rebound to 127.0.0.1


class _Provider:
    """An OpenID Connect provider: its discovery document and token endpoint (`get`, `post`), its keys (JWKS)."""

    def __init__(self):
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.public = dict(jwt.algorithms.RSAAlgorithm.to_jwk(self.key.public_key(), as_dict=True), alg="RS256",
                           kid="k1")
        self.codes, self.claims = {}, {}

    def get(self, url, timeout):
        assert url == ISSUER + "/.well-known/openid-configuration"
        return SimpleNamespace(status_code=200, json=lambda: {
            "issuer": ISSUER, "authorization_endpoint": ISSUER + "/authorize", "token_endpoint": ISSUER + "/token",
            "jwks_uri": ISSUER + "/keys"})

    def get_signing_key_from_jwt(self, token):
        return jwt.PyJWK.from_dict(self.public)

    def authorize(self, location):
        """The provider signs the person in: the console's callback address with a code."""
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(location).query))
        assert (query["client_id"], query["code_challenge_method"], query["scope"]) == (CLIENT_ID, "S256",
                                                                                         "openid email profile")
        self.codes["c-%d" % len(self.codes)] = query
        return "/login/callback?" + urllib.parse.urlencode({"state": query["state"], "code": "c-%d" % (
            len(self.codes) - 1)})

    def post(self, url, data, auth, timeout):
        asked = self.codes.pop(data["code"])
        challenge = base64.urlsafe_b64encode(hashlib.sha256(data["code_verifier"].encode()).digest()).rstrip(b"=")
        assert (auth, data["redirect_uri"], challenge.decode()) == ((CLIENT_ID, CLIENT_SECRET),
                                                                    asked["redirect_uri"], asked["code_challenge"])
        now = int(time.time())
        claims = {"iss": ISSUER, "aud": CLIENT_ID, "sub": "00u1carol", "iat": now, "exp": now + 300,
                  "nonce": asked["nonce"], "name": "Carol Diaz", "email": "carol@corp.com", "email_verified": True,
                  "groups": ["sre", "everyone"], **self.claims}
        token = jwt.encode(claims, self.key, algorithm="RS256", headers={"kid": "k1"})
        return SimpleNamespace(status_code=200, json=lambda: {"id_token": token, "access_token": "x"})


def test_single_sign_on_names_the_person_the_provider_signed_in(site):
    provider = _Provider()
    console = site.console()
    down = SimpleNamespace(get=lambda url, timeout: SimpleNamespace(status_code=503, json=dict))
    client, _ = site.client(sso=sso_module.Sso(console.login.sso, http=down))
    assert client.get("/login/sso", follow_redirects=False).headers["location"] == "/#/signed-out?error=sso"
    sso = sso_module.Sso(console.login.sso, groups={"sre"}, http=provider, jwks=provider)
    client, _ = site.client(sso=sso)
    start = client.get("/login/sso", follow_redirects=False)
    assert start.status_code == 302 and start.headers["location"].startswith(ISSUER + "/authorize?")
    assert "redirect_uri=https%3A%2F%2Ftestserver%2Flogin%2Fcallback" in start.headers["location"]   # off loopback
    back = client.get(provider.authorize(start.headers["location"]), follow_redirects=False)
    code = back.headers["location"].removeprefix("/#/signed-in?code=")
    session = client.post("/v1/login/exchange", json={"code": code}).json()
    assert client.post("/v1/login/exchange", json={"code": code}).status_code == 401      # once
    me = client.get("/v1/me", headers=_as(session["token"])).json()
    assert (me["id"], me["name"], me["recorded_as"], me["acknowledges"]) == (
        "sso:00u1carol", "Carol Diaz", "Carol Diaz (carol@corp.com)", ["acme"])           # by her group sre
    provider.claims = {"nonce": "another sign-in's"}
    start = client.get("/login/sso", follow_redirects=False).headers["location"]
    assert client.get(provider.authorize(start), follow_redirects=False).headers["location"] == (
        "/#/signed-out?error=sso")
    assert client.get("/login/callback?state=made-up&code=c-9", follow_redirects=False).headers["location"] == (
        "/#/signed-out?error=sso")
    provider.claims = {"email_verified": False, "groups": []}
    start = client.get("/login/sso", follow_redirects=False).headers["location"]
    code = client.get(provider.authorize(start), follow_redirects=False).headers["location"].split("code=")[1]
    me = client.get("/v1/me", headers=_as(client.post("/v1/login/exchange", json={"code": code}).json()["token"]))
    assert (me.json()["recorded_as"], me.json()["acknowledges"]) == ("Carol Diaz (sso:00u1carol)", [])
