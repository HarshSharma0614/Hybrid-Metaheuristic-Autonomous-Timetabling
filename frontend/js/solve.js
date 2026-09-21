requireAuth();
document.getElementById("logout-btn").addEventListener("click", logout);
if (getRole() !== "superadmin") {
  document.getElementById("audit-link").classList.add("hidden");
}

const sliders = [
  ["gap-weight", "gap-val"],
  ["pref-weight", "pref-val"],
  ["room-weight", "room-val"],
];
for (const [inputId, labelId] of sliders) {
  const input = document.getElementById(inputId);
  const label = document.getElementById(labelId);
  input.addEventListener("input", () => (label.textContent = Number(input.value).toFixed(1)));
}

let pollHandle = null;

function stopPolling() {
  if (pollHandle) {
    clearInterval(pollHandle);
    pollHandle = null;
  }
}

function renderJob(job) {
  document.getElementById("progress-card").classList.remove("hidden");

  const badge = document.getElementById("job-status-badge");
  badge.textContent = job.status;
  badge.className = "badge badge-" + job.status;

  const pct = job.progress_pct ?? 0;
  document.getElementById("progress-fill").style.width = pct + "%";
  document.getElementById("progress-pct-text").textContent = pct + "%";

  const outcome = document.getElementById("job-outcome");
  if (job.status === "done") {
    outcome.innerHTML = `<div class="success-banner">Solve complete. <a href="/ui/schedules.html">View schedules</a></div>`;
    stopPolling();
  } else if (job.status === "failed") {
    outcome.innerHTML = `<div class="error-banner">${job.error_message || "Solve failed."}</div>`;
    stopPolling();
  } else if (job.status === "cancelled") {
    outcome.innerHTML = `<div class="error-banner">Job was cancelled.</div>`;
    stopPolling();
  } else {
    outcome.innerHTML = "";
  }
}

function pollJob(jobId) {
  stopPolling();
  pollHandle = setInterval(async () => {
    try {
      const res = await apiGet(`/jobs/${jobId}`);
      if (!res.ok) throw new Error(await readError(res));
      renderJob(await res.json());
    } catch (err) {
      stopPolling();
      document.getElementById("job-outcome").innerHTML =
        `<div class="error-banner">${err.message}</div>`;
    }
  }, 2000);
}

document.getElementById("solve-btn").addEventListener("click", async () => {
  const errEl = document.getElementById("solve-error");
  const btn = document.getElementById("solve-btn");
  errEl.classList.add("hidden");

  const body = {
    penalty_weights: {
      gap_hours_weight: Number(document.getElementById("gap-weight").value),
      preference_weight: Number(document.getElementById("pref-weight").value),
      room_fit_weight: Number(document.getElementById("room-weight").value),
    },
    time_limit_seconds: Number(document.getElementById("time-limit").value) || 120,
  };

  btn.disabled = true;
  btn.textContent = "Starting…";
  try {
    const res = await apiPost("/jobs/solve", body);
    if (!res.ok) throw new Error(await readError(res));
    const job = await res.json();
    renderJob(job);
    pollJob(job.id);
  } catch (err) {
    errEl.textContent = err.message;
    errEl.classList.remove("hidden");
  } finally {
    btn.disabled = false;
    btn.textContent = "Run solver";
  }
});

document.getElementById("resolve-btn").addEventListener("click", async () => {
  const errEl = document.getElementById("resolve-error");
  const btn = document.getElementById("resolve-btn");
  errEl.classList.add("hidden");

  const baseId = document.getElementById("base-version-id").value.trim();
  const disruptedRaw = document.getElementById("disrupted-ids").value.trim();
  const reason = document.getElementById("resolve-reason").value.trim();

  if (!baseId || !disruptedRaw || !reason) {
    errEl.textContent = "Fill in the base version ID, disrupted sections, and a reason.";
    errEl.classList.remove("hidden");
    return;
  }

  const body = {
    base_schedule_version_id: baseId,
    disrupted_section_ids: disruptedRaw.split(",").map((s) => s.trim()).filter(Boolean),
    reason,
  };

  btn.disabled = true;
  btn.textContent = "Starting…";
  try {
    const res = await apiPost("/jobs/resolve", body);
    if (!res.ok) throw new Error(await readError(res));
    const job = await res.json();
    renderJob(job);
    pollJob(job.id);
  } catch (err) {
    errEl.textContent = err.message;
    errEl.classList.remove("hidden");
  } finally {
    btn.disabled = false;
    btn.textContent = "Re-solve";
  }
});
