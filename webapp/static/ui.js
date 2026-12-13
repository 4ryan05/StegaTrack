"use strict";
/* Presentation-only behaviour: theme toggle, scroll effects, the hero demo,
   the CLI copy button and the live encode/decode visualiser. Nothing here
   talks to the server; app.js owns all of that. */
(() => {
  const q = (s, el = document) => el.querySelector(s);
  const qa = (s, el = document) => [...el.querySelectorAll(s)];
  const root = document.documentElement;
  const calm = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const save = (k, v) => { try { localStorage.setItem(k, v); } catch { /* private mode */ } };
  const load = (k) => { try { return localStorage.getItem(k); } catch { return null; } };

  /* ---------------- theme ---------------- */
  const themeBtn = q("#themeBtn");
  function labelTheme() {
    const dark = root.dataset.theme !== "light";
    themeBtn.setAttribute("aria-label", dark ? "Switch to light mode" : "Switch to dark mode");
  }
  function setTheme(next, ev) {
    const apply = () => { root.dataset.theme = next; labelTheme(); };
    if (calm()) { apply(); return; }
    if (document.startViewTransition && ev) {
      const r = themeBtn.getBoundingClientRect();
      const x = r.left + r.width / 2, y = r.top + r.height / 2;
      const end = Math.hypot(Math.max(x, innerWidth - x), Math.max(y, innerHeight - y));
      const t = document.startViewTransition(apply);
      t.ready.then(() => {
        root.animate({ clipPath: [`circle(0 at ${x}px ${y}px)`, `circle(${end}px at ${x}px ${y}px)`] },
          { duration: 650, easing: "cubic-bezier(.2,.75,.2,1)", pseudoElement: "::view-transition-new(root)" });
      }).catch(() => {});
      return;
    }
    root.classList.add("theming");
    apply();
    setTimeout(() => root.classList.remove("theming"), 520);
  }
  themeBtn.addEventListener("click", (e) => {
    const next = root.dataset.theme === "light" ? "dark" : "light";
    save("stegatrack.theme", next);
    setTheme(next, e);
  });
  window.matchMedia("(prefers-color-scheme: light)").addEventListener("change", (m) => {
    if (!load("stegatrack.theme")) setTheme(m.matches ? "light" : "dark");
  });
  labelTheme();

  /* ---------------- scroll: progress bar, active link, reveals ---------------- */
  const bar = q("#scrollProgress");
  let ticking = false;
  addEventListener("scroll", () => {
    if (ticking) return;
    ticking = true;
    requestAnimationFrame(() => {
      const max = document.documentElement.scrollHeight - innerHeight;
      bar.style.transform = `scaleX(${max > 0 ? scrollY / max : 0})`;
      ticking = false;
    });
  }, { passive: true });

  const links = qa(".links a");
  const spy = new IntersectionObserver((entries) => {
    entries.forEach((en) => {
      if (!en.isIntersecting) return;
      links.forEach((a) => a.classList.toggle("on", a.getAttribute("href") === `#${en.target.id}`));
    });
  }, { rootMargin: "-45% 0px -50% 0px" });
  links.forEach((a) => { const s = q(a.getAttribute("href")); if (s) spy.observe(s); });

  qa("[data-reveal]").forEach((el) => {
    const sibs = qa(":scope > [data-reveal]", el.parentElement);
    const i = sibs.indexOf(el);
    if (i > 0) el.style.setProperty("--d", `${Math.min(i, 5) * 0.08}s`);
  });
  if ("IntersectionObserver" in window) {
    const rev = new IntersectionObserver((entries) => {
      entries.forEach((en) => { if (en.isIntersecting) { en.target.classList.add("in"); rev.unobserve(en.target); } });
    }, { rootMargin: "0px 0px -8% 0px", threshold: 0.08 });
    qa("[data-reveal]").forEach((el) => rev.observe(el));
  } else {
    qa("[data-reveal]").forEach((el) => el.classList.add("in"));
  }

  /* ---------------- hero ---------------- */
  const hero = q(".hero"), grid = q(".hero-grid");
  let raf = 0;
  hero.addEventListener("pointermove", (e) => {
    if (raf || e.pointerType === "touch") return;
    raf = requestAnimationFrame(() => {
      const r = hero.getBoundingClientRect();
      grid.style.setProperty("--mx", `${e.clientX - r.left}px`);
      grid.style.setProperty("--my", `${e.clientY - r.top}px`);
      raf = 0;
    });
  });
  const revealBtn = q("#heroReveal"), demo = q("#heroDemo");
  revealBtn.addEventListener("click", () => {
    const on = !demo.classList.contains("rv");
    demo.classList.toggle("rv", on);
    revealBtn.setAttribute("aria-pressed", String(on));
    revealBtn.textContent = on ? "Hide marks" : "Reveal marks";
  });

  /* ---------------- CLI copy ---------------- */
  const copyBtn = q("#cliCopy");
  copyBtn.addEventListener("click", async () => {
    const text = q("#cliText").textContent.split("\n").map((l) => l.replace(/^\$\s?/, "")).join("\n");
    try { await navigator.clipboard.writeText(text); copyBtn.textContent = "Copied"; } catch { copyBtn.textContent = "Select and copy"; }
    setTimeout(() => { copyBtn.textContent = "Copy"; }, 1600);
  });

  /* ================= live visualiser (toy model) ================= */
  const TEXT = "Q7. A uniform rod of length 1.2 m and mass 3 kg is pivoted at one end and released from rest in a horizontal position. Find the angular speed of the rod as it passes through the vertical, the linear speed of its free end at that instant, and the reaction force exerted by the pivot. Neglect friction at the pivot and air resistance throughout the motion.";
  const WORDS = TEXT.split(" ");
  const CENTRES = ["C0017", "C0042", "C0123", "C0256", "C0381", "C0500"];
  const PRESETS = [
    { id: "scan", sigma: 0.35, rot: 0, blur: 0 },
    { id: "good", sigma: 0.7, rot: -2, blur: 0.4 },
    { id: "hard", sigma: 1.3, rot: 4, blur: 1 },
    { id: "whatsapp", sigma: 1.7, rot: -3, blur: 0.8 },
    { id: "extreme", sigma: 2.6, rot: 7, blur: 1.8 },
  ];
  const N_PAGE = 180, N_TOTAL = 500;
  const ENC = [["Render the page", "PDF to pixels at 300 dpi"], ["Find words and lines", "every word box located"],
    ["Pick slots", "L/M/R triples, only M moves"], ["Derive the pattern", "keyed by centre code"],
    ["Shift the ink", "paper rebuilt, word moved ±2 px"], ["Write the copy", "one marked PDF per centre"]];
  const DEC = [["Photo arrives", "tilted, blurred, recompressed"], ["Find the page", "SIFT, FLANN, MAGSAC, overlay check"],
    ["Align", "polynomial displacement field"], ["Measure slots", "each word against its neighbours"],
    ["Score centres", "z per centre, Bonferroni-corrected"], ["Verdict", "MATCH only if p ≤ 10⁻⁶"]];
  const SLOTS = [];
  WORDS.forEach((w, i) => { if (i % 4 === 2 && i < WORDS.length - 1 && w.replace(/[^A-Za-z]/g, "").length >= 3) SLOTS.push(i); });
  const SLOT_OF = new Map(SLOTS.map((w, k) => [w, k]));

  function hash(s) {
    let x = 2166136261;
    for (let i = 0; i < s.length; i++) { x ^= s.charCodeAt(i); x = Math.imul(x, 16777619); }
    x ^= x >>> 15; x = Math.imul(x, 2246822507); x ^= x >>> 13;
    return x >>> 0;
  }
  const bit = (c, k) => ((hash(`${c}/${k}`) >>> 7) & 1 ? 1 : -1);
  function rng(seed) {
    return () => {
      seed = (seed + 0x6D2B79F5) | 0;
      let t = Math.imul(seed ^ (seed >>> 15), 1 | seed);
      t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
  }
  function log10p(z) { // one-sided normal tail
    if (z < 4) {
      const t = 1 / (1 + 0.3275911 * z / Math.SQRT2);
      const e = t * (0.254829592 + t * (-0.284496736 + t * (1.421413741 + t * (-1.453152027 + t * 1.061405429)))) * Math.exp(-z * z / 2);
      return Math.log10(Math.max(0.5 * e, 1e-300));
    }
    return (-z * z / 2) / Math.LN10 - Math.log10(z * Math.sqrt(2 * Math.PI));
  }

  const vz = q("#viz");
  const S = { mode: "encode", step: 0, playing: !calm(), centre: "C0017", preset: "hard", mag: 5, seed: 7 };
  let visible = false, logShown = 0, logMode = "";

  const el = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; };

  /* build static parts once */
  const textEl = q("#vzText");
  const wordEls = WORDS.map((w) => { const s = el("span", "vw", w); textEl.appendChild(s); return s; });
  const centreBox = q("#vzCentres");
  const centreBtns = CENTRES.map((c) => {
    const b = el("button", "cchip", c);
    b.type = "button";
    b.addEventListener("click", () => { S.centre = c; if (S.mode === "decode") restart(); else update(); });
    centreBox.appendChild(b);
    return b;
  });
  const presetBox = q("#vzPresets");
  const presetBtns = PRESETS.map((p) => {
    const b = el("button", "", p.id);
    b.type = "button";
    b.addEventListener("click", () => { S.preset = p.id; S.seed++; restart(); });
    presetBox.appendChild(b);
    return b;
  });
  const bitsBox = q("#vzBits");
  const bitEls = SLOTS.map(() => bitsBox.appendChild(el("span", "", "·")));
  const barsBox = q("#vzBars");
  const barEls = CENTRES.map((c) => {
    const row = el("div", "zr");
    const lbl = el("span", "", c), trk = el("span", "zt"), fill = el("i"), val = el("span", "", "–");
    trk.appendChild(fill); row.append(lbl, trk, val); barsBox.appendChild(row);
    return { row, fill, val };
  });
  const kpsBox = q("#vzKps");
  for (let i = 0; i < 16; i++) {
    const k = el("i", "kp");
    k.style.left = `${(hash(`x${i}`) % 90) + 5}%`;
    k.style.top = `${(hash(`y${i}`) % 80) + 10}%`;
    k.style.setProperty("--d", `${(i % 5) * 0.25}s`);
    kpsBox.appendChild(k);
  }

  function setTag(w, cls, text, bg, fg) {
    let t = q(`.vtag.${cls}`, w);
    if (!text) { if (t) t.remove(); return; }
    if (!t) { t = el("b", `vtag ${cls}`); w.appendChild(t); }
    t.textContent = text; t.style.background = bg; t.style.color = fg;
  }

  function compute() {
    const pr = PRESETS.find((p) => p.id === S.preset);
    const r = rng(hash(S.centre + S.preset + S.seed));
    const gauss = () => Math.sqrt(-2 * Math.log(r() + 1e-12)) * Math.cos(2 * Math.PI * r());
    const meas = [];
    for (let k = 0; k < N_PAGE; k++) meas.push(bit(S.centre, k) * 2 + pr.sigma * gauss());
    const zs = CENTRES.map((c) => {
      let a = 0;
      for (let k = 0; k < N_PAGE; k++) a += meas[k] * bit(c, k);
      return a / Math.sqrt(N_PAGE * (4 + pr.sigma * pr.sigma));
    });
    const fw = zs.map((z) => Math.min(0, log10p(z) + Math.log10(N_TOTAL)));
    const hits = fw.filter((v) => v <= -6).length, lead = fw.some((v) => v <= -2);
    const verdict = hits > 1 ? "MULTIPLE_MATCHES" : hits === 1 ? "MATCH" : lead ? "INCONCLUSIVE" : "NO_MATCH";
    return { pr, meas, zs, fw, verdict };
  }

  function update() {
    const dec = S.mode === "decode", st = S.step, m = compute(), px = 0.7 * S.mag;
    qa("[data-vzmode]", vz).forEach((b) => { const on = b.dataset.vzmode === S.mode; b.classList.toggle("on", on); b.setAttribute("aria-selected", String(on)); });
    centreBtns.forEach((b, i) => { const on = CENTRES[i] === S.centre; b.classList.toggle("on", on); b.setAttribute("aria-pressed", String(on)); });
    presetBox.hidden = !dec;
    presetBtns.forEach((b, i) => { const on = PRESETS[i].id === S.preset; b.classList.toggle("on", on); b.setAttribute("aria-pressed", String(on)); });

    wordEls.forEach((w, i) => {
      const k = SLOT_OF.has(i) ? SLOT_OF.get(i) : -1, isSlot = k >= 0;
      const isNb = SLOT_OF.has(i - 1) || SLOT_OF.has(i + 1);
      const b = isSlot ? bit(S.centre, k) : 0;
      const marked = (!dec && st >= 2) || (dec && st >= 3);
      w.className = "vw" + (!dec && st >= 1 ? " box" : "") + (marked ? (isSlot ? " slot" : isNb ? " nb" : "") : "");
      w.style.transform = isSlot && (dec || st >= 4) ? `translateX(${(b * px).toFixed(1)}px)` : "";
      setTag(w, "bit", isSlot && !dec && st >= 3 ? (b > 0 ? "+R" : "−L") : "", b > 0 ? "#0D7A3B" : "#3A4A40", "#fff");
      const mv = isSlot ? m.meas[k] : 0;
      setTag(w, "meas", isSlot && dec && st >= 3 ? `${mv >= 0 ? "+" : ""}${mv.toFixed(1)}` : "", "#07120C", (mv > 0) === (b > 0) ? "#3EE08A" : "#FFB38A");
    });

    const paper = q("#vzPaper");
    paper.style.transform = dec && st < 2 ? `rotate(${m.pr.rot}deg) scale(.97)` : "";
    paper.style.filter = dec ? `blur(${st < 2 ? m.pr.blur : m.pr.blur * 0.4}px) contrast(${st < 2 ? 0.85 : 1})` : "";
    q("#vzTag").textContent = dec ? `PHOTO · ${m.pr.id.toUpperCase()}` : st >= 4 ? `COPY · ${S.centre}` : "CLEAN MASTER";
    kpsBox.hidden = !(dec && st === 1);

    const steps = dec ? DEC : ENC;
    const list = q("#vzSteps");
    if (list.dataset.mode !== S.mode) {
      list.textContent = "";
      steps.forEach(([t, s], i) => {
        const li = el("li"), body = el("span");
        body.append(el("b", "", t), el("small", "", s));
        li.append(el("span", "n", `0${i + 1}`), body);
        list.appendChild(li);
      });
      list.dataset.mode = S.mode;
    }
    qa("li", list).forEach((li, i) => { li.classList.toggle("done", i < st); li.classList.toggle("cur", i === st); });
    q("#vzCount").textContent = `${st + 1} / 6`;
    q("#vzProg").style.width = `${((st + 1) / 6) * 100}%`;

    q("#vzPattern").hidden = dec;
    q("#vzScores").hidden = !dec;
    q("#vzPatTitle").textContent = `Pattern · ${S.centre}`;
    q("#vzSlotCount").textContent = `${SLOTS.length} slots shown`;
    bitEls.forEach((c, k) => {
      const b = bit(S.centre, k), on = !dec && st >= 3;
      c.textContent = on ? (b > 0 ? "+" : "−") : "·";
      c.className = on ? (b > 0 ? "p" : "m") : "";
    });

    const ti = CENTRES.indexOf(S.centre), zmax = Math.max(10, ...m.zs), scored = dec && st >= 4;
    barEls.forEach((r, i) => {
      r.row.classList.toggle("t", scored && i === ti);
      r.fill.style.width = scored ? `${Math.max(2, (m.zs[i] / zmax) * 100).toFixed(1)}%` : "0";
      r.val.textContent = scored ? m.zs[i].toFixed(1) : "–";
    });
    const vEl = q("#vzVerdict"), done = st >= 5;
    vEl.textContent = done ? m.verdict.replace("_", " ") : "RUNNING";
    vEl.className = "viz-verdict" + (done ? (m.verdict === "MATCH" ? " ok" : " no") : "");
    q("#vzP").textContent = scored
      ? `Family-wise p for ${S.centre}: 10^${m.fw[ti].toFixed(1)} over ${N_TOTAL} centres. A MATCH needs 10^-6 or less.`
      : "Scores appear once the slots are measured.";

    renderLog(dec, st, m);
    const play = q("#vzPlay");
    play.textContent = S.playing ? "Pause" : st >= 5 ? "Replay" : "Play";
    q("#vzMagVal").textContent = S.mag;
  }

  function renderLog(dec, st, m) {
    const best = m.zs.indexOf(Math.max(...m.zs));
    const bits = SLOTS.map((_, k) => (bit(S.centre, k) > 0 ? "+" : "−")).join("");
    const lines = dec ? [
      ["c", ">>> trace leak.jpg"], ["d", `photo: ${m.pr.id} preset · tilt ${m.pr.rot}° · blur ${m.pr.blur}px`],
      ["d", "page 2 recognised · homography accepted"], ["d", "displacement field fitted"],
      ["d", `read ${N_PAGE} slots across the page (${SLOTS.length} shown)`],
      ["", `scored all centres · best ${CENTRES[best]} z=${m.zs[best].toFixed(1)}`],
      [m.verdict === "MATCH" ? "c" : "w", `verdict ${m.verdict}`],
    ] : [
      ["c", ">>> prepare exam.pdf --dpi 300"], ["d", "rendered page 2"],
      ["d", `found ${WORDS.length} words in this excerpt`], ["d", `selected ${SLOTS.length} movable slots`],
      ["", `pattern(${S.centre}) = ${bits}`], ["d", `moved ${SLOTS.length} words · paper rebuilt under each`],
      ["c", `wrote to_print/${S.centre}.pdf`],
    ];
    const n = st + 2, box = q("#vzLog"), key = `${S.mode}|${S.centre}|${S.preset}|${S.seed}`;
    if (key !== logMode || n < logShown) { box.textContent = ""; logShown = 0; logMode = key; }
    for (let i = logShown; i < n; i++) box.appendChild(el("div", lines[i][0], lines[i][1]));
    logShown = n;
  }

  function restart() { S.step = 0; S.playing = !calm() || S.playing; update(); }

  qa("[data-vzmode]", vz).forEach((b) => b.addEventListener("click", () => { S.mode = b.dataset.vzmode; restart(); }));
  q("#vzPlay").addEventListener("click", () => {
    if (S.step >= 5) { S.seed++; S.step = 0; S.playing = true; } else S.playing = !S.playing;
    update();
  });
  q("#vzStepBtn").addEventListener("click", () => { S.playing = false; S.step = Math.min(5, S.step + 1); update(); });
  q("#vzReplay").addEventListener("click", () => { S.seed++; S.step = 0; S.playing = true; update(); });
  q("#vzMag").addEventListener("input", (e) => { S.mag = +e.target.value; update(); });

  new IntersectionObserver((en) => { visible = en[0].isIntersecting; }, { threshold: 0.25 }).observe(vz);
  setInterval(() => {
    if (!S.playing || !visible || document.hidden) return;
    if (S.step >= 5) { S.playing = false; update(); return; }
    S.step++;
    update();
  }, 1500);

  update();
})();
