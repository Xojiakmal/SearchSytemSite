// SearchingSystem — sayt mantig'i (build talab qilmaydi).
const $ = (s, root = document) => root.querySelector(s);
const $$ = (s, root = document) => [...root.querySelectorAll(s)];

function el(tag, attrs = {}, ...children) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k === "class") n.className = v;
    else if (k === "text") n.textContent = v;
    else if (k === "style") n.style.cssText = v;
    else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
    else n.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) if (c != null && c !== false) n.append(c instanceof Node ? c : document.createTextNode(String(c)));
  return n;
}

const fmtTs = (sec) => {
  if (sec == null || isNaN(sec)) return "?";
  const t = Math.round(Number(sec)), h = Math.floor(t / 3600), m = Math.floor((t % 3600) / 60), s = t % 60;
  return h ? `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}` : `${m}:${String(s).padStart(2, "0")}`;
};
const fmtNum = (n) => n == null ? "" : n >= 1e6 ? (n / 1e6).toFixed(1).replace(/\.0$/, "") + " mln" : n >= 1e3 ? Math.round(n / 1e3) + " ming" : String(n);
const fmtSize = (b) => !b ? "" : b > 2 ** 20 ? (b / 2 ** 20).toFixed(1) + " MB" : Math.round(b / 1024) + " KB";
const clock = (iso) => iso ? new Date(iso).toLocaleTimeString("uz", { hour: "2-digit", minute: "2-digit", second: "2-digit" }) : "";
const safeUrl = (u) => /^https?:\/\//i.test(u || "") ? u : "#";
const bgImage = (u) => /^https?:\/\//i.test(u || "") ? `background-image:url("${encodeURI(u).replace(/"/g, "%22")}")` : "";

async function api(method, path, body) {
  let r;
  try {
    r = await fetch(path, { method, headers: body ? { "Content-Type": "application/json" } : {}, body: body ? JSON.stringify(body) : undefined });
  } catch {
    throw new Error("Server bilan aloqa yo'q. Internetni tekshiring.");
  }
  let data = null;
  try { data = await r.json(); } catch { /* bo'sh javob */ }
  if (!r.ok) {
    let msg = data?.error?.message;
    if (!msg && Array.isArray(data?.detail)) msg = "Ma'lumot noto'g'ri: " + data.detail.map((d) => d.msg).join("; ");
    if (!msg && typeof data?.detail === "string") msg = data.detail;
    throw new Error(msg || `Xatolik (${r.status})`);
  }
  return data;
}

function toast(text, ms = 3500) {
  const t = el("div", { class: "toast", role: "status", text });
  document.body.append(t);
  setTimeout(() => t.remove(), ms);
}

function showError(node, msg) {
  node.textContent = msg || "";
  node.hidden = !msg;
}

// ================================================================ holat
async function refreshStatus() {
  const dot = $("#status-dot"), text = $("#status-text");
  try {
    const s = await api("GET", "/api/status");
    window.__agentAvailable = s.agent;
    if (Run.id && ["done", "failed", "cancelled"].includes(Run.status)) $("#followup-form").hidden = !s.agent;
    dot.title = s.agent ? `AI: ${s.service} · ${s.model}` : (s.reason || "");
    if (s.backend && s.agent) { dot.className = "dot ok"; text.textContent = `Tizim ishlayapti · ${s.service}`; }
    else if (s.backend) { dot.className = "dot warn"; text.textContent = "AI agent sozlanmagan"; }
    else { dot.className = "dot err"; text.textContent = "Video xizmati ishlamayapti"; }
  } catch {
    dot.className = "dot err"; text.textContent = "Server javob bermayapti";
  }
}

// ================================================================ vazifalar (kesimlar) ombori
const FINAL_JOB = new Set(["done", "failed", "expired", "missing"]);
const Jobs = {
  key: "ss_jobs",
  list() { try { return JSON.parse(localStorage.getItem(this.key)) || []; } catch { return []; } },
  save(items) { localStorage.setItem(this.key, JSON.stringify(items.slice(0, 200))); updateFilesBadge(); },
  add(job, meta = {}) {
    const items = this.list().filter((x) => x.id !== job.id);
    items.unshift({ id: job.id, created: Date.now(), ...meta, last: job });
    this.save(items);
    cards.render(job);
  },
  update(job) {
    const items = this.list();
    const it = items.find((x) => x.id === job.id);
    if (it) { it.last = job; this.save(items); }
  },
  meta(id) { return this.list().find((x) => x.id === id) || {}; },
  clear() { localStorage.removeItem(this.key); updateFilesBadge(); },
};

function updateFilesBadge() {
  const active = Jobs.list().filter((x) => !FINAL_JOB.has(x.last?.status)).length;
  const b = $("#files-badge");
  b.hidden = !active; b.textContent = active;
}

const STATE_TEXT = {
  queued: "⏳ Navbatda…", downloading: "⬇️ Yuklanmoqda", cutting: "✂️ Kesilmoqda", compressing: "🗜 Siqilmoqda",
  uploading: "📤 Tayyorlanmoqda", running: "⚙️ Bajarilmoqda", done: "✅ Tayyor", failed: "❌ Xato",
  expired: "⌛ Muddati tugagan (24 soat)", missing: "Topilmadi",
};

const cards = {
  // Har bir vazifa uchun bir nechta kartochka bo'lishi mumkin (agent sahifasi, Fayllarim, Kesish)
  create(job, meta = {}) {
    const node = $("#tpl-clip").content.firstElementChild.cloneNode(true);
    node.dataset.jobId = job.id;
    const thumb = meta.thumbnail || meta.thumb;
    if (thumb) { $(".clip-thumb", node).style.cssText = bgImage(thumb); if (/^https?:\/\//i.test(thumb)) node.dataset.thumb = thumb; }
    $(".clip-title", node).textContent = meta.title || job.title || "Video";
    const range = job.range || (meta.start != null ? `${fmtTs(meta.start)}–${fmtTs(meta.end)}` : job.kind === "full" ? "to'liq video" : "");
    $(".clip-sub", node).textContent = [range, meta.video_title && meta.video_title !== meta.title ? meta.video_title : job.title && meta.title ? job.title : ""].filter(Boolean).join(" · ");
    this.update(node, job);
    return node;
  },
  update(node, job) {
    if (!job) return;
    const st = job.status || "queued";
    node.dataset.status = st;
    const bar = $(".progress", node), state = $(".clip-state", node), actions = $(".clip-actions", node);
    const pct = Math.max(0, Math.min(100, Number(job.progress) || 0));
    bar.classList.toggle("done", st === "done");
    bar.classList.toggle("indeterminate", st === "queued" || ((st === "cutting" || st === "downloading") && !pct));
    bar.hidden = FINAL_JOB.has(st) && st !== "done";
    $("span", bar).style.width = st === "done" ? "100%" : `${pct}%`;
    bar.setAttribute("aria-valuenow", st === "done" ? 100 : Math.round(pct));
    let label = STATE_TEXT[st] || st;
    if ((st === "downloading" || st === "cutting") && pct) label += ` ${Math.round(pct)}%`;
    if (st === "done") label += [job.clip_duration ? ` · ${fmtTs(job.clip_duration)}` : "", job.file_size ? ` · ${fmtSize(job.file_size)}` : ""].join("");
    if (st === "failed" && job.error?.message) label = "❌ " + job.error.message;
    state.textContent = label;
    state.className = "clip-state" + (st === "failed" ? " err" : st === "done" ? " ok" : "");
    if (st === "done" && job.download_url && node.dataset.ready !== "1") {
      node.dataset.ready = "1";
      const media = $(".clip-media", node);
      media.replaceChildren(el("video", { controls: true, preload: "metadata", src: job.download_url, poster: node.dataset.thumb || null }));
      actions.replaceChildren(
        el("a", { class: "btn primary small", href: job.download_url, download: job.file_name || "" }, "⬇️ Yuklab olish"),
        el("button", { class: "btn ghost small", type: "button", onclick: () => copyLink(job.download_url) }, "🔗 Havola"),
      );
    } else if (st !== "done") {
      actions.replaceChildren(job.source_url ? el("a", { class: "btn ghost small", href: safeUrl(job.source_url), target: "_blank", rel: "noopener" }, "Manba") : "");
    }
  },
  render(job) { $$(`[data-job-id="${CSS.escape(job.id)}"]`).forEach((n) => this.update(n, job)); },
};

function copyLink(path) {
  const url = new URL(path, location.origin).href;
  navigator.clipboard?.writeText(url).then(() => toast("Havola nusxalandi (24 soat amal qiladi)"), () => prompt("Havola:", url));
}

async function pollJobs() {
  const pending = new Set(Jobs.list().filter((x) => !FINAL_JOB.has(x.last?.status)).map((x) => x.id));
  $$("[data-job-id]").forEach((n) => { if (!FINAL_JOB.has(n.dataset.status)) pending.add(n.dataset.jobId); });
  if (pending.size) {
    try {
      const jobs = await api("GET", "/api/jobs?ids=" + encodeURIComponent([...pending].slice(0, 50).join(",")));
      for (const j of jobs) { Jobs.update(j); cards.render(j); }
    } catch { /* keyingi safar */ }
  }
  setTimeout(pollJobs, pending.size ? 2000 : 5000);
}

async function cutSegment(url, start, end, meta, target) {
  try {
    const res = await api("POST", "/api/clips", { url, start: Number(start.toFixed(2)), end: Number(end.toFixed(2)) });
    for (const j of res.jobs) {
      const m = { ...meta, start, end };
      Jobs.add(j, m);
      target?.prepend(cards.create(j, m));
    }
    toast("✂️ Kesish navbatga qo'yildi");
    return true;
  } catch (e) {
    toast("❌ " + e.message, 6000);
    return false;
  }
}

// ================================================================ AI agent
const LANGS = { uz: "O'zbek", en: "Ingliz", ru: "Rus", tr: "Turk", ja: "Yapon", zh: "Xitoy", de: "Nemis", ko: "Koreys", es: "Ispan" };
const PLATS = { youtube: "YouTube", instagram: "Instagram", tiktok: "TikTok", facebook: "Facebook", x: "X (Twitter)", vk: "VK",
  ok: "OK.ru", rutube: "Rutube", vimeo: "Vimeo", twitch: "Twitch", dailymotion: "Dailymotion", bilibili: "Bilibili", peertube: "PeerTube" };
const MAX_LANGS = 3;

function buildChecks() {
  $("#lang-checks").replaceChildren(...Object.entries(LANGS).map(([k, v]) => el("label", {}, el("input", { type: "checkbox", value: k, name: "lang" }), v)));
  $("#plat-checks").replaceChildren(...Object.entries(PLATS).map(([k, v]) => el("label", {}, el("input", { type: "checkbox", value: k, name: "plat" }), v)));
  // ko'pi bilan 3 til: tezlik uchun
  const langs = $$("input[name=lang]");
  const sync = () => {
    const n = langs.filter((x) => x.checked).length;
    langs.forEach((x) => { x.disabled = !x.checked && n >= MAX_LANGS; });
  };
  langs.forEach((x) => x.addEventListener("change", sync));
}

const Run = {
  id: null, es: null, lastStep: 0, status: null, found: new Map(),

  reset() {
    this.close();
    this.id = null; this.lastStep = 0; this.status = null; this.found.clear();
    for (const id of ["#timeline", "#clips", "#report", "#found"]) $(id).replaceChildren();
    for (const id of ["#summary", "#clips-wrap", "#report-wrap", "#found-wrap", "#followup-form"]) $(id).hidden = true;
    $("#results-placeholder").hidden = false;
  },
  close() { if (this.es) { this.es.close(); this.es = null; } },

  async open(id, { push = true } = {}) {
    if (this.id !== id) this.reset();
    this.id = id;
    if (push && location.hash !== `#run/${id}`) history.pushState(null, "", `#run/${id}`);
    showView("agent");
    $("#agent-hero").hidden = true; $("#agent-form").hidden = true; $("#history-wrap").hidden = true;
    $("#run").hidden = false;
    try {
      const run = await api("GET", `/api/agent/runs/${id}`);
      this.applyRun(run);
      this.connect();
    } catch (e) {
      $("#run-prompt").textContent = "Sessiya ochilmadi";
      $("#run-meta").textContent = e.message;
    }
  },

  applyRun(run) {
    this.status = run.status;
    $("#run-prompt").textContent = run.prompt;
    const modeText = run.mode === "auto" ? "⚡ topib, kesib berish" : "🔎 faqat topish";
    const parts = [modeText, STATUS_TEXT[run.status] || run.status];
    if (run.duration_ms) parts.push(`${Math.round(run.duration_ms / 1000)} s`);
    if (run.usage?.tool_calls) parts.push(`${run.usage.tool_calls} ta asbob chaqiruvi`);
    $("#run-meta").textContent = parts.join(" · ");
    const running = run.status === "queued" || run.status === "running";
    $("#run-cancel").hidden = !running;
    $("#followup-form").hidden = running || !window.__agentAvailable;
    $("#agent-submit").disabled = false;
    $$(".timeline li.active").forEach((li) => running || li.classList.remove("active"));
    if (!running) {
      $("#results-placeholder").hidden = true;
      if (run.results?.report && !$("#report").childElementCount) this.renderReport(run.results.report, run.mode);
      for (const c of run.results?.clips || []) this.addClip(c);
      if (run.summary) this.showSummary(run.summary);
      if (run.status === "failed" && run.error && !$("#summary").textContent) this.showSummary("❌ " + run.error.message, true);
    }
  },

  connect() {
    this.close();
    const es = new EventSource(`/api/agent/runs/${this.id}/events?after=${this.lastStep}`);
    this.es = es;
    es.addEventListener("step", (ev) => this.onStep(JSON.parse(ev.data)));
    es.addEventListener("end", (ev) => { this.close(); this.applyRun(JSON.parse(ev.data)); loadHistory(); });
    es.onerror = () => { /* brauzer o'zi qayta ulanadi (Last-Event-ID bilan) */ };
  },

  onStep(st) {
    if (st.id <= this.lastStep) return;
    this.lastStep = st.id;
    this.addTimeline(st);
    const d = st.data || {};
    if (st.kind === "videos") this.addFound(d.videos || []);
    if (st.kind === "clip") this.addClip(d);
    if (st.kind === "results") this.renderReport(d, null);
    if (st.kind === "final") this.showSummary(d.text || st.title);
    if (st.kind === "error") { this.showSummary(st.title, true); $("#results-placeholder").hidden = true; }
    if (st.kind === "status" || st.kind === "user") { $("#run-cancel").hidden = false; $("#followup-form").hidden = true; $("#results-placeholder").hidden = !!($("#clips").childElementCount || $("#report").childElementCount || $("#found").childElementCount); }
  },

  addTimeline(st) {
    $$(".timeline li.active").forEach((li) => li.classList.remove("active"));
    const time = el("span", { class: "t-time" }, clock(st.ts));
    let body;
    if (st.kind === "thinking" || (st.kind === "text" && st.title.length > 140)) {
      const short = st.title.split("\n")[0].slice(0, 110);
      body = el("details", {}, el("summary", {}, time, st.kind === "thinking" ? "💭 " : "💬 ", short + (st.title.length > 110 ? "…" : "")), el("p", {}, st.title));
    } else if (st.kind === "tool_error") {
      let msg = st.data?.error || "";
      try { msg = JSON.parse(msg).message || msg; } catch { /* matn */ }
      body = el("span", {}, time, st.title, el("div", { class: "muted" }, String(msg).slice(0, 300)));
    } else if (st.kind === "final") {
      body = el("span", {}, time, "💬 Yakuniy javob");
    } else if (st.kind === "user") {
      body = el("span", {}, time, "🧑 ", st.title);
    } else {
      body = el("span", {}, time, st.kind === "text" ? "💬 " + st.title : st.title);
    }
    const li = el("li", { class: `k-${st.kind}` + (["done", "error", "final"].includes(st.kind) ? "" : " active") }, body);
    $("#timeline").append(li);
    const box = $(".timeline-card");
    box.scrollTop = box.scrollHeight;
  },

  addFound(videos) {
    const grid = $("#found");
    for (const v of videos) {
      if (!v?.url || this.found.has(v.url)) continue;
      this.found.set(v.url, v);
      grid.append(el("a", { class: "vcard", href: safeUrl(v.url), target: "_blank", rel: "noopener", title: v.title || "" },
        el("div", { class: "thumb", style: bgImage(v.thumbnail) }, v.duration ? el("span", { class: "dur" }, fmtTs(v.duration)) : null),
        el("div", { class: "t" }, v.title || v.url),
        el("div", { class: "muted" }, el("span", { class: "pill" }, v.platform || ""), v.query_lang ? el("span", { class: "pill" }, v.query_lang) : null,
          v.views ? `${fmtNum(v.views)} ko'rish` : ""),
      ));
    }
    $("#found-count").textContent = `(${this.found.size})`;
    $("#found-wrap").hidden = !this.found.size;
    $("#results-placeholder").hidden = true;
  },

  addClip(c) {
    if (!c?.job_id || $(`#clips [data-job-id="${CSS.escape(c.job_id)}"]`)) return;
    const meta = { title: c.title || c.video_title, video_title: c.video_title, thumbnail: c.thumbnail || this.found.get(c.url)?.thumbnail, start: c.start, end: c.end, url: c.url };
    const prev = Jobs.meta(c.job_id);
    const job = prev.last || { id: c.job_id, status: c.status || "queued", source_url: c.url, kind: "clip" };
    if (!prev.id) Jobs.add(job, meta);
    $("#clips").append(cards.create(job, meta));
    $("#clips-wrap").hidden = false;
    $("#results-placeholder").hidden = true;
  },

  renderReport(rep, mode) {
    if (!rep) return;
    const box = $("#report");
    box.replaceChildren();
    for (const it of rep.items || []) {
      const thumb = it.thumbnail || this.found.get(it.url)?.thumbnail;
      const segs = (it.segments || []).map((s) => el("span", { class: "seg" },
        el("b", {}, `${fmtTs(s.start)}–${fmtTs(s.end)}`), s.label || "",
        el("button", { class: "btn ghost small", type: "button", title: "Shu qismni kesish",
          onclick: async (ev) => {
            ev.currentTarget.disabled = true;
            const ok = await cutSegment(it.url, s.start, s.end, { title: s.label || it.title, video_title: it.title, thumbnail: thumb }, $("#clips"));
            if (ok) { $("#clips-wrap").hidden = false; ev.target.textContent = "✓"; } else ev.target.disabled = false;
          } }, "✂️"),
      ));
      box.append(el("article", { class: "ritem card" },
        el("a", { class: "thumb", href: safeUrl(it.url), target: "_blank", rel: "noopener", style: bgImage(thumb), "aria-label": it.title }),
        el("div", {},
          el("h3", {}, el("a", { href: safeUrl(it.url), target: "_blank", rel: "noopener" }, it.title || it.url)),
          el("div", { class: "muted" }, [it.platform, it.channel, it.duration ? fmtTs(it.duration) : "", it.views ? fmtNum(it.views) + " ko'rish" : ""].filter(Boolean).join(" · ")),
          it.why ? el("p", { class: "why" }, it.why) : null,
          segs.length ? el("div", { class: "segs" }, segs) : null,
        ),
      ));
    }
    $("#report-wrap").hidden = !(rep.items || []).length;
    if (rep.summary && !$("#summary").textContent) this.showSummary(rep.summary);
    $("#results-placeholder").hidden = true;
  },

  showSummary(text, isError = false) {
    const s = $("#summary");
    s.textContent = text;
    s.style.borderLeftColor = isError ? "var(--err)" : "";
    s.hidden = !text;
  },
};

const STATUS_TEXT = { queued: "navbatda", running: "ishlamoqda…", done: "tayyor", failed: "xato", cancelled: "to'xtatildi" };

async function startRun(ev) {
  ev.preventDefault();
  const prompt = $("#agent-prompt").value.trim();
  showError($("#agent-error"), "");
  if (prompt.length < 3) return showError($("#agent-error"), "So'rovni yozing (kamida 3 belgi).");
  const body = {
    prompt,
    mode: $("input[name=mode]:checked").value,
    languages: $$("input[name=lang]:checked").map((x) => x.value),
    platforms: $$("input[name=plat]:checked").map((x) => x.value),
  };
  if (!body.languages.length) delete body.languages;
  if (!body.platforms.length) delete body.platforms;
  if ($("#opt-max").value) body.max_results = Number($("#opt-max").value);
  if ($("#opt-len").value) body.clip_length = $("#opt-len").value;
  const btn = $("#agent-submit");
  btn.disabled = true;
  try {
    const res = await api("POST", "/api/agent/runs", body);
    await Run.open(res.id);
  } catch (e) {
    showError($("#agent-error"), e.message);
  } finally {
    btn.disabled = false;
  }
}

async function sendFollowup(ev) {
  ev.preventDefault();
  const input = $("#followup-text");
  const text = input.value.trim();
  if (!text || !Run.id) return;
  try {
    await api("POST", `/api/agent/runs/${Run.id}/messages`, { text });
    input.value = "";
    $("#followup-form").hidden = true;
    $("#run-cancel").hidden = false;
    $("#summary").hidden = true; $("#summary").textContent = "";
    Run.connect();
  } catch (e) {
    toast("❌ " + e.message, 6000);
  }
}

function newRequest() {
  Run.reset();
  history.pushState(null, "", "#agent");
  $("#run").hidden = true;
  $("#agent-hero").hidden = false; $("#agent-form").hidden = false;
  loadHistory();
  $("#agent-prompt").focus();
}

async function loadHistory() {
  try {
    const runs = await api("GET", "/api/agent/runs?limit=10");
    const list = $("#history");
    list.replaceChildren(...runs.map((r) => el("li", {}, el("a", { href: `#run/${r.id}` },
      el("span", {}, r.prompt.length > 90 ? r.prompt.slice(0, 90) + "…" : r.prompt),
      el("span", { class: `st ${r.status}` }, STATUS_TEXT[r.status] || r.status, r.clip_count ? ` · ${r.clip_count} kesim` : "")))));
    $("#history-wrap").hidden = !runs.length || !$("#run").hidden;
  } catch { /* tarix ixtiyoriy */ }
}

// ================================================================ kesish va fayllar
async function submitCut(ev) {
  ev.preventDefault();
  const url = $("#cut-url").value.trim(), ranges = $("#cut-ranges").value.trim();
  showError($("#cut-error"), "");
  const btn = $("#cut-submit");
  btn.disabled = true;
  try {
    const res = ranges ? await api("POST", "/api/clips", { url, ranges }) : await api("POST", "/api/downloads", { url });
    for (const j of res.jobs) {
      const meta = { title: j.title || (ranges ? `Kesim ${j.range || ""}` : "To'liq video"), url };
      Jobs.add(j, meta);
      $("#cut-jobs").prepend(cards.create(j, meta));
    }
    $("#cut-note").textContent = `${res.jobs.length} ta vazifa navbatga qo'yildi`;
    $("#cut-ranges").value = "";
  } catch (e) {
    showError($("#cut-error"), e.message);
  } finally {
    btn.disabled = false;
  }
}

function renderFiles() {
  const items = Jobs.list();
  $("#files").replaceChildren(...items.map((it) => cards.create(it.last || { id: it.id, status: "queued" }, it)));
  $("#files-empty").hidden = !!items.length;
}

// ================================================================ marshrutlash
function showView(name) {
  $$(".view").forEach((v) => (v.hidden = v.dataset.view !== name));
  $$(".tabs a").forEach((a) => a.classList.toggle("active", a.dataset.tab === name));
}

function route() {
  const h = location.hash.slice(1) || "agent";
  if (h.startsWith("run/")) return Run.open(h.slice(4), { push: false });
  if (h === "cut") return showView("cut");
  if (h === "files") { renderFiles(); return showView("files"); }
  showView("agent");
  if (h === "agent" && !Run.id) { $("#run").hidden = true; $("#agent-hero").hidden = false; $("#agent-form").hidden = false; loadHistory(); }
  else if (h === "agent" && Run.id) { $("#history-wrap").hidden = true; }
}

// ================================================================ ishga tushirish
function init() {
  buildChecks();
  $("#agent-form").addEventListener("submit", startRun);
  $("#agent-prompt").addEventListener("keydown", (e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) startRun(e); });
  $$("#examples .chip").forEach((c) => c.addEventListener("click", () => { $("#agent-prompt").value = c.textContent; $("#agent-prompt").focus(); }));
  $("#followup-form").addEventListener("submit", sendFollowup);
  $("#run-new").addEventListener("click", newRequest);
  $("#run-cancel").addEventListener("click", async () => {
    try { await api("POST", `/api/agent/runs/${Run.id}/cancel`); } catch (e) { toast("❌ " + e.message); }
  });
  $("#cut-form").addEventListener("submit", submitCut);
  $("#files-clear").addEventListener("click", () => { if (confirm("Ro'yxat tozalansinmi? (Fayllar serverda 24 soat saqlanadi)")) { Jobs.clear(); renderFiles(); } });
  window.addEventListener("hashchange", route);
  window.addEventListener("popstate", route);
  const q = new URLSearchParams(location.search).get("q");
  if (q) $("#agent-prompt").value = q;
  refreshStatus();
  setInterval(refreshStatus, 30000);
  updateFilesBadge();
  route();
  pollJobs();
}

init();
