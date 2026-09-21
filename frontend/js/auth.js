/*  auth.js — login/logout/token storage.
    Load this BEFORE api.js on every page (login() needs no token yet,
    but shares BASE with api.js). */

async function login(slug, email, password) {
  const res = await fetch("/api/v1/auth/login", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-Tenant-Slug": slug,
    },
    body: JSON.stringify({ email, password }),
  });

  if (!res.ok) {
    let detail = "Login failed";
    try {
      const err = await res.json();
      detail = err.detail || detail;
    } catch {
      // ignore parse failure, keep default message
    }
    throw new Error(detail);
  }

  const data = await res.json();
  localStorage.setItem("access_token", data.access_token);
  localStorage.setItem("refresh_token", data.refresh_token);
  localStorage.setItem("tenant_slug", slug);

  // TokenResponse doesn't carry the user's role — fetch it from /auth/me
  // so pages can gate superadmin-only actions (publish button, audit page).
  const meRes = await fetch("/api/v1/auth/me", {
    headers: { Authorization: "Bearer " + data.access_token },
  });
  if (meRes.ok) {
    const me = await meRes.json();
    localStorage.setItem("user_role", me.role || "");
    localStorage.setItem("user_email", me.email || "");
  }

  return data;
}

async function logout() {
  const token = localStorage.getItem("access_token");
  const refreshToken = localStorage.getItem("refresh_token");
  if (token && refreshToken) {
    await fetch("/api/v1/auth/logout", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Authorization: "Bearer " + token,
      },
      body: JSON.stringify({ refresh_token: refreshToken }),
    }).catch(() => {});
  }
  localStorage.clear();
  window.location.href = "/ui/login.html";
}
