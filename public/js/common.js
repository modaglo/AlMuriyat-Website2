/* Al-Muriyat Equestrian Stable — Shared Frontend Utilities */
(function () {
  "use strict";

  function getCookie(name) {
    const m = document.cookie.match(new RegExp("(?:^|;\\s*)" + name + "=([^;]+)"));
    return m ? decodeURIComponent(m[1]) : "";
  }

  let memoryCsrf = "";

  function resolveApiUrl(url) {
    const cfg = window.AM_CONFIG || {};
    const base = String(cfg.apiBaseUrl || "").trim().replace(/\/+$/, "");
    if (!base || /^https?:\/\//i.test(url)) return url;
    return base + (url.startsWith("/") ? url : "/" + url);
  }

  async function apiFetch(url, options = {}) {
    const cfg = window.AM_CONFIG || {};
    const crossOrigin = Boolean(String(cfg.apiBaseUrl || "").trim());
    const opts = {
      credentials: crossOrigin ? "include" : "same-origin",
      headers: { ...(options.headers || {}) },
      ...options,
    };
    const method = (opts.method || "GET").toUpperCase();
    if (opts.body && typeof opts.body !== "string") {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(opts.body);
    }
    if (method !== "GET" && method !== "HEAD") {
      const csrf = memoryCsrf || getCookie("am_csrf");
      if (csrf) opts.headers["X-CSRF-Token"] = csrf;
    }
    const res = await fetch(resolveApiUrl(url), opts);
    let data = {};
    try {
      data = await res.json();
    } catch (_e) {
      data = {};
    }
    if (data && data.csrf_token) {
      memoryCsrf = data.csrf_token;
    }
    if (!res.ok) {
      const err = new Error(data.detail || data.message || "حدث خطأ غير متوقع. يرجى المحاولة مرة أخرى.");
      err.status = res.status;
      err.data = data;
      throw err;
    }
    return data;
  }

  function escapeHtml(str) {
    return String(str ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#39;");
  }

  function showAlert(container, message, type = "info") {
    if (!container) return;
    if (!message) {
      container.innerHTML = "";
      return;
    }
    const cls = type === "error" ? "alert-error" : type === "success" ? "alert-success" : "alert-info";
    container.innerHTML = `<div class="alert ${cls}" role="status">${escapeHtml(message)}</div>`;
  }

  function initMobileNav() {
    const btn = document.getElementById("mobile-menu-btn");
    const nav = document.getElementById("nav-links");
    if (!btn || !nav) return;
    btn.addEventListener("click", () => {
      const open = nav.classList.toggle("is-open");
      btn.setAttribute("aria-expanded", open ? "true" : "false");
    });
  }

  async function hydratePublicContent() {
    try {
      const data = await apiFetch("/api/v1/public/content");
      const settings = data.settings || {};
      document.querySelectorAll("[data-setting]").forEach((el) => {
        const key = el.getAttribute("data-setting");
        if (key && settings[key] !== undefined && settings[key] !== "") {
          el.textContent = settings[key];
        }
      });
      return data;
    } catch (_e) {
      return null;
    }
  }

  function statusBadge(status) {
    switch (status) {
      case "active": return `<span class="badge badge-ok">نشط</span>`;
      case "suspended": return `<span class="badge badge-err">موقوف</span>`;
      case "completed": return `<span class="badge badge-ok">مكتمل</span>`;
      case "no_show": return `<span class="badge badge-warn">لم يحضر</span>`;
      case "cancelled_member": return `<span class="badge badge-neutral">ملغى (عضو)</span>`;
      case "cancelled_admin": return `<span class="badge badge-err">ملغى (إدارة)</span>`;
      default: return `<span class="badge badge-neutral">${escapeHtml(status)}</span>`;
    }
  }

  function txTypeLabel(tx) {
    switch (tx) {
      case "package_add": return "إضافة باقة (+8)";
      case "booking_deduct": return "خصم حجز";
      case "cancel_refund": return "استرداد إلغاء";
      case "admin_refund": return "استرداد إداري";
      case "admin_adjust": return "تعديل إداري";
      default: return tx;
    }
  }

  function formatMuscatDateTime(iso) {
    if (!iso) return "—";
    try {
      const d = new Date(iso);
      return new Intl.DateTimeFormat("ar-OM", {
        timeZone: "Asia/Muscat",
        year: "numeric",
        month: "short",
        day: "numeric",
        hour: "2-digit",
        minute: "2-digit",
      }).format(d);
    } catch (_e) {
      return iso;
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    initMobileNav();
  });

  window.AM = {
    apiFetch,
    escapeHtml,
    showAlert,
    hydratePublicContent,
    statusBadge,
    txTypeLabel,
    formatMuscatDateTime,
    setCsrf: (tok) => { memoryCsrf = tok; },
  };
})();
