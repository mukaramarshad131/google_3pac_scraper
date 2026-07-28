/**
 * Live progress polling, log streaming, and job controls.
 */
(function () {
  "use strict";

  const GLPA = (window.GLPA = window.GLPA || {});
  const pollInterval = Number(GLPA.pollInterval || 1000);
  let timer = null;
  let stopped = false;

  const els = {
    percent: document.getElementById("progressPercent"),
    bar: document.getElementById("progressBar"),
    status: document.getElementById("jobStatusBadge"),
    keyword: document.getElementById("currentKeyword"),
    row: document.getElementById("currentRow"),
    processed: document.getElementById("statProcessed"),
    remaining: document.getElementById("statRemaining"),
    total: document.getElementById("statTotal"),
    speed: document.getElementById("statSpeed"),
    eta: document.getElementById("statEta"),
    elapsed: document.getElementById("statElapsed"),
    local: document.getElementById("statLocal"),
    failures: document.getElementById("statFailures"),
    retries: document.getElementById("statRetries"),
    skipped: document.getElementById("statSkipped"),
    logs: document.getElementById("logViewer"),
    batchMessage: document.getElementById("batchMessage"),
  };

  function setText(el, value) {
    if (el) el.textContent = value;
  }

  function updateProgress(payload) {
    const progress = payload.progress || {};
    const pct = Number(progress.progress_percent || 0);
    setText(els.percent, pct.toFixed(1) + "%");
    if (els.bar) els.bar.style.width = pct + "%";
    if (els.status) {
      els.status.textContent = progress.status || "Idle";
      els.status.setAttribute("data-status", progress.status || "Idle");
    }
    setText(els.keyword, progress.current_keyword || "—");
    setText(els.row, progress.current_row || "—");
    setText(els.processed, progress.processed || 0);
    setText(els.remaining, progress.remaining || 0);
    setText(els.total, progress.total || 0);
    setText(els.speed, Number(progress.average_speed || 0).toFixed(2));
    setText(els.eta, GLPA.formatDuration(progress.estimated_remaining_seconds));
    if (els.elapsed) {
      setText(els.elapsed, GLPA.formatDuration(progress.elapsed_seconds));
    }
    setText(els.local, progress.local_pack_found || 0);
    setText(els.failures, progress.failures || 0);
    setText(els.retries, progress.retries || 0);
    setText(els.skipped, progress.skipped || 0);
    if (els.batchMessage) {
      const msg = progress.message || "";
      const batchBits = [];
      if (progress.batch_size) {
        batchBits.push(`Batch ${progress.batch_progress || 0}/${progress.batch_size}`);
      }
      els.batchMessage.textContent = [msg, batchBits.join(" ")].filter(Boolean).join(" · ");
    }

    const terminal = ["Completed", "Cancelled", "Failed", "Idle"];
    if (terminal.includes(progress.status)) {
      stopped = true;
      if (timer) {
        clearInterval(timer);
        timer = null;
      }
      if (progress.status === "Completed") {
        GLPA.toast("Processing complete. Opening results…", "success");
        setTimeout(() => {
          window.location.href = GLPA.resultsUrl || "/results";
        }, 900);
      }
    }
  }

  function renderLogs(logs) {
    if (!els.logs) return;
    if (!logs || !logs.length) {
      els.logs.innerHTML = '<div class="empty-note" style="color:#9bb4c0">No log entries yet.</div>';
      return;
    }
    const atBottom =
      els.logs.scrollTop + els.logs.clientHeight >= els.logs.scrollHeight - 40;
    els.logs.innerHTML = logs
      .map((entry) => {
        const time = (entry.timestamp || "").slice(11, 19);
        const level = (entry.level || "INFO").toLowerCase();
        const msg = (entry.raw_message || entry.message || "")
          .replace(/&/g, "&amp;")
          .replace(/</g, "&lt;")
          .replace(/>/g, "&gt;");
        return `<div class="log-line level-${level}">
          <span class="log-time">${time}</span>
          <span class="log-level">${entry.level}</span>
          <span class="log-msg">${msg}</span>
        </div>`;
      })
      .join("");
    if (atBottom) els.logs.scrollTop = els.logs.scrollHeight;
  }

  async function fetchProgress() {
    if (!GLPA.progressUrl) return;
    try {
      const response = await fetch(GLPA.progressUrl, {
        headers: { Accept: "application/json" },
      });
      const data = await response.json();
      if (data.success !== false) updateProgress(data);
    } catch (_) {
      /* keep polling */
    }
  }

  async function fetchLogs() {
    if (!GLPA.logsUrl) return;
    try {
      const response = await fetch(GLPA.logsUrl + "?limit=120", {
        headers: { Accept: "application/json" },
      });
      const data = await response.json();
      if (data.success) renderLogs(data.logs || []);
    } catch (_) {
      /* ignore */
    }
  }

  async function tick() {
    if (stopped) return;
    await Promise.all([fetchProgress(), fetchLogs()]);
  }

  function bindControls() {
    document.querySelectorAll("form.ajax-action").forEach((form) => {
      form.addEventListener("submit", async (e) => {
        e.preventDefault();
        const action = form.getAttribute("data-action");
        if (action === "cancel") {
          const ok = window.confirm("Cancel the current job? Progress is checkpointed.");
          if (!ok) return;
        }
        try {
          const { response, data } = await GLPA.postForm(form);
          if (response.ok && data.success) {
            GLPA.toast(data.message || "OK", "success");
            stopped = false;
            await tick();
            if (!timer) timer = setInterval(tick, pollInterval);
          } else {
            GLPA.toast(data.message || "Action failed.", "error");
          }
        } catch (_) {
          GLPA.toast("Network error.", "error");
        }
      });
    });

    document.getElementById("refreshLogsBtn")?.addEventListener("click", fetchLogs);
  }

  document.addEventListener("DOMContentLoaded", () => {
    if (els.eta && GLPA.initialEta !== undefined) {
      setText(els.eta, GLPA.formatDuration(GLPA.initialEta));
    }
    bindControls();
    tick();
    timer = setInterval(tick, pollInterval);
  });
})();
