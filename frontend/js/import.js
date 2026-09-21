requireAuth();
document.getElementById("logout-btn").addEventListener("click", logout);
if (getRole() !== "superadmin") {
  document.getElementById("audit-link").classList.add("hidden");
}

const FIELD_IDS = {
  courses: "f-courses",
  rooms: "f-rooms",
  instructors: "f-instructors",
  timeslots: "f-timeslots",
  sections: "f-sections",
  enrollments: "f-enrollments",
};

function renderPreflight(container, preflight) {
  if (preflight.is_valid) {
    container.innerHTML = '<div class="success-banner">Data is valid and ready to solve.</div>';
    return;
  }
  const items = preflight.errors.map((e) => `<li>${e}</li>`).join("");
  container.innerHTML = `<div class="error-banner">Data is not ready:<ul>${items}</ul></div>`;
}

document.getElementById("import-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const errEl = document.getElementById("upload-error");
  const resultEl = document.getElementById("upload-result");
  const btn = document.getElementById("upload-btn");
  errEl.classList.add("hidden");
  resultEl.classList.add("hidden");

  const formData = new FormData();
  let anyFile = false;
  for (const [field, inputId] of Object.entries(FIELD_IDS)) {
    const input = document.getElementById(inputId);
    if (input.files.length > 0) {
      formData.append(field, input.files[0]);
      anyFile = true;
    }
  }
  if (!anyFile) {
    errEl.textContent = "Choose at least one file to upload.";
    errEl.classList.remove("hidden");
    return;
  }

  btn.disabled = true;
  btn.textContent = "Uploading…";
  try {
    const res = await apiUpload("/import/upload", formData);
    if (!res.ok) throw new Error(await readError(res));
    const data = await res.json();

    const body = document.getElementById("imported-body");
    body.innerHTML = Object.entries(data.imported)
      .map(([k, v]) => `<tr><td>${k}</td><td>${v}</td></tr>`)
      .join("") || '<tr><td colspan="2" class="muted">No files provided</td></tr>';

    renderPreflight(document.getElementById("preflight-summary"), data.preflight);
    resultEl.classList.remove("hidden");
  } catch (err) {
    errEl.textContent = err.message;
    errEl.classList.remove("hidden");
  } finally {
    btn.disabled = false;
    btn.textContent = "Upload";
  }
});

document.getElementById("validate-btn").addEventListener("click", async () => {
  const out = document.getElementById("validate-out");
  out.innerHTML = '<div class="spinner"></div>';
  try {
    const res = await apiGet("/validate");
    if (!res.ok) throw new Error(await readError(res));
    const data = await res.json();
    renderPreflight(out, data);
  } catch (err) {
    out.innerHTML = `<div class="error-banner">${err.message}</div>`;
  }
});
