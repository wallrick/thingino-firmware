(function () {
  const API_URL = "/x/tool-upgrade.cgi";
  const statusEl = $("#statusMessage");
  const refreshBtn = $("#refreshState");
  const backupBtn = $("#backupButton");
  const partitionSelect = $("#partitionSelect");
  const partitionButton = $("#partitionDownload");
  const otaButton = $("#otaRun");
  const firmwareInput = $("#firmwareInput");
  const uploadButton = $("#uploadButton");
  const verifyButton = $("#verifyButton");
  const applyButton = $("#applyButton");
  const outputEl = $("#output");
  const copyLog = $("#copyLog");
  const clearLog = $("#clearLog");
  const flashProgressModal = $("#flashProgressModal");
  let flashProgressModalInstance = null;

  let metadata = null;
  let stagedFile = null;
  let stagedDigest = "";
  let stagedUploadId = "";
  let stagedVerified = false;
  const buttonLabels = new Map();
  if (otaButton) buttonLabels.set(otaButton, otaButton.innerHTML);
  buttonLabels.set(uploadButton, uploadButton.innerHTML);
  if (verifyButton) buttonLabels.set(verifyButton, verifyButton.innerHTML);
  if (applyButton) buttonLabels.set(applyButton, applyButton.innerHTML);

  function getNested(source, keys, fallback) {
    let current = source;
    for (let i = 0; i < keys.length; i += 1) {
      if (!current || typeof current !== "object" || !(keys[i] in current)) {
        return fallback;
      }
      current = current[keys[i]];
    }
    return typeof current === "undefined" ? fallback : current;
  }

  function setStatus(text, tone = "info") {
    if (!statusEl) return;
    statusEl.className = `alert alert-${tone} flex-grow-1 mb-0 status-overlay`;
    statusEl.textContent = text;
  }

  function formatBytes(bytes) {
    const value = Number(bytes);
    if (!Number.isFinite(value) || value <= 0) return "—";
    const units = ["B", "KB", "MB", "GB", "TB"];
    let size = value;
    let unit = 0;
    while (size >= 1024 && unit < units.length - 1) {
      size /= 1024;
      unit += 1;
    }
    const precision = size >= 10 || unit === 0 ? 0 : 1;
    return `${size.toFixed(precision)} ${units[unit]}`;
  }

  function setButtonBusy(button, busy) {
    if (!button) return;
    button.disabled = !!busy;
    if (busy) {
      button.innerHTML =
        '<span class="spinner-border spinner-border-sm me-2" role="status" aria-hidden="true"></span>Please wait...';
    } else {
      button.innerHTML = buttonLabels.get(button) || button.innerHTML;
    }
  }

  function populatePartitions(list = []) {
    partitionSelect.innerHTML = "";
    if (!list.length) {
      const opt = document.createElement("option");
      opt.textContent = "No mtd partitions detected";
      opt.disabled = true;
      opt.selected = true;
      partitionSelect.appendChild(opt);
      partitionButton.disabled = true;
      return;
    }
    list.forEach((part) => {
      const option = document.createElement("option");
      option.value = part.download_url || `${API_URL}?partition=${part.id}`;
      option.textContent = part.label || part.id;
      partitionSelect.appendChild(option);
    });
    partitionButton.disabled = false;
  }

  function applyState(data = {}) {
    metadata = data;
    const partitions = getNested(data, ["mtd", "partitions"], []);
    populatePartitions(Array.isArray(partitions) ? partitions : []);
  }

  async function loadState() {
    showBusy("Loading flash metadata...");
    if (refreshBtn) refreshBtn.disabled = true;
    try {
      const response = await fetch(API_URL, { cache: "no-store" });
      const payload = await response.json();
      if (!response.ok || payload.error) {
        const message = getNested(
          payload,
          ["error", "message"],
          "Unable to load flash metadata.",
        );
        throw new Error(message);
      }
      applyState(payload.data || {});
      setStatus("Flash metadata loaded.", "success");
    } catch (err) {
      showAlert("danger", err.message || "Failed to load flash metadata.");
      setStatus("Flash metadata unavailable.", "danger");
    } finally {
      hideBusy();
      if (refreshBtn) refreshBtn.disabled = false;
    }
  }

  function startCommand(command, { reboot = true } = {}) {
    if (!command) {
      showAlert("warning", "No command returned by the firmware.");
      return;
    }
    if (outputEl) {
      outputEl.dataset.reboot = reboot ? "true" : "false";
      outputEl.dispatchEvent(
        new CustomEvent("thingino:start-command", {
          detail: { cmd: command, reboot },
        }),
      );
    }
  }

  function showFlashProgress() {
    copyLog.disabled = true;

    if (flashProgressModal) {
      if (
        !flashProgressModalInstance &&
        window.bootstrap &&
        window.bootstrap.Modal
      ) {
        flashProgressModalInstance = new bootstrap.Modal(flashProgressModal);
      }
      if (flashProgressModalInstance) {
        flashProgressModalInstance.show();
      }
    }
  }

  function handleCommandStart() {
    showBusy("Running command...");
    showFlashProgress();
  }

  function handleCommandFinished() {
    hideBusy();
    copyLog.disabled = !(outputEl && outputEl.textContent.trim());
    if (otaButton) loadState();
  }

  async function requestOtaCommand(option) {
    setButtonBusy(otaButton, true);
    try {
      const body = new URLSearchParams({ action: "ota", option });
      const response = await fetch(API_URL, {
        method: "POST",
        headers: { "Content-Type": "application/x-www-form-urlencoded" },
        body: body.toString(),
      });
      const payload = await response.json();
      if (!response.ok || payload.error) {
        const message = getNested(
          payload,
          ["error", "message"],
          "OTA request failed.",
        );
        throw new Error(message);
      }
      if (payload.message) showAlert("success", payload.message);
      startCommand(payload.command || "", { reboot: true });
    } catch (err) {
      showAlert("danger", err.message || "Failed to start OTA upgrade.");
      setStatus("OTA request failed.", "danger");
    } finally {
      setButtonBusy(otaButton, false);
    }
  }

  function uploadRequest(url, body) {
    return new Promise((resolve, reject) => {
      const request = new XMLHttpRequest();
      request.open("POST", url);
      request.setRequestHeader("Content-Type", "application/octet-stream");
      request.responseType = "json";
      request.timeout = 45000;
      request.onerror = () => reject(new Error("Upload connection lost."));
      request.ontimeout = () => reject(new Error("Upload request timed out."));
      request.onabort = () => reject(new Error("Upload request was interrupted."));
      request.onload = () => {
        const payload = request.response;
        if (request.status < 200 || request.status >= 300 || payload?.error) {
          const error = new Error(
            payload?.error?.message || `Upload failed (HTTP ${request.status}).`,
          );
          error.status = request.status;
          reject(error);
          return;
        }
        resolve(payload || {});
      };
      request.send(body);
    });
  }

  async function retryUploadRequest(url, body) {
    const attempts = 5;
    let lastError;
    for (let attempt = 0; attempt < attempts; attempt += 1) {
      try {
        return await uploadRequest(url, body);
      } catch (error) {
        lastError = error;
        if (
          error.status &&
          ![408, 425, 429, 502, 503, 504].includes(error.status)
        ) {
          throw error;
        }
        if (attempt + 1 < attempts) {
          const delay = Math.min(8000, 750 * 2 ** attempt);
          setStatus(
            `${error.message} Retrying in ${Math.ceil(delay / 1000)}s…`,
            "warning",
          );
          await new Promise((resolve) => setTimeout(resolve, delay));
        }
      }
    }
    throw lastError || new Error("Firmware upload failed.");
  }

  async function uploadImage(file, digest, uploadId, bytes) {
    const chunkSize = 128 * 1024;
    let pauseVideo = false;
    const query = (action, offset = 0) => {
      const params = new URLSearchParams({
        action,
        upload_id: uploadId,
        total: String(file.size),
        sha256: digest,
      });
      if (pauseVideo && action === "upload-start") params.set("pause_video", "1");
      if (action === "upload-chunk") params.set("offset", String(offset));
      return `${API_URL}?${params.toString()}`;
    };

    let initial;
    try {
      initial = await retryUploadRequest(query("upload-start"), null);
    } catch (error) {
      if (error.status !== 412) throw error;
      if (!window.confirm(error.message)) throw new Error("Upload cancelled.");
      pauseVideo = true;
      setStatus("Pausing video to free memory…");
      initial = await retryUploadRequest(query("upload-start"), null);
    }
    let offset = Number(initial.received_bytes);
    if (!Number.isSafeInteger(offset) || offset < 0 || offset > file.size) {
      throw new Error("Camera returned an invalid upload resume position.");
    }

    while (offset < file.size) {
      const end = Math.min(file.size, offset + chunkSize);
      const chunk = bytes.slice(offset, end);
      const expected = window.crypto?.subtle ? await sha256(chunk) : "manual";
      setStatus(`Uploading firmware… ${Math.floor((offset / file.size) * 100)}%`);
      const state = await retryUploadRequest(
        query("upload-chunk", offset) + "&chunk_sha=" + expected,
        chunk,
      );
      if (state.ok !== true || state.received_bytes !== end ||
          (expected !== "manual" && state.sha256 !== expected)) {
        throw new Error(`Camera did not confirm the chunk at byte ${offset}.`);
      }
      offset = end;
    }
    return offset;
  }

  async function sha256(bytes) {
    const hash = await window.crypto.subtle.digest("SHA-256", bytes);
    return Array.from(new Uint8Array(hash), (byte) =>
      byte.toString(16).padStart(2, "0"),
    ).join("");
  }

  async function getFirmwareDigest(bytes) {
    if (window.crypto?.subtle) return sha256(bytes);
    const expected = window.prompt(
      "Enter the original firmware SHA-256 to verify the upload, or open the camera over HTTPS for automatic verification.",
    );
    if (!expected || !/^[a-f0-9]{64}$/i.test(expected.trim())) {
      throw new Error("A valid firmware SHA-256 is required.");
    }
    return expected.trim().toLowerCase();
  }

  async function flashImage(digest, uploadId) {
    showFlashProgress();
    outputEl.textContent = "";
    setStatus("Flashing firmware. Keep the camera powered on.", "warning");
    const flashParams = new URLSearchParams({
      action: "flash",
      upload_id: uploadId,
    });
    const start = await uploadRequest(
      `${API_URL}?${flashParams.toString()}`,
      digest,
    );
    if (!/^[a-f0-9]{32}$/.test(start.job || "")) {
      throw new Error("Camera did not return a valid upgrade job ID.");
    }

    let offset = 0;
    let lastConnectionFailure = 0;
    const startedAt = Date.now();
    while (Date.now() - startedAt < 5 * 60 * 1000) {
      try {
        const params = new URLSearchParams({
          action: "flash-progress",
          upload_id: start.job,
          offset: String(offset),
        });
        const controller = new AbortController();
        const timeout = setTimeout(() => controller.abort(), 8000);
        let response;
        try {
          response = await fetch(`${API_URL}?${params.toString()}`, {
            cache: "no-store",
            signal: controller.signal,
          });
        } finally {
          clearTimeout(timeout);
        }
        if (!response.ok) {
          throw new Error(`Progress request failed (HTTP ${response.status}).`);
        }
        const chunk = await response.text();
        outputEl.textContent += chunk.replace(/\x1b\[[0-9;]*m/g, "");
        outputEl.scrollTop = outputEl.scrollHeight;
        offset = Number(response.headers.get("X-Flash-Offset")) || offset;
        const state = response.headers.get("X-Flash-State");
        const completed = outputEl.textContent.includes("Flash completed successfully");
        if (completed || state === "success") {
          copyLog.disabled = !outputEl.textContent.trim();
          setStatus("Flash complete. Waiting for the camera to reboot.", "success");
          return;
        }
        if (state === "failed") {
          throw new Error("Firmware flash failed. Review the progress log before retrying.");
        }
        lastConnectionFailure = 0;
      } catch (error) {
        if (error.message?.startsWith("Firmware flash failed.")) throw error;
        if (outputEl.textContent.includes("Flash completed successfully")) {
          setStatus("Flash complete. Waiting for the camera to reboot.", "success");
          return;
        }
        lastConnectionFailure = Date.now();
        setStatus(
          "Progress connection interrupted. Waiting for the camera…",
          "warning",
        );
      }
      await new Promise((resolve) =>
        setTimeout(resolve, lastConnectionFailure ? 1500 : 700),
      );
    }
    copyLog.disabled = !outputEl.textContent.trim();
    throw new Error("Timed out waiting for flash confirmation. Check camera status before retrying.");
  }

  async function uploadFirmware() {
    const file = firmwareInput.files?.[0];
    if (!file) {
      showAlert("warning", "Select a firmware image first.");
      return;
    }
    setButtonBusy(uploadButton, true);
    firmwareInput.disabled = true;
    verifyButton.disabled = true;
    applyButton.disabled = true;
    stagedFile = null;
    stagedDigest = "";
    stagedUploadId = "";
    stagedVerified = false;
    clearAlerts();
    let uploadComplete = false;
    try {
      setStatus("Preparing firmware upload…");
      const bytes = await file.arrayBuffer();
      const digest = await getFirmwareDigest(bytes);
      const randomBytes = new Uint8Array(16);
      if (window.crypto?.getRandomValues) {
        window.crypto.getRandomValues(randomBytes);
      } else {
        randomBytes.forEach((_, index) => {
          randomBytes[index] = Math.floor(Math.random() * 256);
        });
      }
      const uploadId = Array.from(randomBytes, (byte) =>
        byte.toString(16).padStart(2, "0"),
      ).join("");
      setStatus("Uploading firmware in resumable chunks…");
      const received = await uploadImage(file, digest, uploadId, bytes);
      if (received !== file.size) throw new Error("Camera did not confirm the complete upload.");
      stagedFile = file;
      stagedDigest = digest;
      stagedUploadId = uploadId;
      uploadComplete = true;
      setStatus("Upload complete. Continue to stage 2 to verify the image.", "success");
    } catch (err) {
      const message = err.message || "Firmware upload failed.";
      setStatus(message, "danger");
      showAlert("danger", message);
    } finally {
      firmwareInput.disabled = false;
      setButtonBusy(uploadButton, false);
      uploadButton.disabled = uploadComplete;
      verifyButton.disabled = !uploadComplete;
      applyButton.disabled = true;
    }
  }

  async function verifyFirmware() {
    if (!stagedFile || !stagedDigest || !stagedUploadId) {
      setStatus("Upload firmware before verification.", "danger");
      return;
    }
    firmwareInput.disabled = true;
    setButtonBusy(verifyButton, true);
    applyButton.disabled = true;
    clearAlerts();
    try {
      setStatus("Verifying image size, format, and SHA-256…");
      const params = new URLSearchParams({
        action: "upload-verify",
        upload_id: stagedUploadId,
        total: String(stagedFile.size),
        sha256: stagedDigest,
      });
      const result = await uploadRequest(`${API_URL}?${params.toString()}`, null);
      if (
        result.sha256 !== stagedDigest ||
        Number(result.received_bytes) !== stagedFile.size
      ) {
        throw new Error("Camera verification did not match the selected image.");
      }
      stagedVerified = true;
      setStatus("Verification passed. Continue to stage 3 to apply the firmware.", "success");
    } catch (error) {
      stagedVerified = false;
      stagedFile = null;
      uploadButton.disabled = false;
      const message = error.message || "Firmware verification failed. Restart the upload.";
      setStatus(message, "danger");
      showAlert("danger", message);
    } finally {
      firmwareInput.disabled = false;
      setButtonBusy(verifyButton, false);
      verifyButton.disabled = true;
      applyButton.disabled = !stagedVerified;
    }
  }

  async function applyFirmware() {
    if (!stagedVerified || !stagedDigest || !stagedUploadId) {
      setStatus("Verification must pass before applying firmware.", "danger");
      return;
    }
    setButtonBusy(applyButton, true);
    verifyButton.disabled = true;
    uploadButton.disabled = true;
    firmwareInput.disabled = true;
    clearAlerts();
    try {
      await flashImage(stagedDigest, stagedUploadId);
    } catch (error) {
      const message = `Apply could not be confirmed. Keep power on and check camera status. ${error.message || ""}`;
      setStatus(message, "danger");
      showAlert("danger", message);
      firmwareInput.disabled = false;
      uploadButton.disabled = false;
      verifyButton.disabled = true;
      applyButton.disabled = true;
      stagedVerified = false;
    } finally {
      setButtonBusy(applyButton, false);
      applyButton.disabled = true;
    }
  }

  function handleBackupDownload() {
    const downloadUrl = getNested(metadata, ["backup", "download_url"], "");
    if (!downloadUrl) {
      showAlert("warning", "Backup endpoint unavailable.");
      return;
    }
    window.location.href = downloadUrl;
  }

  function handlePartitionDownload() {
    const option = partitionSelect.value;
    if (!option) {
      showAlert("warning", "Select a partition first.");
      return;
    }
    window.location.href = option;
  }

  async function handleOtaClick() {
    const selected = $('input[name="otaOption"]:checked');
    const selectedLabel = selected
      ? selected.parentElement.querySelector("label .fw-semibold").textContent
      : "update";
    const value = selected ? selected.value : "partial";

    const confirmed = await confirm(
      `Are you sure you want to download and apply ${selectedLabel}?\n\nThis will reboot the camera when finished.`,
    );
    if (!confirmed) {
      return;
    }

    requestOtaCommand(value);
  }

  function copyOutput() {
    const clipboard = window.thinginoClipboard;
    if (
      !clipboard ||
      typeof clipboard.copy !== "function" ||
      !outputEl.textContent.trim()
    )
      return;
    clipboard
      .copy(outputEl.textContent)
      .then(() => {
        copyLog.classList.replace("btn-outline-secondary", "btn-success");
        copyLog.innerHTML = '<i class="bi bi-clipboard-check me-1"></i>Copied';
        setTimeout(() => {
          copyLog.classList.replace("btn-success", "btn-outline-secondary");
          copyLog.innerHTML = '<i class="bi bi-clipboard me-1"></i>Copy';
        }, 1500);
      })
      .catch(() => {
        showAlert("warning", "Clipboard copy failed on this browser.");
      });
  }

  function clearOutput() {
    if (!outputEl) return;
    outputEl.textContent = "";
    copyLog.disabled = true;
  }

  backupBtn?.addEventListener("click", handleBackupDownload);
  partitionButton?.addEventListener("click", handlePartitionDownload);
  otaButton?.addEventListener("click", handleOtaClick);
  uploadButton.addEventListener("click", uploadFirmware);
  verifyButton.addEventListener("click", verifyFirmware);
  applyButton.addEventListener("click", applyFirmware);
  if (refreshBtn) refreshBtn.addEventListener("click", loadState);
  if (copyLog) copyLog.addEventListener("click", copyOutput);
  if (firmwareInput) {
    firmwareInput.addEventListener("change", () => {
      stagedFile = null;
      stagedDigest = "";
      stagedUploadId = "";
      stagedVerified = false;
      verifyButton.disabled = true;
      applyButton.disabled = true;
      uploadButton.disabled =
        !firmwareInput.files || !firmwareInput.files.length;
    });
  }
  if (outputEl) {
    outputEl.addEventListener("thingino:command-start", handleCommandStart);
    outputEl.addEventListener(
      "thingino:command-finished",
      handleCommandFinished,
    );
  }

  if (otaButton) loadState();
})();
