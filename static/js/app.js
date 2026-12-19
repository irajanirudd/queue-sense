/* QueueSense Shared Frontend Utilities */

window.QS = (function () {
  let translations = {};
  let currentLang = localStorage.getItem("qs_lang") || "en";
  let currentTheme = localStorage.getItem("qs_theme") || "system";
  let confirmResolver = null;
  const systemDarkQuery = window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;

  function applyTheme(mode) {
    const resolved = mode === "system"
      ? (systemDarkQuery && systemDarkQuery.matches ? "dark" : "light")
      : mode;
    document.documentElement.setAttribute("data-theme", resolved);
    const sel = document.getElementById("theme-selector");
    if (sel) sel.value = mode;
  }

  function setTheme(mode) {
    currentTheme = mode || "system";
    localStorage.setItem("qs_theme", currentTheme);
    applyTheme(currentTheme);
  }

  if (systemDarkQuery && systemDarkQuery.addEventListener) {
    systemDarkQuery.addEventListener("change", () => {
      if (currentTheme === "system") applyTheme("system");
    });
  }

  async function apiFetch(url, options = {}) {
    const opts = Object.assign({ headers: {} }, options);
    if (opts.body && typeof opts.body === "object" && !(opts.body instanceof FormData)) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(opts.body);
    }
    const res = await fetch(url, opts);
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(data.error || `Request failed (${res.status})`);
    }
    return data;
  }

  function showToast(message, isError = false) {
    const container = document.getElementById("toast-container");
    if (!container) return;
    const el = document.createElement("div");
    el.className = "toast" + (isError ? " error" : "");
    el.textContent = message;
    container.appendChild(el);
    setTimeout(() => {
      el.remove();
    }, 4200);
  }

  function confirmAction(title, message) {
    const modal = document.getElementById("confirm-modal");
    if (!modal) {
      return Promise.resolve(window.confirm(message));
    }
    document.getElementById("confirm-title").textContent = title;
    document.getElementById("confirm-message").textContent = message;
    modal.classList.add("open");
    return new Promise((resolve) => {
      confirmResolver = resolve;
    });
  }

  function resolveConfirm(result) {
    const modal = document.getElementById("confirm-modal");
    if (modal) modal.classList.remove("open");
    if (confirmResolver) {
      confirmResolver(result);
      confirmResolver = null;
    }
  }

  async function loadTranslations() {
    try {
      const res = await fetch("/static/translations.json");
      translations = await res.json();
      applyTranslations();
    } catch (_) {
      // Fallback to default HTML text
    }
  }

  function t(key, fallback) {
    const pack = translations[currentLang] || translations["en"] || {};
    return pack[key] || fallback || key;
  }

  function applyTranslations() {
    document.querySelectorAll("[data-i18n]").forEach((el) => {
      const key = el.getAttribute("data-i18n");
      const val = t(key, el.textContent);
      if (val) el.textContent = val;
    });
    const langSel = document.getElementById("lang-selector");
    if (langSel) langSel.value = currentLang;
  }

  function setLanguage(lang) {
    currentLang = lang;
    localStorage.setItem("qs_lang", lang);
    applyTranslations();
  }

  function startSmartPolling(fn, intervalMs = 6000) {
    let timer = null;
    const tick = async () => {
      if (document.hidden) return;
      try {
        await fn();
      } catch (e) {
        console.warn("Polling error:", e.message);
      }
    };
    tick();
    timer = setInterval(tick, intervalMs);
    document.addEventListener("visibilitychange", () => {
      if (!document.hidden) tick();
    });
    return () => clearInterval(timer);
  }

  async function requestBrowserNotifications() {
    if (!("Notification" in window)) {
      showToast("Browser notifications are not supported on this device.", true);
      return false;
    }
    const perm = await Notification.requestPermission();
    if (perm === "granted") {
      showToast("Browser turn alerts enabled.");
      return true;
    }
    showToast("Notification permission was not granted.", true);
    return false;
  }

  function sendBrowserNotification(title, body) {
    if ("Notification" in window && Notification.permission === "granted") {
      new Notification(title, { body });
    }
  }

  function statusBadgeClass(status) {
    switch (status) {
      case "In Consultation":
      case "Completed":
      case "Available":
        return "badge-success";
      case "Called":
      case "Rejoin Requested":
      case "On Break":
        return "badge-warning";
      case "No Show":
      case "Cancelled":
      case "Offline":
        return "badge-urgent";
      case "Waiting":
      case "Checked In":
      case "Consulting":
        return "badge-info";
      default:
        return "badge-neutral";
    }
  }

  function priorityBadgeClass(prio) {
    if (prio === "Urgent") return "badge-urgent";
    if (prio === "High") return "badge-warning";
    return "badge-neutral";
  }

  function escapeHtml(str) {
    return String(str || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function formatTime(iso) {
    if (!iso) return "--";
    const d = new Date(iso);
    if (isNaN(d.getTime())) return "--";
    return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  }

  document.addEventListener("DOMContentLoaded", () => {
    applyTheme(currentTheme);
    loadTranslations();
    if (window.lucide) {
      window.lucide.createIcons();
    }
    const okBtn = document.getElementById("confirm-ok");
    const cancelBtn = document.getElementById("confirm-cancel");
    if (okBtn) okBtn.addEventListener("click", () => resolveConfirm(true));
    if (cancelBtn) cancelBtn.addEventListener("click", () => resolveConfirm(false));

    const langSel = document.getElementById("lang-selector");
    if (langSel) {
      langSel.addEventListener("change", (e) => setLanguage(e.target.value));
    }
    const themeSel = document.getElementById("theme-selector");
    if (themeSel) {
      themeSel.addEventListener("change", (e) => setTheme(e.target.value));
    }
  });

  return {
    apiFetch,
    showToast,
    confirmAction,
    setLanguage,
    setTheme,
    t,
    startSmartPolling,
    requestBrowserNotifications,
    sendBrowserNotification,
    statusBadgeClass,
    priorityBadgeClass,
    escapeHtml,
    formatTime,
  };
})();
