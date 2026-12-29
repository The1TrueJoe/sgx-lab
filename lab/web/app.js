"use strict";
const $ = (s, r = document) => r.querySelector(s);
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
const TABS = ["boards", "usage", "jobs", "term", "keys"];
let boardsData = [], usageData = null, selDay = null, timer = null, term = null;

async function api(path, opt = {}) {
  const o = {credentials: "same-origin", ...opt};
  if (opt.body !== undefined) { o.method = o.method || "POST"; o.headers = {"Content-Type": "application/json"}; o.body = JSON.stringify(opt.body); }
  const r = await fetch(path, o);
  const d = await r.json().catch(() => ({}));
  if (r.status === 401 && path !== "/api/login") { showLogin(); throw new Error("login needed"); }
  if (!r.ok) throw new Error(d.error || r.statusText);
  return d;
}
function toast(msg) { const t = $("#toast"); t.textContent = msg; t.hidden = false; clearTimeout(toast.t); toast.t = setTimeout(() => t.hidden = true, 4000); }
function ask(msg, yes = "OK") { $("#dlgmsg").textContent = msg; $("#dlgyes").textContent = yes; const d = $("#dlg"); d.showModal();
  return new Promise(res => d.addEventListener("close", () => res(d.returnValue === "yes"), {once: true})); }
const fmtT = ts => ts ? new Date(ts * 1000).toISOString().slice(5, 16).replace("T", " ") : "";
const ago = ts => { if (!ts) return "never"; const s = Date.now() / 1000 - ts; return s < 90 ? "just now" : s < 5400 ? Math.round(s / 60) + " min ago" : s < 172800 ? Math.round(s / 3600) + " h ago" : Math.round(s / 86400) + " d ago"; };
const dur = s => s == null ? "" : s < 90 ? Math.round(s) + " s" : s < 5400 ? Math.round(s / 60) + " min" : (s / 3600).toFixed(1) + " h";
const pill = s => `<span class="pill ${esc(s)}">${esc(s)}</span>`;

// login
function showLogin() { stop(); $("#app").hidden = true; $("#login").hidden = false; }
$("#loginform").addEventListener("submit", async e => {
  e.preventDefault();
  const f = e.target;
  try { await api("/api/login", {body: {user: f.user.value, password: f.password.value}}); f.password.value = ""; $("#loginerr").textContent = ""; start(); }
  catch (x) { $("#loginerr").textContent = x.message; }
});
$("#logout").onclick = async () => { await api("/api/logout", {body: {}}).catch(() => {}); showLogin(); };

// routing
function tab() { return TABS.includes(location.hash.slice(1).split("/")[0]) ? location.hash.slice(1).split("/")[0] : "boards"; }
function route() {
  const t = tab();
  document.querySelectorAll("section").forEach(s => s.classList.toggle("on", s.id === "tab-" + t));
  document.querySelectorAll("nav a").forEach(a => a.classList.toggle("on", a.dataset.tab === t));
  refresh();
}
window.addEventListener("hashchange", route);
async function start() {
  try { const s = await api("/api/session"); $("#who").textContent = s.user; $("#banner").hidden = !s.warning; $("#banner").textContent = s.warning || ""; } catch { return; }
  $("#login").hidden = true; $("#app").hidden = false;
  await loadBoards(); route();
  clearInterval(timer); timer = setInterval(() => { if (!document.hidden) refresh(); }, 10000);
}
function stop() { clearInterval(timer); }
async function refresh() {
  try {
    const t = tab();
    if (t === "boards") await loadBoards();
    else if (t === "usage") await loadUsage();
    else if (t === "jobs") await loadJobs();
    else if (t === "term") fillTargets();
    else if (t === "keys" && !refresh.keysOpen) await loadKeys();
  } catch (e) { if (e.message !== "login needed") toast(e.message); }
}

// boards
async function loadBoards() {
  boardsData = await api("/api/boards");
  $("#cards").innerHTML = boardsData.map(b => {
    const l = b.lease, j = b.job;
    const holder = l ? `${esc(l.holder)}${l.expires_in_min != null ? ` <span class="dim">(${l.expires_in_min} min left)</span>` : ""}` : "none";
    const job = j ? `#${j.id} ${esc(j.type)}${j.pr ? " PR " + j.pr : ""}<br><span class="dim">${esc(j.phase || j.status)}</span>` : "none";
    return `<div class="card ${esc(b.status)}">
      <div class="photo">${b.photo ? `<img src="/photos/${encodeURIComponent(b.photo)}" alt="${esc(b.name)}" loading="lazy">` : esc(b.soc)}</div>
      <div class="body"><div class="top"><span class="name">${esc(b.name)}</span>${pill(b.status)}</div>
      <div class="kv"><span>Core</span><span>${esc(b.core)}</span><span>SoC</span><span>${esc(b.soc)}</span>
        <span>Lease</span><span>${holder}</span><span>Job</span><span>${job}</span>
        <span>Last boot</span><span>${b.last_boot ? `${ago(b.last_boot.ts)} <span class="dim">job ${b.last_boot.job || ""}</span>` : "no job boot yet"}</span>
        ${b.emmc_life ? `<span>eMMC life</span><span>${esc(b.emmc_life)}</span>` : ""}
        ${b.written.length ? `<span>Written</span><span>${b.written.map(w => `job ${w.job}: ${(w.bytes / 1048576).toFixed(1)} MB`).join("<br>")}</span>` : ""}
        ${b.waiting ? `<span>In line</span><span>${b.waiting}</span>` : ""}
        ${b.note ? `<span>Note</span><span class="err">${esc(b.note)}</span>` : ""}</div>
      <div class="row"><button data-term="${esc(b.name)}">Terminal</button></div></div></div>`;
  }).join("");
  document.querySelectorAll("[data-term]").forEach(b => b.onclick = () => { location.hash = "#term/" + b.dataset.term; });
}

// usage
async function loadUsage() {
  usageData = await api("/api/usage?days=" + $("#udays").value);
  if (selDay == null || selDay >= usageData.days.length) selDay = usageData.days.length - 1;
  drawUsage();
}
$("#udays").onchange = () => { selDay = null; loadUsage(); };
function drawUsage() {
  const u = usageData, names = Object.keys(u.boards);
  $("#ustats").innerHTML = `<table><tr><th>Board</th><th class="num">Busy today</th><th class="num">Busy 7 d</th><th class="num">Busy ${u.days.length} d</th>
    <th class="num">Jobs/day 7 d</th><th class="num">Jobs/day ${u.days.length} d</th><th class="num">Queue wait 7 d</th><th class="num">Queue wait ${u.days.length} d</th></tr>` +
    names.map(n => { const s = u.boards[n].stats;
      return `<tr><td>${esc(n)}</td><td class="num">${s.busy_today_pct}%</td><td class="num">${s.busy_7d_pct}%</td><td class="num">${s.busy_window_pct}%</td>
      <td class="num">${s.jobs_per_day_7d}</td><td class="num">${s.jobs_per_day_window}</td><td class="num">${s.mean_wait_7d_s == null ? "n/a" : dur(s.mean_wait_7d_s)}</td>
      <td class="num">${s.mean_wait_window_s == null ? "n/a" : dur(s.mean_wait_window_s)}</td></tr>`; }).join("") + "</table>";
  $("#ucharts").innerHTML = names.map(n => {
    const cols = u.boards[n].daily.map((d, i) => {
      const f = x => (100 * x / 86400).toFixed(2) + "%";
      const tip = `${u.days[i]}: busy ${d.busy_pct}% (jobs ${dur(d.jobs)}, leases ${dur(d.leases)}), ${d.n_jobs} jobs${d.wait == null ? "" : ", mean wait " + dur(d.wait)}`;
      return `<div class="col${i === selDay ? " sel" : ""}" data-i="${i}" title="${esc(tip)}"><div class="j" style="height:${f(d.jobs)}"></div><div class="l" style="height:${f(d.leases)}"></div>
        <div class="i" style="height:${f(d.idle)}"></div><div class="fut"></div></div>`; }).join("");
    const lab = u.days.map(d => `<span>${d.slice(8)}</span>`).join("");
    return `<div class="chart"><h4>${esc(n)}</h4><div class="cols">${cols}</div><div class="labels">${lab}</div></div>`;
  }).join("");
  document.querySelectorAll(".col").forEach(c => c.onclick = () => { selDay = +c.dataset.i; drawUsage(); });
  const d0 = u.t0 + selDay * 86400;
  $("#dayhead").textContent = "Timeline " + u.days[selDay] + " (UTC)";
  $("#daystrips").innerHTML = names.map(n => {
    const bars = u.boards[n].segments.filter(s => s.end > d0 && s.start < d0 + 86400).map(s => {
      const a = Math.max(s.start, d0), z = Math.min(s.end, d0 + 86400);
      return `<b class="${s.kind}" style="left:${(100 * (a - d0) / 86400).toFixed(2)}%;width:${(100 * (z - a) / 86400).toFixed(2)}%" title="${esc(s.label)}: ${fmtT(s.start)} to ${fmtT(s.end)} (${dur(s.end - s.start)})"></b>`; }).join("");
    return `<div>${esc(n)}</div><div class="strip">${bars}</div>`; }).join("") +
    `<div class="hours"><span>00</span><span>06</span><span>12</span><span>18</span><span>24</span></div>`;
}

// jobs
async function loadJobs() {
  const d = await api("/api/jobs");
  const row = (j, act) => `<tr class="click" data-id="${j.id}"><td>${j.id}</td><td>${esc(j.type)}</td><td>${esc(j.box || j.core)}</td><td>${pill(j.status)}</td>
    <td>${esc(j.phase || "")}</td><td>${j.pr_url ? `<a href="${esc(j.pr_url)}" target="_blank" rel="noopener">#${j.pr}</a> <span class="dim">${esc(j.sha)}</span>` : ""}</td>
    <td>${j.verdict ? pill(j.verdict) : ""}${j.perf ? ` <span class="dim">perf ${esc(j.perf)}</span>` : ""}</td><td>${fmtT(j.created)}</td>
    <td class="num">${j.started ? dur((j.finished || Date.now() / 1000) - j.started) : ""}</td>
    <td>${act ? `<button class="danger" data-cancel="${j.id}">Cancel</button>` : ""}</td></tr>`;
  const head = "<tr><th>#</th><th>Type</th><th>Board</th><th>Status</th><th>Phase</th><th>PR</th><th>Verdict</th><th>Queued (UTC)</th><th class='num'>Run</th><th></th></tr>";
  $("#jobtables").innerHTML = `<h3>Queued and running (${d.active.length})</h3><table>${head}${d.active.map(j => row(j, true)).join("") || "<tr><td colspan=10 class=dim>none</td></tr>"}</table>
    <h3>Recent</h3><table>${head}${d.recent.map(j => row(j, false)).join("")}</table>`;
  document.querySelectorAll("[data-cancel]").forEach(b => b.onclick = async e => {
    e.stopPropagation();
    if (!await ask(`Cancel job ${b.dataset.cancel}?`, "Cancel job")) return;
    try { const r = await api(`/api/jobs/${b.dataset.cancel}/cancel`, {body: {}}); toast(`job ${r.job}: ${r.status || r.note}`); loadJobs(); } catch (x) { toast(x.message); }
  });
  document.querySelectorAll("tr.click").forEach(tr => tr.onclick = async () => {
    const nx = tr.nextElementSibling;
    if (nx && nx.classList.contains("detail")) { nx.remove(); return; }
    const j = await api("/api/jobs/" + tr.dataset.id);
    const x = document.createElement("tr"); x.className = "detail";
    x.innerHTML = `<td colspan=10><div class="ev">${esc(j.error ? "error: " + j.error + "\n" : "")}${esc(j.events.map(e => `${fmtT(e.ts)} ${e.level} ${e.msg}`).join("\n").slice(-4000))}</div></td>`;
    tr.after(x);
  });
}

// keys
async function loadKeys() {
  const d = await api("/api/keys");
  $("#keybox").innerHTML = (d.writable ? "" : `<div class="notice">The service cannot write the authorized_keys file (its sandbox keeps the home directory read-only). Keys are listed; adding and removing needs the unit's ReadWritePaths to include the ssh directory (docs/gui.md).</div>`) +
    `<table><tr><th>Type</th><th>Fingerprint</th><th>Comment</th><th></th></tr>` +
    d.keys.map(k => `<tr><td>${esc(k.type)}</td><td><code>${esc(k.fingerprint || "")}</code></td><td>${esc(k.comment || k.line)}</td>
      <td>${k.fingerprint ? `<button class="danger" data-rm="${esc(k.fingerprint)}" ${d.writable ? "" : "disabled"}>Remove</button>` : ""}</td></tr>`).join("") + "</table>" +
    `<div class="keyadd"><h3>Add a public key</h3><textarea id="newkey" placeholder="ssh-ed25519 AAAA... comment" spellcheck="false"></textarea>
      <div class="row"><input id="newcomment" placeholder="comment (optional)"><button class="primary" id="addkey" ${d.writable ? "" : "disabled"}>Add key</button></div></div>` +
    `<h3>Lab key for boards</h3><p class="dim">The lab logs in to boards with this key; put it in a board's authorized_keys to enroll it (docs/operations.md). Public half only.</p>` +
    (d.lab_key ? `<pre class="pub">${esc(d.lab_key.public)}\n${esc(d.lab_key.fingerprint)}</pre>` : `<p class="dim">no key found</p>`);
  document.querySelectorAll("[data-rm]").forEach(b => b.onclick = async () => {
    if (!await ask("Remove this key? Whoever holds it can no longer log in to the lab host.\n" + b.dataset.rm, "Remove")) return;
    try { await api("/api/keys/" + encodeURIComponent(b.dataset.rm), {method: "DELETE", body: {}}); toast("key removed"); loadKeys(); } catch (x) { toast(x.message); }
  });
  const ad = $("#addkey");
  if (ad) ad.onclick = async () => {
    try { await api("/api/keys", {body: {key: $("#newkey").value, comment: $("#newcomment").value}}); toast("key added"); refresh.keysOpen = false; loadKeys(); } catch (x) { toast(x.message); }
  };
  $("#newkey")?.addEventListener("focus", () => refresh.keysOpen = true);
}

// terminal
function fillTargets() {
  const sel = $("#termtarget"), want = location.hash.split("/")[1] || sel.value;
  if (sel.options.length !== boardsData.length + 1) {
    sel.innerHTML = `<option value="lab">lab host</option>` + boardsData.map(b => `<option value="${esc(b.name)}">${esc(b.name)} (${esc(b.status)})</option>`).join("");
  }
  if (want && [...sel.options].some(o => o.value === want) && !term) sel.value = want;
  if (!boardsData.length) loadBoards().then(fillTargets);
}
function closeTerm() { if (term) { try { term.ws.close(); } catch {} } }
$("#termclose").onclick = closeTerm;
$("#termopen").onclick = () => openTerm($("#termtarget").value, false);
async function openTerm(target, confirm) {
  if (term) return;
  const box = $("#termbox"); box.classList.add("on"); box.innerHTML = "";
  const t = new Terminal({cursorBlink: true, fontSize: 14, theme: {background: "#000"}});
  const fit = new FitAddon.FitAddon(); t.loadAddon(fit); t.open(box); fit.fit();
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const ws = new WebSocket(`${proto}://${location.host}/ws/term?target=${encodeURIComponent(target)}&cols=${t.cols}&rows=${t.rows}${confirm ? "&confirm=1" : ""}`);
  ws.binaryType = "arraybuffer";
  term = {ws, t}; let need = null;
  const st = s => $("#termstatus").textContent = s;
  const enc = new TextEncoder();
  st("connecting..."); $("#termopen").disabled = true; $("#termclose").disabled = false;
  ws.onmessage = ev => {
    if (typeof ev.data !== "string") { t.write(new Uint8Array(ev.data)); return; }
    const m = JSON.parse(ev.data);
    if (m.type === "ready") { st(`connected: ${m.target}${m.lease ? " (lease " + m.lease + ")" : ""}`); t.focus(); }
    else if (m.type === "confirm") need = m;
    else if (m.type === "busy" || m.type === "error") { st(m.message || m.error); t.write(`\r\n\x1b[31m${m.message || m.error}\x1b[0m\r\n`); }
    else if (m.type === "exit") st("session ended");
  };
  ws.onopen = () => { t.onData(d => ws.readyState === 1 && ws.send(enc.encode(d))); t.onBinary(d => ws.readyState === 1 && ws.send(Uint8Array.from(d, c => c.charCodeAt(0)))); };
  const onresize = () => { fit.fit(); if (ws.readyState === 1) ws.send(JSON.stringify({resize: [t.cols, t.rows]})); };
  window.addEventListener("resize", onresize);
  ws.onclose = async () => {
    window.removeEventListener("resize", onresize); t.dispose(); term = null;
    $("#termopen").disabled = false; $("#termclose").disabled = true; box.classList.remove("on");
    if (need) { if (await ask(need.message + (need.note ? "\n" + need.note : ""), "Open anyway")) openTerm(target, true); else st("not opened"); }
    else if (!$("#termstatus").textContent.match(/held|error|lost|already/i)) st("closed");
  };
}
window.addEventListener("beforeunload", closeTerm);

$("#termtarget").onchange = () => { history.replaceState(null, "", "#term/" + $("#termtarget").value); };
start();
