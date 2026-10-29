"use strict";

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const store = {
  get(k) { try { return localStorage.getItem(k); } catch { return null; } },
  set(k, v) { try { localStorage.setItem(k, v); } catch { /* private mode */ } },
  del(k) { try { localStorage.removeItem(k); } catch { /* private mode */ } },
};

/* Every request carries X-Requested-With, which the server requires for
   anything that changes state (a cross-site form cannot set it). A 401 shows
   the sign-in screen; a 423 means the paper's key is locked: ask for its
   passphrase, then retry (or resume a decode the server kept waiting). */
async function api(url, opts = {}, retried = false) {
  const res = await fetch(url, { ...opts, headers: { ...(opts.headers || {}), "X-Requested-With": "StegaTrack" } });
  const data = await res.json().catch(() => ({}));
  if (res.status === 401 && data.signin) { showGate(); throw new Error(data.error); }
  if (res.status === 423 && data.locked && !retried) {
    await unlockDialog(data.locked);
    if (data.retry) return api(`/api/decode/${data.retry}/resume`, { method: "POST" }, true);
    return api(url, opts, true);
  }
  if (!res.ok) {
    const err = new Error(data.error || `Request failed (${res.status})`);
    err.data = data;
    throw err;
  }
  return data;
}

let session = null;   // current session summary
let paperFile = null;
let me = null;        // signed-in user {name, role}
let authState = null;

/* ======================= messages editor ======================= */

const msgList = $("#msgList");
const bulk = $("#bulkText");
const examples = ["Centre 017 · JSS College, Mysuru", "Centre 042 · RV College, Bengaluru", "Centre 108 · NIE, Mysuru"];

function addMsg(value = "", focus = false) {
  const row = document.createElement("div");
  row.className = "msg";
  row.innerHTML = `<span class="tagc"></span><input type="text" maxlength="120" placeholder="e.g. ${esc(examples[msgList.children.length % examples.length])}"><button type="button" class="rm" aria-label="Remove">×</button>`;
  const inp = $("input", row);
  inp.value = value;
  inp.addEventListener("input", renumber);
  inp.addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); addMsg("", true); }
  });
  $(".rm", row).addEventListener("click", () => {
    if (msgList.children.length > 1) row.remove(); else inp.value = "";
    renumber();
  });
  msgList.appendChild(row);
  renumber();
  if (focus) inp.focus();
}

function messages() {
  if (!bulk.hidden) return bulk.value.split("\n").map((s) => s.trim()).filter(Boolean);
  return $$("input", msgList).map((i) => i.value.trim()).filter(Boolean);
}

function renumber() {
  $$(".msg", msgList).forEach((r, i) => { $(".tagc", r).textContent = `COPY-${String(i + 1).padStart(3, "0")}`; });
  const n = messages().length;
  $("#msgCount").textContent = n ? `${n} ${n === 1 ? "copy" : "copies"}` : "";
}

$("#addMsg").addEventListener("click", () => {
  if (!bulk.hidden) toggleBulk();
  addMsg("", true);
});

function toggleBulk() {
  const toBulk = bulk.hidden;
  if (toBulk) {
    bulk.value = messages().join("\n");
    msgList.hidden = true; bulk.hidden = false; bulk.focus();
    $("#bulkToggle").textContent = "Edit one by one";
  } else {
    const list = messages();
    msgList.innerHTML = "";
    (list.length ? list : [""]).forEach((m) => addMsg(m));
    msgList.hidden = false; bulk.hidden = true;
    $("#bulkToggle").textContent = "Paste a list";
  }
  renumber();
}
$("#bulkToggle").addEventListener("click", toggleBulk);
bulk.addEventListener("input", renumber);
addMsg(examples[0]);
addMsg(examples[1]);
addMsg(examples[2]);

/* ======================= file drop zones ======================= */

function dropZone(zone, input, onFiles) {
  input.addEventListener("change", () => onFiles([...input.files]));
  ["dragenter", "dragover"].forEach((ev) => zone.addEventListener(ev, (e) => { e.preventDefault(); zone.classList.add("over"); }));
  ["dragleave", "drop"].forEach((ev) => zone.addEventListener(ev, () => zone.classList.remove("over")));
  zone.addEventListener("drop", (e) => { e.preventDefault(); onFiles([...e.dataTransfer.files]); });
}

dropZone($("#paperDrop"), $("#paperInput"), (files) => {
  const f = files.find((x) => /\.pdf$/i.test(x.name));
  if (!f) { $("#encodeErr").textContent = "That is not a PDF."; return; }
  paperFile = f;
  $("#encodeErr").textContent = "";
  $("#paperDrop").classList.add("has");
  $("#paperName").textContent = f.name;
  $("#paperSub").textContent = `${(f.size / 1048576).toFixed(1)} MB · click to replace`;
});

let photoFiles = [];
dropZone($("#photoDrop"), $("#photoInput"), (files) => {
  photoFiles = files.filter((f) => f.type.startsWith("image/") || /\.(pdf|jpe?g|png|webp|bmp|tiff?)$/i.test(f.name)).slice(0, 12);
  $("#photoDrop").classList.toggle("has", photoFiles.length > 0);
  $("#photoName").textContent = photoFiles.length
    ? photoFiles.length === 1 ? photoFiles[0].name : `${photoFiles.length} files selected`
    : "Drop the encoded PDF or photos here, or click to choose";
  $("#upBtn").disabled = !photoFiles.length;
});

/* ======================= encoding ======================= */

$("#encodeForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const err = $("#encodeErr");
  err.textContent = "";
  const msgs = messages();
  if (!paperFile) { err.textContent = "Choose the question paper PDF first."; return; }
  if (!msgs.length) { err.textContent = "Type at least one message to encode."; return; }
  if (new Set(msgs).size !== msgs.length) { err.textContent = "Each message must be different."; return; }
  const p1 = $("#pass1").value, p2 = $("#pass2").value;
  const optional = authState && authState.demo && !p1 && !p2;
  if (!optional) {
    if (p1.length < minPass()) { err.textContent = `The exam key passphrase needs at least ${minPass()} characters.`; return; }
    if (p1 !== p2) { err.textContent = "The two passphrases do not match."; return; }
  }
  const fd = new FormData();
  fd.append("paper", paperFile);
  fd.append("copies", JSON.stringify(msgs));
  fd.append("strength", $("input[name=strength]:checked").value);
  fd.append("passphrase", p1);
  $("#encodeBtn").disabled = true;
  try {
    const s = await api("/api/sessions", { method: "POST", body: fd });
    $("#pass1").value = $("#pass2").value = "";
    passMeter();
    store.set("stegatrack.session", s.id);
    await follow(s);
  } catch (ex) {
    err.textContent = ex.message;
  } finally {
    $("#encodeBtn").disabled = false;
  }
});

async function follow(s) {
  showPanel("progress");
  while (s.state === "working") {
    const p = s.progress || {};
    $("#pStep").textContent = p.step || "Starting…";
    const frac = p.total ? 0.25 + 0.75 * (p.done / p.total) : 0.1;
    $("#pBar").style.width = `${Math.max(5, Math.min(100, frac * 100))}%`;
    await new Promise((r) => setTimeout(r, 700));
    s = await api(`/api/sessions/${s.id}`);
  }
  if (s.state === "failed") {
    showPanel("form");
    $("#encodeErr").textContent = `Encoding failed: ${s.error || "unknown error"}`;
    return;
  }
  $("#pBar").style.width = "100%";
  openSession(s);
}

function showPanel(which) {
  $("#encodeForm").hidden = which !== "form";
  $("#progressCard").hidden = which !== "progress";
  $("#results").hidden = which !== "results";
}

$("#newBtn").addEventListener("click", () => {
  showPanel("form");
  $("#encodeForm").scrollIntoView({ block: "start" });
});

/* passphrase strength: rough guessing-cost estimate from length and variety */
const minPass = () => (authState && authState.min_passphrase) || 12;
function passMeter() {
  const p = $("#pass1").value;
  const pool = [/[a-z]/, /[A-Z]/, /\d/, /[^A-Za-z0-9]/].reduce((n, r, i) => n + (r.test(p) ? [26, 26, 10, 32][i] : 0), 0);
  const bits = p.length * Math.log2(Math.max(pool, 1));
  const lvl = !p ? 0 : p.length < minPass() ? 1 : bits < 60 ? 2 : bits < 80 ? 3 : 4;
  const m = $("#passMeter");
  m.style.width = `${lvl * 25}%`;
  m.className = ["", "weak", "weak", "fair", "strong"][lvl];
  const same = $("#pass2").value && $("#pass2").value !== p ? " The two do not match yet." : "";
  $("#passHint").textContent = (!p
    ? (authState && authState.demo ? "Optional in demo mode. A few unrelated words make a strong passphrase." : "A few unrelated words make a strong passphrase.")
    : ["", `Too short: at least ${minPass()} characters.`, "Weak: add more words.", "Fair.", "Strong."][lvl]) + same;
}
$("#pass1").addEventListener("input", passMeter);
$("#pass2").addEventListener("input", passMeter);

/* ======================= results ======================= */

function openSession(s) {
  session = s;
  store.set("stegatrack.session", s.id);
  showPanel("results");
  const slots = s.pages.reduce((a, p) => a + p.slots, 0);
  $("#rTitle").textContent = s.title;
  $("#rSub").textContent = `${s.copies.length} ${s.copies.length === 1 ? "copy" : "copies"} · ${s.pages.length} ${s.pages.length === 1 ? "page" : "pages"} · ${slots} movable words per copy`;
  $("#zipBtn").href = `/api/sessions/${s.id}/copies.zip`;
  const sec = s.security || {};
  $("#keyBtn").hidden = !sec.scheme;
  $("#keyBtn").href = `/api/sessions/${s.id}/key-backup.zip`;
  $("#rSec").hidden = !sec.scheme;
  if (sec.scheme) {
    const seal = sec.seal === "failed"
      ? `<span class="bad">✕ Exam key files were modified</span>`
      : `<span class="ok">✓ Seal verified</span>`;
    $("#rSec").innerHTML = `<span class="lock">🔒</span> Secured with HMAC-SHA256 · Key ID <b>${esc(sec.key_id)}</b> · ${sec.locked ? "locked" : "unlocked"} · ${seal}`;
  }
  $("#pageChips").innerHTML = s.pages.map((p) =>
    `<span class="chip${p.slots < 40 ? " low" : ""}" title="${p.slots < 40 ? "Few movable words: combine with another page when tracing" : ""}">Page ${p.n} · <b>${p.slots}</b> words</span>`).join("");

  $("#copies").innerHTML = s.copies.map((c) => `
    <div class="copy" data-code="${c.code}">
      <span class="code">${c.code}</span>
      <p class="msgtxt">${esc(c.message)}</p>
      <div class="acts">
        <a class="btn primary small" href="/api/sessions/${s.id}/copies/${c.code}.pdf">Download PDF</a>
        <button class="btn ghost small" type="button" data-view="${c.code}">Inspect</button>
        ${can("investigator", "admin") ? `<button class="btn ghost small" type="button" data-decode="${c.code}">Decode</button>` : ""}
      </div>
    </div>`).join("");
  $$("[data-view]").forEach((b) => b.addEventListener("click", () => {
    $("#vCopy").value = b.dataset.view;
    loadViewer();
    $("#viewer").scrollIntoView({ behavior: "smooth", block: "start" });
  }));

  $$("[data-decode]").forEach((b) => b.addEventListener("click", () => decodeCopy(b.dataset.decode)));

  const copyOpts = s.copies.map((c) => `<option value="${c.code}">${c.code} · ${esc(c.message)}</option>`).join("");
  const pageOpts = s.pages.map((p) => `<option value="${p.n}">Page ${p.n} (${p.slots} words)</option>`).join("");
  $("#vCopy").innerHTML = copyOpts; $("#sCopy").innerHTML = copyOpts;
  $("#vPage").innerHTML = pageOpts; $("#sPage").innerHTML = pageOpts;
  const best = s.pages.reduce((a, p) => (p.slots > a.slots ? p : a), s.pages[0]);
  $("#vPage").value = best.n; $("#sPage").value = best.n;
  loadViewer();

  $("#simNeed").hidden = true;
  $("#simBody").hidden = false;
  $("#verdict").hidden = true;
}

/* ======================= viewer ======================= */

let mode = "compare";
let split = 0.5;
let fullSrc = null;
const fullCache = {};

function previewUrl(kind, full = false) {
  return `/api/sessions/${session.id}/preview/${$("#vPage").value}/${kind}?copy=${$("#vCopy").value}${full ? "&full=1" : ""}`;
}

function loadViewer() {
  if (!session) return;
  const code = $("#vCopy").value;
  const c = session.copies.find((x) => x.code === code);
  $("#vTitle").textContent = `${code} · ${c ? c.message : ""}`;
  $$(".copy").forEach((el) => el.classList.toggle("sel", el.dataset.code === code));
  const locked = !!(session.security && session.security.locked);
  $("#lockedStage").hidden = !locked;
  if (locked) {
    $("#cmp").hidden = $("#reveal").hidden = true;
    $("#vHint").textContent = "Unlock the exam key to compare the original with a marked copy.";
    return;
  }
  $("#imgOrig").src = previewUrl("original");
  $("#imgMarked").src = previewUrl("marked");
  $("#imgReveal").src = previewUrl("reveal");
  $("#cmp").hidden = mode !== "compare";
  $("#reveal").hidden = mode !== "reveal";
  $("#vHint").textContent = mode === "compare"
    ? "Drag the divider to compare. Hold the pointer over the page for a 1:1 magnifier."
    : "Orange words were moved right and blue words left, by 2 px each. Everything else is untouched.";
  setSplit(split);
}

$("#vCopy").addEventListener("change", loadViewer);
$("#vPage").addEventListener("change", loadViewer);
$$("#viewer .tabs button").forEach((b) => b.addEventListener("click", () => {
  mode = b.dataset.mode;
  $$("#viewer .tabs button").forEach((x) => x.classList.toggle("on", x === b));
  loadViewer();
}));

const cmp = $("#cmp");
function setSplit(f) {
  split = Math.max(0, Math.min(1, f));
  $("#cmpTop").style.width = `${split * 100}%`;
  $("#cmpHandle").style.left = `${split * 100}%`;
  $("#imgOrig").style.width = `${cmp.clientWidth}px`;
}
new ResizeObserver(() => setSplit(split)).observe(cmp);
let dragging = false;
cmp.addEventListener("pointerdown", (e) => { dragging = true; cmp.setPointerCapture(e.pointerId); move(e); hideLens(); });
cmp.addEventListener("pointermove", (e) => { if (dragging) move(e); });
cmp.addEventListener("pointerup", () => { dragging = false; });
cmp.addEventListener("keydown", (e) => {
  if (e.key === "ArrowLeft") setSplit(split - 0.05);
  if (e.key === "ArrowRight") setSplit(split + 0.05);
});
cmp.tabIndex = 0;
function move(e) {
  const r = cmp.getBoundingClientRect();
  setSplit((e.clientX - r.left) / r.width);
}

/* magnifier */
const stage = $("#stage");
const lens = $("#lens");
function hideLens() { lens.hidden = true; }
function loadFull(kind) {
  const url = previewUrl(kind, true);
  if (!fullCache[url]) {
    const img = new Image();
    img.src = url;
    fullCache[url] = img;
  }
  return fullCache[url];
}
stage.addEventListener("pointerleave", hideLens);
stage.addEventListener("pointermove", (e) => {
  if (dragging || e.pointerType === "touch") return hideLens();
  const r = stage.getBoundingClientRect();
  const x = e.clientX - r.left, y = e.clientY - r.top;
  const kind = mode === "reveal" ? "reveal" : x / r.width < split ? "original" : "marked";
  const img = loadFull(kind);
  if (!img.complete || !img.naturalWidth) { hideLens(); img.onload = () => {}; return; }
  const k = img.naturalWidth / r.width;
  const L = 230;
  lens.hidden = false;
  lens.style.left = `${x - L / 2}px`;
  lens.style.top = `${y - L / 2}px`;
  lens.style.backgroundImage = `url("${img.src}")`;
  lens.style.backgroundSize = `${img.naturalWidth}px auto`;
  lens.style.backgroundPosition = `${-(x * k - L / 2)}px ${-(y * k - L / 2)}px`;
  fullSrc = img.src;
});

/* ======================= tracing ======================= */

$("#stageUnlock").addEventListener("click", async () => {
  try {
    const s = await unlockDialog({ id: session.id, title: session.title });
    if (s) openSession(s);
  } catch { /* cancelled */ }
});

$$("[data-ttab]").forEach((b) => b.addEventListener("click", () => {
  $$("[data-ttab]").forEach((x) => x.classList.toggle("on", x === b));
  ["sim", "upload", "verify"].forEach((t) => { $(`#ttab-${t}`).hidden = b.dataset.ttab !== t; });
  $("#traceErr").textContent = "";
  $("#sealBlocked").hidden = true;
}));

async function runTrace(req, caption) {
  $("#traceErr").textContent = "";
  $("#sealBlocked").hidden = true;
  $("#verdict").hidden = true;
  $("#traceBusy").hidden = false;
  $("#simBtn").disabled = $("#upBtn").disabled = true;
  try {
    const r = await req();
    showVerdict(r, caption);
  } catch (ex) {
    if (ex.data && ex.data.seal === "failed") {
      const box = $("#sealBlocked");
      box.innerHTML = `<b>✕ Exam key files were modified. Tracing blocked.</b>
        <p>${esc(ex.data.paper ? ex.data.paper.title : "")}: the signed manifest no longer matches the files, so no verdict is given.</p>
        <ul>${(ex.data.problems || []).map((p) => `<li>${esc(p)}</li>`).join("")}</ul>`;
      box.hidden = false;
    } else if (ex.message !== "cancelled") {
      $("#traceErr").textContent = ex.message;
    }
  } finally {
    $("#traceBusy").hidden = true;
    $("#simBtn").disabled = false;
    $("#upBtn").disabled = !photoFiles.length;
  }
}

$("#simBtn").addEventListener("click", () => {
  const body = { copy: $("#sCopy").value, page: +$("#sPage").value, preset: $("#sPreset").value, crop: $("#sCrop").value };
  const cap = `Simulated: ${$("#sPreset").selectedOptions[0].text.toLowerCase()}, ${$("#sCrop").selectedOptions[0].text.toLowerCase()} of page ${body.page}`;
  runTrace(() => api(`/api/sessions/${session.id}/simulate`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  }), cap);
});

function decodeFiles(files, caption, truth) {
  const fd = new FormData();
  files.forEach((f) => fd.append("files", f));
  if (session) fd.append("session", session.id);
  return runTrace(async () => {
    const r = await api("/api/decode", { method: "POST", body: fd });
    if (truth) r.truth = truth;
    return r;
  }, caption);
}

$("#upBtn").addEventListener("click", () => {
  decodeFiles(photoFiles, photoFiles.length === 1 ? photoFiles[0].name : `${photoFiles.length} uploaded files`);
});

/* decode a copy's own encoded PDF, exactly as it downloads */
async function decodeCopy(code) {
  $("#trace").scrollIntoView({ behavior: "smooth", block: "start" });
  $$("[data-ttab]").forEach((x) => x.classList.toggle("on", x.dataset.ttab === "upload"));
  $("#ttab-upload").hidden = false;
  $("#ttab-sim").hidden = true;
  try {
    const res = await fetch(`/api/sessions/${session.id}/copies/${code}.pdf`);
    if (!res.ok) throw new Error("Could not fetch the encoded PDF.");
    const file = new File([await res.blob()], `${code}.pdf`, { type: "application/pdf" });
    decodeFiles([file], `Encoded PDF of ${code}, as downloaded`, code);
  } catch (ex) {
    $("#traceErr").textContent = ex.message;
  }
}

function oddsText(lp) {
  if (lp <= -1) {
    const n = Math.floor(-lp);
    return n > 300 ? "< 1 in 10³⁰⁰" : `1 in 10${String(n).replace(/\d/g, (d) => "⁰¹²³⁴⁵⁶⁷⁸⁹"[d])}`;
  }
  const p = Math.pow(10, lp);
  return p >= 0.995 ? "≈ 1" : p.toFixed(2);
}

function showVerdict(r, caption) {
  const top = r.ranking[0];
  const status = r.status;
  $("#vBadge").className = `badge ${status}`;
  $("#vBadge").textContent = status.replace("_", " ");
  const msg = $("#vMsg");
  msg.classList.remove("none");
  $(".v-label").textContent = "Decoded message";
  if (status === "MATCH") {
    msg.textContent = r.matched[0].message;
  } else if (status === "MULTIPLE_MATCHES") {
    msg.textContent = r.matched.map((m) => m.message).join("  +  ");
    $(".v-label").textContent = "Decoded messages (mixed copies)";
  } else if (status === "INCONCLUSIVE") {
    $(".v-label").textContent = "Leading suspect, not proven";
    msg.textContent = top.message;
  } else {
    msg.textContent = "No registered copy matches";
    msg.classList.add("none");
  }

  const truth = $("#vTruth");
  if (r.truth) {
    const named = r.matched.map((m) => m.code);
    const ok = status === "MATCH" && named[0] === r.truth && (!r.paper || r.paper.id === session.id);
    const t = session.copies.find((c) => c.code === r.truth);
    truth.hidden = false;
    truth.className = `v-truth ${ok || (status !== "MATCH" && !named.length) ? "ok" : "bad"}`;
    truth.textContent = ok
      ? `✓ Correct: this really is ${r.truth}.`
      : named.length && !named.includes(r.truth)
        ? `✗ Wrong copy named: the leak was ${r.truth}.`
        : `The leak was ${r.truth} (${t ? t.message : ""}). Not enough evidence to name it, so nobody is accused.`;
  } else {
    truth.hidden = true;
  }

  const pagesRead = r.photos.filter((p) => p.page != null).length;
  $("#vPaper").textContent = r.paper
    ? pagesRead
      ? `Paper: ${r.paper.title} · ${pagesRead} of ${r.photos.length} ${r.photos.length === 1 ? "image" : "pages/images"} recognised`
      : "None of the saved papers was recognised in this upload."
    : "";

  const lead = r.matched[0] || top;
  $("#vZ").textContent = lead ? lead.z.toFixed(1) : "–";
  $("#vP").textContent = lead ? oddsText(lead.log10_false_alarm) : "–";
  $("#vWords").textContent = r.slots_read;
  $("#vTime").textContent = r.seconds ?? "–";

  const unread = r.photos.filter((p) => p.page == null).length;
  const expl = {
    MATCH: `Only one copy's secret pattern lines up with the measured word shifts. A MATCH needs z ≥ ${r.z_match} here, after correcting for all ${r.copies_registered} registered copies.`,
    MULTIPLE_MATCHES: "Two or more copies each match strongly in different parts of the evidence, so the leak was assembled from several copies.",
    INCONCLUSIVE: `The top copy scores above chance but below the MATCH line (z ${r.z_match}). Add more photos or more of the page.`,
    NO_MATCH: r.slots_read ? "No copy scores higher than chance. Either the paper is unmarked (an original) or the photo is too poor." : "No saved exam page was recognised. Encode this paper first, or check the photo shows a whole page area.",
  }[status];
  $("#vExpl").textContent = expl + (unread ? ` ${unread} photo(s) could not be matched to a page.` : "");

  const zmax = Math.max(r.z_match * 1.25, ...r.ranking.map((e) => e.z), 1);
  const pct = (z) => `${Math.max(0, z) / zmax * 100}%`;
  $("#rank").innerHTML = r.ranking.map((e, i) => `
    <div class="rk${i === 0 ? " top" : ""}${i === 0 && status === "MATCH" ? " ok" : ""}">
      <span class="nm" title="${esc(e.message)}"><small>${e.code}</small>${esc(e.message)}</span>
      <span class="trk"><i style="width:0" data-w="${pct(e.z)}"></i><span class="th" style="left:${pct(r.z_match)}"></span></span>
      <span class="zv">${e.z.toFixed(1)}</span>
    </div>`).join("") +
    `<p class="rank-note">Bars show each copy's z score; the dark line is the MATCH threshold (z ${r.z_match}).${r.copies_registered > r.ranking.length ? ` Top ${r.ranking.length} of ${r.copies_registered} shown.` : ""}</p>`;
  requestAnimationFrame(() => $$("#rank .trk i").forEach((i) => { i.style.width = i.dataset.w; }));

  const tm = r.tamper || {};
  $("#vTamper").hidden = !tm.suspected;
  $("#vTamper").innerHTML = tm.suspected
    ? `<b>⚠ Page appears deliberately altered</b><span>${esc((tm.reasons || []).join("; "))}. The verdict uses only the evidence that remains; treat this leak as tampered with.</span>`
    : "";

  const rep = r.report;
  $("#vSign").hidden = !rep;
  if (rep) {
    const when = new Date(rep.issued_at).toLocaleString();
    $("#vSigned").innerHTML = `<span class="tick">✓</span> Signed by <b>${esc(rep.signer)}</b> · key ${esc(rep.key_id)} · ${esc(when)}`;
    $("#repPdf").href = `/api/reports/${rep.id}.pdf`;
    $("#repJson").href = `/api/reports/${rep.id}.json`;
    $("#vSeal").hidden = r.seal !== "ok";
    $("#vSeal").textContent = "✓ Exam key seal verified: no file of this paper's key was changed.";
    $("#vEvidence").innerHTML = rep.evidence.map((e) =>
      `<div><span class="fn" title="${esc(e.name)}">${esc(e.name)}</span><code title="SHA-256 ${esc(e.sha256)}">${esc(e.sha256.slice(0, 16))}…${esc(e.sha256.slice(-8))}</code></div>`).join("");
  }

  const ph = r.photos.find((p) => p.page != null) || r.photos[0];
  $("#vPhoto").src = ph ? ph.url : "";
  $("#vPhotoCap").textContent = r.photos.length > 1
    ? `${caption} · ${r.photos.filter((p) => p.page != null).map((p) => `page ${p.page}: ${p.slots_read}/${p.slots_on_page} words`).join(" · ")}`
    : caption + (ph && ph.page ? ` · recognised as page ${ph.page}, ${ph.slots_read} of ${ph.slots_on_page} words read` : "");
  $("#verdict").hidden = false;
  $("#verdict").scrollIntoView({ behavior: "smooth", block: "nearest" });
}

/* ======================= sessions drawer ======================= */

async function openDrawer() {
  $("#drawer").hidden = false;
  const list = $("#sessionList");
  list.innerHTML = `<p class="muted small">Loading…</p>`;
  const items = await api("/api/sessions").catch(() => []);
  if (!items.length) { list.innerHTML = `<p class="muted">No papers encoded yet.</p>`; return; }
  list.innerHTML = items.map((s) => {
    const sec = s.security || {};
    const lock = sec.scheme ? `<span class="keyid" title="Exam key ${esc(sec.key_id)}">${sec.locked ? "🔒" : "🔓"} ${esc(sec.key_id)}</span>` : "";
    return `
    <div class="sess">
      <div class="grow"><b>${esc(s.title)}</b><span>${s.copies.length} copies · ${s.state === "ready" ? `${s.pages.length} pages` : s.state} · ${new Date(s.created * 1000).toLocaleString()}</span>${lock}</div>
      ${s.state === "ready" ? `<button class="btn ghost small" data-open="${s.id}">Open</button>` : ""}
      ${can("issuer", "admin") ? `<button class="del" data-del="${s.id}" title="Delete this paper and its private key">Delete</button>` : ""}
    </div>`;
  }).join("");
  $$("[data-open]", list).forEach((b) => b.addEventListener("click", async () => {
    openSession(await api(`/api/sessions/${b.dataset.open}`));
    $("#drawer").hidden = true;
    $("#encode").scrollIntoView({ behavior: "smooth" });
  }));
  $$("[data-del]", list).forEach((b) => b.addEventListener("click", async () => {
    if (!confirm("Delete this paper, its marked copies and its private key? Leaks of it can no longer be traced.")) return;
    await api(`/api/sessions/${b.dataset.del}`, { method: "DELETE" });
    if (session && session.id === b.dataset.del) {
      session = null; store.del("stegatrack.session"); showPanel("form"); $("#simNeed").hidden = false; $("#simBody").hidden = true; $("#verdict").hidden = true;
    }
    openDrawer();
  }));
}
$("#sessionsBtn").addEventListener("click", openDrawer);
$$("[data-open-sessions]").forEach((b) => b.addEventListener("click", openDrawer));
$("#drawerClose").addEventListener("click", () => { $("#drawer").hidden = true; });
$("#drawer").addEventListener("click", (e) => { if (e.target.id === "drawer") $("#drawer").hidden = true; });
document.addEventListener("keydown", (e) => { if (e.key === "Escape") $("#drawer").hidden = true; });

/* resume the last paper */
async function resumeLast() {
  const id = store.get("stegatrack.session");
  if (!id) return;
  try {
    const s = await api(`/api/sessions/${id}`);
    if (s.state === "ready") openSession(s);
    else if (s.state === "working") follow(s);
  } catch { store.del("stegatrack.session"); }
}

/* ======================= dialogs ======================= */

let closeModal = () => {};
function openModal(title, html, onClose) {
  $("#modalTitle").textContent = title;
  $("#modalBody").innerHTML = html;
  $("#modal").hidden = false;
  closeModal = (why) => { $("#modal").hidden = true; closeModal = () => {}; if (onClose) onClose(why); };
  const first = $("#modalBody input, #modalBody select, #modalBody button");
  if (first) first.focus();
}
$("#modalClose").addEventListener("click", () => closeModal("cancel"));
$("#modal").addEventListener("click", (e) => { if (e.target.id === "modal") closeModal("cancel"); });
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !$("#modal").hidden) closeModal("cancel"); });

/* asks for a paper's passphrase; resolves with the unlocked session summary */
function unlockDialog(paper) {
  return new Promise((resolve, reject) => {
    let done = false;
    openModal("Unlock exam key", `
      <form id="unlockForm" class="stack">
        <p class="muted">“${esc(paper.title)}” has a sealed exam key. Enter the passphrase chosen when it was encoded. It stays unlocked for 30 minutes in this sign-in only.</p>
        <label class="fld"><span>Passphrase</span><input type="password" id="unlockPass" autocomplete="off" required></label>
        <p class="err" id="unlockErr" role="alert"></p>
        <div class="row-end"><button class="btn ghost" type="button" data-cancel>Cancel</button><button class="btn primary" type="submit">Unlock</button></div>
      </form>`, () => { if (!done) reject(new Error("cancelled")); });
    $("[data-cancel]", $("#modalBody")).addEventListener("click", () => closeModal("cancel"));
    $("#unlockForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const btn = $("#unlockForm button[type=submit]");
      btn.disabled = true;
      try {
        const s = await api(`/api/sessions/${paper.id}/unlock`, {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ passphrase: $("#unlockPass").value }),
        }, true);
        done = true;
        closeModal("ok");
        if (session && session.id === s.id) { session = s; }
        resolve(s);
      } catch (ex) {
        $("#unlockErr").textContent = ex.message;
        btn.disabled = false;
      }
    });
  });
}

/* ======================= verify a report (public) ======================= */

function mountVerify(slot) {
  slot.innerHTML = `
    <p class="muted">Anyone can check a StegaTrack evidence report: no sign-in and no secret is needed. Drop the signed report (PDF or JSON) here.</p>
    <label class="drop slim vdrop">
      <input type="file" accept="application/pdf,.pdf,application/json,.json" hidden>
      <span class="drop-title">Drop a report here, or click to choose</span>
      <span class="drop-sub">The signature covers every number in the report</span>
    </label>
    <div class="vres" hidden></div>`;
  const zone = $(".vdrop", slot), input = $("input", slot), out = $(".vres", slot);
  dropZone(zone, input, async (files) => {
    if (!files.length) return;
    const fd = new FormData();
    fd.append("file", files[0]);
    $(".drop-title", zone).textContent = files[0].name;
    out.hidden = false;
    out.className = "vres";
    out.textContent = "Checking the signature…";
    try {
      const r = await api("/api/verify", { method: "POST", body: fd });
      const rep = r.report || {};
      out.className = `vres ${r.valid ? "good" : "bad"}`;
      out.innerHTML = `<b>${r.valid ? "✓ Genuine and unaltered" : "✕ Not valid"}</b><p>${esc(r.reason)}</p>` + (rep.id ? `
        <dl>
          <dt>Report</dt><dd>${esc(rep.id)} · ${esc(rep.issued_at || "")}</dd>
          <dt>Paper</dt><dd>${esc(rep.paper || "")}</dd>
          <dt>Verdict</dt><dd>${esc(rep.verdict || "")}${(rep.decoded || []).length ? ` · ${rep.decoded.map((d) => `${esc(d.message)} (z ${d.z})`).join(", ")}` : ""}</dd>
          <dt>Evidence</dt><dd>${(rep.evidence || []).map((e) => `${esc(e.name)} <code>${esc(e.sha256.slice(0, 16))}…</code>`).join("<br>")}</dd>
          ${rep.tamper && rep.tamper.suspected ? `<dt>Warning</dt><dd>Page appeared deliberately altered</dd>` : ""}
        </dl>${r.valid ? "" : "<p class=\"small\">Only the details above come from the report itself; do not rely on them unless it is genuine.</p>"}` : "");
    } catch (ex) {
      out.className = "vres bad";
      out.textContent = ex.message;
    }
  });
}
$$(".verify-slot").forEach(mountVerify);

/* ======================= sign-in and roles ======================= */

const can = (...roles) => !!me && roles.includes(me.role);

function applyRoles() {
  $$("[data-roles]").forEach((el) => { el.hidden = !me || !el.dataset.roles.split(" ").includes(me.role); });
}

function showGate() {
  me = null;
  $("#gate").hidden = false;
  const setup = authState && authState.setup;
  $("#setupForm").hidden = !setup;
  $("#loginForm").hidden = !!setup;
  $("#gateVerify").hidden = true;
  $("#gateSwap").textContent = "Verify a report without signing in";
  $("#liCodeRow").hidden = true;
  (setup ? $("#suUser") : $("#liUser")).focus();
}

$("#gateSwap").addEventListener("click", () => {
  const toVerify = $("#gateVerify").hidden;
  $("#gateVerify").hidden = !toVerify;
  $("#loginForm").hidden = toVerify || !!(authState && authState.setup);
  $("#setupForm").hidden = toVerify || !(authState && authState.setup);
  $("#gateSwap").textContent = toVerify ? "Back to sign-in" : "Verify a report without signing in";
});

$("#loginForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  $("#liErr").textContent = "";
  const body = { username: $("#liUser").value.trim(), password: $("#liPass").value, code: $("#liCode").value };
  try {
    const r = await api("/api/auth/login", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    if (r.need_code) { $("#liCodeRow").hidden = false; $("#liCode").focus(); return; }
    $("#liPass").value = $("#liCode").value = "";
    await boot();
  } catch (ex) { $("#liErr").textContent = ex.message; }
});

$("#setupForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  $("#suErr").textContent = "";
  if ($("#suPass").value !== $("#suPass2").value) { $("#suErr").textContent = "The two passwords do not match."; return; }
  try {
    await api("/api/auth/setup", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username: $("#suUser").value.trim(), password: $("#suPass").value }) });
    $("#suPass").value = $("#suPass2").value = "";
    await boot();
  } catch (ex) { $("#suErr").textContent = ex.message; }
});

/* user menu */
$("#whoBtn").addEventListener("click", () => {
  const open = $("#whoMenu").hidden;
  $("#whoMenu").hidden = !open;
  $("#whoBtn").setAttribute("aria-expanded", String(open));
});
document.addEventListener("click", (e) => { if (!e.target.closest("#who")) $("#whoMenu").hidden = true; });
$$("#whoMenu [data-act]").forEach((b) => b.addEventListener("click", () => {
  $("#whoMenu").hidden = true;
  ({ totp: totpDialog, password: passwordDialog, users: usersDialog, activity: activityDialog, logout })[b.dataset.act]();
}));

async function logout() {
  await api("/api/auth/logout", { method: "POST" }).catch(() => {});
  session = null;
  store.del("stegatrack.session");
  location.reload();
}

const post = (url, body) => api(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });

async function totpDialog() {
  if (authState.demo) { openModal("Two-factor sign-in", `<p class="muted">Not available in demo mode.</p>`); return; }
  if (authState.user.totp) {
    openModal("Two-factor sign-in", `<p class="ok-line">✓ Two-factor sign-in is on for your account.</p><p class="muted small">To move it to a new phone, ask an admin to reset it, then set it up again.</p>`);
    return;
  }
  const t = await post("/api/account/totp/begin", {});
  openModal("Set up two-factor sign-in", `
    <form id="totpForm" class="stack">
      <p class="muted">Scan this with an authenticator app (Google Authenticator, Microsoft Authenticator, Aegis…), then type the 6-digit code it shows.</p>
      <div class="qr"><img src="${t.qr}" alt="QR code for the authenticator app"><div><span class="muted small">Or enter this key by hand</span><code class="secret">${esc(t.secret.replace(/(.{4})/g, "$1 ").trim())}</code></div></div>
      <label class="fld"><span>Code from the app</span><input id="totpCode" inputmode="numeric" maxlength="7" autocomplete="one-time-code" required></label>
      <p class="err" id="totpErr" role="alert"></p>
      <div class="row-end"><button class="btn primary" type="submit">Turn on</button></div>
    </form>`);
  $("#totpForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await post("/api/account/totp/confirm", { code: $("#totpCode").value });
      authState.user.totp = true;
      openModal("Two-factor sign-in", `<p class="ok-line">✓ Two-factor sign-in is on. From now on you will be asked for a code when you sign in.</p>`);
    } catch (ex) { $("#totpErr").textContent = ex.message; }
  });
}

function passwordDialog() {
  if (authState.demo) { openModal("Change password", `<p class="muted">Not available in demo mode.</p>`); return; }
  openModal("Change password", `
    <form id="pwForm" class="stack">
      <label class="fld"><span>Current password</span><input type="password" id="pwOld" autocomplete="current-password" required></label>
      <label class="fld"><span>New password (at least 10 characters)</span><input type="password" id="pwNew" autocomplete="new-password" required></label>
      <label class="fld"><span>Repeat new password</span><input type="password" id="pwNew2" autocomplete="new-password" required></label>
      <p class="err" id="pwErr" role="alert"></p>
      <div class="row-end"><button class="btn primary" type="submit">Change</button></div>
    </form>`);
  $("#pwForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    if ($("#pwNew").value !== $("#pwNew2").value) { $("#pwErr").textContent = "The two new passwords do not match."; return; }
    try {
      await post("/api/account/password", { old: $("#pwOld").value, new: $("#pwNew").value });
      openModal("Change password", `<p class="ok-line">✓ Password changed.</p>`);
    } catch (ex) { $("#pwErr").textContent = ex.message; }
  });
}

async function usersDialog() {
  const { users, roles } = await api("/api/users");
  const roleOpts = (sel) => roles.map((r) => `<option value="${r.id}"${r.id === sel ? " selected" : ""}>${r.label}</option>`).join("");
  openModal("Users and roles", `
    <p class="muted small">Issuers create marked papers. Investigators trace leaks. Admins can do both, manage users and read the activity log.</p>
    <table class="tbl">
      <thead><tr><th>User</th><th>Role</th><th>Two-factor</th><th></th></tr></thead>
      <tbody>${users.map((u) => `
        <tr data-u="${esc(u.name)}">
          <td><b>${esc(u.name)}</b>${u.name === me.name ? ' <span class="muted small">(you)</span>' : ""}</td>
          <td><select data-role>${roleOpts(u.role)}</select></td>
          <td>${u.totp ? `On <button class="link small" type="button" data-reset>reset</button>` : '<span class="muted">Off</span>'}</td>
          <td>${u.name === me.name ? "" : '<button class="del" type="button" data-remove>Remove</button>'}</td>
        </tr>`).join("")}</tbody>
    </table>
    <form id="addUser" class="add-user">
      <h4>Add a user</h4>
      <div class="add-grid">
        <input id="nuName" placeholder="User name" autocomplete="off" required>
        <input id="nuPass" type="password" placeholder="Temporary password (10+)" autocomplete="new-password" required>
        <select id="nuRole">${roleOpts("investigator")}</select>
        <button class="btn primary small" type="submit">Add</button>
      </div>
      <p class="err" id="nuErr" role="alert"></p>
    </form>`);
  const body = $("#modalBody");
  $$("tr[data-u]", body).forEach((tr) => {
    const name = tr.dataset.u;
    $("[data-role]", tr).addEventListener("change", async (e) => {
      try { await post(`/api/users/${encodeURIComponent(name)}`, { role: e.target.value }); } catch (ex) { alert(ex.message); usersDialog(); }
    });
    const reset = $("[data-reset]", tr);
    if (reset) reset.addEventListener("click", async () => {
      if (!confirm(`Reset two-factor sign-in for ${name}? They will set it up again.`)) return;
      await post(`/api/users/${encodeURIComponent(name)}`, { reset_totp: true }); usersDialog();
    });
    const rm = $("[data-remove]", tr);
    if (rm) rm.addEventListener("click", async () => {
      if (!confirm(`Remove ${name}? They are signed out at once.`)) return;
      await api(`/api/users/${encodeURIComponent(name)}`, { method: "DELETE" }); usersDialog();
    });
  });
  $("#addUser").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await post("/api/users", { username: $("#nuName").value.trim(), password: $("#nuPass").value, role: $("#nuRole").value });
      usersDialog();
    } catch (ex) { $("#nuErr").textContent = ex.message; }
  });
}

async function activityDialog() {
  const { entries, intact } = await api("/api/activity");
  openModal("Activity log", `
    <p class="${intact ? "ok-line" : "bad-line"}">${intact ? "✓ Log chain intact: no entry has been edited or removed." : "✕ The log chain is broken: an entry was edited or removed."}</p>
    <div class="tbl-wrap"><table class="tbl log">
      <thead><tr><th>When</th><th>User</th><th>Action</th><th>Details</th></tr></thead>
      <tbody>${entries.map((e) => `<tr><td>${esc(new Date(e.t * 1000).toLocaleString())}</td><td>${esc(e.user)}</td><td>${esc(e.action)}</td><td>${esc(e.detail)}</td></tr>`).join("") || '<tr><td colspan="4" class="muted">Nothing yet.</td></tr>'}</tbody>
    </table></div>`);
}

async function boot() {
  authState = await api("/api/auth/state");
  $("#demoBar").hidden = !authState.demo;
  passMeter();
  if (!authState.user) { showGate(); applyRoles(); return; }
  me = authState.user;
  $("#gate").hidden = true;
  $("#who").hidden = false;
  $("#whoAvatar").textContent = me.name.slice(0, 1).toUpperCase();
  $("#whoName").textContent = me.name;
  $("#whoRole").textContent = authState.demo ? "Demo · Admin" : me.role_label;
  $$("#whoMenu [data-act=totp], #whoMenu [data-act=password]").forEach((b) => { b.hidden = authState.demo; });
  applyRoles();
  await resumeLast();
}

boot();
