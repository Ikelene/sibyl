// Sibyl web UI. Plain JS, no build step: a hash router, one render function per page, and the JSON API in server.py.
"use strict";

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const KEEP = "__keep__";
let META = null;
let LOCAL = true;
let timers = [];

async function api(method, path, body) {
  const opt = { method, headers: { "X-Sibyl": "1" }, credentials: "same-origin" };
  if (body !== undefined) { opt.headers["Content-Type"] = "application/json"; opt.body = JSON.stringify(body); }
  const r = await fetch(path, opt);
  let data = null;
  try { data = await r.json(); } catch { data = null; }
  if (r.status === 401 && !path.startsWith("/api/state")) { boot(); throw new Error("signed out"); }
  if (!r.ok) throw new Error((data && data.error) || `HTTP ${r.status}`);
  if (method !== "GET" && unsaved.submitting) { markSaved(unsaved.submitting); unsaved.submitting = null; }  // that form is saved now
  return data;
}

function toast(msg, bad = false) {
  const t = document.createElement("div");
  t.className = "toast" + (bad ? " bad" : "");
  t.textContent = msg;
  $("#toasts").appendChild(t);
  setTimeout(() => t.remove(), bad ? 6000 : 3200);
}
const fail = (e) => toast(e.message || String(e), true);

function ago(ts) {
  if (!ts) return "never";
  const t = typeof ts === "number" ? ts * 1000 : Date.parse(ts);
  const s = Math.round((Date.now() - t) / 1000);
  if (s < 60) return `${s}s ago`;
  if (s < 3600) return `${Math.round(s / 60)}m ago`;
  if (s < 86400) return `${Math.round(s / 3600)}h ago`;
  return `${Math.round(s / 86400)}d ago`;
}
const when = (iso) => iso ? new Date(iso).toLocaleString() : "unknown";
const clock = (ts) => new Date(ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });

// ---- forms: name="a.b.c" maps into nested objects ----
function collect(form) {
  const out = {};
  for (const el of $$("[name]", form)) {
    let v;
    if (el.type === "checkbox") v = el.checked;
    else if (el.type === "number") v = el.value === "" ? 0 : Number(el.value);
    else v = el.value;
    const path = el.name.split(".");
    let o = out;
    path.slice(0, -1).forEach((k) => { o = o[k] = o[k] || {}; });
    o[path[path.length - 1]] = v;
  }
  return out;
}
const get = (obj, path) => path.split(".").reduce((o, k) => (o == null ? undefined : o[k]), obj);

function field(label, name, value, opts = {}) {
  const type = opts.type || "text";
  const attrs = `name="${esc(name)}" ${opts.placeholder ? `placeholder="${esc(opts.placeholder)}"` : ""} ${opts.step ? `step="${opts.step}"` : ""} ${opts.min !== undefined ? `min="${opts.min}"` : ""} ${opts.max !== undefined ? `max="${opts.max}"` : ""} ${opts.required ? "required" : ""} ${opts.list ? `list="${opts.list}"` : ""}`;
  let input;
  if (type === "textarea") input = `<textarea ${attrs} rows="${opts.rows || 6}">${esc(value)}</textarea>`;
  else if (type === "select") input = `<select ${attrs}>${opts.options.map(([v, l]) => `<option value="${esc(v)}" ${String(v) === String(value) ? "selected" : ""}>${esc(l)}</option>`).join("")}</select>`;
  else input = `<input type="${type}" ${attrs} value="${esc(value)}" ${opts.secret ? 'class="secret" autocomplete="off"' : ""}>`;
  return `<label class="f"><span>${esc(label)}</span>${input}${opts.hint ? `<small>${opts.hint}</small>` : ""}</label>`;
}
function toggle(label, name, value, hint = "") {
  return `<label class="toggle"><input type="checkbox" name="${esc(name)}" ${value ? "checked" : ""}><span class="sw"></span><span><b>${esc(label)}</b>${hint ? `<small>${hint}</small>` : ""}</span></label>`;
}

// ---- sign in / first run ----
async function boot() {
  timers.forEach(clearInterval); timers = [];
  let st;
  try { st = await api("GET", "/api/state"); } catch (e) { $("#app").innerHTML = `<div class="gate"><p class="err">${esc(e.message)}</p></div>`; return; }
  LOCAL = st.local;
  if (st.setup || !st.signed_in) return gate(st.setup, st.local);
  META = await api("GET", "/api/meta");
  shell();
  unsavedBar();
  route();
}

function gate(setup, local) {
  $("#app").innerHTML = `
    <div class="gate"><div class="box"><div class="rule"></div><form class="in" id="gate">
      <div class="mark"><img src="/static/sibyl-mark.svg" alt=""></div>
      <h1>sibyl</h1>
      <p>${setup ? "First run. Pick the admin password for this web UI." : local ? "Sign in to manage your AI and its bots." : "Sign in with the remote username and password."}</p>
      <div class="where ${local ? "" : "remote"}">${icon(local ? "home" : "globe")}${local ? "Local network" : "Remote access"}</div>
      ${local ? "" : field("Username", "username", "", { required: true })}
      ${field("Password", "password", "", { type: "password", required: true })}
      ${setup ? field("Password again", "again", "", { type: "password", required: true, hint: "It only works from your local network. Remote access gets its own username and password, set later in Settings." }) : ""}
      <div class="err" id="gerr"></div>
      <button class="primary" type="submit">${icon(setup ? "shield" : "key")} ${setup ? "Set password" : "Sign in"}</button>
    </form>
    <div class="foot"><div class="row" style="justify-content:center;gap:6px">${platformTag("discord")}${platformTag("ember")}${platformTag("fluxer")}</div>
      <div>made by <a href="https://github.com/Ikelene/sibyl" target="_blank" rel="noopener">Ikelene</a></div></div>
    </div></div>`;
  $("#gate").onsubmit = async (ev) => {
    ev.preventDefault();
    const f = collect(ev.target);
    if (setup && f.password !== f.again) { $("#gerr").textContent = "the two passwords don't match"; return; }
    try { await api("POST", setup ? "/api/setup" : "/api/login", { password: f.password, username: f.username }); boot(); }
    catch (e) { $("#gerr").textContent = e.message; }
  };
  ($("[name=username]") || $("[name=password]")).focus();
}

// ---- shell ----
const NAV = [
  ["", "Overview", "dashboard"], ["activity", "Activity", "activity"], ["ai", "AI", "sparkles"], ["features", "Features", "zap"], ["bots", "Bots", "bot"], ["providers", "Providers", "server"], ["chains", "Models", "layers"],
  null, ["memories", "Memories", "brain"], ["reports", "Reports", "flag"], ["logs", "Logs", "scroll"], ["settings", "Settings", "settings"],
];
function shell() {
  const v = META.version;
  $("#app").innerHTML = `
    <div class="shell">
      <aside class="side">
        <div class="brand"><img src="/static/sibyl-mark.svg" alt=""><div><b>sibyl</b><small>one AI, every chat</small></div></div>
        <div class="rule"><i></i><i></i><i></i></div>
        <nav id="nav">${NAV.map((n) => n ? `<a href="#/${n[0]}" data-r="${n[0]}">${icon(n[2])}${n[1]}</a>` : '<div class="sep"></div>').join("")}</nav>
        <div class="side-foot">
          made by <a href="${esc(META.repo)}" target="_blank" rel="noopener">${esc(META.creator)}</a><br>
          <a href="${esc(META.repo)}" target="_blank" rel="noopener">${esc(META.repo.replace("https://", ""))}</a><br>
          ${v.short ? `commit ${esc(v.short)}${v.dirty ? " (modified)" : ""}` : "not a git checkout"}<br>
          <a href="#" id="signout">sign out</a>
        </div>
      </aside>
      <main><div class="top" id="top"></div><div class="page" id="page"></div></main>
    </div>`;
  $("#signout").onclick = async (e) => { e.preventDefault(); await api("POST", "/api/logout"); boot(); };
}

function topbar(title, sub, actions = "") {
  $("#top").innerHTML = `<div><h1>${esc(title)}</h1>${sub ? `<p>${sub}</p>` : ""}</div><div class="row">${actions}</div>`;
}

document.addEventListener("click", (e) => { const t = e.target.closest("[data-href]"); if (t) location.hash = t.dataset.href; });
document.addEventListener("click", (e) => { if (!e.target.closest(".picker")) $(".picker")?.remove(); });  // menus close on a click elsewhere

// ---- "you have unsaved changes": a bar at the bottom while a form differs from what was loaded ----
// Forms that only do one thing at once (chat, add memory, passwords) don't count. A new, never-saved card always does.
const UNTRACKED = "#pgf, #mf, #rm, #pw, #gate, [data-nodirty]";
const unsaved = { snaps: new WeakMap(), dirty: new Set(), submitting: null, back: false, hash: location.hash };
const tracked = () => $$("#page form").filter((f) => !f.matches(UNTRACKED));
const snapshot = (f) => JSON.stringify($$("input, select, textarea", f).filter((el) => !el.closest("[data-nodirty]")).map((el) => el.type === "checkbox" ? el.checked : el.value));
function recheck() {
  unsaved.dirty.clear();
  for (const f of tracked()) {
    if (!unsaved.snaps.has(f)) unsaved.snaps.set(f, f.dataset.id === "" ? null : snapshot(f));
    const snap = unsaved.snaps.get(f);
    if (snap === null || snapshot(f) !== snap) unsaved.dirty.add(f);
  }
  const bar = $("#unsaved");
  if (bar) bar.classList.toggle("on", unsaved.dirty.size > 0);
}
function markSaved(f) { if (f && f.isConnected) unsaved.snaps.set(f, snapshot(f)); recheck(); }
function resetUnsaved() { unsaved.snaps = new WeakMap(); unsaved.dirty.clear(); $("#unsaved")?.classList.remove("on"); }
function nudge() { const bar = $("#unsaved"); bar.classList.remove("shake"); void bar.offsetWidth; bar.classList.add("shake"); }
document.addEventListener("input", recheck);
document.addEventListener("change", recheck);
document.addEventListener("submit", (e) => { unsaved.submitting = e.target; }, true);
new MutationObserver(() => requestAnimationFrame(recheck)).observe(document.body, { childList: true, subtree: true });
window.addEventListener("beforeunload", (e) => { if (unsaved.dirty.size) e.preventDefault(); });
function unsavedBar() {
  document.body.insertAdjacentHTML("beforeend", `<div id="unsaved" class="unsaved"><span>Careful, you have unsaved changes!</span>
    <button type="button" class="ghost" id="usreset">Reset</button><button type="button" class="primary" id="ussave">${icon("check")}Save changes</button></div>`);
  $("#usreset").onclick = () => { resetUnsaved(); route(); };
  $("#ussave").onclick = () => [...unsaved.dirty].forEach((f) => f.requestSubmit());
}

// leaving the page while something is unsaved: stay, and shake the bar (like Discord)
window.addEventListener("hashchange", () => {
  if (!META) return;
  if (unsaved.back) { unsaved.back = false; return; }
  if (unsaved.dirty.size) { unsaved.back = true; location.hash = unsaved.hash; nudge(); return; }
  unsaved.hash = location.hash;
  route();
});
async function route() {
  timers.forEach(clearInterval); timers = [];
  resetUnsaved();
  unsaved.hash = location.hash;
  const parts = location.hash.replace(/^#\/?/, "").split("/");
  const r = parts[0] || "";
  $$("#nav a").forEach((a) => a.classList.toggle("on", a.dataset.r === r));
  $("#page").innerHTML = "";
  try {
    if (r === "") await pageOverview();
    else if (r === "features") await pageFeatures();
    else if (r === "ai") await pageAI(parts[1] || "settings");
    else if (r === "bots" && parts[1]) await pageBot(parts[1], parts[2] || "settings");
    else if (r === "bots") await pageBots();
    else if (r === "providers") await pageProviders();
    else if (r === "chains") await pageChains();
    else if (r === "memories") await pageMemories();
    else if (r === "reports") await pageReports(parts[1] || "open");
    else if (r === "logs") await pageLogs();
    else if (r === "activity") await pageActivity();
    else if (r === "settings") await pageSettings();
    else location.hash = "#/";
  } catch (e) { if (e.message !== "signed out") $("#page").innerHTML = `<div class="panel"><div class="empty">${icon("alert")}${esc(e.message)}</div></div>`; }
}

const platformTag = (p) => `<span class="tag ${esc(p)}">${esc(p)}</span>`;

// ---- which AI the AI / Features / Memories pages show: the main one ('') or another personality ----
let AIKEY = localStorage.getItem("sibyl.ai") || "";
const aiQ = (sep = "?") => (AIKEY ? `${sep}key=${encodeURIComponent(AIKEY)}` : "");
async function aiList() {
  const list = await api("GET", "/api/ais");
  if (!list.some((a) => a.key === AIKEY)) { AIKEY = ""; localStorage.removeItem("sibyl.ai"); }
  return list;
}
function aiPicker(list) {
  return `<div class="aipick" data-nodirty><select id="aisel" title="which AI">${list.map((a) => `<option value="${esc(a.key)}" ${a.key === AIKEY ? "selected" : ""}>${esc(a.name)}${a.key ? "" : " (main)"}</option>`).join("")}</select>
    <button class="sm" id="ainew" type="button">${icon("plus")}New AI</button>${AIKEY ? `<button class="sm danger" id="aidel" type="button">${icon("trash")}</button>` : ""}</div>`;
}
function aiPickerWire() {
  $("#aisel").onchange = (e) => { AIKEY = e.target.value; localStorage.setItem("sibyl.ai", AIKEY); route(); };
  $("#ainew").onclick = async () => {
    const name = prompt("Name of the new AI (a different personality a bot can be):");
    if (!name) return;
    try { const r = await api("POST", "/api/ais", { name }); AIKEY = r.key; localStorage.setItem("sibyl.ai", AIKEY); toast("made, now set it up"); route(); } catch (e) { fail(e); }
  };
  if ($("#aidel")) $("#aidel").onclick = async () => {
    if (!confirm("Delete this AI and its memories? Bots must point at another AI first. This can't be undone.")) return;
    try { await api("DELETE", `/api/ais/${encodeURIComponent(AIKEY)}`); AIKEY = ""; localStorage.removeItem("sibyl.ai"); toast("deleted"); route(); } catch (e) { fail(e); }
  };
}
const statusDot = (s) => `<span class="dot ${esc(s)}" title="${esc(s)}"></span>`;

// ---- overview ----
async function pageOverview() {
  topbar("Overview", "Every bot, every model, at a glance.", `<button id="chk">${icon("refresh")} Check for updates</button>`);
  const o = await api("GET", "/api/overview");
  const online = o.bots.filter((b) => b.status === "online").length;
  const up = o.updates || {};
  $("#page").innerHTML = `
    ${up.newer ? `<div class="banner">${icon("download")}<div><b>A newer Sibyl is out:</b> <span class="mono">${esc(up.latest.sha.slice(0, 7))}</span> ${esc(up.latest.message)}<div class="muted small">update with <span class="mono">git pull</span> in the Sibyl folder, then restart it. Every bot DMs its owner about it once.</div></div></div>` : ""}
    <div class="grid g4">
      <div class="stat" style="--c:var(--amber)"><b>${online}/${o.bots.length}</b><span>bots online</span></div>
      <div class="stat" style="--c:var(--ember)"><b>${o.counts.providers}</b><span>providers</span></div>
      <div class="stat" style="--c:var(--violet)"><b>${o.counts.chains}</b><span>model chains</span></div>
      <div class="stat" style="--c:var(--bone-2)"><b>${o.counts.memories}</b><span>memories</span></div>
    </div>
    <div class="grid g2" style="margin-top:16px">
      <div class="panel"><header><h2>${icon("bot")}Bots</h2><button class="sm" data-href="#/bots/new">${icon("plus")}Add bot</button></header>
        <div class="body flush">${o.bots.length ? `<table><tbody>${o.bots.map((b) => `
          <tr class="click" data-href="#/bots/${b.id}"><td style="width:24px">${statusDot(b.status)}</td>
          <td><b>${esc(b.name)}</b><div class="muted small">${b.status === "online" ? `as ${esc(b.user)}` : esc(b.error || b.status)}</div></td>
          <td style="text-align:right">${platformTag(b.platform)}</td></tr>`).join("")}</tbody></table>`
          : `<div class="empty">${icon("bot")}No bots yet. Add one to get started.</div>`}</div></div>
      <div class="panel"><header><h2>${icon("git")}Version</h2>${up.checked ? `<span class="muted small">checked ${ago(up.checked)}</span>` : ""}</header>
        <div class="body"><table><tbody>
          <tr><td class="muted">Commit</td><td class="mono">${esc(o.version.short || "unknown")} ${o.version.dirty ? '<span class="tag amber">modified</span>' : ""}</td></tr>
          <tr><td class="muted">Branch</td><td class="mono">${esc(o.version.branch || "-")}</td></tr>
          <tr><td class="muted">Committed</td><td>${when(o.version.committed)}</td></tr>
          <tr><td class="muted">Pulled</td><td>${when(o.version.pulled)}</td></tr>
          <tr><td class="muted">Latest</td><td>${up.latest ? `<span class="mono">${esc(up.latest.sha.slice(0, 7))}</span> ${up.newer ? '<span class="tag amber">update</span>' : '<span class="tag good">up to date</span>'}` : esc(up.error || "not checked yet")}</td></tr>
        </tbody></table></div></div>
    </div>
    <div class="grid g2" style="margin-top:16px">
      <div class="panel"><header><h2>${icon("cpu")}Models, last 24 hours</h2></header>
        <div class="body flush">${o.usage.length ? `<table><thead><tr><th>Provider / model</th><th>OK</th><th>Failed</th><th>Avg</th></tr></thead><tbody>${o.usage.map((u) => `
          <tr><td><div class="row" style="gap:10px;flex-wrap:nowrap">${logo(u.kind)}<div><b>${esc(u.provider)}</b><div class="muted small mono">${esc(u.model)}</div></div></div></td><td class="mono">${u.ok}</td>
          <td class="mono" style="color:${u.failed ? "var(--bad)" : "inherit"}">${u.failed}</td><td class="mono">${(u.avg_ms / 1000).toFixed(1)}s</td></tr>`).join("")}</tbody></table>`
          : `<div class="empty">${icon("cpu")}No model calls yet.</div>`}</div></div>
      <div class="panel"><header><h2>${icon("alert")}Recent warnings</h2><a href="#/logs" class="small">all logs</a></header>
        <div class="body flush">${o.errors.length ? `<div class="logs">${o.errors.map(logLine).join("")}</div>` : `<div class="empty">${icon("check")}Nothing has gone wrong.</div>`}</div></div>
    </div>`;
  $("#chk").onclick = async () => { try { const s = await api("POST", "/api/updates/check"); toast(s.error ? `check failed: ${s.error}` : s.newer ? "a newer version is out" : "you're up to date", !!s.error); route(); } catch (e) { fail(e); } };
}

// ---- bots ----
async function pageBots() {
  topbar("Bots", "Where the AI lives: one account per chat service, all running at once. Who it is and what it can do is on the AI page.", `<button class="primary" data-href="#/bots/new">${icon("plus")}Add bot</button>`);
  const bots = await api("GET", "/api/bots");
  $("#page").innerHTML = bots.length ? `<div class="panel"><table><thead><tr><th></th><th>Name</th><th>Platform</th><th>Owner</th><th>Answers</th><th>Prefix</th></tr></thead><tbody>
    ${bots.map((b) => {
      const modes = { mention: "when mentioned", all: "every message", chance: "mentions + sometimes", off: "commands only" };
      return `<tr class="click" data-href="#/bots/${b.id}"><td style="width:24px">${statusDot(b.status)}</td>
        <td><b>${esc(b.name)}</b><div class="muted small">${b.enabled ? (b.status === "online" ? `online as ${esc(b.user)}` : esc(b.error || b.status)) : "disabled"}</div></td>
        <td>${platformTag(b.platform)}</td><td class="mono small">${esc(b.owner_id)}</td><td class="small">${esc(modes[b.config.reply_mode] || b.config.reply_mode)}</td><td class="mono">${esc(b.config.prefix)}</td></tr>`;
    }).join("")}</tbody></table></div>`
    : `<div class="panel"><div class="empty">${icon("bot")}No bots yet.<br><br><button class="primary" data-href="#/bots/new">${icon("plus")}Add your first bot</button></div></div>`;
}

async function pageBot(id, tab) {
  const isNew = id === "new";
  const bots = isNew ? [] : await api("GET", "/api/bots");
  AILIST = await api("GET", "/api/ais");
  const b = isNew ? { name: "", platform: "discord", token: "", owner_id: "", enabled: true, config: structuredClone(META.bot_defaults) } : bots.find((x) => String(x.id) === id);
  if (!b) throw new Error("that bot doesn't exist");
  topbar(isNew ? "Add a bot" : b.name, isNew ? "Connect the AI to a chat service." : `${platformTag(b.platform)} &nbsp; ${statusDot(b.status)} ${esc(b.status === "online" ? `online as ${b.user}` : b.error || b.status)}`,
    isNew ? "" : `<button id="restart">${icon("refresh")}Restart</button>`);
  const tabs = isNew ? "" : `<div class="tabs">${[["settings", "Settings", "settings"], ["conversations", "Conversations", "users"]].map(([k, l, i]) => `<a href="#/bots/${id}/${k}" class="${tab === k ? "on" : ""}">${icon(i)}${l}</a>`).join("")}</div>`;
  $("#page").innerHTML = tabs + `<div id="tab"></div>`;
  if (!isNew) $("#restart").onclick = async () => { await api("POST", `/api/bots/${id}/restart`); toast("restarting"); setTimeout(route, 1500); };
  if (tab === "conversations") return botConversations(b);
  botForm(b, isNew);
}

let AILIST = [];
function botForm(b, isNew) {
  const c = b.config;
  const nk = c.nookara || { url: "https://nookara.cc", mobile: false, instances: "" };
  $("#tab").innerHTML = `<form id="bf" class="stack">
    <fieldset><legend>${icon("bot")}Account</legend><div class="grid g2">
      ${field("Name", "name", b.name, { required: true, hint: "A label for this account. People call it by the AI's name, or this one." })}
      ${field("Platform", "platform", b.platform, { type: "select", options: [["discord", "Discord"], ["ember", "Ember"], ["fluxer", "Fluxer"], ["nookara", "Nookara account (a person, not a bot)"]] })}
      ${field("AI", "config.ai", c.ai || "", { type: "select", options: AILIST.map((a) => [a.key, a.key ? a.name : `${a.name} (main)`]), hint: "Which personality this account is. Make more on the AI page." })}
      ${field("Token", "token", b.token, { type: "password", secret: true, required: isNew, hint: (isNew ? "A bot token from the platform's developer settings. For a Nookara account: the account's own sign-in token." : "Leave as it is to keep the saved token.") })}
      ${field("Owner ID", "owner_id", b.owner_id, { required: true, hint: "Your user ID on this platform. Your bot DMs you when a newer Sibyl is out, and you can always manage it." })}
      ${field("Owner username (Ember)", "config.owner_username", c.owner_username, { hint: "Ember instances give you a different ID on each one, so your username finds you everywhere." })}
      <div class="stack">${toggle("Running", "enabled", b.enabled, "Off: the bot stays signed out.")}${toggle("Tell me about updates", "config.notify_updates", c.notify_updates, "DM the owner once per new Sibyl version.")}</div>
    </div></fieldset>

    <fieldset><legend>${icon("chat")}When it answers</legend><div class="grid g3">
      ${field("Reply mode", "config.reply_mode", c.reply_mode, { type: "select", options: [["mention", "When mentioned, replied to or named"], ["all", "Every message"], ["chance", "Mentions + sometimes on its own"], ["off", "Commands only"]] })}
      ${field("Chance to join in", "config.reply_chance", c.reply_chance, { type: "number", step: "0.01", min: 0, max: 1, hint: "For the 'sometimes' mode. 0.08 = 8% of messages." })}
      ${field("Command prefix", "config.prefix", c.prefix, { hint: "s!help, s!credits... Discord and Ember also get slash commands." })}
      ${field("Only in channels", "config.channels", c.channels, { placeholder: "everywhere", hint: "Channel IDs, comma separated. Empty: everywhere. DMs always work." })}
    </div></fieldset>

    <fieldset><legend>${icon("globe")}Platform</legend><div class="grid g2">
      ${field("Ember discovery URL", "config.ember.discovery_url", c.ember.discovery_url, { hint: "The primary Ember instance." })}
      ${field("Ember DMs discovery URL", "config.ember.dms_discovery_url", c.ember.dms_discovery_url, { hint: "Nookara's gateway, where bot DMs arrive. Empty: no DMs." })}
      ${toggle("Join every Ember install", "config.ember.multi_instance", c.ember.multi_instance, "Connects to every Ember server that installed the bot.")}
      ${field("Nookara address", "config.nookara.url", nk.url, { hint: "Nookara account: where it signs in." })}
      ${field("Nookara: more Ember instances", "config.nookara.instances", nk.instances || "", { placeholder: "https://chat.example.com", hint: "Nookara account: it opens every Ember instance it has joined, plus these (comma separated)." })}
      ${toggle("Nookara: on its phone", "config.nookara.mobile", nk.mobile, "Nookara account: shows the phone icon next to its name.")}
      ${field("Fluxer discovery URL", "config.fluxer.discovery_url", c.fluxer.discovery_url)}
      ${field("Fluxer emoji server id", "config.fluxer.emoji_guild", c.fluxer.emoji_guild || "", { hint: "One community server for its function icons (sibyl_*). It adds them there (give it Manage Emojis) and uses that server's emojis in every server and DM. If Fluxer won't let it use them somewhere, status lines go out without icons. Empty: only your own servers, each its own. Discord needs nothing: it uploads them once to the app." })}
    </div></fieldset>

    <div class="row end">${isNew ? "" : `<button type="button" class="danger" id="del">${icon("trash")}Delete bot</button>`}
      <button class="primary" type="submit">${icon("check")}${isNew ? "Add bot" : "Save and restart"}</button></div>
  </form>`;
  $("#bf").onsubmit = async (ev) => {
    ev.preventDefault();
    const f = collect(ev.target);
    if (!isNew && f.token === b.token) f.token = KEEP;
    try {
      if (isNew) { const r = await api("POST", "/api/bots", f); toast("bot added, connecting"); location.hash = `#/bots/${r.id}`; }
      else { await api("PUT", `/api/bots/${b.id}`, f); toast("saved, restarting"); setTimeout(route, 1200); }
    } catch (e) { fail(e); }
  };
  if (!isNew) $("#del").onclick = async () => {
    if (!confirm(`Delete ${b.name}? Its conversations go too. This can't be undone.`)) return;
    await api("DELETE", `/api/bots/${b.id}`); toast("deleted"); resetUnsaved(); location.hash = "#/bots";
  };
}

// ---- the AI: one persona, one set of features, shared by every bot ----
async function pageAI(tab) {
  const list = await aiList();
  const [c, chains] = await Promise.all([api("GET", "/api/ai" + aiQ()), api("GET", "/api/chains")]);
  topbar(c.name || "AI", AIKEY ? "Another personality. Bots that pick it on their settings page are this AI, with its own memories." : "Who the AI is and how it talks. Every bot is this AI unless its settings pick another one.", aiPicker(list));
  aiPickerWire();
  const tabs = `<div class="tabs">${[["settings", "Settings", "settings"], ["playground", "Playground", "chat"]].map(([k, l, i]) => `<a href="#/ai/${k}" class="${tab === k ? "on" : ""}">${icon(i)}${l}</a>`).join("")}</div>`;
  $("#page").innerHTML = tabs + `<div id="tab"></div>`;
  if (tab === "playground") return aiPlayground(c);
  const chainOpts = [["", "default (the first chain)"], ...chains.map((x) => [x.name, x.name])];
  const plugins = META.plugins;
  const on = new Set(String(c.plugins || "").split(",").map((s) => s.trim()).filter(Boolean));
  $("#tab").innerHTML = `<form id="af" class="stack">
    <fieldset><legend>${icon("sparkles")}Personality</legend><div class="stack">
      ${field("Name", "name", c.name, { required: true, hint: "What it's called on every platform. People can say it to get an answer. Shown in credits." })}
      ${field("Nicknames", "nicknames", c.nicknames || "", { placeholder: "dan, danny", hint: "Other names people call it, comma separated. Saying one counts like saying its name." })}
      ${field("Persona (system prompt)", "persona", c.persona, { type: "textarea", rows: 12, hint: "Who it is and how it talks. Memories, tools and chat style get added after this." })}
      ${field("Knowledge", "knowledge", c.knowledge || "", { type: "textarea", rows: 10, hint: "Things it should know: your projects, what they are, docs links it can read with web browsing. Added to every prompt, so keep it to what matters." })}
      <label class="f"><span>Plugins</span><small>Python files in the plugins/ folder that add their own habits, lore and commands.</small></label>
      <div class="grid g3">${plugins.length ? plugins.map((p) => toggle(p, `plugin.${p}`, on.has(p))).join("") : '<div class="muted small">No plugins installed. See plugins/example.py.</div>'}</div>
    </div></fieldset>

    <fieldset><legend>${icon("layers")}Chat model</legend><div class="grid g2">
      ${field("Model chain", "chain", c.chain, { type: "select", options: chainOpts, hint: "Tried in order: when one model or key fails, the next answers. Channels can switch with the model command. Features can use their own on the Features page." })}
      ${field("History length", "history", c.history, { type: "number", min: 0, max: 200, hint: "Messages of the channel it reads before answering." })}
    </div></fieldset>

    <fieldset><legend>${icon("send")}Chat style</legend><div class="stack">
      ${toggle("Text like a person", "style.enabled", c.style.enabled, "Several short messages with typing in between, instead of one block. Code and long answers stay in one piece.")}
      <div class="grid g3">
        ${field("Messages per reply, at most", "style.max_messages", c.style.max_messages, { type: "number", min: 1, max: 10 })}
        ${field("Words per message, at most", "style.max_words", c.style.max_words, { type: "number", min: 0, max: 200, hint: "0 = no cap. Jarvis uses 9." })}
        <div>${toggle("lowercase", "style.lowercase", c.style.lowercase)}</div>
        <div>${toggle("Emojis", "style.emojis", c.style.emojis !== false, "Off: no emojis or kaomoji in its messages, even if the model writes some. Reactions are separate (Features).")}</div>
        ${field("Typing pause, shortest (s)", "style.typing_min", c.style.typing_min, { type: "number", step: "0.1", min: 0 })}
        ${field("Typing pause, longest (s)", "style.typing_max", c.style.typing_max, { type: "number", step: "0.1", min: 0 })}
        <div>${toggle("No full stop at the end", "style.no_end_period", c.style.no_end_period)}</div>
        ${field("Drops apostrophes (0-1)", "style.drop_apostrophes", c.style.drop_apostrophes || 0, { type: "number", step: "0.05", min: 0, max: 1, hint: "How often \"don't\" becomes \"dont\" in a message." })}
        ${field("Typos (0-1 per word)", "style.typo_rate", c.style.typo_rate || 0, { type: "number", step: "0.005", min: 0, max: 1, hint: "At most one per message. 0.015 is a person on a keyboard." })}
        ${field("Fixes its typos (0-1)", "style.fix_typos", c.style.fix_typos || 0, { type: "number", step: "0.05", min: 0, max: 1, hint: "How often it notices one and edits the message a few seconds later." })}
      </div>
      ${toggle("Slang", "style.slang", c.style.slang, "Each reply it's shown a few words from its own list (or the ones the person used) to work in.")}
      <div class="grid g2">
        ${field("Slang chance (0-1)", "style.slang_chance", c.style.slang_chance ?? 0.6, { type: "number", step: "0.05", min: 0, max: 1, hint: "How often it's told to use one when nobody said any." })}
      </div>
      ${field("Its slang words", "style.slang_words", c.style.slang_words || META.slang_default, { type: "textarea", rows: 8, hint: "This AI's own list, one per line: <span class=\"mono\">word = what it means | how it could say it</span>. Clear it all to go back to the built-in list." })}
    </div></fieldset>

    <fieldset><legend>${icon("mic")}Voice (Ember voice channels)</legend><div class="stack">
      <div class="grid g2">
        ${field("Voice", "voice.name", (c.voice || {}).name, { type: "select", options: [...new Set([(c.voice || {}).name, ...(META.voices || [])].filter(Boolean))].map((v) => [v, v.replace(/^Amazon /, "")]), hint: "Amazon Polly through Read Aloud, the same as the PBX Jarvis." })}
        ${field("Pitch", "voice.pitch", (c.voice || {}).pitch ?? 1.05, { type: "number", step: "0.01", min: 0.5, max: 2, hint: "1 = the voice as it is. The phone Jarvis is 1.05." })}
        ${field("Speed", "voice.speed", (c.voice || {}).speed ?? 1.25, { type: "number", step: "0.05", min: 0.5, max: 2.5, hint: "1 = normal. The phone Jarvis is 1.25." })}
        ${field("Boost", "voice.boost", (c.voice || {}).boost ?? 3, { type: "number", step: "0.1", min: 1, max: 6, hint: "How hard it's driven: 1 = clean, 3 = the phone Jarvis's slightly clipped sound. Loudness stays about the same." })}
      </div>
      <div class="row"><input id="vtext" placeholder="something to say (empty: a test line)" style="flex:1">
        <button type="button" id="vprev">${icon("play")}Preview</button></div>
    </div></fieldset>

    <div class="row end"><button class="primary" type="submit">${icon("check")}Save</button></div>
  </form>`;
  $("#vprev").onclick = async () => {
    const b = $("#vprev");
    b.disabled = true;
    try {
      const r = await fetch("/api/voice/preview", { method: "POST", credentials: "same-origin", headers: { "X-Sibyl": "1", "Content-Type": "application/json" },
        body: JSON.stringify({ text: $("#vtext").value, voice: (collect($("#af")).voice || {}) }) });
      if (!r.ok) throw new Error(((await r.json().catch(() => null)) || {}).error || `HTTP ${r.status}`);
      const url = URL.createObjectURL(await r.blob());
      const audio = new Audio(url);
      audio.onended = () => URL.revokeObjectURL(url);
      await audio.play();
    } catch (e) { fail(e); } finally { b.disabled = false; }
  };
  $("#af").onsubmit = async (ev) => {
    ev.preventDefault();
    const f = collect(ev.target);
    f.plugins = Object.entries(f.plugin || {}).filter(([, v]) => v).map(([k]) => k).join(",");
    delete f.plugin;
    try { await api("PUT", "/api/ai" + aiQ(), deepMerge(c, f)); toast("saved, its bots use it from the next message"); route(); } catch (e) { fail(e); }
  };
}

// the AI is saved whole, so a page that edits part of it lays its form over what's there
function deepMerge(base, over) {
  const out = structuredClone(base);
  for (const [k, v] of Object.entries(over)) out[k] = v && typeof v === "object" && !Array.isArray(v) && out[k] && typeof out[k] === "object" ? deepMerge(out[k], v) : v;
  return out;
}

// ---- features: what the AI can do, each with the model it uses ----
async function pageFeatures() {
  const list = await aiList();
  const [c, chains] = await Promise.all([api("GET", "/api/ai" + aiQ()), api("GET", "/api/chains")]);
  topbar(`Features${AIKEY ? `: ${c.name}` : ""}`, "What the AI can do, on every bot that is it. A feature can use its own model chain, like a stronger model for writing emails.", aiPicker(list));
  aiPickerWire();
  const f = c.features;
  const a = c.autonomy;
  const chainOpts = [["", "same as chat"], ...chains.map((x) => [x.name, x.name])];
  const model = (name, hint) => field("Model chain", `${name}_chain`, c[`${name}_chain`], { type: "select", options: chainOpts, hint });
  const card = (ico, title, body) => `<fieldset><legend>${icon(ico)}${title}</legend><div class="stack">${body}</div></fieldset>`;
  $("#page").innerHTML = `<form id="ff" class="stack"><div class="grid g2">
    ${card("terminal", "Show its work", `
      ${toggle("On", "features.verbose", f.verbose, "Every bot shows what it's doing as it happens: its message, then a line for each thing it runs (searching the web..., sending an email...) that changes to say it's done, then whatever it says next under that. Slash commands stay quiet.")}`)}
    ${card("flag", "Reports + skipping", `
      ${toggle("Reports", "features.reports", f.reports !== false, "It can quietly flag people who try to dodge a block, inject instructions, fish for private info or push it to do harm. They show up on the Reports page with what they said, where you can block them.")}
      ${toggle("May skip", "features.skip", f.skip !== false, "It can choose to send nothing when a message doesn't need an answer (bait, spam, people talking among themselves). A slash command still gets a short reply.")}`)}
    ${card("brain", "Memories", `
      ${toggle("On", "features.memories", f.memories, "Remembers what people tell it, on every platform. Manage them on the Memories page.")}
      ${toggle("Everywhere", "features.memories_everywhere", f.memories_everywhere, "Off: memories are only used in your DMs and servers you own, so strangers can't fish for them.")}`)}
    ${card("image", "GIFs", `
      ${toggle("On", "features.gifs", f.gifs, "Sends reaction GIFs, like the Ember GIF picker: your saved GIFs first, then search. Set the sources in Settings.")}
      ${field("Chance", "features.gif_chance", f.gif_chance, { type: "number", step: "0.01", min: 0, max: 1, hint: "How often it adds one on its own. Asked for = always." })}
      ${toggle("Ember: only my saved GIFs", "features.gif_ember_saved_only", f.gif_ember_saved_only, "On Ember it only sends GIFs from your picker, never a search. Other platforms can still search.")}
      ${field("Never send", "features.gif_never", f.gif_never, { hint: "Words, separated by commas. A GIF with one in its name or link is never sent." })}`)}
    ${card("sparkles", "Dynamic UI (Ember)", `
      ${toggle("On", "features.ui", f.ui, "Polls, forms, buttons and cards under its messages. Only on Ember.")}
      ${model("ui", "Writes the polls, forms and buttons. A bigger model than the chat one works best.")}`)}
    ${card("globe", "Web search + browsing", `
      ${toggle("On", "features.web", f.web, "Looks things up and reads links. Never reads private network addresses.")}
      ${model("web", "Answers once the results are in. The chat model still decides when to search.")}`)}
    ${card("mail", "Email", `
      ${toggle("On", "features.email", f.email, "Sends email through the SMTP server in Settings. Owner only, unless you change that there.")}
      ${model("email", "Writes the email properly from the chat model's draft. Same as chat: the draft goes out as it is.")}`)}
    ${card("inbox", "Read email", `
      ${toggle("On", "features.inbox", f.inbox, "Checks the connected mailbox when asked: lists the newest emails, searches them and opens one, read only (nothing gets marked as read). Owner only unless you change that in Settings. Needs an IMAP server in Settings.")}`)}
    ${card("server", "Computer", `
      ${toggle("On", "features.computer", f.computer, "Gives it a sandboxed computer, for everyone who talks to it: it writes and runs code, clones repos, hosts what it makes and opens pull requests. Each conversation gets a throwaway container with no way onto your network. Set up Docker, hosting and GitHub under Settings, Computer.")}
      ${toggle("Browser", "features.browser", f.browser !== false, "A real headless Chromium inside the sandbox (Playwright): it opens pages that need javascript, clicks and types through them, reads what they show and takes screenshots it can send into the chat. Only on while Computer is. It still can't reach your network.")}
      ${model("computer", "Drives the computer once it starts using it. A strong model works best here, like a Claude subscription provider. Same as chat: the chat model does it all.")}`)}
    ${card("sparkles", "Act on his own", `
      ${toggle("On", "features.autonomy", f.autonomy, "It chooses for itself: a ping is no longer forced. It can answer its name, a follow-up or anything it finds worth a word, react instead of replying, ignore a message, or speak up after a quiet while. Cheap checks run first, and only likely messages go to the model below.")}
      ${toggle("Hear other bots", "features.other_bots", f.other_bots, "Other bots' messages reach it like a person's, but only as something it may choose to answer (never forced, never commands), and at most two answers in a row without a person writing.")}
      ${model("autonomy", "Decides whether to answer, react or stay quiet, on many messages. Pick a cheap, fast model.")}
      <div class="grid g2">
        ${field("How chatty (0-100)", "autonomy.chatty", a.chatty, { type: "number", min: 0, max: 100, hint: "Scales how often it takes an interest in things nobody said to it. 0 = only when addressed." })}
        ${field("Follow-up window (min)", "autonomy.followup_minutes", a.followup_minutes, { type: "number", min: 0, max: 120, hint: "After it speaks, messages in that channel count as follow-ups for this long." })}
        ${field("Quiet before speaking up, at least (min)", "autonomy.spont_min", a.spont_min, { type: "number", min: 1 })}
        ${field("Quiet before speaking up, at most (min)", "autonomy.spont_max", a.spont_max, { type: "number", min: 1 })}
        ${field("Unprompted messages per channel a day", "autonomy.spont_per_day", a.spont_per_day, { type: "number", min: 0, max: 50, hint: "0 = it never starts talking by itself." })}
        ${field("Pause between its own words (s)", "autonomy.cooldown", a.cooldown, { type: "number", min: 0 })}
        ${field("Quiet hours start", "autonomy.quiet_start", a.quiet_start, { placeholder: "23:00" })}
        ${field("Quiet hours end", "autonomy.quiet_end", a.quiet_end, { placeholder: "08:00", hint: "Edmonton time. No unprompted words, no joining in; direct pings still work. Empty: no quiet hours." })}
        ${field("Only in these channels", "autonomy.allow", a.allow, { placeholder: "channel ids, comma separated", hint: "Empty: any channel it can read." })}
        ${field("Never in these channels", "autonomy.deny", a.deny, { placeholder: "channel ids, comma separated" })}
      </div>
      ${toggle("Always answer the owner", "autonomy.owner_always", a.owner_always, "Its owner's pings and name always get an answer.")}`)}
    ${card("clock", "Scheduled tasks", `
      ${toggle("On", "features.schedule", f.schedule !== false, "It can set itself tasks for later (\"remind me tomorrow at 9\", \"check back on the build in an hour\"). At that time it wakes up in the same chat, sees \"Scheduled task: ...\" and does it. Tasks are kept through restarts, in the AI's time zone (quiet hours setting).")}`)}
    ${card("zap", "Free will", `
      ${toggle("On", "features.free_will", f.free_will, "Now and then it wakes up on its own, with nobody asking, in a chat where people were recently around. It may say something, use a tool, schedule something or join a voice channel where people are hanging out, or do nothing. Quiet hours, the channel lists and the unprompted messages a day above still count.")}
      <div class="grid g2">
        ${field("Wakes up every, at least (min)", "autonomy.free_min", a.free_min ?? 45, { type: "number", min: 5 })}
        ${field("Wakes up every, at most (min)", "autonomy.free_max", a.free_max ?? 120, { type: "number", min: 5 })}
      </div>`)}
    ${card("mic", "Voice channels (Ember)", `
      ${toggle("On", "features.voice", f.voice, "It sees who's in each voice channel and for how long, and can join one ([voice: join name]) when asked or, with free will, when people have been hanging out a while. In a call it talks with its voice: what it writes in the chat it joined from is read out. It leaves after a minute alone. Needs Node and the voice packages on this machine (npm install in voice/). Listening needs a speech-to-text server in Settings.")}
      ${field("Counts as hanging out after (min)", "autonomy.vc_minutes", a.vc_minutes ?? 5, { type: "number", min: 0, hint: "People in a voice channel this long are shown to it as hanging out there." })}
      ${toggle("Joins in on its own", "features.voice_chime", f.voice_chime !== false, "With listening on (Settings, Voice), it follows the conversation in its call and now and then says something without being called, like a friend in the call. How often follows How chatty above. What people say is only held in memory while it's in the call, never saved or logged.")}
      ${field("Between joining in, at least (s)", "autonomy.vc_chime_seconds", a.vc_chime_seconds ?? 45, { type: "number", min: 10 })}
      ${field("Quiet call: thinks about leaving after (min)", "autonomy.vc_idle_minutes", a.vc_idle_minutes ?? 10, { type: "number", min: 1, hint: "Nobody said anything for this long: it decides whether to stay. Three times this long: it leaves. Alone in the channel it leaves after a minute (Settings)." })}`)}
    ${card("pencil", "Edits its messages", `
      ${toggle("On", "features.edits", f.edits, "It can change the last message it sent in a chat, like a person fixing what they wrote. Typo fixing is under the AI's chat style.")}`)}
    ${card("heart", "Reactions", `
      ${toggle("On", "features.reactions", f.reactions, "It may put an emoji on a message, instead of or on top of a reply. Needs the Add Reactions permission.")}`)}
    ${card("eye", "Pictures", `
      ${toggle("On", "features.images", f.images, "Looks at pictures people send.")}
      ${model("images", "Answers messages with pictures in them. Pick a model that can see, like qwen3-vl.")}`)}
    </div><div class="row end"><button class="primary" type="submit">${icon("check")}Save</button></div></form>`;
  $("#ff").onsubmit = async (ev) => {
    ev.preventDefault();
    try { await api("PUT", "/api/ai" + aiQ(), deepMerge(c, collect(ev.target))); toast("saved, its bots use it from the next message"); route(); } catch (e) { fail(e); }
  };
}

function aiPlayground(c) {
  $("#tab").innerHTML = `<div class="panel"><header><h2>${icon("chat")}Talk to ${esc(c.name)}</h2><button class="sm" id="pgreset">${icon("refresh")}New conversation</button></header>
    <div class="chat" id="pgchat"><div class="meta">You are the owner here. Tools, memories and the model chain work like in a real chat.</div></div>
    <form id="pgf" class="row" style="padding:14px 18px;border-top:1px solid var(--line)"><input name="text" placeholder="say something..." autocomplete="off" style="flex:1"><button class="primary">${icon("send")}Send</button></form></div>`;
  const chat = $("#pgchat");
  const add = (html, cls) => { const d = document.createElement("div"); d.className = cls; d.innerHTML = html; chat.appendChild(d); chat.scrollTop = chat.scrollHeight; return d; };
  $("#pgreset").onclick = async () => { await api("POST", "/api/ai/playground" + aiQ(), { reset: true }); chat.innerHTML = ""; toast("fresh start"); };
  $("#pgf").onsubmit = async (ev) => {
    ev.preventDefault();
    const text = ev.target.text.value.trim();
    if (!text) return;
    ev.target.text.value = "";
    add(esc(text), "bubble me");
    const wait = add("...", "bubble bot");
    try {
      const r = await api("POST", "/api/ai/playground" + aiQ(), { text });
      wait.remove();
      r.messages.forEach((m) => add(esc(m), "bubble bot"));
      if (r.gif) add(`<img src="${esc(r.gif)}" alt="gif">`, "bubble bot");
      if (r.ui) add(`<span class="who">dynamic UI</span><span class="mono small">${esc(JSON.stringify(r.ui).slice(0, 600))}</span>`, "bubble bot");
      add(`${esc(r.meta.provider)} / ${esc(r.meta.model)}${r.meta.tried > 1 ? ` (after ${r.meta.tried - 1} fallbacks)` : ""}${r.notes.length ? " &middot; " + esc(r.notes.join(", ")) : ""}`, "meta");
    } catch (e) { wait.textContent = e.message; wait.style.borderLeftColor = "var(--bad)"; }
  };
}

async function botConversations(b) {
  const convs = await api("GET", `/api/bots/${b.id}/conversations`);
  $("#tab").innerHTML = `<div class="grid" style="grid-template-columns:320px 1fr">
    <div class="panel"><header><h2>${icon("users")}Channels</h2></header><div class="body flush">${convs.length ? `<table><tbody>${convs.map((c) => `
      <tr class="click" data-scope="${esc(c.scope)}"><td><div class="mono small">${esc(c.scope)}</div><div class="muted small">${c.messages} messages, ${ago(c.last)}</div></td></tr>`).join("")}</tbody></table>`
      : `<div class="empty">${icon("chat")}No conversations yet.</div>`}</div></div>
    <div class="panel"><header><h2 id="cvt">${icon("chat")}Pick a channel</h2><button class="sm danger" id="cvdel" hidden>${icon("trash")}Forget it</button></header><div class="chat" id="cv"></div></div></div>`;
  $$("[data-scope]").forEach((tr) => tr.onclick = async () => {
    const scope = tr.dataset.scope;
    const rows = await api("GET", `/api/bots/${b.id}/conversation?scope=${encodeURIComponent(scope)}`);
    $("#cvt").innerHTML = `${icon("chat")}<span class="mono">${esc(scope)}</span>`;
    $("#cv").innerHTML = rows.map((r) => `<div class="bubble ${r.role === "assistant" ? "bot" : "me"}"><span class="who">${esc(r.author)} &middot; ${ago(r.ts)}</span>${esc(r.content)}</div>`).join("");
    const del = $("#cvdel"); del.hidden = false;
    del.onclick = async () => { if (!confirm("Forget this conversation?")) return; await api("DELETE", `/api/bots/${b.id}/conversation?scope=${encodeURIComponent(scope)}`); toast("forgotten"); botConversations(b); };
  });
}

// ---- providers ----
const SUB_KINDS = ["claude_code", "codex"];
const subBlock = (p) => `<div class="muted small">Runs the signed-in ${p.kind === "codex" ? "Codex" : "Claude Code"} command on this machine, so there is no API key. Setup: docs/subscriptions.md.</div>
      <div class="small" style="color:var(--bad)">Using a subscription through a bot may break the provider's terms and could get the account flagged or limited.</div>
      ${toggle("Owner only", "extra.owner_only", !!(p.extra || {}).owner_only)}`;
async function pageProviders() {
  topbar("Providers", "Where the AI comes from: cloud APIs, or Ollama on your own machine. Add several keys and they take over from each other.",
    `<span class="picker-wrap"><button class="primary" id="addp" aria-haspopup="true">${icon("plus")}Add provider</button></span>`);
  const ps = await api("GET", "/api/providers");
  const kinds = META.kinds;
  const card = (p) => `<form class="card" data-id="${p.id || ""}">
    <div class="head"><div class="ico">${logo(p.kind)}</div><div style="flex:1">
      <h3>${esc(p.name || "New provider")}</h3><div class="muted small">${esc((kinds[p.kind] || {}).label || p.kind)}</div></div>
      ${p.id ? (p.enabled ? '<span class="tag good">on</span>' : '<span class="tag">off</span>') : '<span class="tag amber">new</span>'}</div>
    <div class="body stack">
      <div class="grid g2">${field("Name", "name", p.name)}${field("Type", "kind", p.kind, { type: "select", options: Object.entries(kinds).map(([k, v]) => [k, v.label]) })}</div>
      ${field("Base URL", "base_url", p.base_url, { placeholder: (kinds[p.kind] || {}).base_url, hint: "Empty: the standard address. For Ollama, where it runs, like http://192.168.1.50:11434." })}
      ${SUB_KINDS.includes(p.kind) ? subBlock(p) : `
      <label class="f"><span>API keys</span><small>Tried top to bottom. A key that fails with an auth or quota error sits out for 30 minutes.</small></label>
      <div class="list-edit keys">${(p.keys.length ? p.keys : [""]).map((k, i) => keyRow(k, i)).join("")}</div>
      <div><button type="button" class="sm addkey">${icon("plus")}Add key</button></div>`}
      ${p.kind === "ollama" ? `<div class="grid g2">${field("Context size", "extra.num_ctx", (p.extra || {}).num_ctx || 8192, { type: "number" })}${field("Keep loaded for", "extra.keep_alive", (p.extra || {}).keep_alive || "15m")}</div>` : ""}
      ${toggle("Enabled", "enabled", p.enabled !== false)}
      <div class="models muted small"></div>
    </div>
    <div class="foot"><button class="primary" type="submit">${icon("check")}Save</button>
      ${p.id ? `<button type="button" class="ls">${icon("layers")}Models</button><button type="button" class="test">${icon("play")}Test</button><button type="button" class="danger del" style="margin-left:auto">${icon("trash")}</button>` : ""}</div>
  </form>`;
  const render = (list) => {
    $("#page").innerHTML = list.length ? `<div class="grid g2" id="pl">${list.map(card).join("")}</div>`
      : `<div class="panel"><div class="empty">${icon("server")}No providers yet. Add OpenAI, Gemini, Anthropic, OpenRouter, or Ollama for local AI.</div></div>`;
    $$("#pl form").forEach(wire);
  };
  const wire = (form) => {
    const id = form.dataset.id;
    form.onsubmit = async (ev) => {
      ev.preventDefault();
      const f = collect(form);
      const body = { name: f.name, kind: f.kind, base_url: f.base_url, enabled: f.enabled, extra: f.extra || {}, keys: SUB_KINDS.includes(f.kind) ? [] : $$(".keys input", form).map((i) => i.value) };
      try { if (id) await api("PUT", `/api/providers/${id}`, body); else await api("POST", "/api/providers", body); toast("saved"); pageProviders(); } catch (e) { fail(e); }
    };
    $("[name=kind]", form).onchange = () => { if (!id) { const k = $("[name=kind]", form).value; $("[name=name]", form).value = kinds[k].label; } };
    if ($(".addkey", form)) $(".addkey", form).onclick = () => { const l = $(".keys", form); l.insertAdjacentHTML("beforeend", keyRow("", l.children.length)); wireKeys(form); };
    if ($(".keys", form)) wireKeys(form);
    if (!id) return;
    $(".del", form).onclick = async () => { if (!confirm("Delete this provider? Chains that use it skip it.")) return; await api("DELETE", `/api/providers/${id}`); pageProviders(); };
    $(".ls", form).onclick = async () => {
      const box = $(".models", form); box.textContent = "loading...";
      try { const ms = await api("GET", `/api/providers/${id}/models`); box.innerHTML = `<b>${ms.length} models:</b> <span class="mono">${ms.map(esc).join(", ")}</span>`; }
      catch (e) { box.innerHTML = `<span style="color:var(--bad)">${esc(e.message)}</span>`; }
    };
    $(".test", form).onclick = async () => {
      const model = prompt("Which model should answer the test?");
      if (!model) return;
      const box = $(".models", form); box.textContent = "testing every key...";
      try {
        const rs = await api("POST", `/api/providers/${id}/test`, { model });
        box.innerHTML = rs.map((r) => `<div>${r.ok ? '<span class="tag good">ok</span>' : '<span class="tag bad">failed</span>'} <span class="mono">${esc(r.key || "no key")}</span> ${r.ms} ms: ${esc(r.text)}</div>`).join("");
      } catch (e) { box.textContent = e.message; }
    };
  };
  const wireKeys = (form) => $$(".keys .rm", form).forEach((b) => b.onclick = () => { b.closest(".item").remove(); });
  render(ps);
  // Add provider: pick what kind first, then its card shows up, filled in for that kind
  const KIND_NOTES = { openai: "GPT models, with an API key", gemini: "Gemini models, with an API key", anthropic: "Claude models, with an API key",
    openrouter: "hundreds of models behind one key", ollama: "models running on your own machine", compatible: "anything that speaks the OpenAI API",
    claude_code: "your Claude subscription via the claude command. may break its terms and risk the account", codex: "your ChatGPT subscription via the codex command. may break its terms and risk the account" };
  const add = (kind) => {
    const pl = $("#pl");
    const html = card({ name: (kinds[kind] || {}).label || kind, kind, base_url: "", keys: [], enabled: true, extra: {} });
    if (pl) { pl.insertAdjacentHTML("afterbegin", html); wire(pl.firstElementChild); }
    else { $("#page").innerHTML = `<div class="grid g2" id="pl">${html}</div>`; wire($("#pl form")); }
    $("#pl form [name=name]").focus();
  };
  $("#addp").onclick = (e) => {
    e.stopPropagation();
    const open = $(".picker");
    if (open) { open.remove(); return; }
    $(".picker-wrap").insertAdjacentHTML("beforeend", `<div class="picker" role="menu">${Object.entries(kinds).map(([k, v]) =>
      `<button type="button" role="menuitem" data-kind="${esc(k)}">${logo(k)}<span><b>${esc(v.label)}</b><small>${esc(KIND_NOTES[k] || "")}</small></span></button>`).join("")}</div>`);
    $$(".picker [data-kind]").forEach((b) => b.onclick = () => { $(".picker").remove(); add(b.dataset.kind); });
  };
}
const keyRow = (k, i) => `<div class="item"><span class="n">${i + 1}</span><input class="secret" value="${esc(k)}" placeholder="key (empty for Ollama)" autocomplete="off"><button type="button" class="ghost rm" title="remove">${icon("x")}</button></div>`;

// ---- chains ----
async function pageChains() {
  topbar("Models", "A chain is a list of models, tried in order. If one fails (no credit, rate limit, offline), the next one answers.",
    `<button class="primary" id="addc">${icon("plus")}New chain</button>`);
  const [chains, ps] = await Promise.all([api("GET", "/api/chains"), api("GET", "/api/providers")]);
  if (!ps.length) { $("#page").innerHTML = `<div class="panel"><div class="empty">${icon("server")}Add a provider first.<br><br><a href="#/providers">Providers</a></div></div>`; return; }
  const pOpts = ps.map((p) => [p.id, p.name]);
  const kindOf = Object.fromEntries(ps.map((p) => [String(p.id), p.kind]));
  const modelCache = {};
  const step = (s, i) => `<div class="item step"><span class="n">${i + 1}</span>
    <span class="row" style="gap:8px"><span class="plogo">${logo(kindOf[String(s.provider || ps[0].id)])}</span><select class="sp">${pOpts.map(([v, l]) => `<option value="${v}" ${String(v) === String(s.provider) ? "selected" : ""}>${esc(l)}</option>`).join("")}</select></span>
    <span class="row" style="gap:8px"><select class="sm-pick"><option value="${esc(s.model)}">${esc(s.model || "loading models...")}</option></select>
    <input class="sm-model" value="${esc(s.model)}" placeholder="model name" hidden></span>
    <span class="row" style="gap:0"><button type="button" class="ghost up" title="up">${icon("arrowUp")}</button><button type="button" class="ghost down" title="down">${icon("arrowDown")}</button><button type="button" class="ghost rm" title="remove">${icon("x")}</button></span></div>`;
  const card = (c) => `<form class="panel" data-id="${c.id || ""}"><header><h2>${icon("layers")}${esc(c.name || "new chain")}</h2>${c === chains[0] ? '<span class="tag amber">default</span>' : ""}</header>
    <div class="body stack">
      <div class="grid g2">${field("Name", "name", c.name, { hint: "One word. People switch to it with the model command, like s!model fast." })}${field("Note", "note", c.note, { placeholder: "what it's for" })}</div>
      <label class="f"><span>Steps</span><small>Every key of step 1 is tried before step 2.</small></label>
      <div class="list-edit steps">${(c.steps.length ? c.steps : [{ provider: ps[0].id, model: "" }]).map(step).join("")}</div>
      <div><button type="button" class="sm adds">${icon("plus")}Add fallback</button></div>
    </div>
    <div class="row" style="padding:12px 18px;border-top:1px solid var(--line)"><button class="primary">${icon("check")}Save</button>${c.id ? `<button type="button" class="danger del" style="margin-left:auto">${icon("trash")}</button>` : ""}</div></form>`;
  $("#page").innerHTML = `<div class="stack" id="cl">${chains.map(card).join("")}</div><div id="dl"></div>` + (chains.length ? "" : `<div class="panel" id="noc"><div class="empty">${icon("layers")}No chains yet. Make one: the first chain is every bot's default.</div></div>`);
  // every model the provider says it has, in a dropdown. "Other" types a name in, for models it doesn't list.
  const loadModels = (pid) => {
    if (!modelCache[pid]) modelCache[pid] = api("GET", `/api/providers/${pid}/models`).catch(() => null);
    return modelCache[pid];
  };
  const OTHER = "__other__";
  const fillModels = async (it) => {
    const pid = $(".sp", it).value, pick = $(".sm-pick", it), input = $(".sm-model", it);
    const current = input.value.trim();
    pick.disabled = true;
    const list = await loadModels(pid);
    if ($(".sp", it).value !== pid) return;  // switched again while this one loaded
    pick.disabled = false;
    const names = list || [];
    const known = !current || names.includes(current);
    pick.innerHTML = (names.length ? "" : `<option value="">${list ? "this provider lists no models" : "couldn't list models"}</option>`)
      + names.map((m) => `<option value="${esc(m)}" ${m === current ? "selected" : ""}>${esc(m)}</option>`).join("")
      + `<option value="${OTHER}" ${known ? "" : "selected"}>other (type a name)</option>`;
    if (!current && names.length) input.value = names[0];
    input.hidden = known && names.length > 0;
  };
  const renumber = (form) => $$(".steps .item", form).forEach((it, i) => { $(".n", it).textContent = i + 1; });
  const wireSteps = (form) => $$(".steps .item", form).forEach((it) => {
    const sel = $(".sp", it);
    const pick = $(".sm-pick", it), input = $(".sm-model", it);
    sel.onchange = () => { $(".plogo", it).innerHTML = logo(kindOf[sel.value]); input.value = ""; fillModels(it); };
    pick.onchange = () => {
      if (pick.value === OTHER) { input.hidden = false; input.value = ""; input.focus(); } else { input.hidden = true; input.value = pick.value; }
    };
    fillModels(it);
    $(".rm", it).onclick = () => { it.remove(); renumber(form); };
    $(".up", it).onclick = () => { if (it.previousElementSibling) it.parentNode.insertBefore(it, it.previousElementSibling); renumber(form); };
    $(".down", it).onclick = () => { if (it.nextElementSibling) it.parentNode.insertBefore(it.nextElementSibling, it); renumber(form); };
  });
  const wire = (form) => {
    const id = form.dataset.id;
    wireSteps(form);
    $(".adds", form).onclick = () => { $(".steps", form).insertAdjacentHTML("beforeend", step({ provider: ps[0].id, model: "" }, $$(".steps .item", form).length)); wireSteps(form); };
    form.onsubmit = async (ev) => {
      ev.preventDefault();
      const f = collect(form);
      const body = { name: f.name, note: f.note, steps: $$(".steps .item", form).map((it) => ({ provider: Number($(".sp", it).value), model: $(".sm-model", it).value.trim() })) };
      try { if (id) await api("PUT", `/api/chains/${id}`, body); else await api("POST", "/api/chains", body); toast("saved"); pageChains(); } catch (e) { fail(e); }
    };
    if (id) $(".del", form).onclick = async () => { if (!confirm("Delete this chain? Bots that use it fall back to the default.")) return; await api("DELETE", `/api/chains/${id}`); pageChains(); };
  };
  $$("#cl form").forEach(wire);
  $("#addc").onclick = () => { $("#noc")?.remove(); $("#cl").insertAdjacentHTML("afterbegin", card({ name: "", note: "", steps: [] })); wire($("#cl form")); };
}

// ---- memories ----
async function pageMemories() {
  const list = await aiList();
  topbar("Memories", "What the AI remembers, shared by every bot that is it. Each AI has its own. People add them by telling it things, or with the remember command.", aiPicker(list));
  aiPickerWire();
  $("#page").innerHTML = `
    <div class="panel" style="margin-bottom:16px"><header><h2>${icon("plus")}Add a memory</h2></header>
      <form class="body grid" id="mf" style="grid-template-columns:240px 1fr auto;align-items:end">
        ${field("About", "scope", "global", { hint: "global, server:&lt;platform&gt;:&lt;id&gt;, or user:&lt;platform&gt;:&lt;id&gt;" })}
        ${field("Memory", "text", "", { placeholder: "the server's movie night is on fridays" })}
        <button class="primary">${icon("plus")}Add</button></form></div>
    <div class="panel"><header><div class="row" style="flex:1">
      <input id="mq" placeholder="search memories" style="max-width:320px"></div><span class="muted small" id="mcount"></span></header>
      <div class="body flush" id="ml"></div></div>`;
  const load = async () => {
    const q = new URLSearchParams({ q: $("#mq").value, ai: AIKEY });
    const rows = await api("GET", `/api/memories?${q}`);
    $("#mcount").textContent = `${rows.length} shown`;
    $("#ml").innerHTML = rows.length ? `<table><thead><tr><th>Memory</th><th>About</th><th>Updated</th><th></th></tr></thead><tbody>${rows.map((m) => `
      <tr data-id="${m.id}"><td style="width:50%"><div class="mt">${esc(m.text)}</div></td>
      <td class="mono small">${esc(m.scope)}${m.subject ? `<div class="muted">${esc(m.subject)}</div>` : ""}</td>
<td class="small muted">${ago(m.updated)}<div>${esc(m.source)}</div></td>
      <td style="white-space:nowrap;text-align:right"><button class="ghost ed" title="edit">${icon("pencil")}</button><button class="ghost rm" title="delete">${icon("trash")}</button></td></tr>`).join("")}</tbody></table>`
      : `<div class="empty">${icon("brain")}Nothing remembered yet.</div>`;
    $$("#ml tr[data-id]").forEach((tr) => {
      const id = tr.dataset.id;
      $(".rm", tr).onclick = async () => { await api("DELETE", `/api/memories/${id}`); tr.remove(); };
      $(".ed", tr).onclick = async () => {
        const cell = $(".mt", tr);
        const text = prompt("Edit memory", cell.textContent);
        if (text == null) return;
        await api("PUT", `/api/memories/${id}`, { text }); cell.textContent = text; toast("saved");
      };
    });
  };
  let deb;
  $("#mq").oninput = () => { clearTimeout(deb); deb = setTimeout(load, 250); };
  $("#mf").onsubmit = async (ev) => { ev.preventDefault(); try { await api("POST", "/api/memories", { ...collect(ev.target), ai: AIKEY }); ev.target.text.value = ""; toast("remembered"); load(); } catch (e) { fail(e); } };
  load();
}

// ---- reports ----
async function pageReports(tab) {
  topbar("Reports", "People the AI flagged: dodging blocks, injecting instructions, fishing for private info. Blocked people get no answers on any bot, until you unblock them here.");
  const tabs = `<div class="tabs">${[["open", "Open", "flag"], ["all", "All", "scroll"], ["blocked", "Blocked", "ban"]].map(([k, l, i]) => `<a href="#/reports/${k}" class="${tab === k ? "on" : ""}">${icon(i)}${l}</a>`).join("")}</div>`;
  const d = await api("GET", `/api/reports?status=${tab === "all" ? "all" : "open"}`);
  const where = (r) => `${platformTag(r.platform)} <span class="mono small muted">${esc(r.scope)}</span>`;
  let body;
  if (tab === "blocked") {
    body = d.blocked.length ? `<table><thead><tr><th>Person</th><th>Why</th><th>Since</th><th></th></tr></thead><tbody>${d.blocked.map((b) => `
      <tr data-p="${esc(b.platform)}" data-u="${esc(b.user_id)}"><td>${platformTag(b.platform)} <b>${esc(b.user_name || "?")}</b><div class="mono small muted">${esc(b.user_id)}</div></td>
      <td class="small">${esc(b.reason)}</td><td class="small muted">${ago(b.ts)}</td>
      <td style="text-align:right"><button class="ghost unb">${icon("check")}Unblock</button></td></tr>`).join("")}</tbody></table>`
      : `<div class="empty">${icon("ban")}Nobody is blocked.</div>`;
  } else {
    body = d.reports.length ? `<table><thead><tr><th>Person</th><th>What they said</th><th>Reason</th><th></th></tr></thead><tbody>${d.reports.map((r) => `
      <tr data-id="${r.id}"><td style="white-space:nowrap"><b>${esc(r.user_name || "?")}</b><div class="mono small muted">${esc(r.user_id)}</div>${where(r)}<div class="small muted">${ago(r.ts)}${r.status !== "open" ? ` · ${esc(r.status)}` : ""}</div></td>
      <td style="width:45%"><div class="mt" style="white-space:pre-wrap;max-height:220px;overflow:auto">${esc(r.message)}</div></td>
      <td class="small">${esc(r.reason)}</td>
      <td style="white-space:nowrap;text-align:right">${r.status === "open"
        ? `<button class="danger blk">${icon("ban")}Block</button><button class="ghost dis">${icon("x")}Dismiss</button>`
        : `<button class="ghost reo">${icon("flag")}Reopen</button>`}</td></tr>`).join("")}</tbody></table>`
      : `<div class="empty">${icon("flag")}${tab === "open" ? "No open reports." : "No reports yet."}</div>`;
  }
  $("#page").innerHTML = tabs + `<div class="panel"><div class="body flush">${body}</div></div>`;
  const act = (id, action, msg) => async () => { try { await api("PUT", `/api/reports/${id}`, { action }); toast(msg); route(); } catch (e) { fail(e); } };
  $$("#page tr[data-id]").forEach((tr) => {
    const id = tr.dataset.id;
    const b = $(".blk", tr), x = $(".dis", tr), o = $(".reo", tr);
    if (b) b.onclick = act(id, "block", "blocked: the AI won't answer them anymore");
    if (x) x.onclick = act(id, "dismiss", "dismissed");
    if (o) o.onclick = act(id, "reopen", "reopened");
  });
  $$("#page tr[data-u]").forEach((tr) => {
    $(".unb", tr).onclick = async () => { try { await api("POST", "/api/blocked/remove", { platform: tr.dataset.p, user_id: tr.dataset.u }); toast("unblocked"); route(); } catch (e) { fail(e); } };
  });
}

// ---- logs ----
const logLine = (l) => `<div class="l ${esc(l.level)}"><span class="muted">${clock(l.ts)}</span><span class="lv">${esc(l.level)}</span><span class="src" title="${esc(l.source)}">${esc(l.source.replace(/^sibyl\./, ""))}</span><span class="msg">${esc(l.message)}</span></div>`;
// ---- activity: what it's doing right now (even with show-its-work off) and its sandboxes ----
const dur = (s) => { s = Math.max(0, Math.round(s)); return s < 60 ? `${s}s` : s < 3600 ? `${Math.floor(s / 60)}m ${s % 60}s` : `${Math.floor(s / 3600)}h ${Math.floor(s % 3600 / 60)}m`; };
const KIND_NAMES = { reply: "reply", schedule: "scheduled task", free_will: "free will", voice_chime: "chiming in (voice)", voice_idle: "voice idle check" };
async function pageActivity() {
  topbar("Activity", "What it's doing right now, and its sandboxes. Updates on its own.", "");
  $("#page").innerHTML = `<div id="act"></div>`;
  const stepRow = (s, now) => `<div class="act-step ${s.state}">${s.state === "running" ? icon("spin") : s.state === "failed" ? icon("x") : icon("check")}
      <span class="${s.state === "running" ? "" : "muted"}">${esc(s.label)}</span>
      <span class="muted small mono">${dur((s.ended || now) - s.started)}</span></div>`;
  const job = (j, now) => `<div class="panel act-job"><header><h2>${icon(j.computer ? "cpu" : "sparkles")}${esc(j.bot || j.bot_name)}
        <span class="tag ${j.phase === "working" ? "amber" : "good"}">${esc(j.phase)}${j.round > 1 ? ` · round ${j.round}` : ""}</span>
        ${j.computer ? '<span class="tag">computer on</span>' : ""}</h2>
        <div class="row" style="gap:10px"><span class="muted small mono">${dur(now - j.started)}</span>
        ${j.stopping ? "" : `<button class="danger small" data-job="${j.id}">${icon("x")}Stop</button>`}</div></header>
      <div class="body"><div class="muted small">${esc(KIND_NAMES[j.kind] || j.kind)} in <span class="mono">${esc(j.scope)}</span>${j.who ? ` for <b>${esc(j.who)}</b>` : ""}</div>
        ${j.text ? `<div class="act-text">${esc(j.text)}</div>` : ""}
        <div class="small" style="margin:6px 0">${icon("layers")}<span class="mono">${esc(j.model || (j.chain ? `chain ${j.chain}` : "picking a model"))}</span></div>
        ${j.steps.length ? `<div class="act-steps">${j.steps.map((s) => stepRow(s, now)).join("")}</div>` : `<div class="muted small">no tools used yet</div>`}</div></div>`;
  const draw = async () => {
    const a = await api("GET", "/api/activity");
    const now = a.now, sb = a.sandbox;
    $("#act").innerHTML = `
      <h3 class="act-h">${icon("activity")}Working on now</h3>
      ${a.live.length ? a.live.map((j) => job(j, now)).join("") : `<div class="panel"><div class="empty">${icon("check")}Idle. Nothing being worked on right now.</div></div>`}
      <div class="panel" style="margin-top:16px"><header><h2>${icon("box")}Sandboxes <span class="muted small">${sb.live.length} of ${sb.max} running</span></h2>
          <span class="muted small">${sb.isolated_at ? `isolation checked ${ago(sb.isolated_at)}` : "isolation not checked yet"} · idle ones stop after ${sb.idle_minutes}m, all after ${sb.max_hours}h</span></header>
        <div class="body flush">${sb.live.length ? `<table><thead><tr><th>Chat</th><th>Container</th><th>Status</th><th>Up</th><th>Last used</th><th>Repos / sites</th><th></th></tr></thead><tbody>${sb.live.map((s) => `
          <tr><td class="mono small">${esc(s.scope)}</td><td class="mono small">${esc(s.name)}</td>
            <td>${s.busy ? '<span class="tag amber">running a command</span>' : '<span class="tag good">idle</span>'}</td>
            <td class="mono small">${dur(now - s.born)}</td><td class="small">${ago(s.used)}</td>
            <td class="small">${[...s.repos, ...s.sites].map((x) => `<span class="mono">${esc(x)}</span>`).join("<br>") || '<span class="muted">none</span>'}</td>
            <td style="text-align:right"><button class="danger small" data-stop="${esc(s.scope)}">${icon("x")}Stop</button></td></tr>`).join("")}</tbody></table>`
          : `<div class="empty">${icon("box")}No sandboxes running.</div>`}</div></div>
      <div class="panel" style="margin-top:16px"><header><h2>${icon("scroll")}Recently finished</h2></header>
        <div class="body flush">${a.recent.length ? `<table><thead><tr><th>When</th><th>Bot</th><th>What</th><th>Model</th><th>Tools</th><th>Took</th></tr></thead><tbody>${a.recent.map((j) => `
          <tr><td class="small">${ago(j.ended)}</td><td><b>${esc(j.bot || j.bot_name)}</b></td>
            <td class="small">${esc(KIND_NAMES[j.kind] || j.kind)}${j.who ? ` for ${esc(j.who)}` : ""}<div class="muted small mono">${esc(j.scope)}</div>${j.failed ? `<div class="small" style="color:var(--bad)">${esc(j.error || "failed")}</div>` : ""}</td>
            <td class="mono small">${esc(j.model || "-")}</td>
            <td class="small">${j.steps.length ? j.steps.map((s) => `<div class="${s.state === "failed" ? "" : "muted"}" ${s.state === "failed" ? 'style="color:var(--bad)"' : ""}>${esc(s.label)}</div>`).join("") : '<span class="muted">none</span>'}</td>
            <td class="mono small">${dur(j.ended - j.started)}</td></tr>`).join("")}</tbody></table>`
          : `<div class="empty">${icon("scroll")}Nothing finished since Sibyl started.</div>`}</div></div>`;
  };
  $("#page").onclick = async (e) => {
    const s = e.target.closest("[data-job]");
    if (s) {
      if (!confirm("Stop this answer? He'll just say he stopped, and anything it already did stays done.")) return;
      try { await api("POST", "/api/activity/stop", { id: Number(s.dataset.job) }); toast("stopped"); } catch (err) { toast(err.message, true); }
      return draw().catch(() => {});
    }
    const b = e.target.closest("[data-stop]");
    if (!b || !confirm(`Stop the sandbox for ${b.dataset.stop}? Anything in it is lost.`)) return;
    try { await api("POST", "/api/activity/sandbox/stop", { scope: b.dataset.stop }); toast("sandbox stopped"); } catch (err) { toast(err.message, true); }
    draw().catch(() => {});
  };
  await draw();
  timers.push(setInterval(() => draw().catch(() => {}), 1500));
}

async function pageLogs() {
  topbar("Logs", "Live. New lines show up on their own.", `<button id="pause">${icon("pause")}Pause</button>`);
  const bots = await api("GET", "/api/bots");
  $("#page").innerHTML = `<div class="panel"><header><div class="row" style="flex:1">
      <select id="lbot" style="width:180px"><option value="">every bot</option>${bots.map((b) => `<option value="${b.id}">${esc(b.name)}</option>`).join("")}</select>
      <select id="llv" style="width:140px"><option value="">every level</option><option>info</option><option>warning</option><option>error</option></select>
      <input id="lq" placeholder="filter" style="max-width:280px"></div></header>
    <div class="logs" id="logs"></div></div>`;
  let last = 0, paused = false;
  const box = $("#logs");
  const pull = async (reset) => {
    if (paused && !reset) return;
    if (reset) { last = 0; box.innerHTML = ""; }
    const q = new URLSearchParams({ after: last, bot: $("#lbot").value, level: $("#llv").value, q: $("#lq").value, limit: reset ? 400 : 200 });
    const rows = await api("GET", `/api/logs?${q}`);
    if (!rows.length) { if (reset) box.innerHTML = `<div class="empty">${icon("scroll")}No log lines.</div>`; return; }
    if (box.querySelector(".empty")) box.innerHTML = "";
    const stick = box.scrollTop + box.clientHeight >= box.scrollHeight - 30;
    box.insertAdjacentHTML("beforeend", rows.map(logLine).join(""));
    last = rows[rows.length - 1].id;
    while (box.children.length > 2000) box.firstChild.remove();
    if (stick || reset) box.scrollTop = box.scrollHeight;
  };
  let deb;
  ["#lbot", "#llv"].forEach((s) => $(s).onchange = () => pull(true));
  $("#lq").oninput = () => { clearTimeout(deb); deb = setTimeout(() => pull(true), 300); };
  $("#pause").onclick = (e) => { paused = !paused; e.currentTarget.innerHTML = paused ? `${icon("play")}Resume` : `${icon("pause")}Pause`; };
  await pull(true);
  timers.push(setInterval(() => pull(false).catch(() => {}), 2000));
}

// ---- settings ----
async function pageSettings() {
  topbar("Settings", "Things every bot shares.");
  const s = await api("GET", "/api/settings");
  const secret = (label, name, hint) => field(label, name, s[name], { type: "password", secret: true, hint: (s[name] === KEEP ? "Saved. Leave as it is to keep it. " : "") + hint });
  $("#page").innerHTML = `<form id="sf" class="stack">
    <fieldset><legend>${icon("image")}GIFs</legend><div class="grid g2">
      ${secret("Ember bot token for GIFs", "gifs.ember_token", "Lets Discord and Fluxer bots use the Ember GIF picker: your saved GIFs and Ember's search. Ember bots use their own token.")}
      ${field("Ember API", "gifs.ember_api", s["gifs.ember_api"])}
      ${secret("Klipy API key", "gifs.klipy_key", "GIF search straight from Klipy, when there's no Ember token or Ember finds nothing.")}
    </div></fieldset>
    <fieldset><legend>${icon("globe")}Web search</legend><div class="grid g2">
      ${field("SearXNG URL", "web.search_url", s["web.search_url"], { placeholder: "https://searx.example.com", hint: "Your own SearXNG with the JSON format on. Empty: DuckDuckGo." })}
    </div></fieldset>
    <fieldset><legend>${icon("mail")}Email</legend><div class="grid g3">
      ${field("SMTP server", "email.host", s["email.host"], { placeholder: "smtp.example.com" })}
      ${field("Port", "email.port", s["email.port"], { type: "number" })}
      ${field("Security", "email.security", s["email.security"], { type: "select", options: [["starttls", "STARTTLS"], ["ssl", "SSL/TLS"], ["none", "None"]] })}
      ${field("Username", "email.username", s["email.username"])}
      ${secret("Password", "email.password", "")}
      ${field("From address", "email.from", s["email.from"], { placeholder: "Sibyl <bot@example.com>" })}
      ${field("Allowed recipients", "email.allowed", s["email.allowed"], { placeholder: "anyone", hint: "Addresses or @domains, comma separated. Empty: anyone." })}
      <div>${toggle("Owner only", "email.owner_only", s["email.owner_only"], "Only a bot's owner can make it send email.")}</div>
      ${field("IMAP server (reading)", "email.imap_host", s["email.imap_host"], { placeholder: "imap.example.com", hint: "For Read email. Uses the same username and password. Empty: reading is off." })}
      ${field("IMAP port", "email.imap_port", s["email.imap_port"], { type: "number", hint: "993 = SSL, 143 = STARTTLS" })}
      ${field("Folder", "email.imap_folder", s["email.imap_folder"], { placeholder: "INBOX" })}
      <div>${toggle("Only the owner can have it read mail", "email.read_owner_only", s["email.read_owner_only"], "Leave this on: otherwise anyone who can talk to the bot can ask it to read your email.")}</div>
      <div class="row" style="align-items:end"><input id="tto" data-nodirty placeholder="test@example.com" style="flex:1"><button type="button" id="tmail">${icon("send")}Send test</button></div>
    </div></fieldset>
    <fieldset><legend>${icon("server")}Computer: sandbox and hosting</legend><div class="grid g3">
      ${field("Sandbox image", "computer.image", s["computer.image"], { hint: "Built from computer/Dockerfile. Containers run on the sibyl-sandbox network (deploy/sandbox-net.sh)." })}
      ${field("Hosting domain", "computer.host_domain", s["computer.host_domain"], { placeholder: "sites.example.com", hint: "Hosted things get name-abc123.<this domain>, needing a wildcard DNS record to the static host port. Empty: hosting is off." })}
      ${field("Hosting addresses", "computer.host_style", s["computer.host_style"], { type: "select", options: [["subdomain", "name.<domain> (wildcard DNS)"], ["path", "<domain>/name/ (one hostname)"]], hint: "Path form needs only one DNS record and works with Cloudflare's free certificate." })}
      ${field("Hosting scheme", "computer.host_scheme", s["computer.host_scheme"], { type: "select", options: [["https", "https"], ["http", "http"]] })}
      ${field("Command time limit (s)", "computer.command_seconds", s["computer.command_seconds"], { type: "number", min: 5, max: 600 })}
      ${field("Idle until removed (min)", "computer.idle_minutes", s["computer.idle_minutes"], { type: "number", min: 1 })}
      ${field("Hosted sites kept (days)", "computer.site_days", s["computer.site_days"], { type: "number", min: 1 })}
      ${field("Memory per sandbox", "computer.memory", s["computer.memory"], { placeholder: "1g" })}
      ${field("CPUs per sandbox", "computer.cpus", s["computer.cpus"], { placeholder: "1.0" })}
      ${field("Disk per sandbox (MB)", "computer.disk_mb", s["computer.disk_mb"], { type: "number", min: 64 })}
    </div></fieldset>
    <fieldset><legend>${icon("git")}Computer: GitHub</legend><div class="grid g2">
      ${secret("GitHub token", "computer.github_token", "A fine-grained token for the account it opens pull requests with (contents and pull requests write). It stays in Sibyl: it is never put into a sandbox.")}
      ${field("Repos it may open PRs on", "computer.github_allowed", s["computer.github_allowed"], { placeholder: "owner, owner/*, owner/repo", hint: "Comma separated. Empty: any repo the token can reach." })}
    </div></fieldset>
    <fieldset><legend>${icon("shield")}Privacy</legend><div class="stack">
      ${field("Never show", "privacy.redact", s["privacy.redact"], { type: "textarea", rows: 3, placeholder: "your street address, your real name...", hint: "One per line. Anything here, and this machine's own public IP (found by itself), is swapped for [content blocked by sandbox] in everything its tools bring back and everything it says." })}
    </div></fieldset>
    <fieldset><legend>${icon("git")}Computer: its own git account</legend><div class="grid g2">
      ${field("Server", "forge.url", s["forge.url"], { placeholder: "https://git.example.com", hint: "A Forgejo or Gitea server. Its own repos go there ([push]), and it opens pull requests there, forking when it can't push." })}
      ${field("Username", "forge.user", s["forge.user"], { placeholder: "jarvis" })}
      ${secret("Access token", "forge.token", "A token of that account with repository write (and user, for making repos). It stays in Sibyl: it is never put into a sandbox.")}
      ${field("Repos it may open PRs on", "forge.allowed", s["forge.allowed"], { placeholder: "owner, owner/*, owner/repo", hint: "Comma separated. Empty: any repo it can see." })}
    </div></fieldset>
    <fieldset><legend>${icon("download")}Updates</legend><div class="grid g3">
      <div>${toggle("Check for updates", "updates.check", s["updates.check"], "Asks GitHub for the newest commit. Each bot DMs its owner once per new version.")}</div>
      ${field("Every (hours)", "updates.interval_hours", s["updates.interval_hours"], { type: "number", min: 1 })}
      ${field("Branch", "updates.branch", s["updates.branch"])}
    </div></fieldset>
    <fieldset><legend>${icon("mic")}Voice (Ember)</legend><div class="grid g2">
      ${field("Speech-to-text server", "voice.transcribe_url", s["voice.transcribe_url"], { placeholder: "http://192.168.1.x:8000", hint: "A faster-whisper server with POST /transcribe. Empty: it only talks in voice, never listens. Speech stays in memory, only what's said to it (its name) is kept." })}
      ${field("Leaves after alone (s)", "voice.alone_seconds", s["voice.alone_seconds"], { type: "number", min: 10 })}
      ${field("Node binary", "voice.node", s["voice.node"], { placeholder: "/opt/node/bin/node", hint: "Empty: /opt/node/bin/node, else node on the PATH." })}
    </div></fieldset>
    <fieldset><legend>${icon("scroll")}Keeping data</legend><div class="grid g3">
      ${field("Logs (days)", "logs.keep_days", s["logs.keep_days"], { type: "number", min: 1 })}
      ${field("Chat history (days)", "history.keep_days", s["history.keep_days"], { type: "number", min: 1 })}
    </div></fieldset>
    <div class="row end"><button class="primary">${icon("check")}Save settings</button></div>
  </form>
  ${LOCAL ? `<form id="rm" class="panel" style="margin-top:16px"><header><h2>${icon("shield")}Remote access</h2><span id="rmstate"></span></header><div class="body stack">
    <div class="hint">This web UI only answers your local network. Anything through a Cloudflare tunnel, reverse proxy or forwarded port gets refused,
      not even the page loads. To use it from outside, set a remote username and password here (only possible from the local network).
      Remote sign-ins last 2 days and get locked out after 5 wrong tries.</div>
    <div class="grid g3" style="align-items:end">${field("Username", "username", "")}${field("Password", "password", "", { type: "password", hint: "At least 12 characters, not the admin password." })}
      <div class="row"><button>${icon("check")}Turn on / change</button><button type="button" class="danger" id="rmoff">${icon("x")}Turn off</button></div></div></div></form>` : ""}
  ${LOCAL ? `<form id="pw" class="panel" style="margin-top:16px"><header><h2>${icon("key")}Admin password</h2></header><div class="body grid g3" style="align-items:end">
    ${field("Current", "current", "", { type: "password" })}${field("New", "new", "", { type: "password" })}<button>${icon("check")}Change password</button></div></form>` : `<div class="panel" style="margin-top:16px"><div class="body muted">${icon("shield")} You're signed in remotely. The admin password and remote access can only be changed from the local network.</div></div>`}
  <div class="panel" style="margin-top:16px"><header><h2>${icon("sparkles")}Credits</h2></header><div class="body"><pre class="mono small" style="margin:0;white-space:pre-wrap">${esc(META.credits)}</pre></div></div>`;
  $("#sf").onsubmit = async (ev) => { ev.preventDefault(); try { const r = await api("PUT", "/api/settings", collect(ev.target)); toast(r.note || "saved"); } catch (e) { fail(e); } };
  // the test uses what's in the form, so it saves first
  $("#tmail").onclick = async () => {
    const b = $("#tmail"); b.disabled = true;
    try { await api("PUT", "/api/settings", collect($("#sf"))); markSaved($("#sf")); await api("POST", "/api/email/test", { to: $("#tto").value }); toast("saved, and the test email is sent"); }
    catch (e) { fail(e); } finally { b.disabled = false; }
  };
  // each security setting has its usual port; picking one fills it in
  $("[name='email.security']").onchange = (e) => { const p = { ssl: 465, starttls: 587, none: 25 }[e.target.value]; if (p) $("[name='email.port']").value = p; };
  if (!LOCAL) return;
  const rmState = async () => { const r = await api("GET", "/api/remote"); $("#rmstate").innerHTML = r.enabled ? `<span class="tag amber">on for ${esc(r.username)}</span>` : '<span class="tag good">off: local only</span>'; $("#rm [name=username]").value = r.username; };
  rmState();
  $("#rm").onsubmit = async (ev) => { ev.preventDefault(); try { await api("PUT", "/api/remote", collect(ev.target)); ev.target.password.value = ""; toast("remote access is on"); rmState(); } catch (e) { fail(e); } };
  $("#rmoff").onclick = async () => { if (!confirm("Turn remote access off? Remote sessions stop working at once.")) return; await api("DELETE", "/api/remote"); toast("local only again"); rmState(); };
  $("#pw").onsubmit = async (ev) => { ev.preventDefault(); try { await api("POST", "/api/password", collect(ev.target)); toast("password changed"); ev.target.reset(); } catch (e) { fail(e); } };
}

boot();
