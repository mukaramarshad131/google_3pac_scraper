/**
 * Shared frontend helpers — upload + auto-start (no column mapping).
 */
(function () {
  "use strict";

  const GLPA = (window.GLPA = window.GLPA || {});

  GLPA.toast = function toast(message, type) {
    const host = document.getElementById("toastHost");
    if (!host) return;
    const el = document.createElement("div");
    el.className = "toast-item " + (type || "info");
    el.textContent = message;
    host.appendChild(el);
    setTimeout(() => {
      el.style.opacity = "0";
      setTimeout(() => el.remove(), 250);
    }, 4000);
  };

  GLPA.formatDuration = function formatDuration(seconds) {
    if (seconds === null || seconds === undefined || Number.isNaN(seconds) || seconds < 0) {
      return "—";
    }
    const total = Math.round(Number(seconds));
    const h = Math.floor(total / 3600);
    const m = Math.floor((total % 3600) / 60);
    const s = total % 60;
    if (h > 0) return `${h}h ${m}m ${s}s`;
    if (m > 0) return `${m}m ${s}s`;
    return `${s}s`;
  };

  GLPA.postForm = async function postForm(form) {
    const action = form.getAttribute("action");
    const method = (form.getAttribute("method") || "POST").toUpperCase();
    const body = new FormData(form);
    const response = await fetch(action, {
      method,
      body,
      headers: {
        "X-Requested-With": "XMLHttpRequest",
        Accept: "application/json",
      },
    });
    let data = {};
    try {
      data = await response.json();
    } catch (_) {
      data = { success: response.ok, message: response.statusText };
    }
    return { response, data };
  };

  function showReady(preview, filename) {
    const panel = document.getElementById("readyPanel");
    const summary = document.getElementById("uploadSummary");
    const startBtn = document.getElementById("startBtn");
    if (panel) panel.classList.remove("is-disabled");
    if (summary) {
      summary.classList.remove("d-none");
      summary.innerHTML = `
        <div><span>File</span><strong>${filename || "workbook.xlsx"}</strong></div>
        <div><span>Rows</span><strong>${preview.row_count || 0}</strong></div>
        <div><span>Keyword column</span><strong>${preview.detected_keyword_column || "Auto-detected"}</strong></div>
      `;
    }
    if (startBtn) startBtn.disabled = false;
  }

  function initUpload() {
    const dropZone = document.getElementById("dropZone");
    const fileInput = document.getElementById("fileInput");
    const uploadForm = document.getElementById("uploadForm");
    const uploadBtn = document.getElementById("uploadBtn");
    const clearBtn = document.getElementById("clearFileBtn");
    const selectedFile = document.getElementById("selectedFile");
    const progressWrap = document.getElementById("uploadProgressWrap");
    const progressBar = document.getElementById("uploadProgressBar");
    const progressLabel = document.getElementById("uploadProgressLabel");

    if (!dropZone || !fileInput || !uploadForm) return;

    function setFile(file) {
      if (!file) return;
      if (!file.name.toLowerCase().endsWith(".xlsx")) {
        GLPA.toast("Only .xlsx files are supported.", "error");
        return;
      }
      const transfer = new DataTransfer();
      transfer.items.add(file);
      fileInput.files = transfer.files;
      selectedFile.classList.remove("d-none");
      selectedFile.innerHTML = `<i class="bi bi-file-earmark-excel"></i> ${file.name}`;
      uploadBtn.disabled = false;
      clearBtn.disabled = false;
    }

    dropZone.addEventListener("click", () => fileInput.click());
    dropZone.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        fileInput.click();
      }
    });
    ["dragenter", "dragover"].forEach((evt) => {
      dropZone.addEventListener(evt, (e) => {
        e.preventDefault();
        dropZone.classList.add("dragover");
      });
    });
    ["dragleave", "drop"].forEach((evt) => {
      dropZone.addEventListener(evt, (e) => {
        e.preventDefault();
        dropZone.classList.remove("dragover");
      });
    });
    dropZone.addEventListener("drop", (e) => setFile(e.dataTransfer.files[0]));
    fileInput.addEventListener("change", () => setFile(fileInput.files[0]));
    clearBtn?.addEventListener("click", () => {
      fileInput.value = "";
      selectedFile.classList.add("d-none");
      uploadBtn.disabled = true;
      clearBtn.disabled = true;
    });

    uploadForm.addEventListener("submit", (e) => {
      e.preventDefault();
      if (!fileInput.files.length) {
        GLPA.toast("Choose an .xlsx file first.", "error");
        return;
      }
      const formData = new FormData(uploadForm);
      const xhr = new XMLHttpRequest();
      xhr.open("POST", uploadForm.action);
      xhr.setRequestHeader("X-Requested-With", "XMLHttpRequest");
      xhr.setRequestHeader("Accept", "application/json");
      progressWrap?.classList.remove("d-none");
      progressBar.style.width = "0%";
      progressLabel.textContent = "Uploading…";
      uploadBtn.disabled = true;

      xhr.upload.addEventListener("progress", (evt) => {
        if (!evt.lengthComputable) return;
        const pct = Math.round((evt.loaded / evt.total) * 100);
        progressBar.style.width = pct + "%";
        progressLabel.textContent = `Uploading… ${pct}%`;
      });

      xhr.onload = () => {
        uploadBtn.disabled = false;
        let data = {};
        try {
          data = JSON.parse(xhr.responseText);
        } catch (_) {
          data = { success: false, error: "Unexpected server response." };
        }
        if (xhr.status >= 200 && xhr.status < 300 && data.success) {
          progressBar.style.width = "100%";
          progressLabel.textContent = "Upload complete";
          GLPA.toast("File ready. Click Start Processing.", "success");
          showReady(data.preview || {}, data.filename);
        } else {
          progressLabel.textContent = "Upload failed";
          GLPA.toast(data.error || "Upload failed.", "error");
        }
      };
      xhr.onerror = () => {
        uploadBtn.disabled = false;
        GLPA.toast("Network error during upload.", "error");
      };
      xhr.send(formData);
    });
  }

  function initStartForm() {
    const startForm = document.getElementById("startForm");
    if (!startForm) return;
    startForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const startBtn = document.getElementById("startBtn");
      if (startBtn) startBtn.disabled = true;
      try {
        const { response, data } = await GLPA.postForm(startForm);
        if (response.ok && data.success) {
          GLPA.toast(data.message || "Processing started.", "success");
          window.location.href = data.redirect || "/progress";
        } else {
          GLPA.toast(data.message || data.error || "Could not start.", "error");
          if (startBtn) startBtn.disabled = false;
        }
      } catch (_) {
        GLPA.toast("Network error while starting.", "error");
        if (startBtn) startBtn.disabled = false;
      }
    });
  }

  document.addEventListener("DOMContentLoaded", () => {
    initUpload();
    initStartForm();
  });
})();
