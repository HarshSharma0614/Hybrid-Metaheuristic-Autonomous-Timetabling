requireRole(["superadmin"], "/ui/schedules.html");
document.getElementById("logout-btn").addEventListener("click", logout);

const PAGE_SIZE = 50;
let skip = 0;
let reachedEnd = false;

function fmtDate(iso) {
  return new Date(iso).toLocaleString();
}

async function loadPage() {
  const body = document.getElementById("audit-body");
  const errEl = document.getElementById("audit-error");
  const loadMoreBtn = document.getElementById("load-more-btn");
  errEl.classList.add("hidden");

  try {
    const res = await apiGet(`/audit?skip=${skip}&limit=${PAGE_SIZE}`);
    if (!res.ok) throw new Error(await readError(res));
    const rows = await res.json();

    if (skip === 0) body.innerHTML = "";
    if (rows.length === 0 && skip === 0) {
      body.innerHTML = '<tr><td colspan="5" class="muted">No audit entries yet.</td></tr>';
    } else {
      body.insertAdjacentHTML(
        "beforeend",
        rows
          .map(
            (r) => `<tr>
              <td>${fmtDate(r.created_at)}</td>
              <td>${r.user_id || "—"}</td>
              <td>${r.action}</td>
              <td>${r.entity_type}</td>
              <td>${r.entity_id}</td>
            </tr>`
          )
          .join("")
      );
    }

    reachedEnd = rows.length < PAGE_SIZE;
    skip += rows.length;
    loadMoreBtn.classList.toggle("hidden", reachedEnd);
  } catch (err) {
    errEl.textContent = err.message;
    errEl.classList.remove("hidden");
  }
}

document.getElementById("load-more-btn").addEventListener("click", loadPage);

loadPage();
