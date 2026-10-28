"use strict";

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const store = {
  get(k) { try { return localStorage.getItem(k); } catch { return null; } },
  set(k, v) { try { localStorage.setItem(k, v); } catch { /* private mode */ } },
  del(k) { try { localStorage.removeItem(k); } catch { /* private mode */ } },
};

async function api(url, opts = {}) {
  const res = await fetch(url, opts);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`);
  return data;
}

let session = null;   // current session summary
let paperFile = null;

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
  const fd = new FormData();
  fd.append("paper", paperFile);
  fd.append("copies", JSON.stringify(msgs));
  fd.append("strength", $("input[name=strength]:checked").value);
  $("#encodeBtn").disabled = true;
  try {
    const s = await api("/api/sessions", { method: "POST", body: fd });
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

/* ======================= results ======================= */

function openSession(s) {
  session = s;
  store.set("stegatrack.session", s.id);
  showPanel("results");
  const slots = s.pages.reduce((a, p) => a + p.slots, 0);
  $("#rTitle").textContent = s.title;
  $("#rSub").textContent = `${s.copies.length} ${s.copies.length === 1 ? "copy" : "copies"} · ${s.pages.length} ${s.pages.length === 1 ? "page" : "pages"} · ${slots} movable words per copy`;
  $("#zipBtn").href = `/api/sessions/${s.id}/copies.zip`;
  $("#pageChips").innerHTML = s.pages.map((p) =>
    `<span class="chip${p.slots < 40 ? " low" : ""}" title="${p.slots < 40 ? "Few movable words: combine with another page when tracing" : ""}">Page ${p.n} · <b>${p.slots}</b> words</span>`).join("");

  $("#copies").innerHTML = s.copies.map((c) => `
    <div class="copy" data-code="${c.code}">
      <span class="code">${c.code}</span>
      <p class="msgtxt">${esc(c.message)}</p>
      <div class="acts">
        <a class="btn primary small" href="/api/sessions/${s.id}/copies/${c.code}.pdf">Download PDF</a>
        <button class="btn ghost small" type="button" data-decode="${c.code}">Decode</button>
        <button class="btn ghost small" type="button" data-view="${c.code}">Inspect</button>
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

$$("[data-ttab]").forEach((b) => b.addEventListener("click", () => {
  $$("[data-ttab]").forEach((x) => x.classList.toggle("on", x === b));
  $("#ttab-sim").hidden = b.dataset.ttab !== "sim";
  $("#ttab-upload").hidden = b.dataset.ttab !== "upload";
  $("#traceErr").textContent = "";
}));

async function runTrace(req, caption) {
  $("#traceErr").textContent = "";
  $("#verdict").hidden = true;
  $("#traceBusy").hidden = false;
  $("#simBtn").disabled = $("#upBtn").disabled = true;
  try {
    const r = await req();
    showVerdict(r, caption);
  } catch (ex) {
    $("#traceErr").textContent = ex.message;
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
  list.innerHTML = items.map((s) => `
    <div class="sess">
      <div class="grow"><b>${esc(s.title)}</b><span>${s.copies.length} copies · ${s.state === "ready" ? `${s.pages.length} pages` : s.state} · ${new Date(s.created * 1000).toLocaleString()}</span></div>
      ${s.state === "ready" ? `<button class="btn ghost small" data-open="${s.id}">Open</button>` : ""}
      <button class="del" data-del="${s.id}" title="Delete this paper and its private key">Delete</button>
    </div>`).join("");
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
(async () => {
  const id = store.get("stegatrack.session");
  if (!id) return;
  try {
    const s = await api(`/api/sessions/${id}`);
    if (s.state === "ready") openSession(s);
    else if (s.state === "working") follow(s);
  } catch { store.del("stegatrack.session"); }
})();
