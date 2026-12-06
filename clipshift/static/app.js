"use strict";

/* Clipshift web UI: plain JS, no build step. The server is the source of truth;
   every edit is saved immediately and the page re-renders from the returned project. */

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

const BUSY_CLIP = new Set(["queued", "rendering", "uploading"]);
const BUSY_PROJECT = new Set(["queued", "downloading", "transcribing", "analyzing"]);

const state = {
  status: null,
  projects: [],
  project: null,
  activeClipId: null,
  stopAt: null,
  pollTimer: null,
};

// ------------------------------------------------------------------ helpers

async function api(path, { method = "GET", json, form } = {}) {
  const opts = { method, headers: { "X-Clipshift": "1" } };
  if (json !== undefined) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(json);
  } else if (form) {
    opts.body = form;
  }
  const res = await fetch(path, opts);
  let data = null;
  try { data = await res.json(); } catch (_) { /* empty body */ }
  if (!res.ok) throw new Error(errorText(data) || `${res.status} ${res.statusText}`);
  return data;
}

function errorText(data) {
  if (!data) return "";
  if (typeof data.detail === "string") return data.detail;
  if (Array.isArray(data.detail)) {
    return data.detail.map((d) => `${(d.loc || []).slice(-1)[0] || "value"}: ${d.msg}`).join("; ");
  }
  return "";
}

function fmtTime(sec) {
  if (sec == null || isNaN(sec)) return "";
  const m = Math.floor(sec / 60);
  const s = sec - m * 60;
  return `${m}:${s.toFixed(1).padStart(4, "0")}`;
}

function fmtDuration(sec) {
  if (!sec) return "";
  sec = Math.round(sec);
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  return h ? `${h}h ${m}m` : m ? `${m}m ${s}s` : `${s}s`;
}

function parseTime(text) {
  text = String(text).trim();
  if (!text) return NaN;
  const parts = text.split(":").map(Number);
  if (parts.some(isNaN)) return NaN;
  return parts.reduce((acc, v) => acc * 60 + v, 0);
}

function toLocalInput(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (isNaN(d)) return "";
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function banner(text, isError = false) {
  $("#banner-text").textContent = text;
  $("#banner").classList.toggle("error", isError);
  $("#banner").hidden = false;
  clearTimeout(banner._t);
  if (!isError) banner._t = setTimeout(() => ($("#banner").hidden = true), 6000);
}

function busy(project) {
  return project && (BUSY_PROJECT.has(project.status) || project.clips.some((c) => BUSY_CLIP.has(c.status)));
}

// ------------------------------------------------------------------ status / YouTube

async function loadStatus() {
  try {
    state.status = await api("/api/status");
  } catch (e) {
    return;
  }
  const s = state.status;
  const pill = $("#claude-pill");
  pill.hidden = false;
  pill.classList.toggle("on", s.claude.configured);
  pill.textContent = s.claude.configured ? "AI picks: Claude" : "AI picks: off";
  pill.title = s.claude.configured
    ? `Highlights are chosen by ${s.claude.model}`
    : "Set ANTHROPIC_API_KEY (or run `ant auth login`) to let Claude pick highlights. Without it, Clipshift uses audio analysis.";
  if (!s.claude.configured && !loadStatus._initialised) $("#new-form [name=use_ai]").checked = false;
  loadStatus._initialised = true;

  const area = $("#yt-area");
  area.innerHTML = "";
  const yt = s.youtube;
  if (yt.connected) {
    const wrap = document.createElement("div");
    wrap.className = "channel";
    if (yt.channel && yt.channel.thumbnail) {
      const img = document.createElement("img");
      img.src = yt.channel.thumbnail;
      img.alt = "";
      wrap.append(img);
    }
    const name = document.createElement("span");
    name.textContent = (yt.channel && yt.channel.title) || "YouTube connected";
    const out = document.createElement("button");
    out.className = "btn ghost small";
    out.textContent = "Disconnect";
    out.onclick = async () => {
      if (!confirm("Disconnect your YouTube channel from Clipshift?")) return;
      await api("/api/youtube/disconnect", { method: "POST" });
      loadStatus();
    };
    wrap.append(name, out);
    area.append(wrap);
  } else {
    const btn = document.createElement("button");
    btn.className = "btn primary";
    btn.textContent = "Connect YouTube";
    btn.onclick = () => {
      if (state.status.youtube.client_secrets) location.href = "/auth/youtube";
      else $("#yt-dialog").showModal();
    };
    area.append(btn);
    if (yt.client_secrets) {
      const setup = document.createElement("button");
      setup.className = "icon-btn";
      setup.title = "Change OAuth client file";
      setup.textContent = "⚙";
      setup.onclick = () => $("#yt-dialog").showModal();
      area.append(setup);
    }
  }
}

$("#secret-file").addEventListener("change", async (ev) => {
  const file = ev.target.files[0];
  if (!file) return;
  const msg = $("#secret-msg");
  const form = new FormData();
  form.append("file", file);
  try {
    await api("/api/youtube/client-secret", { method: "POST", form });
    msg.textContent = "Saved. Redirecting to Google to connect your channel…";
    msg.style.color = "var(--ok)";
    setTimeout(() => (location.href = "/auth/youtube"), 700);
  } catch (e) {
    msg.textContent = e.message;
    msg.style.color = "var(--err)";
  }
  ev.target.value = "";
});

// ------------------------------------------------------------------ new project

$$(".tab").forEach((tab) =>
  tab.addEventListener("click", () => {
    $$(".tab").forEach((t) => t.classList.toggle("active", t === tab));
    $$(".tab-panel").forEach((p) => (p.hidden = p.dataset.panel !== tab.dataset.tab));
  })
);

$("#new-form [name=file]").addEventListener("change", (ev) => {
  const f = ev.target.files[0];
  $("#new-form .drop-text").textContent = f ? `${f.name} (${(f.size / 1e6).toFixed(1)} MB)` : "Choose a video file…";
});

function uploadWithProgress(form, onProgress) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/api/projects");
    xhr.setRequestHeader("X-Clipshift", "1");
    xhr.upload.onprogress = (e) => e.lengthComputable && onProgress(e.loaded / e.total);
    xhr.onload = () => {
      let data = null;
      try { data = JSON.parse(xhr.responseText); } catch (_) { /* ignore */ }
      if (xhr.status >= 200 && xhr.status < 300) resolve(data);
      else reject(new Error(errorText(data) || `Upload failed (${xhr.status})`));
    };
    xhr.onerror = () => reject(new Error("Network error during upload"));
    xhr.send(form);
  });
}

$("#new-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const f = ev.target;
  const mode = $(".tab.active").dataset.tab;
  const form = new FormData();
  if (mode === "url") {
    if (!f.url.value.trim()) return banner("Paste a YouTube link first.", true);
    form.append("url", f.url.value.trim());
  } else {
    if (!f.file.files[0]) return banner("Choose a video file first.", true);
    form.append("file", f.file.files[0]);
    if (f.captions_file.files[0]) form.append("captions_file", f.captions_file.files[0]);
  }
  for (const name of ["num_clips", "min_len", "max_len", "layout"]) form.append(name, f[name].value);
  form.append("use_ai", f.use_ai.checked ? "true" : "false");
  form.append("captions", f.captions.checked ? "true" : "false");

  const submit = $("#new-submit");
  const bar = $("#upload-progress");
  submit.disabled = true;
  try {
    let project;
    if (mode === "file") {
      bar.hidden = false;
      submit.textContent = "Uploading…";
      project = await uploadWithProgress(form, (p) => ($(".bar", bar).style.width = `${(p * 100).toFixed(1)}%`));
    } else {
      project = await api("/api/projects", { method: "POST", form });
    }
    f.url.value = "";
    f.file.value = "";
    f.captions_file.value = "";
    $("#new-form .drop-text").textContent = "Choose a video file…";
    await loadProjects();
    selectProject(project.id);
  } catch (e) {
    banner(e.message, true);
  } finally {
    submit.disabled = false;
    submit.textContent = "Find clips";
    bar.hidden = true;
    $(".bar", bar).style.width = "0";
  }
});

// ------------------------------------------------------------------ project list

const STATUS_LABEL = {
  queued: "Queued", downloading: "Downloading", transcribing: "Transcribing",
  analyzing: "Finding clips", ready: "Ready", error: "Error",
};

async function loadProjects() {
  try {
    state.projects = await api("/api/projects");
  } catch (_) {
    return;
  }
  const list = $("#project-list");
  list.innerHTML = "";
  $("#no-projects").hidden = state.projects.length > 0;
  for (const p of state.projects) {
    const li = document.createElement("li");
    li.dataset.id = p.id;
    li.classList.toggle("active", state.project && state.project.id === p.id);
    const img = document.createElement("img");
    img.className = "pthumb";
    img.alt = "";
    if (p.thumb_url) img.src = p.thumb_url;
    const text = document.createElement("div");
    const title = document.createElement("div");
    title.className = "ptitle";
    title.textContent = p.title;
    const meta = document.createElement("div");
    meta.className = "muted small";
    const label = STATUS_LABEL[p.status] || p.status;
    meta.textContent = p.status === "ready"
      ? `${p.clip_count} clips · ${p.uploaded_count} uploaded${p.duration ? " · " + fmtDuration(p.duration) : ""}`
      : label;
    text.append(title, meta);
    li.append(img, text);
    li.onclick = () => selectProject(p.id);
    list.append(li);
  }
}

// ------------------------------------------------------------------ project view

async function selectProject(id) {
  if (state.project && state.project.id !== id) {
    $("#clip-list").innerHTML = "";
    state.activeClipId = null;
  }
  history.replaceState(null, "", `#p=${id}`);
  try {
    const project = await api(`/api/projects/${id}`);
    renderProject(project);
  } catch (e) {
    banner(e.message, true);
    history.replaceState(null, "", "/");
    return;
  }
  $$("#project-list li").forEach((li) => li.classList.toggle("active", li.dataset.id === id));
  schedulePoll();
}

function schedulePoll() {
  clearTimeout(state.pollTimer);
  if (!state.project) return;
  const delay = busy(state.project) ? 1200 : 8000;
  state.pollTimer = setTimeout(async () => {
    if (!state.project) return;
    const wasBusy = busy(state.project);
    try {
      const project = await api(`/api/projects/${state.project.id}`);
      if (state.project && project.id === state.project.id) renderProject(project);
      if (wasBusy && !busy(project)) loadProjects();
    } catch (_) { /* transient */ }
    schedulePoll();
  }, delay);
}

function renderProject(p) {
  state.project = p;
  $("#empty-state").hidden = true;
  $("#project-view").hidden = false;

  $("#p-title").textContent = p.title;
  const meta = [];
  if (p.duration) meta.push(fmtDuration(p.duration));
  if (p.width) meta.push(`${p.width}×${p.height}`);
  if (p.transcript_source) meta.push(`transcript: ${p.transcript_source}`);
  if (p.source && p.source.url) meta.push(p.source.url);
  $("#p-meta").textContent = meta.join(" · ");

  const working = BUSY_PROJECT.has(p.status);
  $("#p-status").hidden = !working;
  $("#p-message").textContent = p.message || STATUS_LABEL[p.status] || "";
  $("#p-status .bar").style.width = `${Math.round((p.progress || 0) * 100)}%`;
  $("#p-error").hidden = p.status !== "error";
  $("#p-error").textContent = p.error || "";
  $("#p-retry").hidden = p.status !== "error";

  const warnings = $("#p-warnings");
  warnings.hidden = !(p.warnings && p.warnings.length);
  warnings.innerHTML = "";
  for (const w of p.warnings || []) {
    const li = document.createElement("li");
    li.textContent = w;
    warnings.append(li);
  }

  const video = $("#source-video");
  if (p.source_url && video.dataset.src !== p.source_url) {
    video.dataset.src = p.source_url;
    video.src = p.source_url;
  } else if (!p.source_url && video.dataset.src) {
    video.removeAttribute("src");
    delete video.dataset.src;
    video.load();
  }

  const rf = $("#reanalyze-form");
  if (!rf.contains(document.activeElement)) {
    rf.num_clips.value = p.options.num_clips;
    rf.min_len.value = p.options.min_len;
    rf.max_len.value = p.options.max_len;
    rf.use_ai.checked = p.options.use_ai;
  }
  $("#method-note").textContent =
    p.analysis_method === "claude" ? `Clips picked by Claude (${state.status ? state.status.claude.model : ""}).`
    : p.analysis_method === "audio" ? "Clips picked from audio energy and speech density." : "";

  const ready = Boolean(p.source_url) && !working;
  $("#add-clip").disabled = !ready;
  $("#render-all").disabled = !ready || !p.clips.length;
  $("#upload-all").disabled = !ready || !p.clips.length;
  $("#reanalyze-form button").disabled = !ready;
  $("#clip-count").textContent = p.clips.length ? `(${p.clips.length})` : "";

  renderClips(p);
  updateOverlay();
}

// ------------------------------------------------------------------ clips

function renderClips(p) {
  const list = $("#clip-list");
  const existing = new Map($$(".clip-card", list).map((el) => [el.dataset.id, el]));
  const seen = new Set();
  let previous = null;
  for (const clip of p.clips) {
    let card = existing.get(clip.id);
    if (!card) card = createCard(clip.id);
    seen.add(clip.id);
    if (previous ? previous.nextSibling !== card : list.firstChild !== card) {
      if (previous) previous.after(card);
      else list.prepend(card);
    }
    updateCard(card, clip, p);
    previous = card;
  }
  for (const [id, el] of existing) if (!seen.has(id)) el.remove();
}

function createCard(id) {
  const card = $("#clip-template").content.firstElementChild.cloneNode(true);
  card.dataset.id = id;

  card.addEventListener("focusin", () => setActive(id));
  card.addEventListener("click", () => setActive(id));

  for (const el of $$("[data-field]", card)) {
    const field = el.dataset.field;
    el.addEventListener("change", () => saveField(id, field, el));
    if (el.type === "range") el.addEventListener("input", () => updateOverlay(parseFloat(el.value)));
  }
  for (const btn of $$("[data-act]", card)) {
    btn.addEventListener("click", (ev) => {
      ev.stopPropagation();
      setActive(id);
      clipAction(id, btn.dataset.act);
    });
  }
  return card;
}

function clipById(id) {
  return state.project && state.project.clips.find((c) => c.id === id);
}

function fieldValue(clip, field) {
  switch (field) {
    case "start":
    case "end": return fmtTime(clip[field]);
    case "hashtags": return (clip.hashtags || []).join(" ");
    case "publish_at": return toLocalInput(clip.publish_at);
    default: return clip[field] == null ? "" : clip[field];
  }
}

function updateCard(card, clip, project) {
  const isBusy = BUSY_CLIP.has(clip.status);
  card.classList.toggle("active", state.activeClipId === clip.id);

  for (const el of $$("[data-field]", card)) {
    if (el === document.activeElement) continue;
    const field = el.dataset.field;
    if (el.type === "checkbox") el.checked = Boolean(clip[field]);
    else el.value = fieldValue(clip, field);
  }
  const captions = $("[data-field=captions]", card);
  captions.disabled = !project.has_transcript;
  captions.parentElement.title = project.has_transcript ? "" : "No transcript for this video";
  $(".crop-ctl", card).hidden = clip.layout !== "crop";

  // status chip
  const chip = $(".chip", card);
  const pct = `${Math.round((clip.progress || 0) * 100)}%`;
  const labels = {
    draft: "Draft", queued: "Queued", rendering: `Rendering ${pct}`, rendered: "Rendered",
    uploading: `Uploading ${pct}`, uploaded: "On YouTube", error: "Error",
  };
  chip.textContent = labels[clip.status] || clip.status;
  chip.className = "chip " + (isBusy ? "busy" : clip.status);

  const bar = $(".progress", card);
  bar.hidden = !isBusy;
  $(".bar", bar).style.width = pct;

  const err = $(".error-text", card);
  err.hidden = !clip.error;
  err.textContent = clip.error || "";

  $(".reason", card).textContent = clip.reason || "";
  const score = $(".score", card);
  score.hidden = clip.score == null;
  score.textContent = clip.score != null ? `★ ${Math.round(clip.score * 100)}` : "";

  const dur = $(".dur", card);
  dur.textContent = `${clip.duration.toFixed(1)}s`;
  dur.classList.toggle("warn", clip.duration > 60 && clip.duration <= 180);
  dur.classList.toggle("bad", clip.duration > 180);
  dur.title = clip.duration > 60 ? "Shorts can be up to 3 minutes, but under 60 s usually performs best." : "";

  // media: rendered preview or thumbnail
  const img = $(".thumb", card);
  const vid = $(".preview", card);
  if (clip.has_output) {
    if (vid.dataset.src !== clip.output_url) {
      vid.dataset.src = clip.output_url;
      vid.src = clip.output_url;
    }
    vid.hidden = false;
    img.hidden = true;
  } else {
    if (vid.dataset.src) {
      vid.pause();
      vid.removeAttribute("src");
      delete vid.dataset.src;
      vid.load();
    }
    vid.hidden = true;
    img.hidden = false;
    if (clip.thumb_url && img.dataset.src !== clip.thumb_url) {
      img.dataset.src = clip.thumb_url;
      img.src = clip.thumb_url;
    }
  }

  const download = $(".download", card);
  download.hidden = !clip.has_output;
  if (clip.has_output) download.href = `/media/${project.id}/clips/${clip.id}.mp4?download=1`;

  const yt = $(".yt-link", card);
  yt.hidden = !clip.youtube_url;
  if (clip.youtube_url) yt.href = clip.youtube_url;

  const renderBtn = $("[data-act=render]", card);
  renderBtn.disabled = isBusy;
  renderBtn.textContent = clip.has_output ? "Re-render" : "Render preview";
  const uploadBtn = $("[data-act=upload]", card);
  uploadBtn.disabled = isBusy;
  uploadBtn.textContent = clip.status === "uploaded" ? "Upload again" : "Upload to YouTube";
  $("[data-act=delete]", card).disabled = isBusy;
}

async function saveField(id, field, el) {
  const clip = clipById(id);
  if (!clip) return;
  let value;
  if (el.type === "checkbox") value = el.checked;
  else if (el.type === "range") value = parseFloat(el.value);
  else if (field === "start" || field === "end") {
    value = parseTime(el.value);
    if (isNaN(value)) {
      el.value = fmtTime(clip[field]);
      return banner("Times look like 1:23.5 or 83.5", true);
    }
  } else if (field === "publish_at") {
    value = el.value ? new Date(el.value).toISOString() : "";
  } else if (field === "hashtags") {
    value = el.value;
  } else value = el.value;
  await patchClip(id, { [field]: value }, el);
}

async function patchClip(id, body, el) {
  try {
    const project = await api(`/api/projects/${state.project.id}/clips/${id}`, { method: "PATCH", json: body });
    if (el) el.blur();
    renderProject(project);
  } catch (e) {
    banner(e.message, true);
    if (el) {
      el.blur();
      renderProject(state.project); // restore server values
    }
  }
}

async function clipAction(id, act) {
  const clip = clipById(id);
  if (!clip) return;
  const base = `/api/projects/${state.project.id}/clips/${id}`;
  try {
    if (act === "play") {
      video.currentTime = clip.start;
      state.stopAt = clip.end;
      await video.play();
    } else if (act === "set-start" || act === "set-end") {
      const t = Math.round(video.currentTime * 10) / 10;
      await patchClip(id, act === "set-start" ? { start: t } : { end: t });
    } else if (act === "render") {
      renderProject(await api(`${base}/render`, { method: "POST" }));
      schedulePoll();
    } else if (act === "upload") {
      if (!state.status || !state.status.youtube.connected) {
        banner("Connect your YouTube channel first (top right).", true);
        return;
      }
      const vis = clip.publish_at ? `scheduled for ${new Date(clip.publish_at).toLocaleString()}` : clip.privacy;
      const again = clip.status === "uploaded" ? "This clip is already on YouTube. Upload another copy?\n\n" : "";
      if (!confirm(`${again}Upload “${clip.title}” to ${state.status.youtube.channel?.title || "YouTube"} as ${vis}?`)) return;
      renderProject(await api(`${base}/upload`, { method: "POST" }));
      schedulePoll();
    } else if (act === "delete") {
      if (!confirm("Delete this clip?")) return;
      renderProject(await api(base, { method: "DELETE" }));
    }
  } catch (e) {
    banner(e.message, true);
  }
}

// ------------------------------------------------------------------ source player & crop overlay

const video = $("#source-video");
video.addEventListener("timeupdate", () => {
  if (state.stopAt != null && video.currentTime >= state.stopAt) {
    video.pause();
    state.stopAt = null;
  }
});
video.addEventListener("loadedmetadata", () => updateOverlay());
window.addEventListener("resize", () => updateOverlay());

function setActive(id) {
  if (state.activeClipId === id) return;
  state.activeClipId = id;
  $$(".clip-card").forEach((c) => c.classList.toggle("active", c.dataset.id === id));
  updateOverlay();
}

function videoBox() {
  const vw = video.videoWidth, vh = video.videoHeight;
  const cw = video.clientWidth, ch = video.clientHeight;
  if (!vw || !vh || !cw || !ch) return null;
  const scale = Math.min(cw / vw, ch / vh);
  return { vw, vh, scale, offX: (cw - vw * scale) / 2, offY: (ch - vh * scale) / 2 };
}

function updateOverlay(cropXOverride) {
  const overlay = $("#crop-overlay");
  const clip = clipById(state.activeClipId);
  const box = videoBox();
  if (!clip || clip.layout !== "crop" || !box || box.vw / box.vh <= 9 / 16) {
    overlay.hidden = true;
    return;
  }
  const cropX = cropXOverride != null ? cropXOverride : clip.crop_x;
  const cropW = box.vh * 9 / 16;
  const x = (box.vw - cropW) * cropX;
  overlay.style.left = `${box.offX + x * box.scale}px`;
  overlay.style.top = `${box.offY}px`;
  overlay.style.width = `${cropW * box.scale}px`;
  overlay.style.height = `${box.vh * box.scale}px`;
  overlay.hidden = false;
}

(function enableOverlayDrag() {
  const overlay = $("#crop-overlay");
  let drag = null;
  overlay.addEventListener("pointerdown", (ev) => {
    const clip = clipById(state.activeClipId);
    const box = videoBox();
    if (!clip || !box) return;
    overlay.setPointerCapture(ev.pointerId);
    drag = { startX: ev.clientX, cropX: clip.crop_x, box, value: clip.crop_x };
  });
  overlay.addEventListener("pointermove", (ev) => {
    if (!drag) return;
    const { box } = drag;
    const travel = (box.vw - box.vh * 9 / 16) * box.scale;
    if (travel <= 0) return;
    drag.value = Math.min(1, Math.max(0, drag.cropX + (ev.clientX - drag.startX) / travel));
    updateOverlay(drag.value);
    const card = $(`.clip-card[data-id="${state.activeClipId}"]`);
    if (card) $("[data-field=crop_x]", card).value = drag.value;
  });
  const end = () => {
    if (!drag) return;
    const value = Math.round(drag.value * 100) / 100;
    const moved = value !== drag.cropX;
    drag = null;
    if (moved) patchClip(state.activeClipId, { crop_x: value });
  };
  overlay.addEventListener("pointerup", end);
  overlay.addEventListener("pointercancel", end);
})();

// ------------------------------------------------------------------ project-level actions

$("#p-delete").addEventListener("click", async () => {
  const p = state.project;
  if (!p || !confirm(`Delete “${p.title}” and all its clips from this computer? (Videos already on YouTube stay there.)`)) return;
  try {
    await api(`/api/projects/${p.id}`, { method: "DELETE" });
    state.project = null;
    clearTimeout(state.pollTimer);
    $("#project-view").hidden = true;
    $("#empty-state").hidden = false;
    $("#clip-list").innerHTML = "";
    video.removeAttribute("src");
    delete video.dataset.src;
    video.load();
    history.replaceState(null, "", "/");
    loadProjects();
  } catch (e) {
    banner(e.message, true);
  }
});

$("#p-retry").addEventListener("click", async () => {
  try {
    renderProject(await api(`/api/projects/${state.project.id}/retry`, { method: "POST" }));
    schedulePoll();
  } catch (e) {
    banner(e.message, true);
  }
});

$("#add-clip").addEventListener("click", async () => {
  const p = state.project;
  const start = Math.max(0, Math.round(video.currentTime * 10) / 10);
  const length = (p.options.min_len + p.options.max_len) / 2;
  try {
    const project = await api(`/api/projects/${p.id}/clips`, {
      method: "POST",
      json: { start, end: Math.min(p.duration, start + length) },
    });
    renderProject(project);
    const last = project.clips[project.clips.length - 1];
    setActive(last.id);
    const card = $(`.clip-card[data-id="${last.id}"]`);
    if (card) card.scrollIntoView({ behavior: "smooth", block: "center" });
  } catch (e) {
    banner(e.message, true);
  }
});

$("#reanalyze-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const f = ev.target;
  try {
    const project = await api(`/api/projects/${state.project.id}/analyze`, {
      method: "POST",
      json: {
        num_clips: parseInt(f.num_clips.value, 10),
        min_len: parseFloat(f.min_len.value),
        max_len: parseFloat(f.max_len.value),
        use_ai: f.use_ai.checked,
      },
    });
    $("#reanalyze").open = false;
    renderProject(project);
    schedulePoll();
  } catch (e) {
    banner(e.message, true);
  }
});

$("#render-all").addEventListener("click", async () => {
  const p = state.project;
  const todo = p.clips.filter((c) => !c.has_output && !BUSY_CLIP.has(c.status));
  if (!todo.length) return banner("All clips are already rendered.");
  for (const clip of todo) {
    try {
      renderProject(await api(`/api/projects/${p.id}/clips/${clip.id}/render`, { method: "POST" }));
    } catch (e) {
      banner(e.message, true);
      break;
    }
  }
  schedulePoll();
});

$("#upload-all").addEventListener("click", async () => {
  const p = state.project;
  if (!state.status || !state.status.youtube.connected) return banner("Connect your YouTube channel first (top right).", true);
  const todo = p.clips.filter((c) => c.status !== "uploaded" && !BUSY_CLIP.has(c.status));
  if (!todo.length) return banner("Every clip is already uploaded.");
  const summary = todo.map((c) => `• ${c.title} (${c.publish_at ? "scheduled" : c.privacy})`).join("\n");
  if (!confirm(`Upload ${todo.length} clip(s) to ${state.status.youtube.channel?.title || "YouTube"}?\n\n${summary}`)) return;
  for (const clip of todo) {
    try {
      renderProject(await api(`/api/projects/${p.id}/clips/${clip.id}/upload`, { method: "POST" }));
    } catch (e) {
      banner(`${clip.title}: ${e.message}`, true);
      break;
    }
  }
  schedulePoll();
});

$("#banner-close").addEventListener("click", () => ($("#banner").hidden = true));

// ------------------------------------------------------------------ boot

(async function boot() {
  const params = new URLSearchParams(location.search);
  if (params.get("youtube") === "connected") banner("YouTube connected. You can upload clips now.");
  if (params.get("youtube_error")) banner(`YouTube: ${params.get("youtube_error")}`, true);
  if (params.toString()) history.replaceState(null, "", "/" + location.hash);

  await loadStatus();
  await loadProjects();
  const match = location.hash.match(/p=([a-f0-9]+)/);
  if (match && state.projects.some((p) => p.id === match[1])) selectProject(match[1]);
  else if (state.projects.length) selectProject(state.projects[0].id);
  setInterval(loadStatus, 60000);
})();
