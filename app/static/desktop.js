// Desktop integration & persistent backend settings UI (works in browser and inside Tauri v2).
(function () {
  const tauri = window.__TAURI__ || null;
  const invoke = tauri && tauri.core && typeof tauri.core.invoke === "function"
    ? (cmd, args) => tauri.core.invoke(cmd, args)
    : null;
  const listen = tauri && tauri.event && typeof tauri.event.listen === "function"
    ? (ev, cb) => tauri.event.listen(ev, cb)
    : null;

  if (invoke) {
    document.documentElement.classList.add("is-desktop");
  }

  const AUDIO_EXTS = /\.(mp3|wav|flac|ogg|m4a)$/i;

  const ui = {
    dialog: document.getElementById("settingsDialog"),
    wsDir: document.getElementById("cfgWorkspaceDir"),
    wsHint: document.getElementById("cfgWorkspaceHint"),
    pickWs: document.getElementById("cfgPickWorkspaceBtn"),
    openWs: document.getElementById("cfgOpenWorkspaceBtn"),
    sfDirs: document.getElementById("cfgSoundfontDirs"),
    addSf: document.getElementById("cfgAddSfDirBtn"),
    openSf: document.getElementById("cfgOpenSfDirBtn"),
    geniusToken: document.getElementById("cfgGeniusToken"),
    geniusHint: document.getElementById("cfgGeniusHint"),
    saveBtn: document.getElementById("saveAppSettingsBtn"),
    saveStatus: document.getElementById("cfgSaveStatus"),
    fileInput: document.getElementById("audioFileInput"),
    fileDrop: document.getElementById("fileDropZone"),
    fileDisplay: document.getElementById("fileNameDisplay"),
    nameInput: document.getElementById("projectNameInput"),
  };

  let lastSettings = null;

  function showStatus(msg, kind) {
    if (!ui.saveStatus) return;
    ui.saveStatus.textContent = msg;
    ui.saveStatus.className = `status-banner ${kind || ""}`.trim();
    ui.saveStatus.classList.remove("hidden");
  }

  function hideStatus() {
    if (ui.saveStatus) ui.saveStatus.classList.add("hidden");
  }

  function songNameFromPath(filePath) {
    const base = String(filePath).split(/[\\/]/).pop() || "";
    if (typeof songNameFromFile === "function") return songNameFromFile(base);
    return base.replace(/\.[^.]+$/, "");
  }

  function selectNativeAudioPath(filePath) {
    if (!filePath || !AUDIO_EXTS.test(filePath)) return;
    window.escritabSelectedAudioPath = filePath;
    if (ui.fileInput) {
      ui.fileInput.value = "";
      ui.fileInput.removeAttribute("required");
    }
    const baseName = String(filePath).split(/[\\/]/).pop() || filePath;
    if (ui.fileDisplay) {
      ui.fileDisplay.textContent = `${baseName} (${filePath})`;
    }
    if (ui.nameInput && (!ui.nameInput.value || ui.nameInput.dataset.auto === "1")) {
      ui.nameInput.value = songNameFromPath(filePath);
      ui.nameInput.dataset.auto = "1";
    }
  }

  if (ui.fileInput) {
    ui.fileInput.addEventListener("change", () => {
      if (ui.fileInput.files && ui.fileInput.files[0]) {
        window.escritabSelectedAudioPath = "";
      }
    });
  }

  // ---------- Settings (/api/settings) ----------

  async function loadAppSettings() {
    try {
      const res = await fetch("/api/settings");
      if (!res.ok) return;
      const data = await res.json();
      lastSettings = data;
      if (ui.wsDir) {
        ui.wsDir.value = data.workspace_dir || "";
        ui.wsDir.placeholder = data.default_workspace_dir || "Padrão automático";
      }
      if (ui.wsHint) {
        ui.wsHint.textContent = `Em uso: ${data.effective_workspace_dir}`;
      }
      if (ui.sfDirs) {
        ui.sfDirs.value = (data.soundfont_dirs || []).join("\n");
      }
      if (ui.geniusToken) {
        ui.geniusToken.value = "";
      }
      if (ui.geniusHint) {
        ui.geniusHint.textContent = data.genius_configured
          ? `Configurado (${data.genius_token_hint}). Digite outro valor para substituir.`
          : "Não configurado. Cole seu Client Access Token do Genius para buscar letras.";
      }
      hideStatus();
    } catch {
      /* ignore if offline/unavailable */
    }
  }

  async function saveAppSettings() {
    if (!ui.saveBtn) return;
    ui.saveBtn.disabled = true;
    showStatus("Salvando configurações…", "busy");
    try {
      const sfList = (ui.sfDirs ? ui.sfDirs.value : "")
        .split(/\r?\n/)
        .map((s) => s.trim())
        .filter(Boolean);
      const payload = {
        workspace_dir: ui.wsDir ? ui.wsDir.value.trim() : "",
        soundfont_dirs: sfList,
      };
      const typedToken = ui.geniusToken ? ui.geniusToken.value.trim() : "";
      if (typedToken) {
        payload.genius_token = typedToken;
      }
      const res = await fetch("/api/settings", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || `Erro HTTP ${res.status}`);
      lastSettings = data;
      await loadAppSettings();
      if (typeof refreshSoundfonts === "function") await refreshSoundfonts();
      if (typeof loadProjectList === "function" && (!window.state || window.state.view === "projects")) {
        await loadProjectList();
      }
      showStatus("Configurações salvas.", "ok");
    } catch (err) {
      showStatus(`Erro: ${err.message}`, "error");
    } finally {
      ui.saveBtn.disabled = false;
    }
  }

  if (ui.saveBtn) {
    ui.saveBtn.addEventListener("click", saveAppSettings);
  }
  const settingsBtn = document.getElementById("settingsBtn");
  if (settingsBtn) {
    settingsBtn.addEventListener("click", loadAppSettings);
  }
  document.querySelectorAll("[data-open-settings]").forEach((b) => {
    b.addEventListener("click", loadAppSettings);
  });
  loadAppSettings();

  // ---------- Tauri v2 Native Features ----------

  if (!invoke) return;

  if (ui.fileInput) {
    // Allow submitting native path without HTML5 file input blocking validation
    ui.fileInput.removeAttribute("required");
  }

  // Native audio picker when clicking the file drop zone in desktop mode
  if (ui.fileDrop) {
    ui.fileDrop.addEventListener("click", async (e) => {
      e.preventDefault();
      try {
        const picked = await invoke("pick_audio_file");
        if (picked) selectNativeAudioPath(picked);
      } catch (err) {
        console.error("pick_audio_file failed:", err);
      }
    });
  }

  // Native OS file drag-and-drop onto the window
  if (listen) {
    listen("tauri://drag-enter", () => {
      document.documentElement.classList.add("drag-over-window");
    });
    listen("tauri://drag-leave", () => {
      document.documentElement.classList.remove("drag-over-window");
    });
    listen("tauri://drag-drop", (event) => {
      document.documentElement.classList.remove("drag-over-window");
      const paths = (event && event.payload && event.payload.paths) || [];
      const audioPath = paths.find((p) => AUDIO_EXTS.test(p));
      if (!audioPath) return;
      if (window.location.hash && window.location.hash.startsWith("#/p/")) {
        window.location.hash = "#/";
      }
      selectNativeAudioPath(audioPath);
    });
  }

  // Native folder pickers & Open in Explorer in Settings
  if (ui.pickWs) {
    ui.pickWs.addEventListener("click", async () => {
      const folder = await invoke("pick_folder", { title: "Escolher pasta de projetos do EscriTab" });
      if (folder && ui.wsDir) ui.wsDir.value = folder;
    });
  }
  if (ui.openWs) {
    ui.openWs.addEventListener("click", async () => {
      const target = (ui.wsDir && ui.wsDir.value.trim())
        || (lastSettings && lastSettings.effective_workspace_dir)
        || "";
      if (target) await invoke("reveal_path", { path: target });
    });
  }
  if (ui.addSf) {
    ui.addSf.addEventListener("click", async () => {
      const folder = await invoke("pick_folder", { title: "Adicionar pasta de SoundFonts (.sf2 / .sf3)" });
      if (!folder || !ui.sfDirs) return;
      const lines = ui.sfDirs.value.split(/\r?\n/).map((s) => s.trim()).filter(Boolean);
      if (!lines.includes(folder)) lines.push(folder);
      ui.sfDirs.value = lines.join("\n");
    });
  }
  if (ui.openSf) {
    ui.openSf.addEventListener("click", async () => {
      const custom = (ui.sfDirs ? ui.sfDirs.value : "").split(/\r?\n/).map((s) => s.trim()).filter(Boolean)[0];
      const target = custom || ((lastSettings && lastSettings.effective_soundfont_dirs || [])[0]) || "";
      if (target) await invoke("reveal_path", { path: target });
    });
  }

  // Native "Save As..." dialog for exports (.gp5, .musicxml, .mid, .txt, .qtab)
  window.escritabSaveExport = async function (relativeOrFullUrl, suggestedName) {
    const absUrl = new URL(relativeOrFullUrl, window.location.origin).href;
    return await invoke("save_url_to_file", {
      url: absUrl,
      suggestedName: suggestedName || "export",
    });
  };

  document.addEventListener("click", async (e) => {
    const anchor = e.target && e.target.closest ? e.target.closest("a[download]") : null;
    if (!anchor) return;
    const href = anchor.getAttribute("href") || "";
    if (!href || href.startsWith("blob:") || href.startsWith("data:")) return;
    e.preventDefault();
    const suggested = anchor.getAttribute("download") || href.split("/").pop() || "arquivo";
    try {
      await window.escritabSaveExport(href, suggested);
    } catch (err) {
      console.error("save_url_to_file failed:", err);
    }
  });
})();
