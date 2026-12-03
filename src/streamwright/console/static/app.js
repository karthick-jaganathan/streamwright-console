// Copyright 2026 Karthick Jaganathan. Licensed under the Apache License, Version 2.0.
// The StreamWright console: pick a client, see its jobs, acknowledge its problems (where console.yaml lets the person
// signed in). It changes nothing else; every value is set as text, never as HTML.

const state = { config: null, clients: [], client: null, overview: null, me: null };
const TOKEN = "sw-console-token";
const RECENT = "sw-console-recent";
const HEALTH = { failed: "fail", held: "held", rejected: "rej", running: "run", ok: "ok" };
const RUN_STATUS = { failed: "fail", succeeded: "ok", skipped: "idle", busy: "held" };
const STATUS = { completed: "ok", skipped: "ok", failed: "fail", abandoned: "fail", received: "run",
                 processing: "run", committed: "run", acked: "run", succeeded: "ok", queued: "idle", running: "run" };

// --- helpers -----------------------------------------------------------------------------------------------

function el(tag, attrs, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === undefined || value === null || value === false) continue;
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value);
  }
  for (const child of children.flat()) {
    if (child === undefined || child === null || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

function put(node, ...children) {
  node.replaceChildren(...children.flat(Infinity).filter(c => c !== null && c !== undefined && c !== false));
}

// text that wraps after _ : / and , (long names, scopes and paths), not in the middle of a word
function wrapAt(text) { return String(text).split(/(?<=[_:/,])/).flatMap((part, i) => i ? [el("wbr"), part] : [part]); }

function pill(text, kind) { return el("span", { class: "pill " + (kind || "idle"), text }); }
function dot(kind) { return el("span", { class: "dot " + (kind || "idle") }); }

function ago(iso) {
  if (!iso) return "–";
  const seconds = (Date.now() - new Date(iso).getTime()) / 1000;
  if (!isFinite(seconds)) return iso;
  const future = seconds < 0, s = Math.abs(seconds);          // a lease's expiry is often ahead
  if (s < 60) return future ? "in a moment" : "just now";
  const span = s < 3600 ? Math.round(s / 60) + " min" : s < 86400 ? Math.round(s / 3600) + " h"
                                                                   : Math.round(s / 86400) + " d";
  return future ? "in " + span : span + " ago";
}

// stored times are UTC; a tooltip gives the viewer's local time, then UTC
function when(iso) {
  const local = iso ? new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "long" }) : "";
  return el("span", { class: "when", text: ago(iso), title: iso ? local + " · " + iso + " UTC" : "",
                      "data-sort": iso });
}

function duration(ms) {
  if (ms === null || ms === undefined) return "–";
  if (ms < 1000) return ms + " ms";
  const s = Math.round(ms / 1000);
  if (s < 60) return s + " s";
  return Math.floor(s / 60) + " min " + (s % 60) + " s";
}

function number(n) { return n === null || n === undefined ? "–" : Number(n).toLocaleString(); }

// an input's value as written: text as it is, anything else (numbers, booleans, lists) as JSON
function shown(value) { return typeof value === "string" ? value : JSON.stringify(value); }

function outboxText(outbox) {
  const parts = Object.entries(outbox || {}).map(([status, n]) => number(n) + " " + status.replace("_", " "));
  return parts.join(" · ");
}

function command(text) {
  return el("div", { class: "cmd" }, el("code", { text }),
    el("button", { type: "button", text: "copy", onclick: event => {
      const button = event.currentTarget;
      if (!navigator.clipboard) return;
      navigator.clipboard.writeText(text).then(() => {
        button.textContent = "copied";
        setTimeout(() => { button.textContent = "copy"; }, 1500);
      }, () => {});
    } }));
}

// an icon on the 24-unit grid of the sidebar's (stroked, round caps); `paths`: SVG path data
function icon(...paths) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("class", "ico");
  svg.setAttribute("aria-hidden", "true");
  for (const d of paths) {
    const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
    path.setAttribute("d", d);
    svg.append(path);
  }
  return svg;
}

// two arcs around the centre, each ending in an arrowhead (clockwise)
const REFRESH = ["M4.5 12a7.5 7.5 0 0 1 12.8-5.3", "M17.5 3.5V7H14", "M19.5 12a7.5 7.5 0 0 1-12.8 5.3", "M6.5 20.5V17H10"];

// reload(): fetches the screen's data again (its filters, sort and page as they are); the icon turns meanwhile
function refreshButton(reload) {
  const button = el("button", { type: "button", class: "refresh", title: "Refresh", "aria-label": "Refresh" },
                    icon(...REFRESH));
  button.addEventListener("click", async () => {
    button.disabled = true;
    button.classList.add("turning");
    try {
      await Promise.all([reload(), new Promise(done => setTimeout(done, 400))]);    // long enough to see it turn
      button.classList.remove("failed");
      button.title = "Refresh · updated " + new Date().toLocaleTimeString();
    } catch (error) {
      if (error.message === "unauthorized") return;
      button.classList.add("failed");
      button.title = "Refresh · it failed: " + error.message;
    } finally {
      button.disabled = false;
      button.classList.remove("turning");
    }
  });
  return button;
}

function panel(title, sub, ...body) {
  return el("div", { class: "panel" }, el("h3", {}, title, sub ? el("small", { text: sub }) : null), ...body);
}

// a table's sort and column widths, by its key, kept while the page is open (a filter redraws the table)
const tables = {};
const MIN_WIDTH = 48;

// what a cell sorts by: its data-sort (or its first marked child's: a time's ISO value), else its text; blank: null
function sortValue(cell) {
  const marked = cell && (cell.dataset.sort !== undefined ? cell : cell.querySelector("[data-sort]"));
  const text = (marked ? marked.dataset.sort : cell ? cell.textContent : "").trim();
  return text === "" || text === "–" ? null : text;
}

function compareValues(a, b) {
  const x = Number(a), y = Number(b);
  if (a !== "" && b !== "" && isFinite(x) && isFinite(y)) return x - y;
  return a.localeCompare(b, undefined, { numeric: true, sensitivity: "base" });
}

// headers: text or {text, num, sort}; rows: <tr>s; key: the table's name, so its sort and widths outlive a redraw.
// Click a header to sort (ascending, descending, then as given); drag a header's right edge to resize, double-click
// it to fit. `server` ({by, order, onSort}): a page of a longer list, sorted by the server: only headers with a `sort`
// key sort, through onSort(key).
function table(headers, rows, empty, key, server) {
  if (!rows.length) return el("div", { class: "empty", text: empty || "Nothing to show." });
  const saved = key ? (tables[key] = tables[key] || {}) : {};
  const body = el("tbody", {}, rows);
  const node = el("table", {});
  const label = h => h.text || h;
  const sortable = h => !server || h.sort;
  const cells = headers.map((h, column) => el("th", { class: h.num ? "num" : "" },
    sortable(h) ? el("button", { type: "button", class: "sort", text: label(h), title: "Sort by " + label(h),
                                 onclick: () => server ? server.onSort(h.sort) : sortBy(column) })
                : el("span", { class: "sort", text: label(h) }),
    el("span", { class: "grip", title: "Drag to resize · double-click to fit", "aria-hidden": "true",
                 onpointerdown: event => resize(event, column), ondblclick: () => setWidths(null) })));
  const order = () => {
    if (server) {
      cells.forEach((th, i) => th.setAttribute("aria-sort", headers[i].sort !== server.by ? "none"
        : server.order === "asc" ? "ascending" : "descending"));
      return;
    }
    cells.forEach((th, i) => th.setAttribute("aria-sort", i !== saved.column ? "none"
      : saved.direction > 0 ? "ascending" : "descending"));
    const keyed = rows.map((row, index) => [saved.direction ? sortValue(row.cells[saved.column]) : null, index, row]);
    if (saved.direction) keyed.sort(([a, i], [b, j]) => a === null || b === null
      ? (a === b ? i - j : a === null ? 1 : -1)                       // blanks last, either way
      : saved.direction * compareValues(a, b) || i - j);
    body.append(...keyed.map(([, , row]) => row));
  };
  const sortBy = column => {
    saved.direction = saved.column !== column ? 1 : saved.direction === 1 ? -1 : 0;
    saved.column = saved.direction ? column : null;
    order();
  };
  const setWidths = widths => {                                     // null: as the content wants (auto layout)
    saved.widths = widths;
    node.classList.toggle("fixed", Boolean(widths));
    cells.forEach((th, i) => { th.style.width = widths ? widths[i] + "px" : ""; });
    node.style.width = widths ? widths.reduce((a, b) => a + b, 0) + "px" : "";
  };
  const resize = (event, column) => {
    event.preventDefault();
    const grip = event.currentTarget, startX = event.clientX;
    const start = cells.map(th => th.getBoundingClientRect().width);
    setWidths(start.slice());
    grip.setPointerCapture(event.pointerId);
    grip.classList.add("active");
    const move = e => {
      const widths = start.slice();
      widths[column] = Math.max(MIN_WIDTH, start[column] + e.clientX - startX);
      setWidths(widths);
    };
    const stop = () => {
      grip.classList.remove("active");
      grip.removeEventListener("pointermove", move);
      grip.removeEventListener("pointerup", stop);
      grip.removeEventListener("pointercancel", stop);
    };
    grip.addEventListener("pointermove", move);
    grip.addEventListener("pointerup", stop);
    grip.addEventListener("pointercancel", stop);
  };
  node.append(el("thead", {}, el("tr", {}, cells)), body);
  if (saved.widths && saved.widths.length === headers.length) setWidths(saved.widths);
  order();
  return node;
}

function logsLink(requestId, jobId) {
  const link = state.config && state.config.logs_link;
  if (!link || !requestId) return null;
  const href = link.replace("{request_id}", encodeURIComponent(requestId))
    .replace("{job_id}", encodeURIComponent(jobId || ""));
  return el("a", { href, target: "_blank", rel: "noopener noreferrer", text: "open logs ↗" });
}

// --- the API -----------------------------------------------------------------------------------------------

// a GET of the API (`send`: a POST or DELETE with a JSON body), with the session, key or token of this tab; a failure
// throws an Error with the answer's message, its HTTP `status` and its `code`
async function api(path) { return send("GET", path); }

function authHeaders(headers) {
  const token = sessionStorage.getItem(TOKEN);
  return token ? { ...headers, Authorization: "Bearer " + token } : { ...headers };
}

async function send(method, path, body) {
  const headers = authHeaders(body === undefined ? {} : { "Content-Type": "application/json" });
  const response = await fetch(path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  if (response.status === 401) {
    showLogin(headers.Authorization ? "Sign in again: the session ended, or the key or token was not accepted." : "");
    throw new Error("unauthorized");
  }
  const found = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw Object.assign(new Error(found.message || found.code || response.statusText),
                        { status: response.status, code: found.code });
  }
  return found;
}

// a file of the API (a run's log), saved under the name the server gives it; the button says when it failed
async function download(path, button) {
  const label = button.textContent;
  button.disabled = true;
  try {
    const response = await fetch(path, { headers: authHeaders({}) });
    if (response.status === 401) { showLogin("Sign in again: the session ended."); return; }
    if (!response.ok) {
      const found = await response.json().catch(() => ({}));
      throw new Error(found.message || found.code || response.statusText);
    }
    const named = /filename="([^"]+)"/.exec(response.headers.get("Content-Disposition") || "");
    const url = URL.createObjectURL(await response.blob());
    const link = el("a", { href: url, download: named ? named[1] : "run.log" });
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 60000);
  } catch (error) {
    button.textContent = "Download failed";
    button.title = error.message;
    setTimeout(() => { button.textContent = label; }, 4000);
  } finally {
    button.disabled = false;
  }
}

// --- sign in -----------------------------------------------------------------------------------------------

function loginError(message) {
  const box = document.getElementById("login-error");
  box.textContent = message || "";
  box.classList.toggle("hidden", !message);
}

// the login page: what console.yaml sets up (single sign-on, console users), and an API key or token for tools
function showLogin(message) {
  const login = (state.config && state.config.login) || null;
  document.body.classList.add("signed-out");
  document.getElementById("login").classList.remove("hidden");
  document.querySelector(".wrap").classList.add("hidden");
  document.getElementById("login-sso").classList.toggle("hidden", !(login && login.sso));
  document.getElementById("login-sso-label").textContent = "Sign in with " + ((login && login.sso) || "SSO");
  document.getElementById("login-or").classList.toggle("hidden", !(login && login.sso && login.users));
  document.getElementById("login-user").classList.toggle("hidden", !(login && login.users));
  const key = document.getElementById("login-key");
  key.classList.toggle("alone", !login);                       // keys and tokens only: their form is the page
  if (!login) key.open = true;
  document.getElementById("login-foot").textContent = login ? "Your session is kept in this tab only, until it ends or you " +
    "sign out." : "Kept in this tab only.";
  loginError(message);
}

function signedIn(token) {
  sessionStorage.setItem(TOKEN, token);
  document.body.classList.remove("signed-out");
  document.getElementById("login").classList.add("hidden");
  document.querySelector(".wrap").classList.remove("hidden");
  loginError("");
  start();
}

document.getElementById("login-form").addEventListener("submit", event => {
  event.preventDefault();
  signedIn(document.getElementById("login-token").value.trim());
});

document.getElementById("login-user").addEventListener("submit", async event => {
  event.preventDefault();
  const button = event.currentTarget.querySelector("button");
  button.disabled = true;
  try {
    const response = await fetch("/v1/login", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ user: document.getElementById("login-name").value,
                             password: document.getElementById("login-password").value }) });
    const body = await response.json().catch(() => ({}));
    if (!response.ok) {
      loginError(response.status === 401 ? "The user name or password is not right. After 5 tries a name waits a minute."
                 : response.status === 429 ? "Too many tries: wait a minute, then sign in again."
                 : body.message || response.statusText);
      return;
    }
    document.getElementById("login-password").value = "";
    signedIn(body.token);
  } catch (error) {
    loginError("Could not sign in: " + error.message);
  } finally {
    button.disabled = false;
  }
});

document.getElementById("login-sso-button").addEventListener("click", () => { location.href = "/login/sso"; });

// back from single sign-on: #/signed-in?code=... (swapped for a session; the code leaves the address), or
// #/signed-out?error=sso. True when the login page shows why it did not finish.
async function returning() {
  const back = location.hash.match(/^#\/signed-(in|out)\?(?:code|error)=([^&]*)$/);
  if (!back) return false;
  history.replaceState(null, "", location.pathname + location.search);
  if (back[1] === "in") {
    const response = await fetch("/v1/login/exchange", { method: "POST", headers: { "Content-Type": "application/json" },
                                                          body: JSON.stringify({ code: decodeURIComponent(back[2]) }) });
    const body = await response.json().catch(() => ({}));
    if (response.ok) { sessionStorage.setItem(TOKEN, body.token); return false; }
  }
  showLogin("Single sign-on did not finish: sign in again (the console's log says why).");
  return true;
}

// who signed in (top bar)
function initials(name) {
  const words = String(name).replace(/[@(].*$/, "").split(/[\s._-]+/).filter(Boolean);
  return (words.length > 1 ? words[0][0] + words[1][0] : (words[0] || "?").slice(0, 2)).toUpperCase();
}

function showWho(me) {
  document.getElementById("who").classList.toggle("hidden", !me);
  if (!me) return;
  document.getElementById("who-name").textContent = me.name;
  document.getElementById("who-initials").textContent = initials(me.kind === "key" ? me.id.slice(4) : me.name);
  document.getElementById("who").title = "what you acknowledge is recorded as " + me.recorded_as;
}

document.getElementById("signout").addEventListener("click", event => {
  event.preventDefault();
  sessionStorage.removeItem(TOKEN);
  closePicker();
  Object.assign(state, { clients: [], client: null, overview: null, me: null });
  Object.keys(views).forEach(key => delete views[key]);          // the next person starts afresh
  main();
  put(document.getElementById("side-stores"));
  document.getElementById("picker-name").textContent = "Pick a client";
  document.getElementById("picker-stores").textContent = "";
  document.getElementById("login-token").value = "";
  showWho(null);
  showLogin("");
});

// --- the client picker -------------------------------------------------------------------------------------

function recent() { try { return JSON.parse(localStorage.getItem(RECENT) || "[]"); } catch { return []; } }

function renderPicker() {
  const query = document.getElementById("picker-search").value.toLowerCase();
  const list = document.getElementById("picker-list");
  const shown = state.clients.filter(c => (c.name + " " + c.id).toLowerCase().includes(query));
  const firsts = recent().map(id => shown.find(c => c.id === id)).filter(Boolean);
  const option = client => el("button", { type: "button", class: "opt" + (state.client && client.id === state.client.id ? " sel" : ""),
      onclick: () => { location.hash = "#/c/" + encodeURIComponent(client.id) + "/overview"; closePicker(); } },
    el("b", { text: client.name }), el("small", { text: client.stores.length + " store(s)" }));
  put(list, firsts.length && !query ? el("h5", { text: "Recent" }) : null, query ? [] : firsts.map(option),
      el("h5", { text: "All clients (" + shown.length + ")" }), shown.map(option));
}

function openPicker() {
  document.getElementById("dropdown").classList.add("open");
  document.getElementById("picker-search").focus();
  renderPicker();
}
function closePicker() { document.getElementById("dropdown").classList.remove("open"); }
document.getElementById("picker").addEventListener("click", () =>
  document.getElementById("dropdown").classList.contains("open") ? closePicker() : openPicker());
document.getElementById("picker-search").addEventListener("input", renderPicker);
document.getElementById("picker").addEventListener("keydown", event => {
  if (event.key !== "Enter" && event.key !== " ") return;
  event.preventDefault();
  document.getElementById("dropdown").classList.contains("open") ? closePicker() : openPicker();
});
document.addEventListener("keydown", event => { if (event.key === "Escape") closePicker(); });
document.addEventListener("click", event => {
  if (!event.target.closest("#picker, #dropdown")) closePicker();
});

// --- screens -----------------------------------------------------------------------------------------------

function main(...children) { put(document.getElementById("main"), children); }
function loading() { main(el("div", { class: "empty", text: "Loading…" })); }
function failed(error) { main(el("div", { class: "empty err", text: "Could not load: " + error.message })); }
function errorsNote(errors) {
  const entries = Object.entries(errors || {});
  const of = code => entries.filter(([, c]) => c === code).map(([store]) => store);
  const empty = of("not-created"), pending = of("migrations-pending");
  const down = entries.filter(([, code]) => code !== "not-created" && code !== "migrations-pending");
  return [down.length ? el("div", { class: "note err", text: "Not reachable: " + down.map(([s, c]) => s + " (" + c + ")").join(", ") }) : null,
          empty.length ? el("div", { class: "note", text: "No database yet (a first run creates it): " + empty.join(", ") }) : null,
          pending.length ? el("div", { class: "note", text: "No run history yet, its migrations are pending (streamwright state " +
                                                     "migrate): " + pending.join(", ") }) : null];
}

// a client's overview: its stores, then in its period (the last 15 minutes by default) its scopes counted by health and
// its failed runs, and what needs a person
async function overviewScreen(client) {
  const period = viewOf(client, "attention", { acked: "no", kind: "all", limit: 25 });
  const sub = el("div", { class: "sub" }), cards = el("div", { class: "cards" });
  const card = (n, label, kind, link) => el(link ? "a" : "div", { class: "card " + (kind || ""), href: link && link.href,
                                                                    title: link && link.title },
    el("div", { class: "n", text: n }), el("div", { class: "l", text: label }));
  const told = (label, n) => n ? label + " · " + number(n) + " acknowledged" : label;
  const draw = async () => {                                    // the counts: again after an acknowledgement
    const summary = await api("/v1/clients/" + encodeURIComponent(client.id) + "/overview" +
                              queryString(rangeQuery(period)));
    state.overview = summary;
    renderStores(summary.stores.map(s => s.reachable && s.migrations_pending.length ?
                                      { ...s, reachable: false, error: "migrations-pending" } : s));
    const counts = summary.counts, acked = counts.acknowledged || {};
    const badge = document.getElementById("nav-attention");
    badge.textContent = counts.attention;
    badge.classList.toggle("hidden", !counts.attention);
    const pending = summary.stores.reduce((n, s) => n + s.migrations_pending.length, 0);
    sub.textContent = summary.stores.filter(s => s.reachable).length + " of " + summary.stores.length +
      " store(s) reachable · " + number(counts.jobs) + " job(s) · " + number(counts.scopes) + " scope(s)";
    put(cards, card(counts.failed, told("Failed", acked.failed), "fail"),
       card(counts.held, told("Held", acked.held), "held"), card(counts.rejected, told("Rejected", acked.rejected), "rej"),
       card(counts.running, "Running", "run"), card(counts.ok, "OK", "ok"),
       card(counts.failed_runs || 0, told("Failed runs", acked.failed_runs), counts.failed_runs ? "fail" : "", {
         href: "#/c/" + encodeURIComponent(client.id) + "/job-runs?status=failed&period=" +
               encodeURIComponent(periodParam(period)),
         title: "jobs whose latest run failed where no batch shows it (a lookup, a database it could not reach)" }),
       card(pending, "Pending migrations"));
    return summary;
  };
  const summary = await draw();
  const attention = attentionPanel(client, () => Promise.all([draw(), attention.load()]));
  const changed = () => { period.offset = 0; return Promise.all([draw(), attention.load()]); };
  main(el("div", { class: "titlebar" }, el("h1", { text: summary.name }),
         el("div", { class: "filters" }, rangeControl(period, changed), refreshButton(() => overviewScreen(client)))),
       sub, cards, attention.node);
  await attention.load();
}

// --- acknowledging from the page (console.yaml: the client's ack_principals; never a DuckDB store) -----------

const ACK_COMMAND = /^streamwright state (ack|unack) /;

function canAck(client, store) { return Boolean(client.acknowledge && client.acknowledge.includes(store)); }

function acksPath(client, target, query) {
  return "/v1/clients/" + encodeURIComponent(client.id) + "/acks" + (target ? "/" + encodeURIComponent(target) : "") +
    queryString(query || {});
}

// a button that opens a note box; its `go` button sends `post(note)`, then `done()` draws the page again
function noteButton(label, go, post, done) {
  const holder = el("div", { class: "acts" });
  const open = () => {
    const note = el("textarea", { maxlength: "500", "aria-label": "note",
                                  placeholder: "Why (optional): what you know, what happens next" });
    const said = el("span", { class: "err" });
    const submit = el("button", { type: "button", class: "btn small primary", text: go, onclick: async () => {
      submit.disabled = true;
      try { await post(note.value); await done(); } catch (error) {
        if (error.message !== "unauthorized") { said.textContent = error.message; submit.disabled = false; }
      }
    } });
    const form = el("div", { class: "ackform" }, note, el("div", { class: "acts" }, submit,
      el("button", { type: "button", class: "btn small", text: "Cancel", onclick: () => form.replaceWith(holder) }),
      el("span", { class: "note", text: "recorded as " + (state.me ? state.me.recorded_as : "you") }), said));
    holder.replaceWith(form);
    note.focus();
  };
  put(holder, el("button", { type: "button", class: "btn small", text: label, onclick: open }));
  return holder;
}

// a button that sends `action()` at once (an undo), then `done()`
function actButton(label, title, action, done) {
  const said = el("span", { class: "err" });
  const button = el("button", { type: "button", class: "btn small", text: label, title, onclick: async () => {
    button.disabled = true;
    try { await action(); await done(); } catch (error) {
      if (error.message !== "unauthorized") { said.textContent = error.message; button.disabled = false; }
    }
  } });
  return el("div", { class: "acts" }, button, said);
}

// an item's Acknowledge… or Undo (a batch's job id or a run's id), in place of its `state ack` / `unack` command
function ackActions(client, store, job, target, acked, done) {
  return acked ? actButton("Undo", "it needs attention again", () => send("DELETE", acksPath(client, target, { store, job })), done)
    : noteButton("Acknowledge…", "Acknowledge", note => send("POST", acksPath(client), { store, job, target, note }), done);
}

const ATTENTION_FIELDS = [["job", "Job"], ["scope", "Scope"], ["store", "Store"], ["error", "Error"]];
const KINDS = ["failed", "held", "rejected", "run", "other"];
const KIND_PILL = { failed: "fail", held: "held", rejected: "rej", interrupted: "held", unreachable: "fail", run: "fail" };

// one item of the attention list: what, where, since when, who acknowledged it (and why), and what to run (or, for
// a person who may acknowledge, its button instead of the `state ack` command)
function attentionItem(client, item, done) {
  const ack = item.ack, can = canAck(client, item.store);
  const ackable = can && (item.commands || []).some(text => ACK_COMMAND.test(text));
  const commands = (item.commands || []).filter(text => !(can && ACK_COMMAND.test(text)));
  return el("div", { class: "att" }, pill(item.kind, KIND_PILL[item.kind] || "idle"),
    el("div", { class: "what" },
      el("b", {}, item.job_id ? el("a", { href: batchHash(client, item.store, item.job_id, item.job), text: item.job })
                              : item.run_id ? el("a", { href: runHash(client, item.store, item.run_id, item.job), text: item.job })
                              : (item.job || "store " + item.store),
         item.scope ? [" · ", ...wrapAt(item.scope)] : "", item.token ? " · " + item.token : "",
         item.run_id ? " · " + item.run_id : "", ack ? pill("acknowledged", "idle") : null),
      el("div", { class: "meta", text: [item.kind === "failed" && item.status === "abandoned" ? "abandoned" : null,
                                        item.detail,
                                        item.attempts ? "attempt " + item.attempts : null,
                                        item.since ? ago(item.since) : null, "store " + item.store]
                                       .filter(Boolean).join(" · ") }),
      item.kind === "lease" && item.holder_run && showsLogs(client, item.store)
        ? el("div", { class: "loglink" }, "The run that held it: ",
             el("a", { href: runHash(client, item.store, item.holder_run, item.job, "log"), text: "open its log" }))
        : null,
      ack ? el("div", { class: "acked" }, "acknowledged " + ago(ack.at) + " by " + ack.by,
               ack.note ? [": ", el("i", { text: ack.note })] : null) : null,
      ackable ? ackActions(client, item.store, item.job, item.job_id || item.run_id, Boolean(ack), done) : null,
      ...commands.map(command)));
}

// a job's items in one go, under the list: acknowledge them (or undo every acknowledgement of the job)
function attentionJob(client, entry, acked, done) {
  const n = number(entry.items), store = entry.store, job = entry.job;
  const button = !canAck(client, store) ? command(entry.command)
    : acked ? actButton("Undo all " + n, "they need attention again",
                        () => send("DELETE", acksPath(client, null, { store, job, all: 1 })), done)
    : noteButton("Acknowledge all " + n + "…", "Acknowledge " + n,
                 note => send("POST", acksPath(client), { store, job, all: true, note }), done);
  return el("div", { class: "att job" }, pill("job", "idle"),
    el("div", { class: "what" },
      el("b", { text: acked ? "Every acknowledgement of " + entry.job : "Every item of " + entry.job + " (held ones aside)" }),
      el("div", { class: "meta", text: n + (acked ? " acknowledged: undo them in one go"
                                                 : " need attention: acknowledge them in one go") + " · store " + store }),
      button));
}

// the overview's list: what needs a person, or (the other tab) what a person acknowledged; chips by kind and the
// filters, in the overview's period, a page at a time; `changed()`: after an acknowledgement (or its undo)
function attentionPanel(client, changed) {
  const view = viewOf(client, "attention", { acked: "no", kind: "all", limit: 25 });
  const tabs = el("h3", { class: "ptabs", role: "tablist" }), chips = el("span", { class: "chips" });
  const notes = el("div"), list = el("div"), pages = el("div");
  let asked = 0;
  const load = async () => {
    const mine = ++asked;
    const body = await api("/v1/clients/" + encodeURIComponent(client.id) + "/attention" + queryString({
      ...rangeQuery(view), acked: view.acked, kind: view.kind === "all" ? null : view.kind, filter: filterParams(view),
      limit: view.limit, offset: view.offset }));
    if (mine !== asked) return;
    if (!body.items.length && view.offset && body.total) { view.offset = 0; return load(); }
    put(tabs, [["no", "Needs attention", body.needs_attention], ["yes", "Acknowledged", body.acknowledged]].map(
      ([key, label, n]) => el("button", { type: "button", role: "tab", class: view.acked === key ? "on" : null,
                                          "aria-selected": String(view.acked === key),
                                          onclick: () => { view.acked = key; view.kind = "all"; view.offset = 0; load(); } },
        label, el("span", { class: "n" + (key === "no" && n ? " fail" : ""), text: number(n) }))));
    const all = Object.values(body.counts).reduce((a, b) => a + b, 0);
    put(chips, ["all", ...KINDS].map(kind => el("button", {
      type: "button", class: "chip" + (view.kind === kind ? " on" : ""), "aria-pressed": String(view.kind === kind),
      text: (kind === "run" ? "runs" : kind) + " " + number(kind === "all" ? all : body.counts[kind]),
      onclick: () => { view.kind = kind; view.offset = 0; load(); } })));
    storeNames(client, body.errors);
    put(notes, errorsNote(body.errors));
    const acked = view.acked === "yes", narrowed = view.filters.length || view.range !== "all" || view.kind !== "all";
    const switchTab = el("a", { href: "#", text: "Acknowledged", onclick: event => {
      event.preventDefault(); view.acked = "yes"; view.kind = "all"; view.offset = 0; load(); } });
    // what needs a person from before the period (the menu's badge counts it, any time): say so, as the period hides it
    const earlier = !acked && !view.filters.length && view.kind === "all" && view.range !== "all"
      ? ((state.overview || {}).counts || {}).attention || 0 : 0;
    const anyTime = el("a", { href: "#", text: "show any time", onclick: event => {
      event.preventDefault(); Object.assign(view, { range: "all", offset: 0 }); route(); } });
    put(list, body.items.length ? [body.items.map(item => attentionItem(client, item, changed)),
                                   body.jobs.map(entry => attentionJob(client, entry, acked, changed))]
      : el("div", { class: "empty" }, earlier ? ["Nothing in this period needs a person; " + number(earlier) +
                                                 " earlier item(s) do: ", anyTime, "."]
        : narrowed ? "No item matches." : acked ? "Nothing is acknowledged."
        : body.acknowledged ? ["Nothing needs a person. " + number(body.acknowledged) + " acknowledged item(s) are on the ",
                               switchTab, " tab."] : "Nothing needs a person."));
    put(pages, body.total > view.limit || view.offset ? pager(view, body.total, load) : null);
  };
  const filter = filterButton(view, ATTENTION_FIELDS, () => { view.offset = 0; load(); });
  const bar = el("div", { class: "pbar" }, el("div", { class: "filters" }, chips, filter.button), filter.kept);
  return { node: el("div", {}, el("div", { class: "panel unclipped" }, tabs, bar, notes, list), pages), load };
}

// a job's page: its Summary, or its "scopes" or "runs" tab (`query`: what the tab starts at, e.g. "?scope=...", or the
// period it opens at, periodQuery's)
function jobHash(client, job, tab, query) {
  return "#/c/" + encodeURIComponent(client.id) + "/job/" + encodeURIComponent(job) + (tab ? "/" + tab : "") +
    (query || "");
}

// a period as a link carries it (?period=): a preset's key, or custom:FROM:TO
function periodParam(view) {
  return view.range === "custom" ? ["custom", view.from, view.to].join(":") : view.range;
}

// the query a list's link to a job carries, so the job opens at the list's period
function periodQuery(view) {
  return "?period=" + encodeURIComponent(periodParam(view));
}

// the period a ?period= names, or null when it names none the console knows
function periodOf(text) {
  const [range, from, to] = (text || "").split(":");
  if (range === "custom") return from && to ? { range, from, to } : null;
  return RANGES.some(([key]) => key === range) ? { range, from: "", to: "" } : null;
}

// a link inside a clickable row: it opens its own page, not the row's
function rowLink(href, text, cls) {
  return el("a", { href, text, class: cls || null, onclick: event => event.stopPropagation() });
}

// an output's outbox rows by status, as a bar and its legend
function outboxBar(output, counts) {
  const total = Object.values(counts).reduce((a, b) => a + b, 0) || 1;
  const bar = el("div", { class: "stack" });
  for (const [status, color] of [["applied", "#86efac"], ["sent", "#86efac"], ["failed", "#f87171"],
                                 ["in_flight", "#fbbf24"], ["pending", "#cbd5e1"]]) {
    if (counts[status]) { const part = el("i"); part.style.width = (100 * counts[status] / total) + "%"; part.style.background = color; bar.append(part); }
  }
  return el("div", {}, el("b", { text: output }), bar, el("div", { class: "legend", text: outboxText(counts) }));
}

// the outputs of a set of batches (a run's, a job's): rows written to tables and files, and each apply output's bar
function outputsBody(outputs) {
  const written = outputs.filter(o => o.rows !== null && o.rows !== undefined).map(o => el("tr", {},
    el("td", { text: o.name }), el("td", { class: "num", text: number(o.rows) }), el("td", { class: "num", text: number(o.files) })));
  const sent = outputs.filter(o => Object.keys(o.outbox).length).map(o => outboxBar(o.name, o.outbox));
  return el("div", { class: "body" },
    written.length ? table(["Written", { text: "Rows", num: true }, { text: "Files", num: true }], written, null, "written") : null,
    sent.length ? sent : null, !written.length && !sent.length ? "Nothing written." : null);
}

// rejected rows grouped by output, tag and error code, the most first
function rejectionsTable(client, store, job, rejections, key) {
  const rows = rejections.map(r => el("tr", {},
    el("td", { text: r.output }), el("td", {}, el("span", { class: "mono", text: r.tag }), r.then ? el("span", { class: "then", text: " " + r.then }) : ""),
    el("td", { class: "mono", text: r.error_code || "" }), el("td", { class: "num", text: number(r.rows) }),
    el("td", {}, el("div", { class: "clip", text: r.error_message || "", title: r.error_message || null })),
    el("td", {}, el("a", { class: "mono", href: batchHash(client, r.store || store, r.job_id, job), text: sequenceOf(r.job_id), title: r.job_id }))));
  return table(["Output", "Tag", "Error code", { text: "Rows", num: true }, "Message", "A batch"], rows,
               "No row was rejected.", key);
}

// a run's page; `tab` "log": its Log tab
function runHash(client, store, runId, job, tab) {
  return "#/c/" + encodeURIComponent(client.id) + "/job-run/" + encodeURIComponent(store) + "/" +
    encodeURIComponent(runId) + (tab ? "/" + tab : "") + (job ? "?job=" + encodeURIComponent(job) : "");
}

function batchHash(client, store, jobId, job) {
  return "#/c/" + encodeURIComponent(client.id) + "/batch/" + encodeURIComponent(store) + "/" +
    encodeURIComponent(jobId) + (job ? "?job=" + encodeURIComponent(job) : "");
}

// the state picked on a list's chips (kept while moving between screens)
const picked = { leases: "all" };

// --- long lists: the server filters, sorts and pages them -----------------------------------------------------

const PAGE_SIZES = [25, 50, 100, 200];
// a list's periods, the quick ranges of Grafana: the last N minutes count back from now; dates are UTC days, as the times
// are stored, so every viewer gets the same rows wherever they are
const RANGES = [["5m", "Last 5 minutes", 5], ["15m", "Last 15 minutes", 15], ["30m", "Last 30 minutes", 30],
                ["1h", "Last 1 hour", 60], ["3h", "Last 3 hours", 180], ["6h", "Last 6 hours", 360],
                ["12h", "Last 12 hours", 720], ["24h", "Last 24 hours", 1440], ["2d", "Last 2 days", 2880],
                ["7d", "Last 7 days", 10080], ["30d", "Last 30 days", 43200], ["all", "Any time"],
                ["custom", "Between dates (UTC)…"]];
const DESCENDING = ["last", "duration", "rows", "queued", "started", "runs"];   // these sort largest (newest) first
const views = {};

// a screen's query for a client (filters, sort, page), kept while the page is open; a list value repeats its name. A
// list's period: the last 15 minutes, unless its screen says otherwise (a run's batches: all of them)
function viewOf(client, screen, defaults) {
  const key = client.id + "/" + screen;
  return views[key] = views[key] || { range: "15m", from: "", to: "", limit: 50, offset: 0, ...defaults };
}

function queryString(params) {
  const pairs = Object.entries(params).flatMap(([k, v]) => Array.isArray(v) ? v.map(item => [k, item]) : [[k, v]])
    .filter(([, v]) => v !== null && v !== undefined && v !== "");
  return pairs.length ? "?" + pairs.map(([k, v]) => k + "=" + encodeURIComponent(v)).join("&") : "";
}

// since / until of a view's period: the last N minutes up to now, or UTC days (from, to: that day included), which
// the server reads as UTC midnights
function rangeQuery(view) {
  const preset = RANGES.find(([name]) => name === view.range);
  if (preset && preset[2]) return { since: new Date(Date.now() - preset[2] * 6e4).toISOString() };
  return view.range === "custom" ? { since: view.from, until: view.to } : {};
}


const CHECK = ["M5 12.5l4.5 4.5L19 7.5"];
const UP_DOWN = ["M8 9.5l4-4 4 4", "M8 14.5l4 4 4-4"];
const CALENDAR = ["M4.5 7A1.5 1.5 0 0 1 6 5.5h12A1.5 1.5 0 0 1 19.5 7v11a1.5 1.5 0 0 1-1.5 1.5H6A1.5 1.5 0 0 1 4.5 18z",
                  "M4.5 10h15", "M8.5 3.5v4", "M15.5 3.5v4"];
const LEFT = ["M14.5 6l-6 6 6 6"];
const RIGHT = ["M9.5 6l6 6-6 6"];

// a menu or a calendar (.pop): its first child is the button that opens it; a click or the focus anywhere else shuts it
function shutPop(root) {
  root.classList.remove("open", "up", "end");
  root.firstElementChild.setAttribute("aria-expanded", "false");
}
document.addEventListener("click", event => {
  const path = event.composedPath();                       // as dispatched: a day redrawn since is still inside
  for (const root of document.querySelectorAll(".pop.open")) if (!path.includes(root)) shutPop(root);
});
document.addEventListener("focusin", event => {
  for (const root of document.querySelectorAll(".pop.open")) if (!root.contains(event.target)) shutPop(root);
});

// a select the console draws itself (a native one opens the system's own menu, which no style reaches): a button as wide
// as the longest option shows the choice and opens the options under it, or above it near the window's foot. The keys
// work as in a select: arrows, Home and End move, Enter or space picks, Escape or Tab leaves. picked(value) on a change
function menu(label, options, value, picked) {
  const labels = options.map(([key, text]) => el("span", { class: key === value ? "on" : null, text }));
  const button = el("button", { type: "button", class: "menu-button", "aria-haspopup": "listbox", "aria-expanded": "false",
                                "aria-label": label }, el("span", { class: "menu-labels" }, labels), icon(...UP_DOWN));
  const items = options.map(([key, text]) => el("div", { role: "option", tabindex: "-1", "aria-selected": String(key === value),
    onclick: () => choose(key), onmousemove: event => event.currentTarget.focus() }, icon(...CHECK), el("span", { text })));
  const list = el("div", { class: "menu-list", role: "listbox", "aria-label": label, onkeydown: keys }, items);
  const root = el("span", { class: "menu pop" }, button, list);

  function open() {
    document.querySelectorAll(".pop.open").forEach(pop => pop.contains(root) || shutPop(pop));   // not the one it is in
    root.classList.add("open");
    button.setAttribute("aria-expanded", "true");
    const { top, bottom } = button.getBoundingClientRect(), below = window.innerHeight - bottom;
    list.style.maxHeight = "";
    const up = below < list.offsetHeight + 8 && top > below;
    root.classList.toggle("up", up);
    list.style.maxHeight = Math.min(440, Math.max(120, (up ? top : below) - 12)) + "px";   // scrolls in a short window
    items[Math.max(0, options.findIndex(([key]) => key === value))].focus();
  }
  function close() { shutPop(root); button.focus(); }
  function choose(key) {
    close();
    if (key === value) return;
    value = key;
    options.forEach(([k], i) => {
      labels[i].classList.toggle("on", k === key);
      items[i].setAttribute("aria-selected", String(k === key));
    });
    picked(key);
  }
  function keys(event) {
    const at = items.indexOf(document.activeElement);
    const to = { ArrowDown: at + 1, ArrowUp: at - 1, Home: 0, End: items.length - 1 }[event.key];
    if (to !== undefined) items[Math.min(Math.max(to, 0), items.length - 1)].focus();
    else if (event.key === "Enter" || event.key === " ") { if (at >= 0) choose(options[at][0]); }
    else if (event.key === "Escape") close();
    else if (event.key === "Tab") { shutPop(root); return; }
    else return;
    event.preventDefault();
  }
  button.addEventListener("click", () => root.classList.contains("open") ? close() : open());
  button.addEventListener("keydown", event => {
    if (event.key === "ArrowDown" || event.key === "ArrowUp") { event.preventDefault(); open(); }
  });
  return root;
}

// the date pickers' days are UTC days written YYYY-MM-DD, which also sort as text; weeks start where the viewer's
// language says (Sunday when the browser does not tell)
const FIRST_DAY = (() => {
  try {
    const locale = new Intl.Locale(navigator.language);
    return ((locale.getWeekInfo ? locale.getWeekInfo() : locale.weekInfo) || {}).firstDay % 7 || 0;
  } catch { return 0; }
})();
const WEEKDAYS = Array.from({ length: 7 }, (_, i) => new Date(Date.UTC(2023, 0, 1 + (FIRST_DAY + i) % 7))
  .toLocaleDateString(undefined, { weekday: "short", timeZone: "UTC" }).slice(0, 2));   // 1 Jan 2023 was a Sunday
const dayOf = day => new Date(day + "T00:00:00Z");
const isoDay = date => date.toISOString().slice(0, 10);
const todayUTC = () => isoDay(new Date());
const addDays = (day, n) => isoDay(new Date(dayOf(day).getTime() + n * 864e5));
function addMonths(day, n) {
  const date = dayOf(day), year = date.getUTCFullYear(), month = date.getUTCMonth() + n;
  const last = new Date(Date.UTC(year, month + 1, 0)).getUTCDate();
  return isoDay(new Date(Date.UTC(year, month, Math.min(date.getUTCDate(), last))));
}
const dayText = (day, style) => dayOf(day).toLocaleDateString(undefined, { ...style, timeZone: "UTC" });

// view.from or view.to, a date the console draws itself (a native one opens the system's own calendar): a button showing
// the day opens a month under it. Days after today, or past the range's other end, are refused; the days between the two
// ends are shaded. Arrows move a day or a week, Page Up / Page Down a month, Enter picks, Escape leaves; changed() after
// a pick
function datePicker(view, side, changed) {
  const other = side === "from" ? "to" : "from";
  const label = el("span");
  const button = el("button", { type: "button", class: "date-button", "aria-haspopup": "dialog", "aria-expanded": "false",
                                title: side === "from" ? "from (UTC)" : "to, that day included (UTC)" },
                    icon(...CALENDAR), label);
  const title = el("b");
  const back = el("button", { type: "button", class: "cal-nav", "aria-label": "previous month",
                              onclick: () => move(addMonths(cursor, -1)) }, icon(...LEFT));
  const ahead = el("button", { type: "button", class: "cal-nav", "aria-label": "next month",
                               onclick: () => { move(addMonths(cursor, 1)); if (ahead.disabled) back.focus(); } },
                   icon(...RIGHT));
  const grid = el("div", { class: "cal-grid" });
  const today = el("button", { type: "button", text: "Today", onclick: () => pick(todayUTC()) });
  const calendar = el("div", { class: "calendar", role: "dialog", tabindex: "-1", onkeydown: keys,
                               "aria-label": (side === "from" ? "from" : "to") + ", a UTC day" },
    el("div", { class: "cal-head" }, title, back, ahead), grid,
    el("div", { class: "cal-foot" }, el("button", { type: "button", text: "Clear", onclick: () => pick("") }), today));
  const root = el("span", { class: "datepick pop" }, button, calendar);
  let cursor = "";                                          // the day the keys move from, in the month shown

  const refused = day => day > todayUTC() || Boolean(side === "from" ? view.to && day > view.to
                                                                      : view.from && day < view.from);
  function caption() {
    const day = view[side];
    label.textContent = day ? dayText(day, { day: "numeric", month: "short", year: "numeric" })
                            : side === "from" ? "From" : "To";
    button.classList.toggle("empty", !day);
    button.setAttribute("aria-label", (side === "from" ? "from" : "to") + " (UTC): " + (day ? label.textContent : "not set"));
  }
  function move(day, focus) {
    cursor = day;
    const month = day.slice(0, 8) + "01", now = todayUTC();
    title.textContent = dayText(month, { month: "long", year: "numeric" });
    ahead.disabled = month >= now.slice(0, 8) + "01";
    today.disabled = refused(now);
    const lead = (dayOf(month).getUTCDay() - FIRST_DAY + 7) % 7;
    const [low, high] = [view.from, view.to];
    put(grid, WEEKDAYS.map(name => el("span", { class: "cal-wd", text: name })),
      Array.from({ length: 42 }, (_, i) => addDays(month, i - lead)).map(d => el("button", {
        type: "button", tabindex: d === day ? "0" : "-1", "data-day": d,
        class: ["cal-day", d.slice(0, 7) !== month.slice(0, 7) && "out", d === now && "today", d === view[side] && "sel",
                d === view[other] && "edge", low && high && d > low && d < high && "between"].filter(Boolean).join(" "),
        "aria-pressed": String(d === view[side]), "aria-disabled": refused(d) ? "true" : null,
        "aria-label": dayText(d, { weekday: "long", day: "numeric", month: "long", year: "numeric" }),
        onclick: () => refused(d) || pick(d) }, Number(d.slice(8)))));
    if (focus) grid.querySelector('[data-day="' + day + '"]').focus();
  }
  function open() {
    document.querySelectorAll(".pop.open").forEach(shutPop);
    root.classList.add("open");
    button.setAttribute("aria-expanded", "true");
    move(view[side] || view[other] || todayUTC(), true);
    root.classList.toggle("end", calendar.getBoundingClientRect().right > document.documentElement.clientWidth - 8);
  }
  function close() { shutPop(root); button.focus(); }
  function pick(day) {
    close();
    if (day === view[side]) return;
    view[side] = day;
    caption();
    changed();
  }
  function keys(event) {
    const step = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7 }[event.key];
    const onDay = Boolean(event.target.dataset && event.target.dataset.day);
    if (event.key === "Escape") close();
    else if (step && onDay) move(addDays(cursor, step), true);
    else if ((event.key === "PageUp" || event.key === "PageDown") && onDay)
      move(addMonths(cursor, event.key === "PageUp" ? -1 : 1), true);
    else return;
    event.preventDefault();
  }
  button.addEventListener("click", () => root.classList.contains("open") ? close() : open());
  button.addEventListener("keydown", event => {
    if (event.key === "ArrowDown") { event.preventDefault(); open(); }
  });
  caption();
  return root;
}

// the period of a list: the menu and the dates change a draft, read when Apply is pressed (Apply stands out while the
// draft differs); the chips, the search, the sort, the pages and refresh keep the period last applied
function rangeControl(view, changed) {
  const draft = { range: view.range, from: view.from, to: view.to };
  const applied = () => draft.range === view.range && (draft.range !== "custom" ||
                                                       draft.from === view.from && draft.to === view.to);
  const apply = el("button", { type: "button", class: "apply", text: "Apply", title: "read the list for this period",
                               onclick: () => { Object.assign(view, draft); mark(); changed(); } });
  const mark = () => { apply.disabled = applied(); apply.classList.toggle("pending", !apply.disabled); };
  const custom = el("span", { class: "custom" + (draft.range === "custom" ? "" : " hidden") },
    datePicker(draft, "from", mark), " – ", datePicker(draft, "to", mark));
  const when = menu("when", RANGES, draft.range, range => {
    draft.range = range;
    custom.classList.toggle("hidden", range !== "custom");
    mark();
  });
  mark();
  return el("span", { class: "range" }, when, custom, apply);
}

// "1–50 of 12,345", previous / next and the page size; changed() reloads
function pager(view, total, changed) {
  const last = Math.min(view.offset + view.limit, total);
  const go = offset => { view.offset = Math.max(0, offset); changed(); };
  return el("div", { class: "pager" },
    el("span", { text: total ? number(view.offset + 1) + "–" + number(last) + " of " + number(total) : "0 of 0" }),
    el("button", { type: "button", text: "‹ Previous", disabled: view.offset === 0,
                   onclick: () => go(view.offset - view.limit) }),
    el("button", { type: "button", text: "Next ›", disabled: last >= total, onclick: () => go(view.offset + view.limit) }),
    menu("rows per page", PAGE_SIZES.map(size => [size, size + " per page"]), view.limit,
         size => { view.limit = size; go(0); }));
}

// a header click on a server-sorted table: the same column flips, another starts with its natural order
function resort(view, key) {
  view.order = view.sort === key ? (view.order === "asc" ? "desc" : "asc") : DESCENDING.includes(key) ? "desc" : "asc";
  view.sort = key;
  view.offset = 0;
}

// --- filters: conditions a list's rows must all meet ----------------------------------------------------------

// the comparisons, as the API names them (filter=FIELD:OP:VALUE)
const OPERATORS = [["contains", "contains"], ["not_contains", "does not contain"], ["equals", "equals"],
                   ["not_equals", "does not equal"], ["starts_with", "starts with"]];
const FUNNEL = ["M4 5.5h16l-6.2 7.3v5.2l-3.6 1.8v-7z"];
const PLUS = ["M12 5v14", "M5 12h14"];

// a view's filters, as the API takes them: one filter=FIELD:OP:VALUE each
function filterParams(view) { return (view.filters || []).map(f => f.field + ":" + f.op + ":" + f.value); }

// a list's filters (view.filters: the ones applied). The Filter button opens a panel of rows, each a column, a
// comparison and a value; + Add filter adds a row, × drops one. The rows are a draft until Apply (or Enter): then the
// rows with a value become the list's filters (all must hold, case aside) and applied() asks the server again. Escape
// or a click outside leaves them as they were. The button counts the filters applied; each shows as a chip under the
// filter row, whose × drops it at once. `fields`: [[key, label]]. Returns { button, kept }
function filterButton(view, fields, applied) {
  view.filters = view.filters || [];
  let draft = [];
  const blank = () => ({ field: (fields.find(([key]) => !draft.some(f => f.field === key)) || fields[0])[0],
                         op: "contains", value: "" });
  const name = (list, key) => (list.find(([k]) => k === key) || [key, key])[1];
  const used = rows => rows.filter(f => f.value.trim()).map(f => ({ field: f.field, op: f.op, value: f.value.trim() }));
  const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
  const count = el("span", { class: "n" });
  const button = el("button", { type: "button", class: "fbtn", "aria-haspopup": "dialog", "aria-expanded": "false",
                                title: "filter the list" }, icon(...FUNNEL), "Filter", count);
  const rows = el("div", { class: "frows" });
  const apply = el("button", { type: "button", class: "apply", text: "Apply", title: "read the list with these filters",
                               onclick: () => commit() });
  const panel = el("div", { class: "fpop", role: "dialog", "aria-label": "filters", onkeydown: event => {
      if (event.key === "Escape" && !event.defaultPrevented) { event.preventDefault(); close(); } } },
    rows,
    el("div", { class: "ffoot" },
      el("button", { type: "button", class: "fadd", onclick: () => { draft.push(blank()); draw(); focusLast(); } },
         icon(...PLUS), "Add filter"),
      el("span", { class: "spacer" }),
      el("button", { type: "button", class: "fclear", text: "Clear all", onclick: () => {
        draft = [blank()];
        draw();
        focusLast();
      } }),
      apply));
  const root = el("span", { class: "fwrap pop" }, button, panel);
  const kept = el("div", { class: "kept" });

  // the button's count and the chips of the filters applied
  function show() {
    count.textContent = view.filters.length || "";
    button.classList.toggle("on", view.filters.length > 0);
    put(kept, view.filters.map(filter => el("span", { class: "fchip" },
        name(fields, filter.field) + " " + name(OPERATORS, filter.op) + " ", el("b", { text: filter.value }),
        el("button", { type: "button", "aria-label": "drop this filter", title: "drop this filter", text: "×",
                       onclick: () => set(view.filters.filter(f => f !== filter)) }))),
      view.filters.length > 1 ? el("button", { type: "button", class: "clear", text: "Clear all",
                                               onclick: () => set([]) }) : null);
  }
  // the filters applied become `filters`: the list is read again
  function set(filters) {
    view.filters = filters;
    show();
    applied();
  }
  // Apply stands out while the draft differs from the filters applied
  function mark() {
    apply.disabled = same(used(draft), view.filters);
    apply.classList.toggle("pending", !apply.disabled);
  }
  function draw() {
    put(rows, draft.map(filter => {
      const input = el("input", { class: "finput", value: filter.value, placeholder: "value", "aria-label": "value",
                                  oninput: event => { filter.value = event.target.value; mark(); },
                                  onkeydown: event => { if (event.key === "Enter") { event.preventDefault(); commit(); } } });
      const change = key => value => { filter[key] = value; mark(); input.focus(); };
      return el("div", { class: "frow" },
        menu("column", fields.map(([key, text]) => [key, text]), filter.field, change("field")),
        menu("comparison", OPERATORS, filter.op, change("op")),
        input,
        el("button", { type: "button", class: "fx", text: "×", title: "remove this filter",
                       "aria-label": "remove this filter", onclick: () => {
                         draft.splice(draft.indexOf(filter), 1);
                         if (!draft.length) draft.push(blank());
                         draw();
                         focusLast();
                       } }));
    }));
    mark();
  }
  function focusLast() {
    const inputs = rows.querySelectorAll("input");
    if (inputs.length) inputs[inputs.length - 1].focus();
  }
  function open() {
    document.querySelectorAll(".pop.open").forEach(shutPop);
    draft = view.filters.map(f => ({ ...f }));
    if (!draft.length) draft.push(blank());
    draw();
    root.classList.add("open");
    button.setAttribute("aria-expanded", "true");
    root.classList.toggle("end", panel.getBoundingClientRect().right > document.documentElement.clientWidth - 8);
    focusLast();
  }
  function close() {
    shutPop(root);
    button.focus();
  }
  function commit() {
    const filters = used(draft);
    close();
    if (!same(filters, view.filters)) set(filters);
  }
  button.addEventListener("click", () => root.classList.contains("open") ? close() : open());
  show();
  return { button: root, kept };
}

const JOB_SUMMARY_FIELDS = [["job", "Job"], ["store", "Store"]];
const SCOPE_FIELDS = [["scope", "Scope"], ["store", "Store"]];
const JOB_RUN_FIELDS = [["job", "Job"], ["run", "Run id"], ["store", "Store"], ["error", "Error"]];
const RUN_OF_JOB_FIELDS = [["run", "Run id"], ["store", "Store"], ["error", "Error"]];
const SERVE_RUN_FIELDS = [["job", "Job"], ["run", "Run id"], ["caller", "Caller"], ["store", "Store"],
                          ["error", "Error code"]];

const HEALTH_ORDER = ["failed", "held", "rejected", "running", "ok"];

// Jobs: each job that ran in the period once, the worst first: its scopes' health now, its latest run, its runs and rows
// in the period; a line under the list counts the jobs that did not run in it
async function jobsScreen(client) {
  const view = viewOf(client, "jobs", { health: "all", sort: "health", order: "asc" });
  const chips = el("span", { class: "chips" }), notes = el("div"), box = el("div", { class: "panel", id: "jobs-table" });
  const pages = el("div");
  let asked = 0;
  const load = async () => {
    const mine = ++asked;
    const body = await api("/v1/clients/" + encodeURIComponent(client.id) + "/job-summaries" + queryString({
      ...rangeQuery(view), health: view.health === "all" ? null : view.health, filter: filterParams(view),
      sort: view.sort, order: view.order, limit: view.limit, offset: view.offset }));
    if (mine !== asked) return;
    if (!body.jobs.length && view.offset && body.total) { view.offset = 0; return load(); }
    const all = Object.values(body.counts).reduce((a, b) => a + b, 0);
    put(chips, ["all", ...HEALTH_ORDER].map(health => el("button", {
      type: "button", class: "chip" + (view.health === health ? " on" : ""), "aria-pressed": String(view.health === health),
      text: health + " " + number(health === "all" ? all : body.counts[health]),
      onclick: () => { view.health = health; view.offset = 0; load(); } })));
    put(notes, errorsNote(body.errors));
    storeNames(client, body.errors);
    const rows = body.jobs.map(job => {
      const run = job.last_run, rows = job.rows;
      const lines = [[rows.written, "written"], [rows.applied, "applied"], [rows.rejected, "rejected", "issue rej"],
                     [rows.held, "held", "issue held"]].filter(([n]) => n);
      const open = jobHash(client, job.job, null, periodQuery(view));
      return el("tr", { class: "click", onclick: () => location.hash = open },
        el("td", {}, pill(job.health, HEALTH[job.health])),
        el("td", {}, el("div", { class: "job" }, rowLink(open, job.job))),
        el("td", {}, Object.keys(job.scopes).length
          ? el("div", { class: "hc" }, HEALTH_ORDER.filter(h => job.scopes[h]).map(h => pill(number(job.scopes[h]) + " " + h, HEALTH[h])))
          : el("span", { class: "muted", text: "no batch yet" }),
          job.acknowledged ? el("div", { class: "scope acked", text: number(job.acknowledged) + " acknowledged" }) : null),
        el("td", {}, run ? [el("div", {}, pill(run.status, RUN_STATUS[run.status]), " ",
                                rowLink(runHash(client, run.store, run.run_id, job.job), ago(run.started_at))),
                             el("div", { class: "scope", text: duration(run.duration_ms) + " · " + number(run.batches) +
                                                                " batch(es)" })] : "–"),
        el("td", { class: "num", "data-sort": job.runs.total }, number(job.runs.total),
           job.runs.statuses.failed ? el("div", { class: "issue", text: number(job.runs.statuses.failed) + " failed" }) : null),
        el("td", { class: "num lines" }, lines.length ? lines.map(([n, what, cls]) =>
          el("div", { class: cls || null, text: number(n) + " " + what })) : "–"),
        el("td", { text: job.stores.join(", ") }));
    });
    put(box, table(
      [{ text: "Health", sort: "health" }, { text: "Job", sort: "job" }, "Scopes now", { text: "Last run", sort: "last" },
       { text: "Runs", num: true, sort: "runs" }, { text: "Rows", num: true }, "Store"],
      rows, view.filters.length ? "No job matches the filters." : all ? "No job matches."
        : view.range !== "all" ? "No job ran in this period." : "No job yet.", "job-summaries",
      { by: view.sort, order: view.order, onSort: key => { resort(view, key); load(); } }));
    put(pages, body.outside ? el("div", { class: "outside", text: number(body.outside) + " more job(s) did not run " +
                                         "in this period" }) : null,
        body.total ? pager(view, body.total, load) : null);
  };
  const filter = filterButton(view, JOB_SUMMARY_FIELDS, () => { view.offset = 0; load(); });
  main(el("h1", { text: "Jobs" }),
    el("div", { class: "sub", text: client.name + " · each job that ran in the period, once: its scopes' health now, " +
                                    "its runs and rows" }),
    el("div", { class: "filters" }, chips, filter.button, rangeControl(view, () => { view.offset = 0; load(); }),
       el("span", { class: "spacer" }), refreshButton(load)),
    filter.kept, notes, box, pages);
  await load();
}

// a job's Scopes tab: each scope's newest batch, newest first (`scope`: the one it starts at; `several`: the job is in
// several stores, so a Store column); a row opens the batch. Its period is the job page's, which its tabs share
// (`periodChanged`: called when it changes)
function scopesTab(client, job, scope, several, periodChanged) {
  const view = viewOf(client, "scopes:" + job, { health: "all", sort: "last", order: "desc" });
  const period = viewOf(client, "job:" + job, {});
  if (scope !== null) { view.filters = [{ field: "scope", op: "equals", value: scope }]; view.health = "all"; view.offset = 0; }
  const chips = el("span", { class: "chips" }), notes = el("div"), box = el("div", { class: "panel", id: "jobs-table" });
  const pages = el("div");
  let asked = 0;
  const load = async () => {
    const mine = ++asked;
    const body = await api("/v1/clients/" + encodeURIComponent(client.id) + "/jobs" + queryString({
      job, ...rangeQuery(period), health: view.health === "all" ? null : view.health, filter: filterParams(view),
      sort: view.sort, order: view.order, limit: view.limit, offset: view.offset }));
    if (mine !== asked) return;
    if (!body.jobs.length && view.offset && body.total) { view.offset = 0; return load(); }
    const all = Object.values(body.counts).reduce((a, b) => a + b, 0);
    put(chips, ["all", ...HEALTH_ORDER].map(health => el("button", {
      type: "button", class: "chip" + (view.health === health ? " on" : ""), "aria-pressed": String(view.health === health),
      text: health + " " + number(health === "all" ? all : body.counts[health]),
      onclick: () => { view.health = health; view.offset = 0; load(); } })));
    put(notes, errorsNote(body.errors));
    storeNames(client, body.errors);
    const rows = body.jobs.map(row => el("tr", { class: "click", onclick: () => location.hash =
        batchHash(client, row.store, row.last.job_id, row.job) },
      el("td", {}, pill(row.health, HEALTH[row.health]), row.ack ? el("div", { class: "acked" }, el("span", {
        class: "pill idle", text: "acknowledged", title: "acknowledged " + ago(row.ack.at) + " by " + row.ack.by +
          (row.ack.note ? ": " + row.ack.note : "") })) : null),
      el("td", { class: "mono" }, el("div", { class: "long" }, wrapAt(row.scope || "–"))),
      several ? el("td", { text: row.store }) : null,
      el("td", {}, when(row.last.created_at)),
      el("td", { class: "num", text: duration(row.last.duration_ms) }),
      el("td", { class: "num" }, number(row.last.rows_written),
         Object.entries(row.last.outbox).map(([status, n]) =>
           el("div", { class: "scope", text: number(n) + " " + status.replace("_", " ") }))),
      el("td", { class: "day", title: "open the row: its batch page lists this scope's batches" },
         Object.entries(row.day).map(([s, n]) => el("div", { text: n + " " + s })), Object.keys(row.day).length ? null : "–"),
      el("td", { class: "issue " + (HEALTH[row.health] || "") }, el("div", { class: "clip", text: row.issue || "", title: row.issue || null }))));
    put(box, table(
      [{ text: "Health", sort: "health" }, { text: "Scope", sort: "job" }, several ? { text: "Store", sort: "store" } : null,
       { text: "Last batch", sort: "last" }, { text: "Duration", num: true, sort: "duration" },
       { text: "Rows", num: true, sort: "rows" }, "Last 24 h", "Issue"].filter(Boolean),
      rows, view.filters.length ? "No scope matches the filters." : period.range !== "all" ? "No scope ran in this period."
        : all ? "No scope matches." : "No batch yet.", "scopes",
      { by: view.sort, order: view.order, onSort: key => { resort(view, key); load(); } }));
    put(pages, body.outside ? el("div", { class: "outside", text: number(body.outside) + " more scope(s) last ran " +
                                         "outside this period" }) : null,
        body.total ? pager(view, body.total, load) : null);
  };
  const filter = filterButton(view, SCOPE_FIELDS, () => { view.offset = 0; load(); });
  return { node: el("div", {}, el("div", { class: "filters" }, chips, filter.button,
                                  rangeControl(period, () => { view.offset = 0; load(); if (periodChanged) periodChanged(); })),
                    filter.kept, notes, box, pages), load };
}

const HISTORY = 20;
const sequenceOf = id => { const tail = id.split("-").pop(); return /^\d+$/.test(tail) ? "#" + Number(tail) : id; };

// the batches of a batch's job and scope, newest first (this one marked); each other one opens it
async function scopeBatches(client, store, batch) {
  let body;
  try {
    body = await api("/v1/clients/" + encodeURIComponent(client.id) + "/jobs/" + encodeURIComponent(batch.job) +
                     "/batches?store=" + encodeURIComponent(store) + "&scope=" + encodeURIComponent(batch.scope || "") +
                     "&limit=" + HISTORY);
  } catch (error) {
    return null;                                              // the batch itself still shows
  }
  const rows = body.batches.map(b => {
    const current = b.job_id === batch.job_id;
    return el("tr", { class: current ? "current" : "click", "aria-current": current ? "page" : null,
                      onclick: current ? null : () => { location.hash = batchHash(client, store, b.job_id, batch.job); } },
      el("td", { class: "mono", text: sequenceOf(b.job_id), title: b.job_id, "data-sort": b.job_id }),
      el("td", {}, pill(b.status, STATUS[b.status])), el("td", {}, when(b.created_at)),
      el("td", { class: "num", text: duration(b.duration_ms), "data-sort": b.duration_ms }),
      el("td", { class: "num", text: number(b.rows_written), "data-sort": b.rows_written }),
      el("td", { class: "nowrap", text: outboxText(b.outbox) || "–" }),
      el("td", { class: "issue fail", text: b.error || "", title: b.error || null }));
  });
  return panel("Batches", "this job and scope, newest first" + (rows.length >= HISTORY ? " · the last " + HISTORY : ""),
    el("div", { class: "history" },
       table(["Batch", "Status", "Created", { text: "Duration", num: true }, { text: "Rows", num: true }, "Outbox",
              "Error"], rows, "No batch.", "history")));
}

// who acknowledged a batch's or a run's problem, when and why; its Undo (`state unack` under Fix it otherwise)
function acknowledged(ack, undo) {
  return ack ? panel("Acknowledged", ago(ack.at) + " by " + ack.by, el("div", { class: "body" },
    ack.note || el("span", { class: "muted", text: "no note" }), undo)) : null;
}

// a batch's or a run's Fix it: its commands; for a person who may acknowledge, Acknowledge… instead of `state ack`
function fixIt(client, store, job, target, ack, commands, done) {
  const can = canAck(client, store), ackable = can && !ack && commands.some(text => ACK_COMMAND.test(text));
  const shown = commands.filter(text => !(can && ACK_COMMAND.test(text)));
  return shown.length || ackable ? panel("Fix it", can ? "acknowledge here; the other fixes with the state CLI"
                                                       : "actions come to the console later; today, with the state CLI",
    el("div", { class: "body" }, ackable ? ackActions(client, store, job, target, false, done) : null,
       shown.map(command))) : null;
}

async function batchScreen(client, store, jobId, job) {
  const query = "?store=" + encodeURIComponent(store) + (job ? "&job=" + encodeURIComponent(job) : "");
  const batch = await api("/v1/clients/" + encodeURIComponent(client.id) + "/batches/" + encodeURIComponent(jobId) + query);
  const steps = [["received", batch.created_at], ["processing", batch.started_at]];
  const failedStep = ["failed", "abandoned"].includes(batch.status);
  const ended = failedStep || ["completed", "skipped"].includes(batch.status);
  steps.push([failedStep ? batch.status + (batch.failed_from ? " (from " + batch.failed_from + ")" : "") : batch.status,
              batch.finished_at || (ended ? batch.updated_at : null)]);
  const timeline = el("div", { class: "timeline" }, steps.map(([name, at], i) =>
    el("div", { class: "step" + (i === steps.length - 1 && failedStep ? " x" : "") + (at || i === 0 ? "" : " n") },
      el("div", { class: "c", text: i === steps.length - 1 && failedStep ? "✕" : "✓" }),
      el("b", { text: name }), el("small", { text: at ? at.replace("T", " ").replace("Z", " UTC") : "–" }))));
  const manifest = batch.manifest || {};
  const kv = el("dl", { class: "kv" });
  const add = (k, v) => { if (v !== undefined && v !== null && v !== "") kv.append(el("dt", {}, wrapAt(k)), el("dd", { class: "mono" }, wrapAt(v))); };
  add("scope", batch.scope); add("job key", batch.job_key); add("batch time", manifest.batch_ts);
  add("run", manifest.run_id); add("duration", duration(batch.duration_ms));
  if (manifest.inputs && manifest.inputs.config) Object.entries(manifest.inputs.config).forEach(([k, v]) => add(k, shown(v)));
  if (manifest.input) add("input rows", number(manifest.input.rows) + " (sha256 " + String(manifest.input.sha256 || "").slice(0, 12) + "…)");
  if (manifest.messages) add("messages", manifest.messages);
  if (manifest.pinned) add("pinned values", manifest.pinned.join(", "));
  const receipts = Object.entries(batch.receipts || {}).map(([output, r]) => el("tr", {},
    el("td", { text: output }), el("td", { class: "num", text: number(r.rows), "data-sort": r.rows }),
    el("td", { class: "mono", text: (r.files && r.files.length > 1 ? r.files.length + " files" : r.destination) || "–" })));
  const outbox = Object.entries(batch.outbox || {}).map(([output, counts]) => outboxBar(output, counts));
  const rows = (batch.outbox_rows || []).map(r => el("tr", {}, el("td", { text: r.output }),
    el("td", { class: "num", text: r.row }), el("td", {}, pill(r.status.replace("_", " "), STATUS[r.status] || (r.status === "in_flight" ? "held" : "fail"))),
    el("td", {}, r.tag ? el("span", { class: "mono", text: r.tag }) : "", r.then ? el("span", { class: "then", text: " " + r.then }) : ""),
    el("td", { class: "num", text: r.attempts }), el("td", { class: "mono", text: r.error_code || "" }),
    el("td", { text: r.error_message || "" })));
  const history = await scopeBatches(client, store, batch), redraw = () => batchScreen(client, store, jobId, job);
  const log = batchLogPanel(client, store, batch);
  main(el("div", { class: "crumbs" }, el("a", { href: "#/c/" + encodeURIComponent(client.id) + "/jobs", text: "Jobs" }),
       " / ", el("a", { href: jobHash(client, batch.job), text: batch.job }), " / ",
       el("a", { href: jobHash(client, batch.job, "scopes", "?scope=" + encodeURIComponent(batch.scope || "")),
                 title: "this scope on its job's Scopes tab" }, wrapAt(batch.scope || "–")), " / store " + store),
    el("div", { class: "bhead" }, el("h1", { class: "mono", text: batch.job_id }), pill(batch.status, STATUS[batch.status]),
       el("span", { class: "meta", text: "attempt " + batch.attempts + (batch.error ? " · " + batch.error : "") }),
       batch.request_id ? el("span", { class: "meta" }, "run ",
         el("a", { class: "mono", href: runHash(client, store, batch.request_id, batch.job), text: batch.request_id }),
         batch.resumed_by ? [" · resumed by ", el("a", { class: "mono", href: runHash(client, store, batch.resumed_by, batch.job),
                                                         text: batch.resumed_by })] : null,
         " ", logsLink(batch.request_id, batch.job_id)) : null,
       refreshButton(() => batchScreen(client, store, jobId, job))),
    acknowledged(batch.ack, batch.ack && canAck(client, store) ?
                 ackActions(client, store, batch.job, batch.job_id, true, redraw) : null),
    panel("Timeline", "times in UTC", el("div", { class: "body" }, timeline)),
    history,
    el("div", { class: "grid2 wide-first" },
      panel("Pinned", "no row values, no secrets", el("div", { class: "body" }, kv)),
      panel("Outputs", null, el("div", { class: "body" },
        receipts.length ? table(["Written", { text: "Rows", num: true }, "Where"], receipts, null, "receipts") : null,
        outbox.length ? outbox : null, !receipts.length && !outbox.length ? "No output yet." : null))),
    panel("Rows not applied", (batch.outbox_rows || []).length + " · row values are not shown",
      table(["Output", { text: "Row", num: true }, "Status", "Tag", { text: "Attempts", num: true }, "Error code", "Message"], rows,
            Object.keys(batch.outbox || {}).length ? "Every row was applied or sent." : "No row was queued to apply.",
            "rows")),
    fixIt(client, store, batch.job, batch.job_id, batch.ack, batch.commands || [], redraw),
    log ? log.node : null);                       // its lines last: what the page says first, how it went after
  if (log) await log.load();
}

async function runsScreen(client) {
  const view = viewOf(client, "runs", { sort: "queued", order: "desc" });
  const notes = el("div"), box = el("div", { class: "panel" }), pages = el("div");
  let asked = 0;
  const load = async () => {
    const mine = ++asked;
    const body = await api("/v1/clients/" + encodeURIComponent(client.id) + "/runs" + queryString({
      ...rangeQuery(view), filter: filterParams(view), sort: view.sort, order: view.order, limit: view.limit,
      offset: view.offset }));
    if (mine !== asked) return;
    const rows = body.runs.map(run => el("tr", {},
      el("td", { class: "mono small", text: run.run_id }), el("td", { text: run.job }), el("td", { text: run.caller }),
      el("td", {}, pill(run.status, STATUS[run.status])), el("td", {}, when(run.created_at)),
      el("td", { class: "result" },
        Object.entries(run.result.responses).map(([n, r]) => el("div", { text: n + ": " + number(r.total) + " row(s)",
          title: r.expired ? "its rows were cleared after response.ttl" : null }, r.expired ? el("span", { class: "muted", text: " · cleared" }) : null)),
        Object.entries(run.result.downloads).map(([n, f]) => el("div", { text: n + ": " + f + " file(s)" })),
        (run.result.outputs || []).filter(o => !(o.name in run.result.responses) && !(o.name in run.result.downloads))
          .map(o => el("div", { text: o.name + ": " + number(o.rows) + " row(s) written" })),
        run.error_code ? el("div", { class: "issue", text: run.error_code }) : null)));
    storeNames(client, body.errors);
    put(notes, errorsNote(body.errors));
    put(box, el("h3", {}, "Requests", el("small", { text: "inputs and row values are never shown" })),
      table([{ text: "Run", sort: "run" }, { text: "Job", sort: "job" }, { text: "Caller", sort: "caller" },
             { text: "Status", sort: "status" }, { text: "Queued", sort: "queued" }, "Result"],
            rows, view.filters.length ? "No serve request matches the filters." : view.range === "all"
              ? "No serve request in these stores." : "No serve request in this period.", "runs",
            { by: view.sort, order: view.order, onSort: key => { resort(view, key); load(); } }));
    put(pages, body.total ? pager(view, body.total, load) : null);
  };
  const filter = filterButton(view, SERVE_RUN_FIELDS, () => { view.offset = 0; load(); });
  main(el("h1", { text: "Serve requests" }),
    el("div", { class: "sub", text: client.name + " · the runs callers asked serve for, in stores that are a serve queue" }),
    el("div", { class: "filters" }, filter.button, rangeControl(view, () => { view.offset = 0; load(); }),
       el("span", { class: "spacer" }), refreshButton(load)),
    filter.kept, notes, box, pages);
  await load();
}

// the runs of the jobs (sw_runs), newest first: how each ended, its batches and passes, and what failed where no batch
// shows it. `job`: one job's (its page's Runs tab: no job column, no job filter, the job page's period, which its tabs
// share; `several`: in several stores, so a Store column; `periodChanged`: called when the period changes); `status`,
// `jobFilter`: where the Runs page starts (a link's ?status= or ?job=), at the link's period (`carried`, periodOf's);
// `refresh`: the list has its own refresh button
function runsTable(client, { job = null, several = true, status = null, jobFilter = null, carried = null,
                             refresh = false, periodChanged = null } = {}) {
  const view = viewOf(client, job ? "runs-of:" + job : "job-runs", { status: "all", sort: "started", order: "desc" });
  const period = job ? viewOf(client, "job:" + job, {}) : view;
  if (status) { view.status = status; view.offset = 0; }
  if (jobFilter) {
    view.filters = [{ field: "job", op: "equals", value: jobFilter }];
    Object.assign(view, { status: status || "all", offset: 0 });
  }
  // a link's runs are in the list at the period it carries (the overview's Failed runs card: the overview's), or
  // whatever their age
  if (status || jobFilter || carried) Object.assign(period, carried || { range: "all", from: "", to: "" });
  const chips = el("span", { class: "chips" }), notes = el("div"), box = el("div", { class: "panel" });
  const pages = el("div"), logs = Boolean(client.logs && client.logs.length);
  several = several || !job;                     // the Runs page always has its Store column
  let asked = 0;
  const load = async () => {
    const mine = ++asked;
    const body = await api("/v1/clients/" + encodeURIComponent(client.id) + "/job-runs" + queryString({
      job, ...rangeQuery(period), status: view.status === "all" ? null : view.status, filter: filterParams(view),
      sort: view.sort, order: view.order, limit: view.limit, offset: view.offset }));
    if (mine !== asked) return;
    const all = Object.values(body.counts).reduce((a, b) => a + b, 0);
    put(chips, ["all", "failed", "succeeded", "skipped", "busy"].map(s => el("button", {
      type: "button", class: "chip" + (view.status === s ? " on" : ""), "aria-pressed": String(view.status === s),
      text: s + " " + number(s === "all" ? all : body.counts[s]),
      onclick: () => { view.status = s; view.offset = 0; load(); } })));
    storeNames(client, body.errors);
    put(notes, errorsNote(body.errors));
    const rows = body.runs.map(run => el("tr", { class: "click", onclick: () => location.hash =
        runHash(client, run.store, run.run_id, run.job) },
      el("td", {}, pill(run.status, RUN_STATUS[run.status])),
      job ? el("td", { class: "mono", text: run.run_id })
          : el("td", {}, el("div", { class: "job" }, rowLink(jobHash(client, run.job, null, periodQuery(period)), run.job)),
               el("div", { class: "scope mono", text: run.run_id })),
      several ? el("td", { text: run.store }) : null, el("td", {}, when(run.started_at)),
      el("td", { class: "num", text: duration(run.duration_ms) }),
      el("td", { class: "num", text: number(run.batches), title: "the scopes it worked on (a batch each)" }),
      el("td", { class: "num", text: run.passes === null ? "–" : number(run.passes) +
                 (run.failed_passes ? " (" + number(run.failed_passes) + " failed)" : "") }),
      el("td", { class: "num" + (run.unbatched_failures ? " err" : ""),
                 text: run.unbatched_failures ? number(run.unbatched_failures) : "–" }),
      el("td", { class: "issue fail" }, el("div", { class: "clip", text: run.error || "", title: run.error || null })),
      logs ? logCell(client, run) : null));
    put(box, table(
      [{ text: "Status", sort: "status" }, job ? "Run" : { text: "Job · run", sort: "job" }, several ? "Store" : null,
       { text: "Started", sort: "started" }, { text: "Duration", num: true, sort: "duration" },
       { text: "Batches", num: true }, { text: "Passes", num: true }, { text: "Before a batch", num: true }, "Error",
       logs ? "Log" : null].filter(Boolean),
      rows, view.filters.length ? "No run matches the filters." : period.range === "all"
        ? "No run is recorded in these stores." : "No run in this period.", job ? "runs-of-job" : "job-runs",
      { by: view.sort, order: view.order, onSort: key => { resort(view, key); load(); } }));
    put(pages, body.total ? pager(view, body.total, load) : null);
  };
  const filter = filterButton(view, job ? RUN_OF_JOB_FIELDS : JOB_RUN_FIELDS, () => { view.offset = 0; load(); });
  return { node: el("div", {}, el("div", { class: "filters" }, chips, filter.button,
                                  rangeControl(period, () => { view.offset = 0; load(); if (periodChanged) periodChanged(); }),
                                  refresh ? [el("span", { class: "spacer" }), refreshButton(load)] : null),
                    filter.kept, notes, box, pages), load };
}

// Runs: every run of every job, newest first (a link's ?status= or ?job= is where it starts, at its ?period=)
async function jobRunsScreen(client, status, job, carried) {
  const runs = runsTable(client, { status, jobFilter: job, carried, refresh: true });
  main(el("h1", { text: "Runs" }),
    el("div", { class: "sub", text: client.name + " · every run of every job, newest first, also those that failed " +
                "before a batch" }), runs.node);
  await runs.load();
}

// a few numbers in cards: [value, label, kind]
function cardsOf(items) {
  return el("div", { class: "cards" }, items.map(([n, label, kind]) =>
    el("div", { class: "card " + (kind || "") }, el("div", { class: "n", text: n }), el("div", { class: "l", text: label }))));
}

// the rows a set of batches did not apply: output, row, status, tag, attempts, error (never the row's values)
function notAppliedTable(client, store, job, rows, key) {
  return table(["Batch", "Output", { text: "Row", num: true }, "Status", "Tag", { text: "Attempts", num: true }, "Error code", "Message"],
    rows.map(r => el("tr", {},
      el("td", {}, el("a", { class: "mono", href: batchHash(client, store, r.job_id, job), text: sequenceOf(r.job_id), title: r.job_id })),
      el("td", { text: r.output }), el("td", { class: "num", text: r.row }),
      el("td", {}, pill(r.status.replace("_", " "), STATUS[r.status] || (r.status === "in_flight" ? "held" : "fail"))),
      el("td", {}, r.tag ? el("span", { class: "mono", text: r.tag }) : "", r.then ? el("span", { class: "then", text: " " + r.then }) : ""),
      el("td", { class: "num", text: r.attempts }), el("td", { class: "mono", text: r.error_code || "" }),
      el("td", {}, el("div", { class: "clip", text: r.error_message || "", title: r.error_message || null })))),
    "Every row was applied or sent.", key);
}

// a run's batches (those it made or resumed): the scopes it worked on, a page at a time
function runBatches(client, store, run) {
  const view = viewOf(client, "run-batches:" + run.run_id, { status: "all", limit: 25, range: "all" });
  const chips = el("span", { class: "chips" }), box = el("div"), pages = el("div");
  const base = "/v1/clients/" + encodeURIComponent(client.id) + "/job-runs/" + encodeURIComponent(run.run_id) + "/batches";
  const load = async () => {
    const body = await api(base + queryString({ store, job: run.job, status: view.status === "all" ? null : view.status,
                                                limit: view.limit, offset: view.offset }));
    const all = Object.values(body.counts).reduce((a, b) => a + b, 0);
    put(chips, ["all", ...Object.keys(body.counts).sort()].map(s => el("button", {
      type: "button", class: "chip" + (view.status === s ? " on" : ""), "aria-pressed": String(view.status === s),
      text: s + " " + number(s === "all" ? all : body.counts[s]), onclick: () => { view.status = s; view.offset = 0; load(); } })));
    put(box, table(["Scope", "Batch", "Status", "Created", { text: "Duration", num: true }, { text: "Rows", num: true }, "Outbox", "Error"],
      body.batches.map(b => el("tr", { class: "click", onclick: () => { location.hash = batchHash(client, store, b.job_id, run.job); } },
        el("td", { class: "mono" }, el("div", { class: "long" }, wrapAt(b.scope || "–"))),
        el("td", { class: "mono", text: sequenceOf(b.job_id), title: b.job_id }),
        el("td", {}, pill(b.status, STATUS[b.status]), b.resumed ? el("span", { class: "muted", text: " resumed" }) : null),
        el("td", {}, when(b.created_at)), el("td", { class: "num", text: duration(b.duration_ms) }),
        el("td", { class: "num", text: number(b.rows_written) }), el("td", { class: "nowrap", text: outboxText(b.outbox) || "–" }),
        el("td", { class: "issue fail" }, el("div", { class: "clip", text: b.error || "", title: b.error || null })))),
      "No scope: the run failed before a batch, or had nothing new.", "run-batches"));
    put(pages, body.total > view.limit ? pager(view, body.total, load) : null);
  };
  return { load, panel: panel("Scopes it worked on", "a batch each, made or resumed by this run",
                              el("div", { class: "body" }, el("div", { class: "filters" }, chips)), box, pages) };
}

// --- a run's own log file (--log-dir), where the store's console.yaml entry sets logs.dir --------------------------

const LOG_VIEW = { level: "", q: "", job_id: "" };
const LOG_LEVELS = [["", "All"], ["error", "Errors"], ["warning", "Warnings"], ["info", "Info"], ["debug", "Debug"]];
const LOG_KINDS = { CRITICAL: "ERROR", ERROR: "ERROR", WARNING: "WARNING", INFO: "INFO", DEBUG: "DEBUG" };
const LOG_TAGS = ["item", "scope", "step", "output", "lookup"];              // the log context a line shows
const LOG_STATUS = { writing: ["run", "the run is still writing it"], complete: ["ok", null],
                     cut: ["held", "lines were dropped from its middle: it reached --log-max-size"],
                     failed: ["fail", "writing it failed part way: the file ends early"] };
const NO_LOG = "This run wrote no log file: it ran without --log-dir (or STREAMWRIGHT_LOG_DIR).";
const FOLLOW_MS = 5000;
const FOLLOW_IDLE = 120;                      // reads without a new line (10 minutes) before following pauses

function showsLogs(client, store) { return Boolean(client.logs && client.logs.includes(store)); }

// a count and its noun: "1 error", "2 errors"
function counted(n, one, many) { return number(n) + " " + (Number(n) === 1 ? one : many); }

function logBase(client, runId) {
  return "/v1/clients/" + encodeURIComponent(client.id) + "/job-runs/" + encodeURIComponent(runId) + "/log";
}

function sizeOf(bytes) {
  if (bytes === null || bytes === undefined) return "–";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let value = bytes, unit = 0;
  while (value >= 1024 && unit < units.length - 1) { value /= 1024; unit += 1; }
  return (unit ? value.toFixed(value < 10 ? 1 : 0) : value) + " " + units[unit];
}

// a path as a shell reads it: quoted when it holds more than letters, digits and / . _ - : , = + @ %
function shellWord(text) { return /^[\w@%+=:,./-]+$/.test(text) ? text : "'" + text.replace(/'/g, "'\\''") + "'"; }

// one line: its number (a finished file's), time (UTC), level, logger, message, context and traceback; its batch is a
// button where onBatch(job_id) picks it
function logLine(line, numbered, onBatch) {
  const level = line.level ? String(line.level) : "", kind = LOG_KINDS[level] || "";
  const labels = line.labels && typeof line.labels === "object" ? Object.entries(line.labels) : [];
  const batch = line.job_id ? String(line.job_id) : null;
  const tags = [...LOG_TAGS.filter(key => line[key]).map(key => el("span", {
                  text: key === "item" ? String(line.item) : key + "=" + line[key] })),
                ...labels.map(([key, value]) => el("span", { text: key + "=" + value })),
                batch && onBatch ? el("button", { type: "button", text: "batch " + sequenceOf(batch),
                                                  title: "only this batch's lines · " + batch, onclick: () => onBatch(batch) })
                  : batch ? el("span", { text: "batch " + sequenceOf(batch), title: batch }) : null].filter(Boolean);
  return el("tr", { class: kind || null },
    numbered ? el("td", { class: "n", text: line.line === undefined ? "" : number(line.line) }) : null,
    el("td", { class: "t", text: line.time ? String(line.time).slice(11, 23) : "", title: line.time || null }),
    el("td", { class: "lv" }, level ? el("span", { class: "lvl " + kind, text: level }) : null),
    el("td", { class: "lg", text: String(line.logger || "").replace(/^streamwright\.(core\.)?/, ""),
               title: line.logger || null }),
    el("td", { class: "msg" }, line.message === undefined ? "" : String(line.message),
       tags.length ? el("div", { class: "ctx" }, tags) : null,
       line.exception ? el("pre", { class: "exc", text: String(line.exception) }) : null,
       line.stack ? el("pre", { class: "exc", text: String(line.stack) }) : null));
}

// a run's lines meeting filters() ({level, q, job_id}): a page of its last lines (a short log: all of it) in a box that
// opens at its top, "Load earlier" above them; a file still written is followed (new lines every FOLLOW_MS, the box
// staying at its end once scrolled there) until the run ends it, the person pauses, or none came for a while.
// shown(body): each first page's answer (where the file is, whether this host reads it); onBatch(job_id): a line's batch
function logLines(client, store, runId, job, filters, { shown = () => {}, onBatch = null } = {}) {
  const rows = el("tbody"), top = el("div"), foot = el("div");
  const box = el("div", { class: "logscroll" }, top, el("table", { class: "loglines" }, rows));
  const node = el("div", {}, box, foot);
  const ask = cursor => api(logBase(client, runId) + queryString({ store, job, ...filters(), ...cursor }));
  const narrowed = () => Object.values(filters()).some(Boolean);
  let before = null, after = null, numbered = false, following = false, paused = false, idle = 0, timer = null;
  let asked = 0, turns = 0, first = null;             // first: the number of the first line shown (a finished file's)
  const draw = (lines, atStart) => {
    const made = lines.map(line => logLine(line, numbered, onBatch));
    if (atStart) rows.prepend(...made); else rows.append(...made);
    if (lines.length && lines[0].line !== undefined && (atStart || first === null)) first = lines[0].line;
  };
  const earlier = () => before ? el("div", { class: "more" }, el("button", {
    type: "button", class: "btn small", text: narrowed() ? "Search earlier lines"
      : "Load earlier lines" + (first > 1 ? " (" + number(first - 1) + " more)" : ""),
    onclick: async event => {
      const button = event.currentTarget, mine = asked;
      button.disabled = true;
      try {
        const body = await ask({ before });
        if (mine !== asked) return;
        if (body.reset) { load(); return; }       // the run ended it since: its last lines again
        const height = box.scrollHeight;
        before = body.before;
        draw(body.lines, true);
        put(top, earlier());
        box.scrollTop += box.scrollHeight - height;             // the lines in view stay in view
        put(foot, ending());
      } catch (error) {
        button.disabled = false;
        button.title = "It failed: " + error.message;
      }
    } })) : null;
  const ending = () => [
    rows.children.length ? null : el("div", { class: "empty", text: narrowed() ? "No line matches." + (before
      ? " Search earlier lines for more." : "") : following ? "No line yet." : "The log has no line." }),
    following ? el("div", { class: "follow" }, el("span", { class: "live" + (paused ? " off" : "") }),
      paused ? (idle >= FOLLOW_IDLE ? "No new line for 10 minutes: paused" : "Paused")
             : "Following: new lines every " + FOLLOW_MS / 1000 + " seconds",
      el("button", { type: "button", class: "btn small", text: paused ? "Resume" : "Pause", onclick: () => {
        paused = !paused;
        idle = 0;
        put(foot, ending());
        if (!paused) tick();
      } })) : null];
  const tick = async () => {
    clearTimeout(timer);
    if (!node.isConnected || paused || !following) return;          // another page, or not followed now
    const mine = asked, turn = ++turns;                              // a later turn (Resume) takes over
    try {
      const body = await ask({ after });
      if (mine !== asked || turn !== turns || !node.isConnected) return;
      if (body.reset || body.log.status !== "writing") { load(); return; }    // the run ended it: as it is now
      after = body.after;
      idle = body.lines.length ? 0 : idle + 1;
      const atEnd = box.scrollHeight - box.scrollTop - box.clientHeight < 40;   // at the end: it stays there
      draw(body.lines, false);
      if (atEnd) box.scrollTop = box.scrollHeight;
      paused = idle >= FOLLOW_IDLE;
      put(foot, ending());
    } catch (error) {
      if (error.message === "unauthorized" || mine !== asked || turn !== turns) return;
    }
    if (!paused) timer = setTimeout(tick, FOLLOW_MS);
  };
  const load = async () => {
    const mine = ++asked;
    clearTimeout(timer);
    let body;
    try {
      body = await ask({});
    } catch (error) {
      if (mine !== asked || error.message === "unauthorized") return;
      following = false;
      put(rows);
      put(top);
      put(foot, el("div", { class: "empty" + (error.code === "no-log" ? "" : " err"),
                            text: error.code === "no-log" ? NO_LOG : "Could not read the log: " + error.message }));
      return;
    }
    if (mine !== asked) return;
    numbered = body.lines.some(line => line.line !== undefined);
    [before, after, first] = [body.before, body.after, null];
    following = body.readable && body.log.status === "writing";
    idle = 0;
    put(rows);
    draw(body.lines, false);
    put(top, earlier());
    shown(body);
    put(foot, body.readable ? ending() : null);
    box.scrollTop = 0;                                          // its first lines in view
    if (following && !paused) timer = setTimeout(tick, FOLLOW_MS);
  };
  return { node, load };
}

// a log toolbar's level chips (All, Errors, ...) in `node`: view.level; counts ({error, warning} or null) by the chips
function levelChips(node, view, counts, changed) {
  put(node, LOG_LEVELS.map(([key, label]) => {
    const n = counts ? counts[key] : null;
    return el("button", { type: "button", class: "chip" + (view.level === key ? " on" : ""),
                          "aria-pressed": String(view.level === key),
                          text: label + (n === null || n === undefined ? "" : " " + number(n)),
                          onclick: () => { view.level = key; levelChips(node, view, counts, changed); changed(); } });
  }));
}

// a search box: its text (trimmed) in view.q, then changed(), at Enter or after a pause in the typing
function searchBox(view, changed) {
  const box = el("input", { type: "search", class: "search", placeholder: "Search messages",
                            "aria-label": "Search the log's messages", value: view.q || null });
  let typing = null;
  const apply = () => {
    clearTimeout(typing);
    if (box.value.trim() === view.q) return;
    view.q = box.value.trim();
    changed();
  };
  box.addEventListener("input", () => { clearTimeout(typing); typing = setTimeout(apply, 500); });
  box.addEventListener("keydown", event => { if (event.key === "Enter") apply(); });
  return box;
}

// where a run's log file is: its path (as the host that wrote it names it), state, lines, size, host and start
function logWhere(log) {
  const [kind, why] = LOG_STATUS[log.status] || ["idle", null];
  const known = value => value !== null && value !== undefined;
  return el("div", { class: "where" }, el("span", { class: "mono", text: log.path || "–" }),
    el("span", { title: why }, pill(log.status, kind)),
    known(log.line_count) ? el("span", { text: counted(log.line_count, "line", "lines") }) : null,
    known(log.bytes) ? el("span", { text: sizeOf(log.bytes) + (known(log.stored_bytes) && log.stored_bytes !== log.bytes
      ? " (" + sizeOf(log.stored_bytes) + " stored)" : "") }) : null,
    log.host ? el("span", { text: "written on " + log.host }) : null, el("span", {}, "started ", when(log.started_at)));
}

// a log this host cannot show: why, and how to open it where it is (or in the log tool, links.logs)
function logNotice(runId, body) {
  const log = body.log, host = log.host || "the host that wrote it", file = log.path || "", link = logsLink(runId, null);
  const open = (file.endsWith(".gz") ? "gzip -dc " : log.status === "writing" ? "tail -f " : "cat ") + shellWord(file);
  return el("div", { class: "notice" }, el("b", { text: "This log cannot be shown here" }),
    ": " + String(body.message || "").replace(/\.$/, "") + ".",
    body.reason === "refused" ? el("div", { text: "Its row names a file that is not this run's log: the console's own " +
                                                  "log says which." })
      : [el("div", {}, "Give this store a ", el("code", { text: "logs.dir" }), " the console can read (a shared folder " +
                        "such as NFS or EFS), or open it on " + host + ":"), file ? command(open) : null],
    link ? el("div", {}, link, " (links.logs)") : null);
}

// a run's Log tab: its lines with a toolbar (a level, a search, one batch, the file to download) and where the file is;
// or, when this host cannot read it, where it is and how to open it. `listBatches`: false for a run with no history
// (the batch list needs one; a line's batch tag still picks a batch)
function runLogPanel(client, store, runId, job, { listBatches = true } = {}) {
  const view = viewOf(client, "log:" + store + ":" + runId, LOG_VIEW);
  const chips = el("span", { class: "chips" }), batches = el("span"), where = el("div");
  const sub = el("small", { text: "its own log file" });
  const file = el("button", { type: "button", class: "btn small", text: "Download", title: "the whole file",
                              onclick: () => download(logBase(client, runId) + "/download" + queryString({ store, job }),
                                                      file) });
  let counts = null, listed = [];
  const pick = id => { view.job_id = id; drawBatches(); part.load(); };
  const part = logLines(client, store, runId, job, () => ({ level: view.level || null, q: view.q || null,
                                                            job_id: view.job_id || null }), {
    onBatch: pick,
    shown: body => {
      const log = body.log, done = log.status !== "writing";
      counts = done ? { error: log.error_count, warning: log.warning_count } : null;
      levelChips(chips, view, counts, () => part.load());
      bar.hidden = !body.readable;
      file.textContent = done ? "Download" : "Download so far";
      sub.textContent = body.readable ? "its own log file" : [log.status,
        done ? counted(log.line_count, "line", "lines") : null, done ? counted(log.error_count, "error", "errors") : null,
        done ? counted(log.warning_count, "warning", "warnings") : null].filter(Boolean).join(" · ");
      put(where, body.readable ? logWhere(log) : logNotice(runId, body));
    } });
  const bar = el("div", { class: "pbar" }, el("div", { class: "filters" }, chips, searchBox(view, () => part.load()),
                                              batches, el("span", { class: "spacer" }), file));
  // the batch menu: the run's first batches (a line's batch tag picks any other)
  const drawBatches = () => {
    const options = listed.map(b => [b.job_id, sequenceOf(b.job_id) + " · " + clipped(b.scope || "–", 32)]);
    if (view.job_id && !options.some(([id]) => id === view.job_id)) options.unshift([view.job_id, sequenceOf(view.job_id)]);
    put(batches, options.length ? menu("batch", [["", "All batches"], ...options], view.job_id, pick) : null);
  };
  const loadBatches = async () => {
    try {
      listed = listBatches ? (await api("/v1/clients/" + encodeURIComponent(client.id) + "/job-runs/" +
                                        encodeURIComponent(runId) + "/batches" + queryString({ store, job, limit: 50 })))
        .batches : [];
    } catch (error) {
      listed = [];
    }
    drawBatches();
  };
  levelChips(chips, view, counts, () => part.load());
  drawBatches();
  return { node: el("div", { class: "panel log unclipped" }, el("h3", {}, "Log", sub), bar, where, part.node),
           load: () => Promise.all([part.load(), loadBatches()]) };
}

function clipped(text, size) { return text.length > size ? text.slice(0, size - 1) + "…" : text; }

// a batch's Log: its lines (its job_id) in the log of the run that made it and of the one that resumed it, each under
// its run, whose link opens that run's Log tab on this batch
function batchLogPanel(client, store, batch) {
  const runs = [[batch.request_id, "made it"], [batch.resumed_by, "resumed it"]]
    .filter(([id], i, all) => id && all.findIndex(([other]) => other === id) === i);
  if (!showsLogs(client, store) || !runs.length) return null;
  const view = viewOf(client, "batch-log:" + store + ":" + batch.job_id, LOG_VIEW);
  const filters = () => ({ level: view.level || null, q: view.q || null, job_id: batch.job_id });
  const groups = runs.map(([runId, role]) => {
    const title = el("div", { class: "group" });
    const link = el("a", { class: "mono", href: runHash(client, store, runId, batch.job, "log"), text: runId,
                           title: "the run's Log tab, on this batch", onclick: () => {
                             viewOf(client, "log:" + store + ":" + runId, LOG_VIEW).job_id = batch.job_id; } });
    put(title, "Run ", link, " · " + role);
    const part = logLines(client, store, runId, batch.job, filters, { shown: body => put(title, "Run ", link,
      " · " + role, body.log.host ? " · " + body.log.host : "", " · started ", when(body.log.started_at),
      body.readable ? null : el("div", { class: "muted", text: "This log cannot be shown here: " + body.message })) });
    return { node: el("div", { class: "loggroup" }, title, part.node), load: part.load };
  });
  const chips = el("span", { class: "chips" });
  const load = () => Promise.all(groups.map(group => group.load()));
  levelChips(chips, view, null, load);
  return { node: el("div", { class: "panel log unclipped" },
                    el("h3", {}, "Log", el("small", { text: "this batch's lines, from each run that worked on it" })),
                    el("div", { class: "pbar" }, el("div", { class: "filters" }, chips, searchBox(view, load))),
                    groups.map(group => group.node)), load };
}

// a run's Log cell on a runs list: its log's errors and warnings (or that it is still written), its Log tab a click away
function logCell(client, run) {
  const log = run.log;
  if (!showsLogs(client, run.store)) return el("td", { class: "logcol muted", text: "–" });
  if (!log) return el("td", { class: "logcol muted", text: "none", title: NO_LOG });
  const errors = log.error_count || 0, warnings = log.warning_count || 0;
  return el("td", { class: "logcol" }, rowLink(runHash(client, run.store, run.run_id, run.job, "log"), "Log"),
    el("div", {}, log.status === "writing" ? el("span", { class: "muted", text: "writing" })
      : errors || warnings ? [errors ? el("span", { class: "e", text: number(errors) + " err" }) : null,
                              errors && warnings ? " " : null,
                              warnings ? el("span", { class: "w", text: number(warnings) + " warn" }) : null]
      : el("span", { class: "muted", text: "no errors" })));
}

// a run's tabs where its store shows logs: Overview, and Log (its errors; "live" while the run writes it)
function runTabs(client, store, run, tab) {
  const log = run.log, errors = log && log.status !== "writing" ? log.error_count : 0;
  const count = log && log.status === "writing" ? el("span", { class: "n", text: "live" })
    : errors ? el("span", { class: "n fail", text: counted(errors, "error", "errors") }) : null;
  const on = tab === "log" ? "log" : "overview";
  return el("div", { class: "tabs", role: "tablist" }, [["overview", "Overview", null], ["log", "Log", count]].map(
    ([key, label, extra]) => el("a", { href: runHash(client, store, run.run_id, run.job, key === "log" ? "log" : null),
                                       role: "tab", class: key === on ? "on" : null, "aria-selected": String(key === on) },
                                label, extra)));
}

// a run with no history (sw_runs) but a log file: still going, or it stopped before it could record how it ended
async function unrecordedRunScreen(client, store, runId, job, missing) {
  let found;
  try {
    found = await api(logBase(client, runId) + queryString({ store, job, limit: 1 }));
  } catch (error) {
    throw error.status === 404 ? missing : error;
  }
  const log = found.log, part = runLogPanel(client, store, runId, found.job, { listBatches: false });
  main(el("div", { class: "crumbs" }, el("a", { href: "#/c/" + encodeURIComponent(client.id) + "/job-runs", text: "Runs" }),
       " / ", el("a", { href: jobHash(client, found.job), text: found.job }), " / store " + store),
    el("div", { class: "bhead" }, el("h1", { class: "mono", text: runId }), pill("no history", "held"),
       el("span", { class: "meta" }, found.job + " · started ", when(log.started_at), log.host ? " · on " + log.host : ""),
       refreshButton(() => jobRunScreen(client, store, runId, job, "log"))),
    el("div", { class: "sub", text: "It has no run history yet: the run is still going, or it stopped before it could " +
                "record how it ended (it died). Its log is below." }),
    part.node);
  await part.load();
}

// one run: how it ended, its batches' totals, outputs and rows not applied, what failed before a batch, how to settle
// it; where its store shows logs, its Log tab too (`tab` "log"); a run with no history but a log: that log
async function jobRunScreen(client, store, runId, job, tab) {
  const base = "/v1/clients/" + encodeURIComponent(client.id) + "/job-runs/" + encodeURIComponent(runId);
  const query = "?store=" + encodeURIComponent(store) + (job ? "&job=" + encodeURIComponent(job) : "");
  const logs = showsLogs(client, store), onLog = logs && tab === "log";
  let run, notApplied;
  try {
    [run, notApplied] = await Promise.all([api(base + query), onLog ? null : api(base + "/rows" + query)]);
  } catch (error) {
    if (logs && error.status === 404) return unrecordedRunScreen(client, store, runId, job, error);
    throw error;
  }
  const crumbs = el("div", { class: "crumbs" },
    el("a", { href: "#/c/" + encodeURIComponent(client.id) + "/job-runs", text: "Runs" }),
    " / ", el("a", { href: jobHash(client, run.job), text: run.job }), " / store " + store);
  const head = el("div", { class: "bhead" }, el("h1", { class: "mono", text: run.run_id }),
    pill(run.status, RUN_STATUS[run.status]),
    el("span", { class: "meta" }, run.job + " · started " + run.started_at.replace("T", " ").replace("Z", " UTC") + " · " +
       duration(run.duration_ms) + " ", logsLink(run.run_id, null)),
    refreshButton(() => jobRunScreen(client, store, runId, job, tab)));
  const tabs = logs ? runTabs(client, store, run, tab) : null;
  if (onLog) {
    const part = run.log ? runLogPanel(client, store, run.run_id, run.job) : null;
    main(crumbs, head, tabs, part ? part.node : panel("Log", null, el("div", { class: "empty", text: NO_LOG })));
    if (part) await part.load();
    return;
  }
  const t = run.totals;
  const kv = el("dl", { class: "kv" });
  const add = (k, v) => { if (v !== undefined && v !== null && v !== "") kv.append(el("dt", {}, wrapAt(k)), el("dd", {}, wrapAt(v))); };
  add("store", run.store); add("started", run.started_at.replace("T", " ").replace("Z", " UTC"));
  add("finished", run.finished_at.replace("T", " ").replace("Z", " UTC")); add("duration", duration(run.duration_ms));
  if (run.passes !== null) add("passes", number(run.passes) + (run.failed_passes ? ", " + number(run.failed_passes) + " failed or not run" : ""));
  add("ran on", run.owner_id);
  const before = run.failures.filter(f => !f.job_ids.length && f.status !== "busy");
  const busy = run.failures.filter(f => f.status === "busy");
  const batches = runBatches(client, store, run), redraw = () => jobRunScreen(client, store, runId, job, tab);
  main(crumbs, head, tabs,
    cardsOf([[number(t.batches), "Batches"], [number(t.statuses.failed || 0), "Failed batches", t.statuses.failed ? "fail" : ""],
             [number(t.rows_written), "Rows written"], [number(t.applied), "Rows applied", "ok"],
             [number(t.rejected), "Rows rejected", t.rejected ? "rej" : ""], [number(t.in_flight + t.pending), "Rows held", t.in_flight ? "held" : ""],
             [number(run.unbatched_failures), "Failed before a batch", run.unbatched_failures ? "fail" : ""]]),
    acknowledged(run.ack, run.ack && canAck(client, store) ? ackActions(client, store, run.job, run.run_id, true, redraw)
                                                           : null),
    run.error ? panel("Error", "redacted", el("div", { class: "body issue fail", text: run.error })) : null,
    before.length ? panel("Failed before a batch", before.length + " · no batch shows these",
      table(["Item", "Error"], before.map(f => el("tr", {}, el("td", { class: "mono", text: f.item }),
        el("td", { class: "issue fail", text: f.error_message || "" }))), null, "before")) : null,
    busy.length ? panel("Busy", busy.length + " · another run held their lease; a later run does them",
      table(["Item", "Held by"], busy.map(f => el("tr", {}, el("td", { class: "mono", text: f.item }),
        el("td", { class: "issue", text: f.error_message || "" }))), null, "busy")) : null,
    el("div", { class: "grid2" }, panel("Run", "times in UTC", el("div", { class: "body" }, kv)),
       panel("Outputs", "this run's batches", outputsBody(run.outputs))),
    batches.panel,
    panel("Rows not applied", notApplied.rows.length + (notApplied.rows.length >= notApplied.limit ? "+" : "") +
          " · row values are not shown",
      notApplied.rejections.length ? el("div", { class: "body" }, el("b", { text: "Rejected, by error" }),
        rejectionsTable(client, store, run.job, notApplied.rejections, "run-rejections")) : null,
      notAppliedTable(client, store, run.job, notApplied.rows, "run-rows")),
    fixIt(client, store, run.job, run.run_id, run.ack, run.commands, redraw),
    panel("From the state CLI", null, el("div", { class: "body" },
      command("streamwright state runs --url \"$STATE_URL\" --run-id " + run.run_id + " --job " + run.job),
      command("streamwright state list --url \"$STATE_URL\" --job " + run.job + " --request-id " + run.run_id))));
  await batches.load();
}

// a job's Summary tab: its runs and batches in a period (the last 15 minutes by default), its outputs and rejected rows
function jobSummary(client, job, periodChanged) {
  const view = viewOf(client, "job:" + job, {});             // the job page's period, which its tabs share
  const body = el("div"), notes = el("div");
  let asked = 0;
  const load = async () => {
    const mine = ++asked;
    const data = await api("/v1/clients/" + encodeURIComponent(client.id) + "/jobs/" + encodeURIComponent(job) +
                           queryString(rangeQuery(view)));
    if (mine !== asked) return;
    storeNames(client, data.errors);
    put(notes, errorsNote(data.errors));
    const r = data.runs, t = data.totals;
    put(body,
      cardsOf([[number(r.statuses.succeeded || 0), "Runs succeeded", "ok"], [number(r.statuses.failed || 0), "Runs failed", r.statuses.failed ? "fail" : ""],
               [r.success_rate === null ? "–" : r.success_rate + "%", "Success rate"], [r.median_ms === null ? "–" : duration(r.median_ms), "Median run"],
               [r.p95_ms === null ? "–" : duration(r.p95_ms), "p95 run"], [number(t.rows_written), "Rows written"],
               [number(t.applied), "Rows applied", "ok"], [number(t.rejected), "Rows rejected", t.rejected ? "rej" : ""],
               [number(data.scope_counts.failed || 0), "Scopes failing now", data.scope_counts.failed ? "fail" : ""]]),
      panel("Outputs", "the period's batches", outputsBody(data.outputs)),
      panel("Rejected, by error", "the period's batches", rejectionsTable(client, null, job, data.rejections, "job-rejections")));
  };
  return { node: el("div", {}, el("div", { class: "filters" }, rangeControl(view, () => {
    load(); if (periodChanged) periodChanged(); })), notes, body), load };
}

const JOB_TABS = [["summary", "Summary"], ["scopes", "Scopes"], ["runs", "Runs"]];

// one job, every store's: its Summary, its Scopes (each scope's newest batch) and its Runs, as tabs that share one
// period (`carried`: the one the list it was opened from had, periodOf's); the line under its name gives its stores
// and its last run, the tabs how many scopes and runs they list in the period (a Store column only for a job in
// several stores)
async function jobScreen(client, job, tab, scope, carried) {
  tab = JOB_TABS.some(([key]) => key === tab) ? tab : "summary";
  const sub = el("div", { class: "sub", text: client.name }), tabs = el("div", { class: "tabs", role: "tablist" });
  const base = "/v1/clients/" + encodeURIComponent(client.id), period = viewOf(client, "job:" + job, {});
  if (carried) Object.assign(period, carried);
  const summary = async () => (await api(base + "/job-summaries" + queryString({ job }))).jobs[0];
  const counts = { scopes: null, runs: null };
  const showTabs = () => put(tabs, JOB_TABS.map(([key, label]) => el("a", {
    href: jobHash(client, job, key === "summary" ? null : key), role: "tab", class: key === tab ? "on" : null,
    "aria-selected": String(key === tab) }, label,
    counts[key] === null || counts[key] === undefined ? null : el("span", { class: "n", text: number(counts[key]) }))));
  let counted = 0;
  // the scopes and runs in the period, as the Scopes and Runs tabs count them (their "all" chips, before a filter)
  const count = async () => {
    const mine = ++counted, sum = body => Object.values(body.counts).reduce((a, b) => a + b, 0);
    let scopes, runs;
    try {
      [scopes, runs] = await Promise.all([
        api(base + "/jobs" + queryString({ job, ...rangeQuery(period), limit: 1 })),
        api(base + "/job-runs" + queryString({ job, ...rangeQuery(period), limit: 1 }))]);
    } catch (error) { return; }                      // the tab's own list says what failed
    if (mine !== counted) return;
    Object.assign(counts, { scopes: sum(scopes), runs: sum(runs) });
    showTabs();
  };
  const show = found => {
    const run = found && found.last_run;
    put(sub, client.name + (found ? " · " + (found.stores.length > 1 ? "stores " : "store ") + found.stores.join(", ") : "") +
        (run ? " · last run " + run.status + " " + ago(run.started_at) : ""));
  };
  const found = await summary();
  const several = found ? found.stores.length > 1 : client.stores.length > 1;
  const part = tab === "scopes" ? scopesTab(client, job, scope, several, count)
    : tab === "runs" ? runsTable(client, { job, several, periodChanged: count }) : jobSummary(client, job, count);
  show(found);
  showTabs();
  main(el("div", { class: "crumbs" }, el("a", { href: "#/c/" + encodeURIComponent(client.id) + "/jobs", text: "Jobs" }), " / " + job),
    el("div", { class: "titlebar" }, el("h1", { text: job }),
       refreshButton(() => Promise.all([summary().then(show), count(), part.load()]))),
    sub, tabs, part.node);
  await Promise.all([part.load(), count()]);
}

const LEASE_PILL = { held: "run", expired: "held" };
const LEASE_FIELDS = [["job", "Job"], ["token", "Token"], ["holder", "Holder"], ["store", "Store"]];

function leaseState(lease) { return lease.held ? "held" : "expired"; }     // a row lives while it is held

// a lease's holder; its run's id opens that run's log where the store shows logs
function holderOf(client, lease) {
  if (!lease.holder) return "–";
  if (!lease.holder_run || !showsLogs(client, lease.store)) return lease.holder;
  return [el("a", { href: runHash(client, lease.store, lease.holder_run, lease.job, "log"), text: lease.holder_run,
                    title: "its run's log" }), lease.holder.slice(lease.holder_run.length)];
}

async function leasesScreen(client) {
  const view = viewOf(client, "leases", {});
  let body = { leases: [], errors: {} };
  const chips = el("span", { class: "chips" }), notes = el("div"), box = el("div", { class: "panel", id: "leases-table" });
  const render = () => {
    const met = body.leases;
    put(chips, ["all", "held", "expired"].map(state => el("button", {
      type: "button", class: "chip" + (picked.leases === state ? " on" : ""), "aria-pressed": String(picked.leases === state),
      text: state + " " + met.filter(lease => state === "all" || leaseState(lease) === state).length,
      onclick: () => { picked.leases = state; render(); } })));
    const shown = met.filter(lease => picked.leases === "all" || leaseState(lease) === picked.leases);
    const rows = shown.map(lease => el("tr", {},
      el("td", { text: lease.job }), el("td", { class: "mono" }, el("div", { class: "long" }, wrapAt(lease.token || "(job)"))),
      el("td", { class: "mono" }, holderOf(client, lease)), el("td", { class: "num", text: lease.epoch }),
      el("td", {}, pill(leaseState(lease), LEASE_PILL[leaseState(lease)])),
      el("td", {}, when(lease.expires_at)), el("td", { text: lease.store })));
    put(box, table(
      ["Job", "Token", "Holder", { text: "Epoch", num: true }, "State", "Expires", "Store"], rows,
      body.leases.length ? "No lease matches." : view.filters.length ? "No lease matches the filters." : "No lease.",
      "leases"));
  };
  const load = async () => {
    body = await api("/v1/clients/" + encodeURIComponent(client.id) + "/leases" +
                     queryString({ filter: filterParams(view) }));
    storeNames(client, body.errors);
    put(notes, errorsNote(body.errors));
    render();
  };
  const filter = filterButton(view, LEASE_FIELDS, load);
  main(el("h1", { text: "Leases" }), el("div", { class: "sub", text: client.name + " · who holds which job's lease" }),
    el("div", { class: "filters" }, chips, filter.button, el("span", { class: "spacer" }), refreshButton(load)),
    filter.kept, notes, box);
  await load();
}

// the sidebar's stores after a screen read them: the ones in `errors` failed, the others answered (`known`: false
// before anything was read, so their dots stay grey)
function storeNames(client, errors, known = true) {
  renderStores(client.stores.map(name => ({ name, reachable: !(errors || {})[name], error: (errors || {})[name], known })));
}

function renderStores(stores) {
  const SIDE = { "not-created": ["idle", "not created yet"], "migrations-pending": ["held", "migrations pending"] };
  put(document.getElementById("side-stores"), stores.map(s => el("div", { class: "store" },
    dot(s.reachable ? (s.known === false ? "idle" : "ok") : (SIDE[s.error] || ["fail"])[0]),
    el("span", { class: "name", text: s.name, title: s.name }),
    s.reachable ? null : el("small", { text: (SIDE[s.error] || [null, s.error])[1] }))));
}

// --- routing -----------------------------------------------------------------------------------------------

async function route() {
  const match = location.hash.match(/^#\/c\/([^/]+)\/([a-z-]+)(?:\/([^/?]+))?(?:\/([^?]+))?(?:\?(.*))?$/);
  if (!match) {
    if (state.clients.length) {
      const first = recent().find(id => state.clients.some(c => c.id === id)) || state.clients[0].id;
      location.hash = "#/c/" + encodeURIComponent(first) + "/overview";
    } else main(el("div", { class: "empty", text: "No client is listed for you." }));
    return;
  }
  const [, id, view, store, jobId, search] = match;
  const query = new URLSearchParams(search || ""), job = query.get("job"), carried = periodOf(query.get("period"));
  const client = state.clients.find(c => c.id === decodeURIComponent(id));
  if (!client) { main(el("div", { class: "empty err", text: "No such client." })); return; }
  if (!state.client || state.client.id !== client.id) {
    state.client = client;
    localStorage.setItem(RECENT, JSON.stringify([client.id, ...recent().filter(r => r !== client.id)].slice(0, 5)));
    document.getElementById("picker-name").textContent = client.name;
    document.getElementById("picker-stores").textContent = client.stores.join(" · ");
    document.getElementById("side-stores").replaceChildren();
    storeNames(client, {}, false);
  }
  document.querySelectorAll("[data-nav]").forEach(a => {
    a.classList.toggle("active", a.dataset.nav === ({ batch: "jobs", job: "jobs", "job-run": "job-runs" }[view] || view));
    a.href = "#/c/" + encodeURIComponent(client.id) + "/" + a.dataset.nav;
  });
  loading();
  try {
    if (view === "overview") await overviewScreen(client);
    else if (view === "jobs") await jobsScreen(client);
    else if (view === "batch") await batchScreen(client, decodeURIComponent(store), decodeURIComponent(jobId), job);
    else if (view === "job-runs") await jobRunsScreen(client, query.get("status"), job, carried);
    else if (view === "job" && store) await jobScreen(client, decodeURIComponent(store), jobId || null,
                                                      query.get("scope"), carried);
    else if (view === "job-run") {
      const [run, tab] = (jobId || "").split("/");           // <run id>/log: its Log tab
      await jobRunScreen(client, decodeURIComponent(store), decodeURIComponent(run), job, tab === "log" ? "log" : null);
    }
    else if (view === "runs") await runsScreen(client);
    else if (view === "leases") await leasesScreen(client);
    else main(el("div", { class: "empty err", text: "No such page." }));
  } catch (error) { if (error.message !== "unauthorized") failed(error); }
}

async function start() {
  try {
    state.config = await api("/v1/config");
    document.getElementById("signout").classList.toggle("hidden", !state.config.auth);   // no auth: nobody signs in
    if (await returning()) return;
    if (state.config.auth && !sessionStorage.getItem(TOKEN)) { showLogin(""); return; }
    const [listed, me] = await Promise.all([api("/v1/clients"), api("/v1/me")]);   // signed in: the logs link too
    state.clients = listed.clients;
    state.config.logs_link = listed.logs_link;
    state.me = me;
    showWho(me);
    route();
  } catch (error) { if (error.message !== "unauthorized") failed(error); }
}

window.addEventListener("hashchange", route);
start();
