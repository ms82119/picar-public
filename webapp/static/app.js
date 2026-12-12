const btnPhoto = document.getElementById("btnPhoto");
const btnAudio = document.getElementById("btnAudio");
const btnMovie = document.getElementById("btnMovie");
const btnRefresh = document.getElementById("btnRefresh");
const btnClosePlayer = document.getElementById("btnClosePlayer");
const btnReloadControls = document.getElementById("btnReloadControls");
const fileList = document.getElementById("fileList");
const settingsGrid = document.getElementById("settingsGrid");
const statusMeta = document.getElementById("statusMeta");
const toastEl = document.getElementById("toast");
const recPill = document.getElementById("recPill");
const player = document.getElementById("player");
const playerBody = document.getElementById("playerBody");

let recordingAudio = false;
let recordingMovie = false;
let controls = [];
let controlTimer = null;

function toast(msg, kind = "ok") {
  toastEl.textContent = msg;
  toastEl.classList.remove("hidden", "ok", "error");
  toastEl.classList.add(kind === "error" ? "error" : "ok");
}

function fmtBytes(n) {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / (1024 * 1024)).toFixed(1)} MB`;
}

function fmtTime(ts) {
  return new Date(ts * 1000).toLocaleString();
}

async function api(path, options = {}) {
  const res = await fetch(path, options);
  const data = await res.json().catch(() => ({}));
  if (!res.ok || data.ok === false) {
    throw new Error(data.error || `Request failed (${res.status})`);
  }
  return data;
}

async function refreshStatus() {
  try {
    const data = await api("/api/status");
    const c = data.camera || {};
    statusMeta.textContent = `${c.device || "camera"} · ${c.width}×${c.height} · ${c.fps || 0} fps · mic ${data.audio_device || "?"}`;
    recordingAudio = !!data.recording_audio;
    recordingMovie = !!data.recording_movie;
    syncButtons();
  } catch (e) {
    statusMeta.textContent = "camera offline";
  }
}

function syncButtons() {
  btnAudio.textContent = recordingAudio ? "Stop audio" : "Record audio";
  btnAudio.classList.toggle("recording", recordingAudio);
  btnMovie.textContent = recordingMovie ? "Stop movie" : "Record movie";
  btnMovie.classList.toggle("recording", recordingMovie);
  recPill.classList.toggle("hidden", !(recordingAudio || recordingMovie));
  btnPhoto.disabled = recordingMovie;
}

async function refreshLibrary() {
  const data = await api("/api/library");
  fileList.innerHTML = "";
  if (!data.items.length) {
    fileList.innerHTML = `<li class="empty">No saved files yet.</li>`;
    return;
  }
  for (const item of data.items) {
    const li = document.createElement("li");
    li.innerHTML = `
      <div class="file-main" data-play="${item.url}" data-kind="${item.kind}" data-name="${item.name}">
        <div class="file-name"><span class="kind ${item.kind}">${item.kind}</span>${item.name}</div>
        <div class="file-meta">${fmtBytes(item.size)} · ${fmtTime(item.mtime)}</div>
      </div>
      <div class="file-actions">
        <button type="button" class="btn ghost tight" data-play="${item.url}" data-kind="${item.kind}" data-name="${item.name}">Play</button>
        <button type="button" class="btn ghost tight" data-del="${item.name}">Delete</button>
      </div>
    `;
    fileList.appendChild(li);
  }
}

function openPlayer(kind, url, name) {
  player.classList.remove("hidden");
  playerBody.innerHTML = "";
  if (kind === "image") {
    const img = document.createElement("img");
    img.src = url;
    img.alt = name;
    playerBody.appendChild(img);
  } else if (kind === "audio") {
    const audio = document.createElement("audio");
    audio.controls = true;
    audio.autoplay = true;
    audio.src = url;
    playerBody.appendChild(audio);
  } else {
    const video = document.createElement("video");
    video.controls = true;
    video.autoplay = true;
    video.src = url;
    playerBody.appendChild(video);
  }
}

function displayValue(ctrl) {
  if (ctrl.type === "bool") return ctrl.value ? "on" : "off";
  if (ctrl.id === "mic_volume" && ctrl.value_label) return ctrl.value_label;
  if (ctrl.value_label) return `${ctrl.value} · ${ctrl.value_label}`;
  return String(ctrl.value);
}

function renderControls(list) {
  controls = list;
  settingsGrid.innerHTML = "";
  for (const ctrl of list) {
    const card = document.createElement("div");
    card.className = `ctrl${ctrl.inactive ? " inactive" : ""}`;
    card.dataset.id = ctrl.id;

    let inputHtml = "";
    if (ctrl.type === "bool") {
      inputHtml = `
        <div class="ctrl-toggle-row">
          <span class="ctrl-value" data-val="${ctrl.id}">${displayValue(ctrl)}</span>
          <label class="switch">
            <input type="checkbox" data-ctrl="${ctrl.id}" ${ctrl.value ? "checked" : ""} />
            <span></span>
          </label>
        </div>`;
    } else if (ctrl.type === "menu" && ctrl.menu_labels) {
      const opts = Object.entries(ctrl.menu_labels)
        .map(([k, label]) => `<option value="${k}" ${Number(k) === ctrl.value ? "selected" : ""}>${label}</option>`)
        .join("");
      inputHtml = `<select data-ctrl="${ctrl.id}" ${ctrl.inactive ? "disabled" : ""}>${opts}</select>`;
    } else {
      const min = ctrl.min ?? 0;
      const max = ctrl.max ?? 100;
      const step = ctrl.step ?? 1;
      inputHtml = `
        <input type="range" data-ctrl="${ctrl.id}" min="${min}" max="${max}" step="${step}" value="${ctrl.value}" ${ctrl.inactive ? "disabled" : ""} />`;
    }

    card.innerHTML = `
      <div class="ctrl-group-tag">${ctrl.group || ""}</div>
      <div class="ctrl-top">
        <div class="ctrl-label">${ctrl.label}</div>
        <span class="ctrl-value" data-val="${ctrl.id}">${displayValue(ctrl)}</span>
      </div>
      ${ctrl.hint ? `<p class="ctrl-hint">${ctrl.hint}</p>` : ""}
      ${inputHtml}
    `;
    settingsGrid.appendChild(card);
  }
}

async function loadControls() {
  const data = await api("/api/controls");
  renderControls(data.controls);
}

async function setControl(id, value) {
  const data = await api("/api/controls", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ id, value: Number(value) }),
  });
  renderControls(data.controls);
}

settingsGrid.addEventListener("input", (e) => {
  const el = e.target.closest("[data-ctrl]");
  if (!el || el.type !== "range") return;
  const valEl = settingsGrid.querySelectorAll(`[data-val="${el.dataset.ctrl}"]`);
  const ctrl = controls.find((c) => c.id === el.dataset.ctrl);
  let text = el.value;
  if (ctrl && ctrl.id === "mic_volume" && ctrl.max != null && ctrl.min != null) {
    const pct = Math.round((100 * (Number(el.value) - ctrl.min)) / (ctrl.max - ctrl.min));
    text = `${pct}%`;
  }
  valEl.forEach((node) => {
    node.textContent = text;
  });
});

settingsGrid.addEventListener("change", async (e) => {
  const el = e.target.closest("[data-ctrl]");
  if (!el) return;
  const id = el.dataset.ctrl;
  let value;
  if (el.type === "checkbox") value = el.checked ? 1 : 0;
  else value = el.value;
  try {
    await setControl(id, value);
    toast(`Updated ${id}`);
  } catch (err) {
    toast(err.message, "error");
    loadControls().catch(() => {});
  }
});

document.querySelector(".preset-row")?.addEventListener("click", async (e) => {
  const btn = e.target.closest("[data-preset]");
  if (!btn) return;
  try {
    const res = await fetch("/api/controls/preset", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ preset: btn.dataset.preset }),
    });
    const data = await res.json().catch(() => ({}));
    if (data.controls) renderControls(data.controls);
    if (!res.ok && res.status !== 207) {
      throw new Error(data.error || `Request failed (${res.status})`);
    }
    if (data.errors && data.errors.length) {
      toast(data.errors.join("; "), "error");
    } else {
      toast(`Applied preset: ${btn.dataset.preset}`);
    }
  } catch (err) {
    toast(err.message, "error");
  }
});

btnReloadControls?.addEventListener("click", () => {
  loadControls().then(() => toast("Controls reloaded")).catch((e) => toast(e.message, "error"));
});

btnClosePlayer.addEventListener("click", () => {
  player.classList.add("hidden");
  playerBody.innerHTML = "";
});

fileList.addEventListener("click", async (e) => {
  const t = e.target.closest("[data-play], [data-del]");
  if (!t) return;
  if (t.dataset.del) {
    if (!confirm(`Delete ${t.dataset.del}?`)) return;
    try {
      await api(`/api/library/${encodeURIComponent(t.dataset.del)}`, { method: "DELETE" });
      toast(`Deleted ${t.dataset.del}`);
      await refreshLibrary();
    } catch (err) {
      toast(err.message, "error");
    }
    return;
  }
  openPlayer(t.dataset.kind, t.dataset.play, t.dataset.name);
});

btnPhoto.addEventListener("click", async () => {
  btnPhoto.disabled = true;
  try {
    const data = await api("/api/photo", { method: "POST" });
    toast(`Saved photo ${data.file}`);
    await refreshLibrary();
    openPlayer("image", data.url, data.file);
  } catch (err) {
    toast(err.message, "error");
  } finally {
    syncButtons();
  }
});

btnAudio.addEventListener("click", async () => {
  btnAudio.disabled = true;
  try {
    if (!recordingAudio) {
      const data = await api("/api/audio/start", { method: "POST" });
      recordingAudio = true;
      toast(`Recording audio… (${data.file})`);
    } else {
      const data = await api("/api/audio/stop", { method: "POST" });
      recordingAudio = false;
      toast(`Saved audio ${data.file}`);
      await refreshLibrary();
      openPlayer("audio", data.url, data.file);
    }
  } catch (err) {
    toast(err.message, "error");
    await refreshStatus();
  } finally {
    btnAudio.disabled = false;
    syncButtons();
  }
});

btnMovie.addEventListener("click", async () => {
  btnMovie.disabled = true;
  try {
    if (!recordingMovie) {
      await api("/api/movie/start", { method: "POST" });
      recordingMovie = true;
      toast(`Recording movie…`);
      syncButtons();
    } else {
      toast("Stopping & encoding movie… this can take a bit on the Pi 3");
      const data = await api("/api/movie/stop", { method: "POST" });
      recordingMovie = false;
      toast(data.warning ? `${data.file} (${data.warning})` : `Saved movie ${data.file}`);
      await refreshLibrary();
      if (data.url) openPlayer("video", data.url, data.file);
    }
  } catch (err) {
    toast(err.message, "error");
    await refreshStatus();
  } finally {
    btnMovie.disabled = false;
    syncButtons();
  }
});

btnRefresh.addEventListener("click", () => {
  refreshLibrary().catch((e) => toast(e.message, "error"));
});

refreshStatus();
refreshLibrary().catch(() => {});
loadControls().catch((e) => toast(e.message, "error"));
setInterval(refreshStatus, 2000);
