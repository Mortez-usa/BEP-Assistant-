"use strict";

const TOKEN = new URLSearchParams(location.search).get("t") || "";
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

let state = null;        // /api/state
let current = null;      // selected doc id
let docData = null;      // /api/docs/{id}
let busy = false;        // chat streaming
const ui = { filter: "all", discipline: "", q: "", more: {} };

// ---------------------------------------------------------------- API
async function api(path, opts = {}) {
  opts.headers = Object.assign({ "X-App-Token": TOKEN }, opts.headers || {});
  if (opts.json !== undefined) {
    opts.method = opts.method || "POST";
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(opts.json);
  }
  const r = await fetch(path, opts);
  const d = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(d.error || `HTTP ${r.status}`);
  return d;
}

function toast(msg, err = false, ms) {
  let box = $("#toasts");
  if (!box) { box = document.createElement("div"); box.id = "toasts"; document.body.appendChild(box); }
  const t = document.createElement("div");
  t.className = "toast" + (err ? " err" : "");
  t.innerHTML = `<span></span><button class="toast-x" aria-label="Dismiss">✕</button>`;
  $("span", t).textContent = msg;
  $(".toast-x", t).addEventListener("click", () => t.remove());
  box.appendChild(t);
  const life = ms ?? (err ? 12000 : 3500);
  if (life) setTimeout(() => t.remove(), life);
  return t;
}

// citations: [p.12] [§5.1] [part 3]
const CITE_RE = /\[((?:p\.\d+|§[\d.]+|part \d+)(?:\s*[,;]\s*(?:p\.\d+|§[\d.]+|part \d+))*)\]/g;
function cites(html) {
  return html.replace(CITE_RE, (_, inner) => inner.split(/\s*[,;]\s*/).map((r) => `<span class="cite" data-ref="${r}">${r}</span>`).join(" "));
}
function md(src) {
  const inline = (s) => cites(s.replace(/`([^`\n]+)`/g, '<span class="code">$1</span>').replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>"));
  const out = [];
  for (const para of esc(src).split(/\n{2,}/)) {
    const lines = para.split("\n").filter((l) => l.trim());
    if (!lines.length) continue;
    if (lines.every((l) => /^\s*([-*•]|\d+[.)])\s+/.test(l))) {
      const tag = /^\s*\d/.test(lines[0]) ? "ol" : "ul";
      out.push(`<${tag}>` + lines.map((l) => `<li>${inline(l.replace(/^\s*([-*•]|\d+[.)])\s+/, ""))}</li>`).join("") + `</${tag}>`);
    } else if (/^#{1,4}\s/.test(lines[0])) {
      out.push(`<p><strong>${inline(lines[0].replace(/^#+\s*/, ""))}</strong></p>` + (lines.length > 1 ? `<p>${inline(lines.slice(1).join("<br>"))}</p>` : ""));
    } else {
      out.push(`<p>${inline(lines.join("<br>"))}</p>`);
    }
  }
  return out.join("");
}
const KW = /\b(shall not|must not|will not|should not|may not|cannot|do not|don't|never|not permitted|not allowed|prohibited|forbidden|shall|must|required|mandatory|should|recommended|ensure|always)\b/gi;
const emph = (t) => esc(t).replace(KW, '<span class="kw">$1</span>');

// ---------------------------------------------------------------- sidebar
const ICON = { pdf: "PDF", docx: "DOCX", txt: "TXT", md: "MD", rtf: "RTF", html: "HTML" };
function renderDocs() {
  const box = $("#docs");
  box.innerHTML = state.docs.map((d) => {
    const kind = d.kind || d.ext.slice(1);
    const size = d.pages ? `${d.pages} page${d.pages === 1 ? "" : "s"}` : `${Math.max(1, Math.round(d.chars / 1000))}k characters`;
    let meta = `${size} · analyzed`;
    if (d.status === "analyzing") meta = `Analyzing <span class="mini-progress"><div style="width:${d.progress || 3}%"></div></span> ${d.progress || 0}%`;
    if (d.status === "error") meta = `${size} · <span class="err">partly analyzed</span>`;
    return `<div class="doc ${d.id === current ? "active" : ""}" data-id="${d.id}" role="button" tabindex="0">
      <span class="ftype ${["pdf", "docx", "txt", "md"].includes(kind) ? kind : "txt"}">${ICON[kind] || "TXT"}</span>
      <span style="min-width:0"><span class="name" title="${esc(d.name)}">${esc(d.name)}</span><span class="meta">${meta}</span></span>
      <button class="del" data-del="${d.id}" title="Remove from the list" aria-label="Remove ${esc(d.name)}">✕</button></div>`;
  }).join("") || `<div class="empty-note" style="padding:4px 6px">No documents yet.</div>`;
  $$(".doc", box).forEach((el) => {
    el.addEventListener("click", (e) => { if (!e.target.closest(".del")) select(el.dataset.id); });
    el.addEventListener("keydown", (e) => { if (e.key === "Enter") select(el.dataset.id); });
  });
  $$(".del", box).forEach((b) => b.addEventListener("click", async () => {
    const d = state.docs.find((x) => x.id === b.dataset.del);
    if (!confirm(`Remove "${d.name}" from BEP Assistant? Its analysis and chat will be deleted (the original file on your PC is not touched).`)) return;
    await api(`/api/docs/${d.id}`, { method: "DELETE" });
    if (current === d.id) { current = null; docData = null; }
    await refresh();
  }));
}

function openSettings() {
  if (!$("#settingsDlg").open) $("#settingsDlg").showModal();
  // when a new version is waiting, show the updates section straight away
  if (["available", "ready", "downloading"].includes(state.update?.status)) $("#updCard").scrollIntoView({ block: "nearest" });
}
$("#openSettings").addEventListener("click", openSettings);

// ---------------------------------------------------------------- colour theme
const THEMES = { crimson: "Crimson", ocean: "Ocean", forest: "Forest", amethyst: "Amethyst" };
function renderThemes() {
  const cur = document.documentElement.dataset.palette || "crimson";
  $("#themes").innerHTML = Object.entries(THEMES).map(([key, name]) => `
    <button class="theme-opt${key === cur ? " on" : ""}" data-palette="${key}" role="radio" aria-checked="${key === cur}">
      <span class="theme-prev" data-palette="${key}"><i></i><i></i><i></i></span>
      <span class="theme-name">${name}</span>
    </button>`).join("");
}
$("#themes").addEventListener("click", async (ev) => {
  const btn = ev.target.closest(".theme-opt");
  if (!btn) return;
  const prev = document.documentElement.dataset.palette;
  document.documentElement.dataset.palette = btn.dataset.palette;   // instant preview
  renderThemes();
  try { await api("/api/settings/palette", { json: { palette: btn.dataset.palette } }); }
  catch (e) { document.documentElement.dataset.palette = prev; renderThemes(); toast("Could not save the theme: " + e.message, true); }
});
renderThemes();
$("#settingsClose").addEventListener("click", () => $("#settingsDlg").close());

// ---------------------------------------------------------------- app updates (GitHub releases)
function notesHtml(md) {
  // release notes are short Markdown: keep bullets and bold, show everything else as text
  const lines = esc(md || "").replace(/\*\*(.+?)\*\*/g, "<b>$1</b>").split(/\r?\n/);
  let out = "", inList = false;
  for (const raw of lines) {
    const line = raw.replace(/^#+\s*/, "");
    const item = /^\s*[-*]\s+/.test(line);
    if (item && !inList) { out += "<ul>"; inList = true; }
    if (!item && inList) { out += "</ul>"; inList = false; }
    if (item) out += `<li>${line.replace(/^\s*[-*]\s+/, "")}</li>`;
    else if (line.trim()) out += `<div>${/^#/.test(raw) ? `<b>${line}</b>` : line}</div>`;
  }
  return out + (inList ? "</ul>" : "");
}

let updateToastShown = false;
function renderUpdate() {
  const u = state.update;
  if (!u) return;
  const dot = $("#updDot"), main = $("#updMain"), sub = $("#updSub"), bar = $("#updBar");
  const latest = u.latest, ju = u.just_updated;
  bar.classList.add("hidden");
  $("#updPage").classList.add("hidden");
  $("#updCheck").disabled = ["checking", "downloading"].includes(u.status);
  // release notes: of the update just installed, or of the one waiting to be installed
  const notes = ju && ju.notes ? { v: ju.to, md: ju.notes } : (latest && latest.notes && ["ready", "downloading", "available"].includes(u.status) ? { v: latest.version, md: latest.notes } : null);
  $("#updNotesWrap").classList.toggle("hidden", !notes);
  if (notes && $("#updNotes").dataset.v !== notes.v) { $("#updNotes").innerHTML = notesHtml(notes.md); $("#updNotes").dataset.v = notes.v; }
  const auto = "Updates download in the background and install by themselves when you close the app.";
  if (u.status === "checking") {
    dot.className = "dot busy"; main.textContent = "Checking for updates…"; sub.textContent = auto;
  } else if (u.status === "downloading") {
    dot.className = "dot busy"; main.textContent = `Downloading version ${latest.version} in the background · ${u.progress}%`;
    sub.textContent = "Keep working. It installs by itself the next time you close BEP Assistant.";
    bar.classList.remove("hidden"); $("div", bar).style.width = u.progress + "%";
  } else if (u.status === "ready") {
    dot.className = "dot"; main.textContent = `Version ${latest.version} is ready`;
    sub.textContent = "It installs by itself the next time you close BEP Assistant (about a minute, no questions asked). Your documents are kept.";
  } else if (u.status === "available") {          // not on Windows: point to the download page
    dot.className = "dot busy"; main.textContent = `Version ${latest.version} is available`;
    sub.textContent = `You have ${u.current}.`; $("#updPage").classList.remove("hidden");
  } else if (u.status === "error") {
    dot.className = "dot err"; main.textContent = `BEP Assistant ${u.current}`;
    sub.textContent = (u.error || "") + " You can also get the new version from the download page.";
    $("#updPage").classList.remove("hidden");
  } else if (ju) {
    dot.className = "dot"; main.textContent = `Updated to version ${ju.to}`; sub.textContent = auto;
  } else {
    dot.className = "dot";
    main.textContent = u.status === "current" ? `You have the latest version (${u.current})` : `BEP Assistant ${u.current}`;
    const when = u.checked_at ? ` Last checked ${new Date(u.checked_at * 1000).toLocaleDateString([], { day: "numeric", month: "short" })}.` : "";
    sub.textContent = auto + when;
  }
  // tell the user once that the app was updated
  if (ju && !ju.seen && !updateToastShown) {
    updateToastShown = true;
    const t = toast("", false, 0);
    t.classList.add("updated");
    $("span", t).innerHTML = `BEP Assistant was updated to version <b>${esc(ju.to)}</b>.${ju.notes ? " Click to see what's new." : ""}`;
    $("span", t).addEventListener("click", () => { t.remove(); openSettings(); $("#updNotesWrap").open = true; $("#updCard").scrollIntoView({ block: "nearest" }); });
    api("/api/update/seen", { json: {} }).catch(() => {});
  }
}

function renderEngine() {
  const e = state.engine;
  const dot = $("#engDot"), main = $("#engMain"), sub = $("#engSub"), bar = $("#engBar");
  // compact status next to the gear icon
  const gb = (n) => (n / 1e9).toFixed(1);
  const diskFull = (msg) => /disk space/i.test(msg || "");
  const up = e.update;      // background upgrade of the offline AI (previous version stays in use meanwhile)
  let mini = { ready: ["", "Offline AI · Ready"], download: ["busy", e.phase === "verifying" ? "Offline AI · checking…" : `Offline AI · setting up ${e.progress}%`],
    error: ["err", "Offline AI needs setup"] }[e.status] || ["busy", "Offline AI · starting…"];
  if (up && up.status === "installing") mini = ["busy", "Offline AI · switching…"];
  else if (up && e.status === "ready" && up.status === "download") mini = ["", up.phase === "verifying" ? "Offline AI · checking…" : `Offline AI · updating ${up.progress}%`];
  $("#miniDot").className = "dot " + mini[0];
  $("#miniText").textContent = mini[1];
  $("#openSettings").classList.toggle("attention", e.status === "error");
  $("#aboutInfo").textContent = `BEP Assistant ${state.version} · AI runs on this PC, nothing is uploaded.`;
  $("#dataInfo").textContent = `${state.docs.length} document${state.docs.length === 1 ? "" : "s"} in your library.`;
  bar.classList.add("hidden");
  $("#engActions").classList.toggle("hidden", !(e.status === "error" || (up && up.status === "error")));
  $("#engBrowser").classList.remove("hidden");
  if (up && (e.status === "ready" || up.status === "installing")) {
    // the app keeps working with the current AI while the improved one is prepared
    if (up.status === "installing") {
      dot.className = "dot busy"; main.textContent = "Switching to the improved offline AI…";
      sub.textContent = "This takes a few seconds. Answers in progress finish first.";
    } else if (up.status === "download") {
      dot.className = "dot"; main.textContent = "Ready · improving the offline AI";
      sub.textContent = up.phase === "verifying" ? "Checking the update…"
        : `One-time update download · ${gb(e.total * up.progress / 100)} of ${gb(e.total)} GB (${up.progress}%). Keep working: the app switches over by itself when it is done.`;
      bar.classList.remove("hidden"); $("div", bar).style.width = up.progress + "%";
    } else if (up.status === "error" && diskFull(up.error)) {
      dot.className = "dot"; main.textContent = "Ready · update paused";
      sub.textContent = "There is not enough free space on the drive for the improved offline AI. " +
        "The current one keeps working. Free up some space; the app tries again every 2 minutes.";
      $("#engWhy").textContent = up.error || "";
      $("#engBrowser").classList.add("hidden");
    } else if (up.status === "error") {
      dot.className = "dot"; main.textContent = "Ready · update paused";
      sub.innerHTML = "Your network blocked the download of the improved offline AI. The current one keeps working. " +
        "Press <b>Download in browser</b>; when the browser finishes, the app picks the file up from your Downloads folder by itself. " +
        "It also retries every 2 minutes.";
      $("#engWhy").textContent = up.error || "";
    } else {
      dot.className = "dot"; main.textContent = "Ready";
      sub.textContent = up.error || "";
    }
    return;
  }
  $("#quitBtn").classList.toggle("hidden", !state.can_quit);
  if (e.status === "ready") {
    dot.className = "dot"; main.textContent = "Ready";
    sub.textContent = (e.gpu ? "Using the graphics card" : "Runs on this PC") + " · nothing is uploaded";
  } else if (e.status === "download") {
    dot.className = "dot busy";
    if (e.phase === "verifying") {
      main.textContent = "Checking the download…";
      sub.textContent = "Making sure the file is complete and genuine.";
    } else {
      main.textContent = `Setting up · ${e.progress}%`;
      sub.textContent = `One-time download · ${gb(e.downloaded)} of ${gb(e.total)} GB. Rules already work; AI answers start when this finishes.`;
    }
    bar.classList.remove("hidden"); $("div", bar).style.width = e.progress + "%";
  } else if (e.status === "error") {
    dot.className = "dot err"; main.textContent = "Needs one more step";
    const download = /download/i.test(e.error || "") && !diskFull(e.error);
    sub.innerHTML = diskFull(e.error)
      ? "There is not enough free space on the drive for the offline AI. Free up some space, then press <b>Retry</b>. " +
        esc(e.error.replace(/^.*Details: /, "(") + ")")
      : download
      ? "Your network blocked the automatic download. Press <b>Download in browser</b> (your browser can get through). " +
        "When the browser finishes, the app picks the file up from your Downloads folder by itself. " +
        "It also retries the automatic download every 2 minutes."
      : esc(e.error || "");
    $("#engBrowser").classList.toggle("hidden", !download);
    $("#engWhy").textContent = e.error || "";
  } else {
    dot.className = "dot busy"; main.textContent = "Starting…"; sub.textContent = "Loading the offline AI";
  }
}

// ---------------------------------------------------------------- main view
function welcome() {
  $("#main").innerHTML = `<div class="welcome">
    <h1>Read any BIM Execution Plan in seconds</h1>
    <p>Add a BEP and BEP Assistant pulls out every rule project members must follow, the naming convention,
       milestones, roles and software, then answers your questions about it. Everything stays on this PC.</p>
    <div class="welcome-drop" id="bigDrop"><strong>Drop a BEP here</strong><br><small style="color:var(--muted)">PDF, DOCX, TXT, MD, RTF or HTML</small><br>
    <button class="btn primary" id="bigAdd">Choose a file…</button></div></div>`;
  $("#bigAdd").addEventListener("click", () => $("#fileInput").click());
}

const SECTION_DEFS = [["sum", "Summary"], ["rules", "Must / Do / Don't"], ["naming", "Naming"], ["deliver", "Deliverables & LOD"], ["roles", "Roles"], ["tech", "Software & CDE"]];

let titleEditing = false;   // pauses dashboard re-render while the title is being edited
function renderDoc() {
  if (!docData || titleEditing) return;
  const { meta, analysis: a } = docData;
  const ai = a.ai || {};
  const ov = ai.overview || {};
  const analyzing = meta.status === "analyzing";
  const scroll = $("#main").scrollTop;
  const t = a.timings || {};
  const total = (t.read_s || 0) + (t.rules_s || 0) + (t.ai_s || 0);
  const std = (a.quick_facts || []).find((f) => f.label === "Standard");
  let statusPill = `<span class="pill ok">✓ Analyzed in ${total < 60 ? Math.round(total) + " s" : Math.round(total / 60) + " min"}</span>`;
  if (analyzing) statusPill = `<span class="pill busy">Analyzing… ${meta.progress || 0}%</span>`;
  if (meta.status === "error") statusPill = `<span class="pill bad">Partly analyzed</span>`;
  const title = meta.title || ov.title || a.title_guess || meta.name;

  const sections = [];
  // steps (only while analyzing or after errors)
  if (analyzing || meta.status === "error") {
    sections.push(`<section class="card"><h2>Analysis${meta.status === "error" ? ` <button class="btn small right" id="retryDoc">Retry</button>` : ""}</h2><div class="steps" style="margin:0">` +
      (a.steps || []).map((s) => ({ ...s, reason: s.reason || (s.state === "error"
        ? "This step failed in an earlier version of BEP Assistant (its answer was probably cut off for being too long)." : "") }))
      .map((s) => `<div class="step ${s.state === "error" ? "todo fail" : s.state}">
        <span class="st">${s.state === "done" ? "✓" : s.state === "error" ? "!" : ""}</span>
        <span class="t">${esc(s.label)}</span><span class="d">${s.state === "todo" ? (state.engine.status === "ready" ? "waiting" : "waits for the offline AI") : esc(s.detail)}</span>
        ${fixable(s) ? fixButton(s) : ""}</div>`).join("") +
      `</div><p class="empty-note" style="margin:10px 0 0">Results appear card by card. You can already read the rules and ask questions.</p></section>`);
  }

  // summary
  const qf = (a.quick_facts || []).map((f) => `<div class="fact"><div class="k">${esc(f.label)}</div><div class="v">${esc(f.values.join(", "))}</div><div class="s"><span class="cite" data-ref="${esc(f.ref)}">${esc(f.ref)}</span></div></div>`).join("");
  if (ov.summary) {
    const people = [["Project", ov.project], ["Client", ov.client], ["Lead appointed party", ov.lead_party]].filter((x) => x[1]);
    const norm = (v) => String(v || "").toLowerCase().replace(/[^a-z0-9]/g, "");
    const known = people.map(([, v]) => norm(v));
    const extra = (ov.facts || []).filter((f) => !/^(project( name)?|client|lead appointed party|appointing party)$/i.test(f.label.trim())
      && !known.some((k) => k && (norm(f.value).startsWith(k) || k.startsWith(norm(f.value)))));
    const facts = people.map(([k, v]) => `<div class="fact"><div class="k">${k}</div><div class="v">${esc(v)}</div></div>`)
      .concat(extra.slice(0, 8 - people.length).map((f) => `<div class="fact"><div class="k">${esc(f.label)}</div><div class="v">${esc(f.value)}</div>${f.ref ? `<div class="s"><span class="cite" data-ref="${esc(f.ref)}">${esc(f.ref)}</span></div>` : ""}</div>`));
    sections.push(`<section class="card" id="sum"><h2>Summary</h2><div class="summary">${md(ov.summary)}</div>
      ${facts.length ? `<div class="facts">${facts.join("")}</div>` : ""}
      ${qf ? `<h2 style="margin-top:16px">Detected in the document</h2><div class="qf">${qf}</div>` : ""}</section>`);
  } else {
    sections.push(`<section class="card" id="sum"><h2>Summary</h2>${analyzing ? `<div class="skel" style="width:95%"></div><div class="skel" style="width:88%"></div><div class="skel" style="width:60%"></div>` : `<p class="empty-note">No summary available.</p>`}
      ${qf ? `<h2 style="margin-top:16px">Detected in the document</h2><div class="qf">${qf}</div>` : ""}</section>`);
  }

  sections.push(rulesCard(a));

  // naming
  const nm = ai.naming;
  if (nm && nm.found && (nm.pattern || nm.fields?.length)) {
    const parts = (nm.fields || []).map((f) => `<div class="seg-part"><b>${esc(f.field)}</b><small>${esc(f.meaning)}</small></div>`).join('<span class="dash">-</span>');
    sections.push(`<section class="card" id="naming"><h2>File naming convention ${nm.ref ? `<span class="right cite" data-ref="${esc(nm.ref)}">${esc(nm.ref)}</span>` : ""}</h2>
      ${nm.pattern ? `<div class="example" style="margin:0 0 10px">Pattern: <code>${esc(nm.pattern)}</code></div>` : ""}<div class="naming">${parts}</div>
      ${nm.example ? `<div class="example">Example: <code>${esc(nm.example)}</code></div>` : ""}</section>`);
  } else if ((a.naming_examples || []).length) {
    sections.push(`<section class="card" id="naming"><h2>File naming convention</h2>${a.naming_examples.map((x) => `<div class="example">Example found: <code>${esc(x.example)}</code> <span class="cite" data-ref="${esc(x.ref)}">${esc(x.ref)}</span></div>`).join("")}
      ${analyzing && !nm ? `<div class="skel" style="width:70%"></div>` : ""}</section>`);
  } else if (analyzing && !nm) {
    sections.push(`<section class="card" id="naming"><h2>File naming convention</h2><div class="skel" style="width:70%"></div></section>`);
  }

  const stepOf = (key) => (a.steps || []).find((x) => x.key === key) || {};
  const shortened = (key) => { const st = stepOf(key); return st.state === "done" && st.reason
    ? ` <span class="pill busy">list shortened</span> ${fixButton(st)}` : ""; };
  const table = (rows, cols) => `<table><tr>${cols.map((c) => `<th>${c[1]}</th>`).join("")}<th></th></tr>${rows.map((r) => `<tr>${cols.map((c) => `<td>${esc(r[c[0]] || "—")}</td>`).join("")}<td>${r.ref ? `<span class="cite" data-ref="${esc(r.ref)}">${esc(r.ref)}</span>` : ""}</td></tr>`).join("")}</table>`;
  const pending = (key, id, title) => (analyzing && !ai[key]) ? `<section class="card" id="${id}"><h2>${title}</h2><div class="skel" style="width:90%"></div><div class="skel" style="width:75%"></div></section>` : "";

  const dl = ai.deliverables;
  const twoParts = [];
  if (dl && (dl.milestones?.length || dl.deliverables?.length)) {
    const ms = (dl.milestones || []).slice(0, 8);
    twoParts.push(`<section class="card" id="deliver"><h2>Milestones &amp; LOD${shortened("deliverables")}</h2>
      ${ms.length ? `<div class="timeline" style="grid-template-columns:repeat(${ms.length},1fr)">${ms.map((m) => `<div class="ms"><b>${esc(m.name)}</b>${m.lod ? `<span>${esc(m.lod)}</span>` : ""}${m.date ? `<span>${esc(m.date)}</span>` : ""}</div>`).join("")}</div>` : ""}
      ${dl.deliverables?.length ? `<div style="margin-top:14px">${table(dl.deliverables, [["name", "Deliverable"], ["format", "Format"], ["when", "When"]])}</div>` : ""}
      ${ms.some((m) => m.description) ? `<div style="margin-top:12px">${table(ms, [["name", "Stage"], ["description", "What is required"], ["lod", "LOD"]])}</div>` : ""}</section>`);
  } else twoParts.push(pending("deliverables", "deliver", "Milestones &amp; LOD"));
  const ro = ai.roles;
  if (ro && ro.roles?.length) twoParts.push(`<section class="card" id="roles"><h2>Roles &amp; responsibilities${shortened("roles")}</h2>${table(ro.roles, [["role", "Role"], ["who", "Who"], ["responsibility", "Responsible for"]])}</section>`);
  else twoParts.push(pending("roles", "roles", "Roles &amp; responsibilities"));
  const filled = twoParts.filter(Boolean);
  if (filled.length) sections.push(filled.length === 2 ? `<div class="two">${filled.join("")}</div>` : filled[0]);

  const sw = ai.software;
  if (sw && sw.items?.length) sections.push(`<section class="card" id="tech"><h2>Software, formats &amp; CDE${shortened("software")}</h2>${table(sw.items, [["use", "Use"], ["name", "Software / format"], ["version", "Version"]])}</section>`);
  else if (pending("software", "tech", "Software, formats &amp; CDE")) sections.push(pending("software", "tech", "Software, formats &amp; CDE"));

  const body = sections.join("");
  const present = SECTION_DEFS.filter(([id]) => body.includes(`id="${id}"`));
  $("#main").innerHTML = `<div class="doc-head"><div class="doc-title"><span class="title-wrap"><h1>${esc(title)}</h1><button class="title-pen" id="editTitle" title="Edit name" aria-label="Edit name"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 20h4L19 9l-4-4L4 16v4zM13.5 6.5l4 4" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round" stroke-linecap="round"/></svg></button></span>
      <span class="pill">${meta.pages ? meta.pages + " pages" : esc((meta.kind || "").toUpperCase())}</span>
      ${std ? `<span class="pill">${esc(std.values[0])}</span>` : ""}${statusPill}
      <div class="head-actions"><button class="btn small" id="openDoc">Open file</button><button class="btn small" id="exportBtn">Export checklist</button>
      <button class="btn small" id="toggleChat">${$("#app").classList.contains("chat-closed") ? "Ask AI" : "Hide chat"}</button></div></div>
      <nav class="jump">${present.map(([id, l], i) => `<a href="#${id}" class="${i ? "" : "active"}">${l}</a>`).join("")}</nav></div>
    <div class="content">${body}</div>`;
  $("#main").scrollTop = scroll;
  wireDoc();
}

// Pen -> the title becomes a text box with a tick (save) and a cross (cancel). Enter saves, Esc cancels.
function startTitleEdit() {
  const wrap = $(".title-wrap");
  if (!wrap || !docData) return;
  const id = docData.meta.id;
  const h1 = $("h1", wrap);
  const before = h1.textContent;
  titleEditing = true;
  wrap.innerHTML = `<span class="title-edit"><input maxlength="200" aria-label="Name">
    <button class="ok" title="Save" aria-label="Save"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12.5l4.5 4.5L19 7.5" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/></svg></button>
    <button class="cancel" title="Cancel" aria-label="Cancel">✕</button></span>`;
  const input = $("input", wrap);
  input.value = before;
  input.focus(); input.select();
  let done = false;
  const finish = async (save) => {
    if (done) return;
    const value = input.value.trim();
    if (save && !value) { toast("The name cannot be empty.", true); input.focus(); return; }
    done = true;
    if (save && value !== before) {
      try { docData.meta = await api(`/api/docs/${id}/title`, { json: { title: value } }); }
      catch (err) { toast("Could not save the name: " + err.message, true); }
    }
    titleEditing = false;
    renderDoc();
  };
  $(".ok", wrap).addEventListener("click", () => finish(true));
  $(".cancel", wrap).addEventListener("click", () => finish(false));
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); finish(true); }
    if (e.key === "Escape") { e.preventDefault(); finish(false); }
  });
}

function rulesCard(a) {
  const rules = a.rules || [];
  const discs = [...new Set(rules.flatMap((r) => r.disciplines))].filter((d) => d !== "All").sort();
  const match = (r) => (!ui.discipline || r.disciplines.includes(ui.discipline) || r.disciplines.includes("All"))
    && (!ui.q || (r.text + " " + r.ref).toLowerCase().includes(ui.q.toLowerCase()));
  const counts = { must: 0, do: 0, dont: 0 };
  rules.filter(match).forEach((r) => counts[r.kind]++);
  const col = (kind, label, icon) => {
    if (ui.filter !== "all" && ui.filter !== kind) return "";
    const items = rules.filter((r) => r.kind === kind && match(r));
    const limit = ui.more[kind] ? items.length : (ui.filter === "all" ? 8 : 40);
    return `<div class="col ${kind}"><h3><span class="icon-badge">${icon}</span> ${label}</h3>
      ${items.slice(0, limit).map((r) => `<div class="rule"><p>${emph(r.text)}</p><div class="tags">${r.disciplines.map((d) => `<span class="tag">${esc(d)}</span>`).join("")}<span class="cite" data-ref="${esc(r.ref.split(" ").pop())}">${esc(r.ref)}</span></div></div>`).join("")
        || `<p class="empty-note">None found.</p>`}
      ${items.length > limit ? `<button class="more" data-more="${kind}">Show all ${items.length}</button>` : ""}</div>`;
  };
  const total = rules.length;
  return `<section class="card" id="rules"><h2>Must / Do / Don't <span class="count">· ${total} rule${total === 1 ? "" : "s"} found, quoted from the document</span></h2>
    <div class="rules-tools">
      <div class="seg" role="tablist">${[["all", "All", counts.must + counts.do + counts.dont], ["must", "Must", counts.must], ["do", "Do", counts.do], ["dont", "Don't", counts.dont]].map(([k, l, n]) => `<button data-f="${k}" class="${ui.filter === k ? "on" : ""}">${l}<span class="n">${n}</span></button>`).join("")}</div>
      <select class="search" id="discSel" aria-label="Applies to"><option value="">All disciplines</option>${discs.map((d) => `<option ${ui.discipline === d ? "selected" : ""}>${esc(d)}</option>`).join("")}</select>
      <input class="search" id="ruleSearch" placeholder="Search rules…" aria-label="Search rules" value="${esc(ui.q)}">
    </div>
    <div class="rule-cols" style="${ui.filter !== "all" ? "grid-template-columns:1fr" : ""}">${col("must", "Must", "!")}${col("do", "Do", "✓")}${col("dont", "Don't", "✕")}</div></section>`;
}

function wireDoc() {
  $("#editTitle")?.addEventListener("click", startTitleEdit);
  $$(".seg button").forEach((b) => b.addEventListener("click", () => { ui.filter = b.dataset.f; renderDoc(); }));
  $("#discSel")?.addEventListener("change", (e) => { ui.discipline = e.target.value; renderDoc(); });
  const s = $("#ruleSearch");
  s?.addEventListener("input", (e) => { ui.q = e.target.value; const pos = e.target.selectionStart; renderDoc(); const n = $("#ruleSearch"); n.focus(); n.setSelectionRange(pos, pos); });
  $$("[data-more]").forEach((b) => b.addEventListener("click", () => { ui.more[b.dataset.more] = true; renderDoc(); }));
  $("#exportBtn")?.addEventListener("click", async () => {
    try { const r = await api(`/api/docs/${current}/export`, { json: {} }); toast("Checklist saved to " + r.path); } catch (e) { toast(e.message, true); }
  });
  $("#openDoc")?.addEventListener("click", () => api(`/api/docs/${current}/open`, { json: {} }).catch((e) => toast(e.message, true)));
  $$(".fix-btn").forEach((b) => b.addEventListener("click", (ev) => { ev.stopPropagation(); openFixMenu(b); }));
  $("#retryDoc")?.addEventListener("click", async () => { await api(`/api/docs/${current}/retry`, { json: {} }); refresh(); });
  $("#toggleChat")?.addEventListener("click", () => setChat($("#app").classList.contains("chat-closed")));
  $$(".jump a").forEach((a) => a.addEventListener("click", (ev) => {
    ev.preventDefault();
    $$(".jump a").forEach((x) => x.classList.toggle("active", x === a));
    const el = document.getElementById(a.getAttribute("href").slice(1));
    if (el) $("#main").scrollTo({ top: el.offsetTop - $(".doc-head").offsetHeight - 12, behavior: "smooth" });
  }));
}

// ---------------------------------------------------------------- "Fix": re-run one card with more room
const LEVELS = [
  { id: "standard", label: "Standard", tokens: 2048, items: "normal lists" },
  { id: "long", label: "Longer", tokens: 4096, items: "up to 1.5× more items" },
  { id: "max", label: "Maximum", tokens: 5600, items: "up to 2× more items" },
];
const STEP_NAMES = { overview: "Summary & key facts", naming: "Naming convention",
  deliverables: "Milestones, deliverables & LOD", roles: "Roles & responsibilities", software: "Software, formats & CDE" };

function fixable(s) { return !["read", "rules"].includes(s.key) && (s.state === "error" || (s.state === "done" && !!s.reason)); }
function fixButton(s) {
  return `<button class="btn small fix-btn" data-fix="${s.key}" data-level="${s.level || "standard"}" data-why="${esc(s.reason || "")}">Fix</button>`;
}

function closeFixMenu() {
  const m = document.querySelector(".fix-menu");
  if (m) m.parentNode.removeChild(m);
  document.removeEventListener("mousedown", outsideFix, true);
}
function outsideFix(e) { if (!e.target.closest(".fix-menu")) closeFixMenu(); }

function openFixMenu(btn) {
  closeFixMenu();
  const key = btn.dataset.fix;
  const used = Math.max(0, LEVELS.findIndex((l) => l.id === (btn.dataset.level || "standard")));
  const why = (btn.dataset.why || "").replace(/ Press (Fix|Retry)\b.*$/, "");
  const m = document.createElement("div");
  m.className = "fix-menu";
  m.setAttribute("role", "menu");
  m.innerHTML = `<div class="fix-title">Give the AI more room for “${esc(STEP_NAMES[key] || key)}”</div>
    ${why ? `<div class="fix-why">${esc(why)}</div>` : ""}
    ${LEVELS.map((l, i) => {
      // levels already tried are greyed out; "Maximum" can always be tried again
      const disabled = i < used || (i === used && i < LEVELS.length - 1);
      return `<button class="fix-opt" role="menuitem" data-level="${l.id}" ${disabled ? "disabled" : ""}>
        <b>${l.label}</b><span>${l.tokens.toLocaleString()} tokens · ${l.items}</span>
        ${i === used ? "<em>used last time</em>" : i < used ? "<em>smaller</em>" : ""}</button>`;
    }).join("")}
    <div class="fix-note">Only this card is re-run; everything else is kept. Longer answers take longer to write
      (roughly 1–3 extra minutes without a graphics card).</div>`;
  document.body.appendChild(m);
  const r = btn.getBoundingClientRect();
  const w = m.offsetWidth, h = m.offsetHeight;
  m.style.left = Math.max(8, Math.min(r.right - w, innerWidth - w - 8)) + "px";
  m.style.top = (r.bottom + 6 + h > innerHeight ? Math.max(8, r.top - h - 6) : r.bottom + 6) + "px";
  const first = m.querySelector(".fix-opt:not([disabled])");
  if (first) first.focus();
  m.querySelectorAll(".fix-opt").forEach((o) => o.addEventListener("click", async () => {
    closeFixMenu();
    try {
      await api(`/api/docs/${current}/steps/${key}/fix`, { json: { level: o.dataset.level } });
      toast(`Re-running “${STEP_NAMES[key] || key}” with a ${o.querySelector("b").textContent.toLowerCase()} answer…`);
      refresh();
    } catch (e) { toast(e.message, true); }
  }));
  m.addEventListener("keydown", (e) => { if (e.key === "Escape") { closeFixMenu(); btn.focus(); } });
  setTimeout(() => document.addEventListener("mousedown", outsideFix, true), 0);
}

// ---------------------------------------------------------------- citations
document.addEventListener("click", async (e) => {
  const c = e.target.closest(".cite[data-ref]");
  if (!c || !current) return;
  const ref = c.dataset.ref;
  $("#srcTitle").textContent = "Source · " + ref;
  $("#srcBody").innerHTML = `<div class="skel"></div>`;
  $("#srcDlg").showModal();
  try {
    const r = await api(`/api/docs/${current}/source?ref=${encodeURIComponent(ref)}`);
    $("#srcBody").innerHTML = r.passages.map((p) => `<div class="passage">${p.section ? `<small>${esc(p.section)}</small>` : ""}${emph(p.text)}</div>`).join("")
      || `<p class="empty-note">This reference could not be found in the extracted text.</p>`;
  } catch (err) { $("#srcBody").textContent = err.message; }
});
$("#srcClose").addEventListener("click", () => $("#srcDlg").close());
$("#openOrig").addEventListener("click", () => api(`/api/docs/${current}/open`, { json: {} }).catch((e) => toast(e.message, true)));

// ---------------------------------------------------------------- chat
const QUICK = ["Summarize this BEP in 5 bullets", "What must modelers do before uploading to the CDE?", "Make a checklist for the MEP team", "What is the file naming convention?"];
function renderChatShell(messages) {
  const d = state.docs.find((x) => x.id === current);
  $("#chatSrc").textContent = d ? "Answers come only from " + d.name : "Add a document to start";
  const box = $("#msgs");
  box.innerHTML = `<div class="quick">${QUICK.map((q) => `<button class="chip">${esc(q)}</button>`).join("")}</div>` +
    messages.map((m) => m.role === "user" ? `<div class="bubble-u">${esc(m.content)}</div>` : `<div class="bubble-a">${md(m.content)}</div>`).join("");
  $$(".chip", box).forEach((b) => b.addEventListener("click", () => ask(b.textContent)));
  box.scrollTop = box.scrollHeight;
  updateChatNote();
}

function updateChatNote() {
  const note = $("#chatNote");
  const e = state?.engine;
  const blocked = !current || !e || e.status !== "ready";
  $("#sendBtn").disabled = !current || busy;
  let msg = "";
  if (!current) msg = "Add or select a document to ask questions.";
  else if (e.status === "download") msg = `The offline AI is being set up (${e.progress}%, see Settings). You can type now; the answer starts when it is ready.`;
  else if (e.status === "starting" || e.status === "idle") msg = "The offline AI is starting…";
  else if (e.status === "error") msg = "The offline AI needs one more step: open Settings (gear icon, bottom left).";
  note.textContent = msg;
  note.classList.toggle("hidden", !blocked);
}

async function ask(q) {
  if (!current || busy || !q.trim()) return;
  if ($("#app").classList.contains("chat-closed")) setChat(true);
  busy = true; updateChatNote();
  const box = $("#msgs");
  box.insertAdjacentHTML("beforeend", `<div class="bubble-u">${esc(q)}</div><div class="bubble-a"><div class="cursor"></div></div>`);
  const out = box.lastElementChild;
  box.scrollTop = box.scrollHeight;
  let text = "", meta = null;
  try {
    const r = await fetch(`/api/docs/${current}/chat`, { method: "POST", headers: { "Content-Type": "application/json", "X-App-Token": TOKEN }, body: JSON.stringify({ message: q }) });
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || `HTTP ${r.status}`);
    const reader = r.body.getReader(); const dec = new TextDecoder(); let buf = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      let i;
      while ((i = buf.indexOf("\n\n")) >= 0) {
        const line = buf.slice(0, i); buf = buf.slice(i + 2);
        if (!line.startsWith("data:")) continue;
        const ev = JSON.parse(line.slice(5));
        if (ev.type === "text") { text += ev.text; out.innerHTML = md(text) + '<div class="cursor"></div>'; }
        else if (ev.type === "status") out.innerHTML = `<p class="empty-note">${esc(ev.message)}</p><div class="cursor"></div>`;
        else if (ev.type === "meta") meta = ev;
        else if (ev.type === "error") out.insertAdjacentHTML("beforeend", `<div class="err-box">${esc(ev.message)}</div>`);
        box.scrollTop = box.scrollHeight;
      }
    }
    out.innerHTML = md(text) + (meta ? `<div class="speed">First words after ${meta.first_token_s} s</div>` : "") + ($(".err-box", out)?.outerHTML || "");
  } catch (e) {
    out.innerHTML = `<div class="err-box">${esc(e.message)}</div>`;
  } finally {
    busy = false; updateChatNote(); box.scrollTop = box.scrollHeight;
  }
}

$("#composer").addEventListener("submit", (e) => { e.preventDefault(); const t = $("#input"); const q = t.value; t.value = ""; autosize(); ask(q); });
$("#input").addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); $("#composer").requestSubmit(); } });
const autosize = () => { const t = $("#input"); t.style.height = "auto"; t.style.height = Math.min(t.scrollHeight, 160) + "px"; };
$("#input").addEventListener("input", autosize);
$("#clearChat").addEventListener("click", async () => { if (!current) return; await api(`/api/docs/${current}/chat/reset`, { json: {} }); renderChatShell([]); });

// ---------------------------------------------------------------- uploads
async function upload(files) {
  const ok = [], failed = [];
  const supported = state ? state.supported : null;
  const todo = files.filter((f) => {
    const ext = "." + f.name.split(".").pop().toLowerCase();
    if (supported && !supported.includes(ext)) { failed.push(`${f.name}: unsupported file type (use PDF, DOCX, TXT, MD, RTF or HTML)`); return false; }
    return true;
  });
  const progress = todo.length ? toast(todo.length === 1 ? `Reading ${todo[0].name}…` : `Reading ${todo.length} files…`, false, 0) : null;
  for (const [i, f] of todo.entries()) {
    if (progress && todo.length > 1) $("span", progress).textContent = `Reading ${i + 1} of ${todo.length}: ${f.name}`;
    try {
      const meta = await api("/api/docs", { method: "POST", headers: { "X-File-Name": encodeURIComponent(f.name), "Content-Type": "application/octet-stream" }, body: f });
      ok.push(meta);
      if (ok.length === 1) { await refresh(); await select(meta.id); }   // show the first file right away
    } catch (e) { failed.push(`${f.name}: ${e.message}`); }
  }
  progress?.remove();
  await refresh();
  if (ok.length > 1) toast(`Added ${ok.length} files. Their rules are ready; the AI analyzes them one after another.`);
  for (const msg of failed) toast(msg, true);
}
$("#addBtn").addEventListener("click", () => $("#fileInput").click());
$("#fileInput").addEventListener("change", (e) => { upload([...e.target.files]); e.target.value = ""; });
let dragDepth = 0;
window.addEventListener("dragenter", (e) => { if (e.dataTransfer?.types?.includes("Files")) { dragDepth++; $("#overlay").classList.remove("hidden"); } });
window.addEventListener("dragleave", () => { if (--dragDepth <= 0) { dragDepth = 0; $("#overlay").classList.add("hidden"); } });
window.addEventListener("dragover", (e) => e.preventDefault());
window.addEventListener("drop", (e) => { e.preventDefault(); dragDepth = 0; $("#overlay").classList.add("hidden"); if (e.dataTransfer.files.length) upload([...e.dataTransfer.files]); });
$("#engRetry").addEventListener("click", async () => { await api("/api/engine/retry", { json: {} }); refresh(); });
$("#updCheck").addEventListener("click", async () => {
  $("#updCheck").disabled = true; $("#updMain").textContent = "Checking for updates…";
  try { await api("/api/update/check", { json: {} }); } catch (e) { toast(e.message, true); }
  refresh();
});
$("#updPage").addEventListener("click", () => api("/api/update/page", { json: {} }).catch(() => {}));
$("#engBrowser").addEventListener("click", () => { api("/api/engine/browser", { json: {} }); toast("The download started in your browser. When it finishes, the app sets itself up automatically."); });
$("#engChoose").addEventListener("click", async () => {
  try { const r = await api("/api/engine/choose", { json: {} }); if (r.ok) toast("Checking the file…"); refresh(); }
  catch (e) { toast(e.message, true); }
});
$("#quitBtn").addEventListener("click", async () => {
  $("#settingsDlg").close(); await api("/api/quit", { json: {} }).catch(() => {}); document.body.innerHTML = "<p style='padding:40px'>BEP Assistant has been closed.</p>"; });

// ---------------------------------------------------------------- selection + polling
async function select(id) {
  if (current !== id) { titleEditing = false; ui.filter = "all"; ui.discipline = ""; ui.q = ""; ui.more = {}; }
  current = id;
  try { localStorage.setItem("bep.current", id); } catch {}
  renderDocs();
  const changed = docData?.meta?.id !== id;
  docData = await api(`/api/docs/${id}`);
  renderDoc();
  if (changed) $("#main").scrollTop = 0;
  const h = await api(`/api/docs/${id}/chat`);
  renderChatShell(h.messages);
}

let lastSig = "";
async function refresh() {
  try { state = await api("/api/state"); } catch { return; }
  renderEngine();
  renderUpdate();
  renderDocs();
  updateChatNote();
  if (!state.docs.length) { current = null; docData = null; welcome(); renderChatShell([]); return; }
  if (!current || !state.docs.find((d) => d.id === current)) {
    let saved = null; try { saved = localStorage.getItem("bep.current"); } catch {}
    return select(state.docs.find((d) => d.id === saved) ? saved : state.docs[0].id);
  }
  const d = state.docs.find((x) => x.id === current);
  const sig = `${d.status}|${d.progress}`;
  if (sig !== lastSig || d.status === "analyzing") {
    lastSig = sig;
    const fresh = await api(`/api/docs/${current}`);
    if (JSON.stringify(fresh) !== JSON.stringify(docData)) { docData = fresh; if (document.activeElement?.id !== "ruleSearch") renderDoc(); }
  }
}

// narrow windows start with the chat tucked away (it slides in with "Ask AI")
const narrow = () => window.matchMedia("(max-width: 1100px)").matches;
if (narrow()) $("#app").classList.add("chat-closed");
function setChat(open) {
  $("#app").classList.toggle("chat-closed", !open);
  const b = $("#toggleChat"); if (b) b.textContent = open ? "Hide chat" : "Ask AI";
  if (open) setTimeout(() => { const m = $("#msgs"); m.scrollTop = m.scrollHeight; $("#input").focus(); }, 50);
}
$("#chatClose").addEventListener("click", () => setChat(false));

// ---------------------------------------------------------------- resizable chat panel
(function chatResizer() {
  const handle = $("#chatResize"), root = document.documentElement;
  const MIN = 300, MAX = 900, MAIN_MIN = 420;
  const sidebarW = () => $(".sidebar").getBoundingClientRect().width;
  const clamp = (w) => Math.round(Math.max(MIN, Math.min(w, MAX, window.innerWidth - sidebarW() - MAIN_MIN)));
  const save = (w) => api("/api/settings/chat-width", { json: { width: w } }).catch(() => {});
  let startX = 0, startW = 0;
  handle.addEventListener("pointerdown", (e) => {
    if (e.button !== 0) return;
    startX = e.clientX; startW = $("#chat").getBoundingClientRect().width;
    handle.setPointerCapture(e.pointerId);
    handle.classList.add("dragging"); document.body.classList.add("resizing");
    e.preventDefault();
  });
  handle.addEventListener("pointermove", (e) => {
    if (!handle.hasPointerCapture(e.pointerId)) return;
    root.style.setProperty("--chat-w", clamp(startW + (startX - e.clientX)) + "px");
  });
  const end = (e) => {
    if (!handle.classList.contains("dragging")) return;
    handle.classList.remove("dragging"); document.body.classList.remove("resizing");
    save(Math.round($("#chat").getBoundingClientRect().width));
  };
  handle.addEventListener("pointerup", end);
  handle.addEventListener("lostpointercapture", end);
  handle.addEventListener("dblclick", () => { root.style.removeProperty("--chat-w"); save(null); });
  // keyboard: focus the edge and use the arrow keys
  handle.tabIndex = 0;
  handle.addEventListener("keydown", (e) => {
    if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
    const w = clamp($("#chat").getBoundingClientRect().width + (e.key === "ArrowLeft" ? 20 : -20));
    root.style.setProperty("--chat-w", w + "px"); save(w); e.preventDefault();
  });
  // a window made smaller later never squeezes the document below its minimum
  window.addEventListener("resize", () => {
    const cur = parseInt(getComputedStyle(root).getPropertyValue("--chat-w"));
    if (cur && cur !== clamp(cur)) root.style.setProperty("--chat-w", clamp(cur) + "px");
  });
})();
refresh().then(() => { if (!narrow()) $("#input").focus(); });
setInterval(refresh, 1500);
