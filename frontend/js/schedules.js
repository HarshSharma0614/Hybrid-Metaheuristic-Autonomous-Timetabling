requireAuth();
document.getElementById("logout-btn").addEventListener("click", logout);
if (getRole() !== "superadmin") {
  document.getElementById("audit-link").classList.add("hidden");
}

const DAY_ORDER = { Monday: 0, Tuesday: 1, Wednesday: 2, Thursday: 3, Friday: 4, Saturday: 5, Sunday: 6 };
const STATUS_BADGE = { draft: "draft", published: "published", archived: "archived" };

let currentAssignments = [];
let lookups = null; // { sections, courses, instructors, rooms, timeslots }

function fmtDate(iso) {
  return new Date(iso).toLocaleString();
}

async function loadSchedules() {
  const body = document.getElementById("schedules-body");
  const errEl = document.getElementById("list-error");
  errEl.classList.add("hidden");
  body.innerHTML = '<tr><td colspan="5" class="muted">Loading…</td></tr>';

  try {
    const res = await apiGet("/schedules");
    if (!res.ok) throw new Error(await readError(res));
    const schedules = await res.json();

    if (schedules.length === 0) {
      body.innerHTML = '<tr><td colspan="5" class="muted">No schedules yet — run a solve first.</td></tr>';
      return;
    }

    // Version numbers aren't on the list response, so fetch each schedule's
    // detail (which includes latest_version) in parallel.
    const details = await Promise.all(
      schedules.map((s) =>
        apiGet(`/schedules/${s.id}`).then((r) => (r.ok ? r.json() : null))
      )
    );

    const role = getRole();
    body.innerHTML = schedules
      .map((s, i) => {
        const detail = details[i];
        const version = detail && detail.latest_version ? detail.latest_version.version_number : "—";
        const badgeClass = STATUS_BADGE[s.status] || "draft";
        const publishBtn =
          role === "superadmin" && s.status !== "published" && s.status !== "archived"
            ? `<button class="btn-link" data-action="publish" data-id="${s.id}">Publish</button>`
            : "";
        const archiveBtn =
          role === "superadmin" && s.status !== "archived"
            ? `<button class="btn-link" data-action="archive" data-id="${s.id}">Archive</button>`
            : "";
        return `<tr>
          <td>${s.name}</td>
          <td><span class="badge badge-${badgeClass}">${s.status}</span></td>
          <td>${version}</td>
          <td>${fmtDate(s.created_at)}</td>
          <td>
            <button class="btn-link" data-action="view" data-id="${s.id}" data-name="${s.name}">View</button>
            ${publishBtn} ${archiveBtn}
          </td>
        </tr>`;
      })
      .join("");
  } catch (err) {
    errEl.textContent = err.message;
    errEl.classList.remove("hidden");
    body.innerHTML = "";
  }
}

document.getElementById("schedules-body").addEventListener("click", async (e) => {
  const btn = e.target.closest("button[data-action]");
  if (!btn) return;
  const id = btn.dataset.id;
  const action = btn.dataset.action;

  if (action === "view") {
    await openGrid(id, btn.dataset.name);
    return;
  }

  if (action === "publish" && confirm("Publish this schedule?")) {
    const res = await apiPost(`/schedules/${id}/publish`, {});
    if (!res.ok) return alert(await readError(res));
    loadSchedules();
  }

  if (action === "archive" && confirm("Archive this schedule? This cannot be undone from the UI.")) {
    const res = await apiDelete(`/schedules/${id}`);
    if (!res.ok) return alert(await readError(res));
    loadSchedules();
  }
});

document.getElementById("refresh-btn").addEventListener("click", loadSchedules);

// ------------------------------------------------------------- Grid view

async function fetchLookups() {
  if (lookups) return lookups;
  const [sectionsRes, coursesRes, instructorsRes, roomsRes, timeslotsRes] = await Promise.all([
    apiGet("/sections?limit=5000"),
    apiGet("/courses?limit=5000"),
    apiGet("/instructors?limit=5000"),
    apiGet("/rooms?limit=5000"),
    apiGet("/timeslots?limit=5000"),
  ]);
  const [sections, courses, instructors, rooms, timeslots] = await Promise.all([
    sectionsRes.json(), coursesRes.json(), instructorsRes.json(), roomsRes.json(), timeslotsRes.json(),
  ]);
  lookups = {
    sections: Object.fromEntries(sections.map((s) => [s.id, s])),
    courses: Object.fromEntries(courses.map((c) => [c.id, c])),
    instructors: Object.fromEntries(instructors.map((i) => [i.id, i])),
    rooms: Object.fromEntries(rooms.map((r) => [r.id, r])),
    timeslots: Object.fromEntries(timeslots.map((t) => [t.id, t])),
  };
  return lookups;
}

async function openGrid(scheduleId, name) {
  const card = document.getElementById("grid-card");
  const errEl = document.getElementById("grid-error");
  errEl.classList.add("hidden");
  card.classList.remove("hidden");
  document.getElementById("grid-title").textContent = `Timetable — ${name}`;
  card.dataset.scheduleId = scheduleId;
  card.scrollIntoView({ behavior: "smooth" });

  try {
    const [lk, versionsRes] = await Promise.all([fetchLookups(), apiGet(`/schedules/${scheduleId}/versions`)]);
    if (!versionsRes.ok) throw new Error(await readError(versionsRes));
    const versions = await versionsRes.json();
    if (versions.length === 0) {
      currentAssignments = [];
      document.getElementById("timetable-grid").innerHTML = '<caption class="muted">No versions yet</caption>';
      return;
    }
    currentAssignments = versions[0].assignments || []; // newest first
    populateRoomFilter(lk);
    renderGrid();
  } catch (err) {
    errEl.textContent = err.message;
    errEl.classList.remove("hidden");
  }
}

function populateRoomFilter(lk) {
  const select = document.getElementById("room-filter");
  const roomIds = [...new Set(currentAssignments.map((a) => a.room_id))];
  const options = roomIds
    .map((id) => lk.rooms[id])
    .filter(Boolean)
    .sort((a, b) => a.code.localeCompare(b.code))
    .map((r) => `<option value="${r.id}">${r.code}</option>`)
    .join("");
  select.innerHTML = '<option value="">Show all rooms</option>' + options;
}

function renderGrid() {
  const lk = lookups;
  const filterRoom = document.getElementById("room-filter").value;
  const assignments = filterRoom
    ? currentAssignments.filter((a) => a.room_id === filterRoom)
    : currentAssignments;

  const roomIds = filterRoom
    ? [filterRoom]
    : [...new Set(currentAssignments.map((a) => a.room_id))].filter((id) => lk.rooms[id]);
  const rooms = roomIds.map((id) => lk.rooms[id]).filter(Boolean).sort((a, b) => a.code.localeCompare(b.code));

  const slotIds = [...new Set(assignments.map((a) => a.timeslot_id))];
  const slots = slotIds
    .map((id) => lk.timeslots[id])
    .filter(Boolean)
    .sort((a, b) => {
      const dayDiff = (DAY_ORDER[a.day] ?? 7) - (DAY_ORDER[b.day] ?? 7);
      return dayDiff !== 0 ? dayDiff : a.start_time.localeCompare(b.start_time);
    });

  const cellFor = {};
  for (const a of assignments) {
    const section = lk.sections[a.section_id];
    if (!section) continue;
    const course = lk.courses[section.course_id];
    const instructor = section.instructor_id ? lk.instructors[section.instructor_id] : null;
    const key = `${a.timeslot_id}|${a.room_id}`;
    cellFor[key] = `${course ? course.code : "?"}<br><span class="muted">${instructor ? instructor.name : ""}</span>`;
  }

  const grid = document.getElementById("timetable-grid");
  if (rooms.length === 0 || slots.length === 0) {
    grid.innerHTML = '<caption class="muted">Nothing scheduled yet</caption>';
    return;
  }

  let html = "<thead><tr><th>Time</th>" + rooms.map((r) => `<th>${r.code}</th>`).join("") + "</tr></thead><tbody>";
  for (const slot of slots) {
    html += `<tr><td>${slot.day} ${slot.start_time.slice(0, 5)}\u2013${slot.end_time.slice(0, 5)}</td>`;
    for (const room of rooms) {
      const content = cellFor[`${slot.id}|${room.id}`];
      html += `<td>${content || ""}</td>`;
    }
    html += "</tr>";
  }
  html += "</tbody>";
  grid.innerHTML = html;
}

document.getElementById("room-filter").addEventListener("change", renderGrid);

document.getElementById("export-btn").addEventListener("click", async () => {
  const scheduleId = document.getElementById("grid-card").dataset.scheduleId;
  if (!scheduleId) return;
  const token = getToken();
  const res = await fetch(`/api/v1/schedules/${scheduleId}/export`, {
    headers: { Authorization: "Bearer " + token },
  });
  if (!res.ok) {
    alert(await readError(res));
    return;
  }
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `timetable_${scheduleId}.xlsx`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
});

loadSchedules();
