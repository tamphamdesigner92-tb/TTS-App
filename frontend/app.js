(function () {
  "use strict";

  const state = {
    folders: [],
    files: [],
    selected: new Set(),
    reference: { ref_audio: "", ref_text: "", exists: false },
    voiceMode: "fast",
    timingMode: "auto_fit",
    ttsModelId: "vieneu_v2",
    ttsModels: [],
    generationStatus: "idle",
    pollingTimer: null,
    modelStatusTimer: null,
    socket: null,
    lastLogLength: 0,
    lastGpuWarning: "",
    voiceModeLogged: false,
    timingModeLogged: false,
    shutdownAfterDone: false,
    shutdownTargetTime: "06:00",
    shutdownPlan: null,
    shutdownPlanTimer: null,
    socketDisconnectedLogged: false,
    socketConnectErrorLogged: false,
    pollingFetchErrorLogged: false,
    estimateTimer: null,
    estimateRequestId: 0,
  };

  const $ = (id) => document.getElementById(id);
  const els = {
    pillModel: $("pill-model"),
    pillModelVal: $("pill-model-val"),
    pillDevice: $("pill-device"),
    pillDeviceVal: $("pill-device-val"),
    pillParser: $("pill-parser"),
    pillParserVal: $("pill-parser-val"),
    ttsModelSelect: $("tts-model-select"),
    voiceModeControl: $("voice-mode-control"),
    timingModeControl: $("timing-mode-control"),
    btnRefSettings: $("btn-ref-settings"),
    btnLoadModel: $("btn-load-model"),
    folderList: $("folder-list"),
    badgeFolders: $("badge-folders"),
    hintFolders: $("hint-folders"),
    inputFolder: $("input-folder"),
    btnAddFolder: $("btn-add-folder"),
    btnScan: $("btn-scan"),
    filesToolbar: $("files-toolbar"),
    checkAll: $("check-all"),
    selectedCount: $("selected-count"),
    fileList: $("file-list"),
    hintFiles: $("hint-files"),
    badgeFiles: $("badge-files"),
    statFiles: $("stat-files"),
    statEntries: $("stat-entries"),
    statGenerated: $("stat-generated"),
    statFailed: $("stat-failed"),
    progressFile: $("progress-file"),
    progressPct: $("progress-pct"),
    progressBar: $("progress-bar"),
    progressSub: $("progress-sub"),
    estimateWorkload: $("estimate-workload"),
    estimateSkipped: $("estimate-skipped"),
    estimateTime: $("estimate-time"),
    estimateNote: $("estimate-note"),
    shutdownAfterDone: $("shutdown-after-done"),
    shutdownTime: $("shutdown-time"),
    shutdownPlanDetails: $("shutdown-plan-details"),
    shutdownPlanned: $("shutdown-planned"),
    shutdownDeferred: $("shutdown-deferred"),
    shutdownTargetAt: $("shutdown-target-at"),
    shutdownEffectiveAt: $("shutdown-effective-at"),
    shutdownPlanWarning: $("shutdown-plan-warning"),
    shutdownCountdown: $("shutdown-countdown"),
    shutdownSeconds: $("shutdown-seconds"),
    btnCancelShutdown: $("btn-cancel-shutdown"),
    btnGenerate: $("btn-generate"),
    btnStop: $("btn-stop"),
    btnClearLog: $("btn-clear-log"),
    logContent: $("log-content"),
    modalRef: $("modal-ref"),
    btnCloseRef: $("btn-close-ref"),
    btnCancelRef: $("btn-cancel-ref"),
    btnSaveRef: $("btn-save-ref"),
    refAudioPath: $("ref-audio-path"),
    refText: $("ref-text"),
    refStatus: $("ref-status"),
    modalPreview: $("modal-preview"),
    btnClosePreview: $("btn-close-preview"),
    previewTitle: $("preview-title"),
    previewMeta: $("preview-meta"),
    previewList: $("preview-list"),
    toastContainer: $("toast-container"),
  };

  function escapeHtml(value) {
    return String(value ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#039;");
  }

  function basename(path) {
    return String(path || "").split(/[\\/]/).pop() || path || "";
  }

  function formatBytes(bytes) {
    const n = Number(bytes || 0);
    if (n < 1024) return `${n} B`;
    if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
    return `${(n / 1024 / 1024).toFixed(1)} MB`;
  }

  function formatDuration(seconds) {
    const total = Math.max(0, Math.round(Number(seconds || 0)));
    if (!total) return "0 phút";
    const days = Math.floor(total / 86400);
    const hours = Math.floor((total % 86400) / 3600);
    const minutes = Math.max(1, Math.round((total % 3600) / 60));
    if (days) return `${days} ngày ${hours} giờ`;
    if (hours) return `${hours} giờ ${minutes} phút`;
    return `${minutes} phút`;
  }

  function formatDateTime(value) {
    if (!value) return "—";
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return "—";
    return date.toLocaleString("vi-VN", {
      day: "2-digit",
      month: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
    });
  }

  async function api(path, options = {}) {
    const headers = new Headers(options.headers || {});
    const init = { ...options, headers };
    if (init.body && !(init.body instanceof FormData)) {
      headers.set("Content-Type", "application/json");
      init.body = JSON.stringify(init.body);
    }

    const response = await fetch(path, init);
    const text = await response.text();
    let data = {};
    if (text) {
      try {
        data = JSON.parse(text);
      } catch {
        data = { error: text };
      }
    }

    if (!response.ok) {
      throw new Error(data.error || data.message || `HTTP ${response.status}`);
    }
    return data;
  }

  function setPill(pill, valueEl, status, value) {
    pill.classList.remove("ok", "err", "busy", "warn");
    if (status) pill.classList.add(status);
    valueEl.textContent = value;
  }

  function toast(message, type = "ok") {
    const item = document.createElement("div");
    item.className = `toast ${type}`;
    item.textContent = message;
    els.toastContainer.appendChild(item);
    window.setTimeout(() => item.classList.add("out"), 3200);
    window.setTimeout(() => item.remove(), 3600);
  }

  function logClass(level) {
    if (level === "error") return "error";
    if (level === "warning" || level === "warn") return "warning";
    if (level === "success" || level === "ok") return "success";
    if (level === "accent") return "accent";
    return "info";
  }

  function addLog(message, level = "info") {
    const entry = document.createElement("div");
    entry.className = `log-entry log-${logClass(level)}`;
    entry.textContent = `${new Date().toLocaleTimeString()}  ${message}`;
    els.logContent.appendChild(entry);
    els.logContent.scrollTop = els.logContent.scrollHeight;
  }

  function setButtonText(button, label) {
    const svg = button.querySelector("svg");
    button.textContent = "";
    if (svg) button.appendChild(svg);
    button.append(` ${label}`);
  }

  function setLoading(button, loading, label) {
    button.disabled = loading;
    if (!button.dataset.originalLabel) button.dataset.originalLabel = button.textContent.trim();
    setButtonText(button, loading ? label : button.dataset.originalLabel);
  }

  function updateBadges() {
    els.badgeFolders.textContent = state.folders.length;
    els.badgeFolders.classList.toggle("has-items", state.folders.length > 0);
    els.badgeFiles.textContent = state.files.length;
    els.badgeFiles.classList.toggle("has-items", state.files.length > 0);
    els.statFiles.textContent = state.files.length;
  }

  function renderFolders() {
    updateBadges();
    els.folderList.innerHTML = "";
    if (!state.folders.length) {
      els.folderList.appendChild(els.hintFolders);
      return;
    }

    state.folders.forEach((folder, index) => {
      const row = document.createElement("div");
      row.className = "folder-item";
      row.innerHTML = `
        <span class="folder-icon">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">
            <path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>
          </svg>
        </span>
        <span class="folder-path" title="${escapeHtml(folder)}">${escapeHtml(folder)}</span>
        <button class="folder-remove" type="button" title="Xóa thư mục" data-remove-folder="${index}">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
            <path d="M18 6 6 18M6 6l12 12"/>
          </svg>
        </button>`;
      els.folderList.appendChild(row);
    });
  }

  function renderFiles() {
    updateBadges();
    els.fileList.innerHTML = "";
    els.filesToolbar.style.display = state.files.length ? "flex" : "none";

    if (!state.files.length) {
      els.fileList.appendChild(els.hintFiles);
      updateSelectionControls();
      return;
    }

    state.files.forEach((file) => {
      const selected = state.selected.has(file.path);
      const deferred = state.shutdownAfterDone && !selected && !file.completed;
      const card = document.createElement("div");
      card.className = `file-card${selected ? " selected scheduled" : ""}${deferred ? " deferred" : ""}`;
      card.innerHTML = `
        <div class="file-card-header" data-toggle-file="${escapeHtml(file.path)}">
          <input class="file-checkbox" type="checkbox" ${selected ? "checked" : ""} ${state.shutdownAfterDone ? "disabled" : ""} aria-label="Chọn file" />
          <div class="file-card-info">
            <div class="file-name" title="${escapeHtml(file.path)}">${escapeHtml(file.name)}</div>
            <div class="file-meta">
              <span>${escapeHtml(file.relative_path || file.parent || "")}</span>
              <span class="file-meta-sep">•</span>
              <span>${formatBytes(file.size_bytes)}</span>
              ${file.completed ? `<span class="file-wavs-badge">Đã TTS</span>` : ""}
              ${file.existing_wavs ? `<span class="file-wavs-badge">${file.existing_wavs} WAV</span>` : ""}
            </div>
          </div>
          <button class="file-preview-btn" type="button" title="Preview SRT" data-preview="${escapeHtml(file.path)}">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
              <path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7-10-7-10-7z"/>
              <circle cx="12" cy="12" r="3"/>
            </svg>
          </button>
        </div>`;
      els.fileList.appendChild(card);
    });

    updateSelectionControls();
  }

  function updateSelectionControls() {
    const total = state.files.length;
    const selected = state.selected.size;
    els.selectedCount.textContent = `${selected} đã chọn`;
    els.checkAll.checked = total > 0 && selected === total;
    els.checkAll.indeterminate = selected > 0 && selected < total;
    els.checkAll.disabled = state.shutdownAfterDone;
    updateGenerateButton();
    scheduleEstimate();
  }

  function scheduleEstimate() {
    window.clearTimeout(state.estimateTimer);
    state.estimateTimer = window.setTimeout(updateEstimate, 180);
  }

  async function updateEstimate() {
    const paths = [...state.selected];
    const requestId = ++state.estimateRequestId;
    if (!paths.length) {
      els.estimateWorkload.textContent = "0 file · 0 câu";
      els.estimateSkipped.textContent = "0 file";
      els.estimateTime.textContent = "—";
      els.estimateNote.textContent = "Chọn file để tính thời gian.";
      return;
    }

    els.estimateTime.textContent = "Đang tính...";
    try {
      const data = await api("/api/estimate", { method: "POST", body: { paths } });
      if (requestId !== state.estimateRequestId) return;
      els.estimateWorkload.textContent = `${data.pending_files} file · ${data.pending_sentences} câu`;
      els.estimateSkipped.textContent = `${data.skipped_completed_files} file`;
      els.estimateTime.textContent = data.estimated_seconds
        ? `${formatDuration(data.estimated_min_seconds)} – ${formatDuration(data.estimated_max_seconds)}`
        : "Không cần chạy";
      els.estimateNote.textContent = data.history_samples
        ? `Ước tính từ ${data.history_samples} phiên TTS trước, chạy ${data.parallel_files} file song song.`
        : "Chưa có đủ lịch sử; đang dùng tốc độ mặc định và sẽ chính xác hơn sau các lần chạy.";
    } catch (error) {
      if (requestId !== state.estimateRequestId) return;
      els.estimateTime.textContent = "Không tính được";
      els.estimateNote.textContent = error.message;
    }
  }

  function updateGenerateButton() {
    const generating = state.generationStatus === "generating";
    const hasWork = state.shutdownAfterDone ? state.files.length > 0 : state.selected.size > 0;
    els.btnGenerate.disabled = generating || !hasWork;
    els.btnGenerate.classList.toggle("running", generating);
    els.btnStop.disabled = !generating;
  }

  function applyShutdownStatus(shutdown) {
    if (!shutdown) return;
    const active = Boolean(shutdown.countdown_active);
    const remaining = Math.max(0, Number(shutdown.remaining_seconds || 0));
    const previousSelection = [...state.selected].join("\n");
    const previousEnabled = state.shutdownAfterDone;
    state.shutdownAfterDone = Boolean(shutdown.enabled);
    state.shutdownPlan = shutdown;
    state.shutdownTargetTime = shutdown.target_time || state.shutdownTargetTime;
    if (els.shutdownAfterDone) {
      els.shutdownAfterDone.checked = state.shutdownAfterDone;
    }
    if (els.shutdownTime && state.shutdownTargetTime) {
      els.shutdownTime.value = state.shutdownTargetTime;
    }
    if (state.shutdownAfterDone && Array.isArray(shutdown.planned_paths)) {
      state.selected = new Set(shutdown.planned_paths);
    }
    if (els.shutdownPlanDetails) {
      els.shutdownPlanDetails.hidden = !state.shutdownAfterDone;
    }
    if (els.shutdownPlanned) {
      els.shutdownPlanned.textContent = `${Number(shutdown.planned_files || 0)} file`;
    }
    if (els.shutdownDeferred) {
      els.shutdownDeferred.textContent = `${Number(shutdown.deferred_files || 0)} file`;
    }
    if (els.shutdownTargetAt) {
      els.shutdownTargetAt.textContent = formatDateTime(shutdown.target_at);
    }
    if (els.shutdownEffectiveAt) {
      els.shutdownEffectiveAt.textContent = formatDateTime(shutdown.effective_shutdown_at);
    }
    if (els.shutdownPlanWarning) {
      els.shutdownPlanWarning.textContent = shutdown.warning || "";
    }
    if (els.shutdownCountdown) {
      els.shutdownCountdown.hidden = !active;
    }
    if (els.shutdownSeconds) {
      els.shutdownSeconds.textContent = String(remaining || 0);
    }
    if (els.btnCancelShutdown) {
      els.btnCancelShutdown.disabled = !active;
    }
    if (previousEnabled !== state.shutdownAfterDone || previousSelection !== [...state.selected].join("\n")) {
      renderFiles();
    } else {
      els.selectedCount.textContent = `${state.selected.size} đã chọn`;
      els.checkAll.disabled = state.shutdownAfterDone;
      updateGenerateButton();
    }
  }

  function setFiles(files, selectAll = false) {
    state.files = Array.isArray(files) ? files : [];
    const paths = new Set(state.files.map((file) => file.path));
    state.selected = selectAll ? new Set(paths) : new Set([...state.selected].filter((path) => paths.has(path)));
    renderFiles();
  }

  function applyProgress(progress) {
    if (!progress) return;
    state.generationStatus = progress.status || state.generationStatus || "idle";

    const currentSeq = Number(progress.current_seq || 0);
    const totalEntries = Number(progress.total_entries || 0);
    const pct = totalEntries > 0 ? Math.round((currentSeq / totalEntries) * 100) : 0;
    const filesDone = Number(progress.files_done || 0);
    const filesTotal = Number(progress.files_total || 0);

    els.statEntries.textContent = totalEntries || 0;
    els.statGenerated.textContent = progress.total_generated || 0;
    els.statFailed.textContent = progress.total_failed || 0;
    els.progressFile.textContent = progress.current_file || "—";
    els.progressPct.textContent = `${Math.max(0, Math.min(100, pct))}%`;
    els.progressBar.style.width = `${Math.max(0, Math.min(100, pct))}%`;

    if (state.generationStatus === "generating") {
      els.progressSub.textContent = `File ${filesDone}/${filesTotal} · Câu ${currentSeq}/${totalEntries || "?"}`;
    } else if (state.generationStatus === "done") {
      els.progressSub.textContent = "Hoàn tất";
    } else if (state.generationStatus === "stopped") {
      els.progressSub.textContent = "Đã dừng";
    } else if (state.generationStatus === "error") {
      els.progressSub.textContent = "Có lỗi";
    } else if (state.generationStatus === "loading") {
      els.progressSub.textContent = "Đang load model";
    } else {
      els.progressSub.textContent = "Chờ bắt đầu";
    }

    if (Array.isArray(progress.log)) {
      progress.log.slice(state.lastLogLength).forEach((entry) => addLog(entry.msg, entry.level));
      state.lastLogLength = progress.log.length;
    }
    applyShutdownStatus(progress.shutdown);

    updateGenerateButton();
    updateVoiceModeControl();
    updateTimingModeControl();
    updateTtsModelControl();
  }

  function setModelStatus(status) {
    if (status.voice_mode) {
      applyVoiceMode(status.voice_mode, false);
    }
    if (status.timing_mode) {
      applyTimingMode(status.timing_mode, false);
    }
    if (status.tts_model_id) {
      state.ttsModelId = status.tts_model_id;
      if (Array.isArray(status.tts_models)) {
        renderTtsModels(status.tts_models, status.tts_model_id);
      } else if (els.ttsModelSelect) {
        els.ttsModelSelect.value = status.tts_model_id;
      }
    }

    if (status.loading) {
      setPill(els.pillModel, els.pillModelVal, "busy", "Loading");
      els.btnLoadModel.disabled = true;
    } else if (status.loaded || status.model_loaded) {
      setPill(els.pillModel, els.pillModelVal, "ok", "Loaded");
      els.btnLoadModel.disabled = true;
    } else if (status.error) {
      setPill(els.pillModel, els.pillModelVal, "err", "Lỗi");
      els.btnLoadModel.disabled = false;
    } else {
      setPill(els.pillModel, els.pillModelVal, "", "Chưa load");
      els.btnLoadModel.disabled = false;
    }
    const activeDevice = status.active_device || status.device || "";
    const preferredDevice = status.preferred_device || activeDevice;
    const deviceLabel = preferredDevice === "cuda" && activeDevice === "cpu"
      ? "CPU fallback"
      : (activeDevice || "—").toUpperCase();
    const deviceState = status.gpu_preflight_status === "failed" ? "warn" : (activeDevice ? "ok" : "");
    setPill(els.pillDevice, els.pillDeviceVal, deviceState, deviceLabel);

    if (status.gpu_preflight_status === "failed" && status.gpu_error) {
      const warningKey = `${status.gpu_preflight_status}:${status.gpu_error}`;
      if (state.lastGpuWarning !== warningKey) {
        state.lastGpuWarning = warningKey;
        addLog(`GPU fallback sang CPU: ${status.gpu_error}`, "warning");
      }
    }
    updateTtsModelControl();
  }

  function applyVoiceMode(mode, logChange = true) {
    const normalized = mode === "quality" ? "quality" : "fast";
    if (state.voiceMode === normalized && !logChange) {
      updateVoiceModeControl();
      return;
    }

    state.voiceMode = normalized;
    updateVoiceModeControl();

    if (logChange) {
      const message = normalized === "quality"
        ? "Voice mode: Quality (nfe_step 48, chậm hơn khoảng 50%)."
        : "Voice mode: Fast (nfe_step 32).";
      addLog(message, "accent");
    }
  }

  function updateVoiceModeControl() {
    if (!els.voiceModeControl) return;
    const generating = state.generationStatus === "generating";
    els.voiceModeControl.querySelectorAll("[data-voice-mode]").forEach((button) => {
      const active = button.dataset.voiceMode === state.voiceMode;
      button.classList.toggle("active", active);
      button.disabled = generating;
    });
  }

  function applyTimingMode(mode, logChange = true) {
    const normalized = normalizeTimingMode(mode);
    if (state.timingMode === normalized && !logChange) {
      updateTimingModeControl();
      return;
    }

    state.timingMode = normalized;
    updateTimingModeControl();

    if (logChange) {
      const message = normalized === "fixed_duration"
        ? "Timing: Fixed duration (giữ timestamp SRT, có thể trim câu dài)."
        : normalized === "dynamic_shift"
          ? "Timing: Shift (không cắt câu dài, tự đẩy timeline)."
          : "Timing: Auto Fit (tăng tốc câu dài, nếu cần sẽ đẩy câu sau lùi lại).";
      addLog(message, "accent");
    }
  }

  function normalizeTimingMode(mode) {
    if (mode === "fixed_duration") return "fixed_duration";
    if (mode === "dynamic_shift") return "dynamic_shift";
    return "auto_fit";
  }

  function updateTimingModeControl() {
    if (!els.timingModeControl) return;
    const generating = state.generationStatus === "generating";
    els.timingModeControl.querySelectorAll("[data-timing-mode]").forEach((button) => {
      const active = button.dataset.timingMode === state.timingMode;
      button.classList.toggle("active", active);
      button.disabled = generating;
    });
  }

  function renderTtsModels(models, activeModel) {
    state.ttsModels = Array.isArray(models) ? models : [];
    state.ttsModelId = activeModel || state.ttsModelId || "vieneu_v2";
    if (!els.ttsModelSelect) return;

    els.ttsModelSelect.innerHTML = "";
    state.ttsModels.forEach((model) => {
      const option = document.createElement("option");
      option.value = model.id;
      option.textContent = model.available ? model.label : `${model.label} (chưa cài)`;
      option.disabled = !model.available;
      option.title = model.description || model.label;
      els.ttsModelSelect.appendChild(option);
    });

    els.ttsModelSelect.value = state.ttsModelId;
    updateTtsModelControl();
  }

  function updateTtsModelControl() {
    if (!els.ttsModelSelect) return;
    const busy = state.generationStatus === "generating" || els.pillModel.classList.contains("busy");
    els.ttsModelSelect.disabled = busy;
  }

  async function setTtsModel(modelId) {
    if (!modelId || modelId === state.ttsModelId) return;

    const selected = state.ttsModels.find((model) => model.id === modelId);
    if (selected && !selected.available) {
      els.ttsModelSelect.value = state.ttsModelId;
      toast(`${selected.label} chưa khả dụng.`, "warn");
      addLog(`${selected.label} chưa khả dụng: ${selected.description || "chưa có adapter/checkpoint."}`, "warning");
      return;
    }

    try {
      els.ttsModelSelect.disabled = true;
      const data = await api("/api/tts-models", {
        method: "POST",
        body: { model_id: modelId },
      });
      renderTtsModels(data.models || state.ttsModels, data.active_model || modelId);
      setModelStatus(data.status || {});
      toast(`Đã chọn ${selected?.label || modelId}.`, "ok");
      addLog(`Model TTS: ${selected?.label || modelId}.`, "accent");
      await loadModel();
      if (state.shutdownAfterDone) await setShutdownSchedule(true);
    } catch (error) {
      els.ttsModelSelect.value = state.ttsModelId;
      toast(error.message, "err");
      addLog(error.message, "error");
    } finally {
      updateTtsModelControl();
    }
  }

  function getStoredVoiceMode() {
    try {
      const value = window.localStorage.getItem("viTtsVoiceMode");
      return value === "quality" || value === "fast" ? value : null;
    } catch {
      return null;
    }
  }

  function storeVoiceMode(mode) {
    try {
      window.localStorage.setItem("viTtsVoiceMode", mode);
    } catch {
      // Ignore storage failures; runtime mode still applies.
    }
  }

  function getStoredTimingMode() {
    try {
      const value = window.localStorage.getItem("viTtsTimingMode");
      return ["auto_fit", "fixed_duration", "dynamic_shift"].includes(value) ? value : null;
    } catch {
      return null;
    }
  }

  function storeTimingMode(mode) {
    try {
      window.localStorage.setItem("viTtsTimingMode", mode);
    } catch {
      // Ignore storage failures; runtime mode still applies.
    }
  }

  function getStoredShutdownAfterDone() {
    try {
      return window.localStorage.getItem("viTtsShutdownAfterDone") === "1";
    } catch {
      return false;
    }
  }

  function storeShutdownAfterDone(enabled) {
    try {
      window.localStorage.setItem("viTtsShutdownAfterDone", enabled ? "1" : "0");
    } catch {
      // Ignore storage failures; current checkbox state still applies.
    }
  }

  function getStoredShutdownTime() {
    try {
      return window.localStorage.getItem("viTtsShutdownTime") || "06:00";
    } catch {
      return "06:00";
    }
  }

  function storeShutdownTime(value) {
    try {
      window.localStorage.setItem("viTtsShutdownTime", value);
    } catch {
      // Backend remains the source of truth for the active plan.
    }
  }

  function scheduleShutdownPlanUpdate() {
    window.clearTimeout(state.shutdownPlanTimer);
    state.shutdownPlanTimer = window.setTimeout(() => {
      if (state.shutdownAfterDone) setShutdownSchedule(true);
    }, 250);
  }

  async function setShutdownSchedule(enabled) {
    const previous = state.shutdownAfterDone;
    state.shutdownAfterDone = Boolean(enabled);
    if (els.shutdownAfterDone) els.shutdownAfterDone.checked = state.shutdownAfterDone;
    storeShutdownAfterDone(state.shutdownAfterDone);
    state.shutdownTargetTime = els.shutdownTime?.value || state.shutdownTargetTime || "06:00";
    storeShutdownTime(state.shutdownTargetTime);

    try {
      const shutdown = await api("/api/shutdown/plan", {
        method: "POST",
        body: {
          enabled: state.shutdownAfterDone,
          target_time: state.shutdownTargetTime,
        },
      });
      applyShutdownStatus(shutdown);
      addLog(
        state.shutdownAfterDone
          ? `Đã lập kế hoạch TTS theo giờ tắt ${state.shutdownTargetTime}.`
          : "Đã hủy lịch tắt máy.",
        "accent",
      );
    } catch (error) {
      state.shutdownAfterDone = previous;
      if (els.shutdownAfterDone) els.shutdownAfterDone.checked = previous;
      storeShutdownAfterDone(previous);
      toast(error.message, "err");
      addLog(error.message, "error");
    }
  }

  async function setVoiceMode(mode) {
    const normalized = mode === "quality" ? "quality" : "fast";
    if (normalized === state.voiceMode) return;

    try {
      applyVoiceMode(normalized, false);
      const data = await api("/api/voice-mode", {
        method: "POST",
        body: { voice_mode: normalized },
      });
      applyVoiceMode(data.voice_mode || normalized, true);
      storeVoiceMode(state.voiceMode);
      toast(`Đã chọn ${state.voiceMode === "quality" ? "Quality" : "Fast"}.`, "ok");
      if (state.shutdownAfterDone) await setShutdownSchedule(true);
    } catch (error) {
      const status = await api("/api/model/status").catch(() => null);
      if (status?.voice_mode) applyVoiceMode(status.voice_mode, false);
      toast(error.message, "err");
      addLog(error.message, "error");
    }
  }

  async function setTimingMode(mode) {
    const normalized = normalizeTimingMode(mode);
    if (normalized === state.timingMode) return;

    try {
      applyTimingMode(normalized, false);
      const data = await api("/api/timing-mode", {
        method: "POST",
        body: { timing_mode: normalized },
      });
      applyTimingMode(data.timing_mode || normalized, true);
      storeTimingMode(state.timingMode);
      const label = state.timingMode === "fixed_duration"
        ? "Fixed duration"
        : state.timingMode === "dynamic_shift"
          ? "Shift"
          : "Auto Fit";
      toast(`Đã chọn ${label}.`, "ok");
      if (state.shutdownAfterDone) await setShutdownSchedule(true);
    } catch (error) {
      const status = await api("/api/model/status").catch(() => null);
      if (status?.timing_mode) applyTimingMode(status.timing_mode, false);
      toast(error.message, "err");
      addLog(error.message, "error");
    }
  }

  async function loadInitialState() {
    try {
      const [health, model, parser, reference, voiceMode, timingMode, shutdownStatus, ttsModels, folders, files] = await Promise.all([
        api("/api/health"),
        api("/api/model/status"),
        api("/api/srt/backend"),
        api("/api/reference"),
        api("/api/voice-mode"),
        api("/api/timing-mode"),
        api("/api/shutdown/status"),
        api("/api/tts-models"),
        api("/api/folders"),
        api("/api/files"),
      ]);

      setModelStatus({ ...health, ...model });
      renderTtsModels(ttsModels.models || model.tts_models || [], ttsModels.active_model || model.tts_model_id || "vieneu_v2");
      applyVoiceMode(voiceMode.voice_mode || model.voice_mode || "fast", false);
      applyTimingMode(timingMode.timing_mode || model.timing_mode || "auto_fit", false);
      state.shutdownTargetTime = shutdownStatus.target_time || getStoredShutdownTime();
      if (els.shutdownTime) els.shutdownTime.value = state.shutdownTargetTime;
      applyShutdownStatus(shutdownStatus);
      setPill(els.pillParser, els.pillParserVal, parser.backend === "cpp" ? "ok" : "", (parser.backend || "python").toUpperCase());
      state.reference = reference;
      state.folders = folders.folders || [];
      renderFolders();
      setFiles(files.files || [], false);
      applyShutdownStatus(shutdownStatus);
      addLog("Vi-TTS Studio sẵn sàng.", "success");
      if (model.voice_mode === "fast" && !state.voiceModeLogged) {
        state.voiceModeLogged = true;
        addLog("Fast voice đang dùng reference mặc định; không cần cấu hình giọng mẫu để bắt đầu.", "accent");
      }
      const storedVoiceMode = getStoredVoiceMode();
      if (storedVoiceMode && storedVoiceMode !== state.voiceMode) {
        setVoiceMode(storedVoiceMode);
      }
      const storedTimingMode = getStoredTimingMode();
      if (storedTimingMode && storedTimingMode !== state.timingMode) {
        setTimingMode(storedTimingMode);
      }
      ensureModelLoading(model);
    } catch (error) {
      addLog(`Không thể tải trạng thái ban đầu: ${error.message}`, "error");
      toast(error.message, "err");
    }
  }

  function bindEvents() {
    els.btnAddFolder.addEventListener("click", addFolder);
    els.inputFolder.addEventListener("keydown", (event) => {
      if (event.key === "Enter") addFolder();
    });

    els.folderList.addEventListener("click", (event) => {
      const button = event.target.closest("[data-remove-folder]");
      if (button) removeFolder(Number(button.dataset.removeFolder));
    });

    els.btnScan.addEventListener("click", scanFolders);
    els.fileList.addEventListener("click", (event) => {
      const previewButton = event.target.closest("[data-preview]");
      if (previewButton) {
        event.stopPropagation();
        previewFile(previewButton.dataset.preview);
        return;
      }

      const row = event.target.closest("[data-toggle-file]");
      if (!row) return;
      if (state.shutdownAfterDone) return;
      const path = row.dataset.toggleFile;
      state.selected.has(path) ? state.selected.delete(path) : state.selected.add(path);
      renderFiles();
    });

    els.checkAll.addEventListener("change", () => {
      if (state.shutdownAfterDone) return;
      state.selected = els.checkAll.checked ? new Set(state.files.map((file) => file.path)) : new Set();
      renderFiles();
    });

    els.btnLoadModel.addEventListener("click", loadModel);
    els.ttsModelSelect?.addEventListener("change", () => {
      setTtsModel(els.ttsModelSelect.value);
    });
    els.voiceModeControl?.addEventListener("click", (event) => {
      const button = event.target.closest("[data-voice-mode]");
      if (!button || button.disabled) return;
      setVoiceMode(button.dataset.voiceMode);
    });
    els.timingModeControl?.addEventListener("click", (event) => {
      const button = event.target.closest("[data-timing-mode]");
      if (!button || button.disabled) return;
      setTimingMode(button.dataset.timingMode);
    });
    els.btnGenerate.addEventListener("click", startGeneration);
    els.btnStop.addEventListener("click", stopGeneration);
    els.shutdownAfterDone?.addEventListener("change", () => {
      setShutdownSchedule(Boolean(els.shutdownAfterDone.checked));
    });
    els.shutdownTime?.addEventListener("change", () => {
      state.shutdownTargetTime = els.shutdownTime.value || "06:00";
      storeShutdownTime(state.shutdownTargetTime);
      scheduleShutdownPlanUpdate();
    });
    els.btnCancelShutdown?.addEventListener("click", cancelShutdown);
    els.btnClearLog.addEventListener("click", () => {
      els.logContent.innerHTML = "";
      state.lastLogLength = 0;
    });

    els.btnRefSettings.addEventListener("click", openReferenceModal);
    els.btnCloseRef.addEventListener("click", closeReferenceModal);
    els.btnCancelRef.addEventListener("click", closeReferenceModal);
    els.btnSaveRef.addEventListener("click", saveReference);
    els.btnClosePreview.addEventListener("click", closePreviewModal);

    els.modalRef.addEventListener("click", (event) => {
      if (event.target === els.modalRef) closeReferenceModal();
    });
    els.modalPreview.addEventListener("click", (event) => {
      if (event.target === els.modalPreview) closePreviewModal();
    });
  }

  async function addFolder() {
    const path = els.inputFolder.value.trim();
    if (!path) {
      toast("Nhập đường dẫn thư mục trước.", "warn");
      return;
    }

    try {
      setLoading(els.btnAddFolder, true, "Đang thêm");
      const data = await api("/api/folders", { method: "POST", body: { path } });
      state.folders = data.folders || [];
      els.inputFolder.value = "";
      renderFolders();
      toast("Đã thêm thư mục.", "ok");
    } catch (error) {
      toast(error.message, "err");
      addLog(error.message, "error");
    } finally {
      setLoading(els.btnAddFolder, false);
    }
  }

  async function removeFolder(index) {
    try {
      const data = await api(`/api/folders/${index}`, { method: "DELETE" });
      state.folders = data.folders || [];
      renderFolders();
      await refreshFiles();
      toast("Đã xóa thư mục.", "ok");
    } catch (error) {
      toast(error.message, "err");
      addLog(error.message, "error");
    }
  }

  async function scanFolders() {
    try {
      setLoading(els.btnScan, true, "Đang quét");
      const data = await api("/api/scan", { method: "POST", body: {} });
      setFiles(data.files || [], true);
      if (state.shutdownAfterDone) await setShutdownSchedule(true);
      const completed = (data.files || []).filter((file) => file.completed).length;
      const pendingSentences = (data.files || []).reduce((sum, file) => sum + Number(file.pending_entries || 0), 0);
      addLog(`Quét xong: ${data.count || 0} file SRT, bỏ qua ${completed} file đã có speech, còn ${pendingSentences} câu.`, "success");
      (data.errors || []).forEach((item) => addLog(`${item.folder}: ${item.error}`, "warning"));
      toast(`Tìm thấy ${data.count || 0} file SRT.`, "ok");
    } catch (error) {
      toast(error.message, "err");
      addLog(error.message, "error");
    } finally {
      setLoading(els.btnScan, false);
    }
  }

  async function refreshFiles() {
    const data = await api("/api/files");
    setFiles(data.files || [], false);
  }

  async function previewFile(path) {
    const file = state.files.find((item) => item.path === path);
    els.previewTitle.textContent = basename(path);
    els.previewMeta.innerHTML = "";
    els.previewList.innerHTML = '<div class="log-entry log-info">Đang tải preview...</div>';
    els.modalPreview.style.display = "flex";

    try {
      const data = await api("/api/files/preview", { method: "POST", body: { path } });
      els.previewMeta.innerHTML = `
        <div>Tổng câu: <span>${data.total_entries}</span></div>
        <div>Bỏ qua nhạc: <span>${data.skipped_music}</span></div>
        <div>Encoding: <span>${escapeHtml(data.encoding)}</span></div>
        ${file ? `<div>File: <span>${escapeHtml(file.relative_path || file.name)}</span></div>` : ""}`;

      els.previewList.innerHTML = "";
      if (!data.entries || !data.entries.length) {
        els.previewList.innerHTML = '<div class="empty-hint"><p>Không có câu hợp lệ.</p></div>';
        return;
      }

      data.entries.forEach((entry) => {
        const row = document.createElement("div");
        row.className = "preview-entry";
        row.innerHTML = `
          <div class="preview-seq">#${entry.seq}</div>
          <div class="preview-time">${escapeHtml(entry.start)}<br>${escapeHtml(entry.end)}</div>
          <div class="preview-text">${escapeHtml(entry.text)}</div>`;
        els.previewList.appendChild(row);
      });
    } catch (error) {
      els.previewList.innerHTML = `<div class="log-entry log-error">${escapeHtml(error.message)}</div>`;
    }
  }

  function closePreviewModal() {
    els.modalPreview.style.display = "none";
  }

  async function openReferenceModal() {
    try {
      state.reference = await api("/api/reference");
    } catch (error) {
      addLog(error.message, "warning");
    }

    els.refAudioPath.value = state.reference.ref_audio || "";
    els.refText.value = state.reference.ref_text || "";
    els.refStatus.className = `ref-status ${state.reference.exists ? "ok" : "err"}`;
    els.refStatus.textContent = state.reference.exists ? "Reference audio tồn tại." : "Không tìm thấy reference audio.";
    els.modalRef.style.display = "flex";
  }

  function closeReferenceModal() {
    els.modalRef.style.display = "none";
  }

  async function saveReference() {
    const ref_audio = els.refAudioPath.value.trim();
    const ref_text = els.refText.value.trim();

    try {
      setLoading(els.btnSaveRef, true, "Đang lưu");
      state.reference = await api("/api/reference", { method: "POST", body: { ref_audio, ref_text } });
      els.refStatus.className = `ref-status ${state.reference.exists ? "ok" : "err"}`;
      els.refStatus.textContent = state.reference.exists ? "Đã lưu reference audio." : "Đã lưu, nhưng file chưa tồn tại.";
      toast("Đã lưu reference.", "ok");
      window.setTimeout(closeReferenceModal, 500);
    } catch (error) {
      els.refStatus.className = "ref-status err";
      els.refStatus.textContent = error.message;
      toast(error.message, "err");
    } finally {
      setLoading(els.btnSaveRef, false);
    }
  }

  async function loadModel() {
    try {
      setPill(els.pillModel, els.pillModelVal, "busy", "Loading");
      els.btnLoadModel.disabled = true;
      addLog("Đang load model...", "accent");
      const data = await api("/api/model/load", { method: "POST", body: {} });
      const status = await api("/api/model/status");
      setModelStatus(status);
      if (data.status === "already_loaded" || status.loaded) {
        toast("Model đã được load.", "ok");
        addLog("Model đã sẵn sàng.", "success");
      } else {
        toast("Model đang tự động load trong nền.", "ok");
        startModelStatusPolling();
      }
    } catch (error) {
      setPill(els.pillModel, els.pillModelVal, "err", "Lỗi");
      toast(error.message, "err");
      addLog(error.message, "error");
    } finally {
      if (!els.pillModel.classList.contains("busy")) {
        els.btnLoadModel.disabled = false;
      }
    }
  }

  async function ensureModelLoading(modelStatus) {
    if (modelStatus.loaded || modelStatus.model_loaded) {
      return;
    }

    if (modelStatus.loading) {
      addLog("Model đang được load tự động...", "accent");
      startModelStatusPolling();
      return;
    }

    addLog("Tự động load model khi mở ứng dụng...", "accent");
    await loadModel();
  }

  function startModelStatusPolling() {
    if (state.modelStatusTimer) return;
    state.modelStatusTimer = window.setInterval(async () => {
      try {
        const status = await api("/api/model/status");
        setModelStatus(status);

        if (status.loaded || status.model_loaded) {
          stopModelStatusPolling();
          toast("Model đã sẵn sàng.", "ok");
          addLog("Model đã sẵn sàng.", "success");
        } else if (!status.loading && status.error) {
          stopModelStatusPolling();
          toast(status.error, "err");
          addLog(status.error, "error");
        }
      } catch (error) {
        addLog(`Kiểm tra model lỗi: ${error.message}`, "warning");
      }
    }, 2500);
  }

  function stopModelStatusPolling() {
    if (!state.modelStatusTimer) return;
    window.clearInterval(state.modelStatusTimer);
    state.modelStatusTimer = null;
  }

  async function startGeneration() {
    if (!state.shutdownAfterDone && !state.selected.size) {
      toast("Chọn ít nhất một file SRT.", "warn");
      return;
    }

    try {
      const paths = [...state.selected];
      state.generationStatus = "generating";
      state.lastLogLength = 0;
      updateGenerateButton();
      addLog(`Bắt đầu tạo speech cho ${paths.length} file.`, "accent");
      const data = await api("/api/generate", {
        method: "POST",
        body: {
          paths,
          ref_audio: state.reference.ref_audio || undefined,
          ref_text: state.reference.ref_text || undefined,
          shutdown_after_done: state.shutdownAfterDone,
          target_time: state.shutdownAfterDone ? state.shutdownTargetTime : undefined,
        },
      });
      const skipped = Number(data.skipped_completed || 0);
      toast(
        skipped
          ? `Bắt đầu ${data.files_count || 0} file, bỏ qua ${skipped} file đã TTS.`
          : `Đã bắt đầu ${data.files_count || paths.length} file.`,
        "ok",
      );
      startPolling();
    } catch (error) {
      state.generationStatus = "idle";
      updateGenerateButton();
      toast(error.message, "err");
      addLog(error.message, "error");
    }
  }

  async function stopGeneration() {
    try {
      const data = await api("/api/generate/stop", { method: "POST", body: {} });
      toast(data.status === "not_running" ? "Không có tiến trình đang chạy." : "Đã gửi yêu cầu dừng.", "warn");
    } catch (error) {
      toast(error.message, "err");
      addLog(error.message, "error");
    }
  }

  async function cancelShutdown() {
    try {
      const data = await api("/api/shutdown/cancel", { method: "POST", body: {} });
      applyShutdownStatus(data.shutdown);
      toast(data.status === "cancelled" ? "Đã hủy tắt máy." : "Không có countdown tắt máy.", "warn");
      addLog(data.status === "cancelled" ? "Đã hủy tắt máy." : "Không có countdown tắt máy đang chạy.", "warning");
    } catch (error) {
      toast(error.message, "err");
      addLog(error.message, "error");
    }
  }

  function initSocketLegacy() {
    if (!window.io) {
      addLog("Socket.IO CDN chưa sẵn sàng, dùng polling.", "warning");
      startPolling();
      return;
    }

    state.socket = window.io({ transports: ["websocket", "polling"], reconnectionAttempts: 10 });
    state.socket.on("connect", () => {
      addLog("Đã kết nối WebSocket.", "success");
      stopPolling();
    });
    state.socket.on("disconnect", () => {
      addLog("Mất WebSocket, chuyển sang polling.", "warning");
      startPolling();
    });
    state.socket.on("connect_error", () => startPolling());
    state.socket.on("status", applyProgress);
    state.socket.on("progress", applyProgress);
    state.socket.on("generation_done", (payload) => {
      state.generationStatus = payload.status || "done";
      updateGenerateButton();
      refreshFiles().catch(() => {});
      toast(payload.status === "error" ? "Generation lỗi." : "Generation hoàn tất.", payload.status === "error" ? "err" : "ok");
    });
  }

  function initSocket() {
    if (!window.io) {
      addLog("Socket.IO CDN chua san sang, dung polling.", "warning");
      startPolling();
      return;
    }

    state.socket = window.io({ transports: ["websocket", "polling"], reconnectionAttempts: 10 });
    state.socket.on("connect", () => {
      state.socketDisconnectedLogged = false;
      state.socketConnectErrorLogged = false;
      state.pollingFetchErrorLogged = false;
      addLog("Da ket noi WebSocket.", "success");
      stopPolling();
    });
    state.socket.on("disconnect", (reason) => {
      if (!state.socketDisconnectedLogged) {
        state.socketDisconnectedLogged = true;
        addLog(`Mat WebSocket (${reason || "disconnect"}), chuyen sang polling.`, "warning");
      }
      startPolling();
    });
    state.socket.on("connect_error", (error) => {
      if (!state.socketConnectErrorLogged) {
        state.socketConnectErrorLogged = true;
        addLog(`Khong ket noi duoc WebSocket: ${error?.message || "connect_error"}. Dang dung polling.`, "warning");
      }
      startPolling();
    });
    state.socket.on("status", applyProgress);
    state.socket.on("progress", applyProgress);
    state.socket.on("generation_done", (payload) => {
      state.generationStatus = payload.status || "done";
      updateGenerateButton();
      refreshFiles().catch(() => {});
      toast(payload.status === "error" ? "Generation loi." : "Generation hoan tat.", payload.status === "error" ? "err" : "ok");
    });
  }

  function startPollingLegacy() {
    if (state.pollingTimer) return;
    state.pollingTimer = window.setInterval(async () => {
      try {
        applyProgress(await api("/api/generate/status"));
      } catch (error) {
        addLog(`Polling lỗi: ${error.message}`, "warning");
      }
    }, 1500);
  }

  function startPolling() {
    if (state.pollingTimer) return;
    state.pollingTimer = window.setInterval(async () => {
      try {
        applyProgress(await api("/api/generate/status"));
        if (state.pollingFetchErrorLogged) {
          state.pollingFetchErrorLogged = false;
          addLog("Da ket noi lai backend qua polling.", "success");
        }
      } catch (error) {
        const message = error.message === "Failed to fetch"
          ? "Khong ket noi duoc backend, dang thu lai..."
          : `Polling loi: ${error.message}`;
        if (!state.pollingFetchErrorLogged) {
          state.pollingFetchErrorLogged = true;
          addLog(message, "warning");
        }
      }
    }, 1500);
  }

  function stopPolling() {
    if (!state.pollingTimer) return;
    window.clearInterval(state.pollingTimer);
    state.pollingTimer = null;
  }

  document.addEventListener("DOMContentLoaded", () => {
    bindEvents();
    loadInitialState();
    initSocket();
    updateGenerateButton();
  });
})();
