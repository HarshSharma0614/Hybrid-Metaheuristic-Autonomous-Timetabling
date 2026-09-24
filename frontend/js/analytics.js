requireAuth();
document.getElementById("logout-btn").addEventListener("click", logout);
if (getRole() !== "superadmin") {
  document.getElementById("audit-link").classList.add("hidden");
}

let roomChart = null;
let facultyChart = null;
let gapChart = null;

function showLoading(id, on) {
  document.getElementById(id).classList.toggle("hidden", !on);
}

async function populateVersionSelect() {
  const select = document.getElementById("version-select");
  try {
    const schedulesRes = await apiGet("/schedules?limit=100");
    if (!schedulesRes.ok) throw new Error(await readError(schedulesRes));
    const schedules = await schedulesRes.json();

    const versionLists = await Promise.all(
      schedules.map((s) => apiGet(`/schedules/${s.id}/versions`).then((r) => (r.ok ? r.json() : [])))
    );

    const options = [];
    schedules.forEach((s, i) => {
      for (const v of versionLists[i]) {
        options.push({ id: v.id, label: `${s.name} — v${v.version_number}` });
      }
    });

    if (options.length === 0) {
      select.innerHTML = '<option value="">No solved schedules yet</option>';
      return null;
    }

    select.innerHTML = options.map((o) => `<option value="${o.id}">${o.label}</option>`).join("");
    return options[0].id;
  } catch (err) {
    select.innerHTML = '<option value="">Failed to load schedules</option>';
    document.getElementById("analytics-error").textContent = err.message;
    document.getElementById("analytics-error").classList.remove("hidden");
    return null;
  }
}

function utilColor(pct) {
  if (pct > 70) return "#2a7a4f";
  if (pct >= 40) return "#a5730f";
  return "#b3392c";
}

async function loadRoomUtilization(versionId) {
  showLoading("room-util-loading", true);
  try {
    const res = await apiGet(`/analytics/room-utilization?schedule_version_id=${versionId}`);
    if (!res.ok) throw new Error(await readError(res));
    const rows = await res.json();

    const ctx = document.getElementById("room-util-chart");
    if (roomChart) roomChart.destroy();
    roomChart = new Chart(ctx, {
      type: "bar",
      data: {
        labels: rows.map((r) => r.room_code),
        datasets: [
          {
            label: "Utilisation %",
            data: rows.map((r) => Math.round(r.utilization_pct * 10) / 10),
            backgroundColor: rows.map((r) => utilColor(r.utilization_pct)),
          },
        ],
      },
      options: {
        indexAxis: "y",
        scales: { x: { min: 0, max: 100, title: { display: true, text: "% of timeslots occupied" } } },
        plugins: { legend: { display: false } },
      },
    });
  } catch (err) {
    showError(err);
  } finally {
    showLoading("room-util-loading", false);
  }
}

async function loadFacultyLoad(versionId) {
  showLoading("faculty-load-loading", true);
  try {
    const res = await apiGet(`/analytics/faculty-load?schedule_version_id=${versionId}`);
    if (!res.ok) throw new Error(await readError(res));
    const rows = await res.json();

    const ctx = document.getElementById("faculty-load-chart");
    if (facultyChart) facultyChart.destroy();
    facultyChart = new Chart(ctx, {
      type: "bar",
      data: {
        labels: rows.map((r) => r.instructor_name),
        datasets: [
          {
            label: "Assigned hours / week",
            data: rows.map((r) => Math.round(r.scheduled_hours * 10) / 10),
            backgroundColor: "#2a4d8f",
          },
        ],
      },
      options: {
        scales: { y: { title: { display: true, text: "Hours" } } },
        plugins: { legend: { display: false } },
      },
    });
  } catch (err) {
    showError(err);
  } finally {
    showLoading("faculty-load-loading", false);
  }
}

async function loadGapTrend() {
  showLoading("gap-trend-loading", true);
  document.getElementById("gap-trend-empty").classList.add("hidden");
  try {
    const res = await apiGet("/analytics/gap-hours-trend");
    if (!res.ok) throw new Error(await readError(res));
    const rows = await res.json();

    if (rows.length < 2) {
      if (gapChart) { gapChart.destroy(); gapChart = null; }
      document.getElementById("gap-trend-chart").classList.add("hidden");
      document.getElementById("gap-trend-empty").classList.remove("hidden");
      return;
    }
    document.getElementById("gap-trend-chart").classList.remove("hidden");

    const ctx = document.getElementById("gap-trend-chart");
    if (gapChart) gapChart.destroy();
    gapChart = new Chart(ctx, {
      type: "line",
      data: {
        labels: rows.map((_, i) => `Solve ${i + 1}`),
        datasets: [
          {
            label: "Avg. student gap-hours",
            data: rows.map((r) => Math.round(r.avg_gap_hours * 100) / 100),
            borderColor: "#2a4d8f",
            backgroundColor: "#e8eefb",
            tension: 0.25,
            fill: true,
          },
        ],
      },
      options: { plugins: { legend: { display: false } } },
    });
  } catch (err) {
    showError(err);
  } finally {
    showLoading("gap-trend-loading", false);
  }
}

function showError(err) {
  const el = document.getElementById("analytics-error");
  el.textContent = err.message;
  el.classList.remove("hidden");
}

async function refreshAll() {
  document.getElementById("analytics-error").classList.add("hidden");
  const versionId = document.getElementById("version-select").value;
  const tasks = [loadGapTrend()];
  if (versionId) {
    tasks.push(loadRoomUtilization(versionId), loadFacultyLoad(versionId));
  }
  await Promise.all(tasks);
}

document.getElementById("version-select").addEventListener("change", refreshAll);
document.getElementById("refresh-btn").addEventListener("click", refreshAll);

(async () => {
  const firstVersionId = await populateVersionSelect();
  if (firstVersionId) document.getElementById("version-select").value = firstVersionId;
  await refreshAll();
})();
