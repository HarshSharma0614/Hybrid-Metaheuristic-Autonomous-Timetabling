/*  api.js — central fetch wrapper.
    All pages load this (after auth.js) and call apiGet / apiPost / etc.
    Injects the Authorization header automatically and redirects to the
    login page on a 401 (the backend's access tokens are short-lived and
    this app does not attempt silent refresh — see auth.js). */

const BASE = "/api/v1";

function getToken() {
  return localStorage.getItem("access_token");
}

function getRole() {
  return localStorage.getItem("user_role") || "";
}

function getTenantSlug() {
  return localStorage.getItem("tenant_slug") || "demo";
}

function goToLogin() {
  localStorage.removeItem("access_token");
  localStorage.removeItem("refresh_token");
  window.location.href = "/ui/login.html";
}

async function apiFetch(path, options = {}) {
  const headers = { ...(options.headers || {}) };
  if (!(options.body instanceof FormData)) {
    headers["Content-Type"] = "application/json";
  }
  const token = getToken();
  if (token) headers["Authorization"] = "Bearer " + token;

  const res = await fetch(BASE + path, { ...options, headers });

  if (res.status === 401) {
    goToLogin();
    // Return a never-resolving-enough stub so callers that don't guard
    // against undefined don't throw before the redirect takes effect.
    throw new Error("Session expired");
  }
  return res;
}

async function apiGet(path) {
  return apiFetch(path, { method: "GET" });
}

async function apiPost(path, body) {
  return apiFetch(path, { method: "POST", body: JSON.stringify(body) });
}

async function apiPatch(path, body) {
  return apiFetch(path, { method: "PATCH", body: JSON.stringify(body) });
}

async function apiDelete(path) {
  return apiFetch(path, { method: "DELETE" });
}

// Multipart upload (for Excel/CSV import) — no Content-Type header, the
// browser sets the multipart boundary itself.
async function apiUpload(path, formData) {
  return apiFetch(path, { method: "POST", body: formData });
}

function requireAuth() {
  if (!getToken()) {
    window.location.href = "/ui/login.html";
  }
}

function requireRole(allowedRoles, redirectTo = "/ui/schedules.html") {
  requireAuth();
  if (!allowedRoles.includes(getRole())) {
    window.location.href = redirectTo;
  }
}

// Reads a JSON error body's "detail" field, falling back to the status
// text. FastAPI validation errors put detail as a list/dict rather than
// a string, so this stringifies whatever comes back.
async function readError(res) {
  try {
    const data = await res.json();
    if (typeof data.detail === "string") return data.detail;
    if (data.detail) return JSON.stringify(data.detail);
    return res.statusText;
  } catch {
    return res.statusText;
  }
}
