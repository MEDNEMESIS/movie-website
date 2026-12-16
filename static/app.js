const KEYS = {
  theme: "fena_theme",
};

let SESSION = null;
let WATCHLIST = [];
let accountMenuInteractionsBound = false;
let accountMenuCloseTimer = null;

// Centralized loading state — multiple features can request loading at once.
// The body shows a subtle overlay while any request is in flight.
const LOADING_KEYS = new Set();

function setLoading(key, isLoading) {
  if (isLoading) LOADING_KEYS.add(key);
  else LOADING_KEYS.delete(key);
  document.body.classList.toggle("is-loading", LOADING_KEYS.size > 0);
  document.body.dataset.loadingCount = String(LOADING_KEYS.size);
}

async function apiFetchWithLoading(path, options = {}, loadingKey = null) {
  if (loadingKey) setLoading(loadingKey, true);
  try {
    return await apiFetch(path, options);
  } finally {
    if (loadingKey) setLoading(loadingKey, false);
  }
}

let scrollIdleTimer = null;
window.addEventListener(
  "scroll",
  () => {
    document.body.classList.add("is-scrolling");
    clearTimeout(scrollIdleTimer);
    scrollIdleTimer = setTimeout(() => document.body.classList.remove("is-scrolling"), 160);
  },
  { passive: true }
);

function qs(name) {
  return new URLSearchParams(location.search).get(name);
}

// Only follow a ?next= destination that stays on this site.
function safeNext(fallback = "index.html") {
  const next = qs("next");
  if (!next) return fallback;
  try {
    const url = new URL(next, location.href);
    return url.origin === location.origin ? `${url.pathname}${url.search}${url.hash}` : fallback;
  } catch (error) {
    return fallback;
  }
}

const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]{2,}$/;

function validEmail(value) {
  return EMAIL_RE.test(String(value || "").trim());
}

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (ch) => {
    switch (ch) {
      case "&":
        return "&amp;";
      case "<":
        return "&lt;";
      case ">":
        return "&gt;";
      case '"':
        return "&quot;";
      default:
        return "&#39;";
    }
  });
}

function starRatingMarkup(rating) {
  const value = Math.max(0, Math.min(10, Number(rating) || 0));
  const filled = Math.round(value / 2);
  const stars = Array.from({ length: 5 }, (_, index) => {
    const checked = index < filled;
    return `<i class="${checked ? "fas" : "far"} fa-star${checked ? " checked" : ""}" aria-hidden="true"></i>`;
  }).join("");
  return `<span class="star-rating" role="img" aria-label="Rated ${value.toFixed(1)} out of 10">${stars}</span>`;
}

function safeUrl(value) {
  const url = String(value || "");
  return /^(https?:\/\/|\/)/i.test(url) ? escapeHtml(url) : "";
}

/* ---------- Skeleton screens (movie catalog) ---------- */

function skeletonMovieCard() {
  return `
    <div class="card skeleton-card">
      <div class="card-media skeleton-media">
        <div class="skeleton-poster"></div>
        <div class="skeleton-line short"></div>
      </div>
      <div class="card-body">
        <div class="skeleton-line"></div>
        <div class="skeleton-line short"></div>
        <div class="skeleton-line short"></div>
      </div>
    </div>`;
}

function skeletonMovieGrid(count = 8) {
  return Array.from({ length: count }, skeletonMovieCard).join("");
}

/* ---------- Skeleton screens (profile) ---------- */

function skeletonProfilePanel() {
  return `
    <div class="profile-panel skeleton-panel">
      <div class="skeleton-avatar"></div>
      <div class="skeleton-line"></div>
      <div class="skeleton-line short"></div>
      <div class="skeleton-line"></div>
      <div class="skeleton-line short"></div>
    </div>`;
}

function whatsappShareUrl(title, url) {
  return `https://wa.me/?text=${encodeURIComponent(`${title} on Fena Tulabe — ${url}`)}`;
}

function pageUrl(page, params) {
  const url = new URL(page, location.href);
  Object.entries(params || {}).forEach(([key, value]) => {
    if (value !== undefined && value !== null && value !== "") url.searchParams.set(key, value);
  });
  return url.href;
}

const PAGE_SIZE = 12;

function readPageParam() {
  const page = Number(qs("page"));
  return Number.isInteger(page) && page > 0 ? page : 1;
}

function syncPageParam(page) {
  const url = new URL(location.href);
  if (page > 1) url.searchParams.set("page", String(page));
  else url.searchParams.delete("page");
  history.replaceState(null, "", url);
}

function pageData(items, page, perPage = PAGE_SIZE) {
  const total = items.length;
  const pages = Math.max(1, Math.ceil(total / perPage));
  const current = Math.min(Math.max(1, page), pages);
  const start = (current - 1) * perPage;
  return {
    total,
    pages,
    page: current,
    start: total ? start + 1 : 0,
    end: Math.min(start + perPage, total),
    items: items.slice(start, start + perPage),
  };
}

function pageNumbers(current, pages) {
  if (pages <= 7) return Array.from({ length: pages }, (_, i) => i + 1);
  const wanted = [...new Set([1, 2, current - 1, current, current + 1, pages - 1, pages])]
    .filter((p) => p >= 1 && p <= pages)
    .sort((a, b) => a - b);
  const out = [];
  wanted.forEach((p, i) => {
    if (i && p - wanted[i - 1] > 1) out.push("gap");
    out.push(p);
  });
  return out;
}

function pagerMarkup(data) {
  return `
    <p class="pager-summary">Showing ${data.start}–${data.end} of ${data.total}</p>
    <nav class="pager-controls" aria-label="Pagination">
      <button type="button" class="pager-btn pager-step" data-page="${data.page - 1}"
              aria-label="Previous page" ${data.page === 1 ? "disabled" : ""}>
        <i class="fas fa-chevron-left"></i>
      </button>
      ${pageNumbers(data.page, data.pages)
        .map((p) =>
          p === "gap"
            ? `<span class="pager-gap" aria-hidden="true">…</span>`
            : `<button type="button" class="pager-btn ${p === data.page ? "is-current" : ""}" data-page="${p}"
                       aria-label="Page ${p}" ${p === data.page ? 'aria-current="page"' : ""}>${p}</button>`
        )
        .join("")}
      <button type="button" class="pager-btn pager-step" data-page="${data.page + 1}"
              aria-label="Next page" ${data.page === data.pages ? "disabled" : ""}>
        <i class="fas fa-chevron-right"></i>
      </button>
    </nav>`;
}

function mountPager(grid, data, onPage) {
  let pager = grid.nextElementSibling;
  if (pager && !pager.classList.contains("catalog-pager")) pager = null;
  if (!data || data.pages <= 1) {
    if (pager) pager.remove();
    return;
  }
  if (!pager) {
    pager = document.createElement("div");
    pager.className = "catalog-pager";
    grid.insertAdjacentElement("afterend", pager);
  }
  pager.innerHTML = pagerMarkup(data);
  pager.querySelectorAll("button[data-page]").forEach((btn) =>
    btn.addEventListener("click", () => {
      if (!btn.disabled) onPage(Number(btn.dataset.page));
    })
  );
}

function renderPagedGrid(grid, items, page, renderItem, options = {}) {
  const data = pageData(items, page, options.perPage);
  if (!items.length) {
    grid.innerHTML = options.empty || "";
    mountPager(grid, null);
    if (options.syncUrl !== false) syncPageParam(1);
    return data;
  }
  grid.innerHTML = data.items.map(renderItem).join("");
  mountPager(grid, data, (next) => {
    renderPagedGrid(grid, items, next, renderItem, { ...options, scroll: true });
  });
  if (options.syncUrl !== false) syncPageParam(data.page);
  if (options.scroll) {
    const reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    grid.scrollIntoView({ behavior: reduce ? "auto" : "smooth", block: "start" });
  }
  return data;
}

function csrfToken() {
  const match = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]*)/);
  return match ? decodeURIComponent(match[1]) : "";
}

const PROTECTED_PAGES = new Set([
  "watch",
  "watchlist",
  "profile",
  "plans",
  "payment-return",
  "become-a-vj",
]);

let expiredHandled = false;

function handleExpiredSession() {
  if (expiredHandled) return;
  expiredHandled = true;
  const wasSignedIn = Boolean(SESSION);
  SESSION = null;
  const page = document.body ? document.body.dataset.page || "" : "";
  if (!wasSignedIn && !PROTECTED_PAGES.has(page)) return;
  const next = location.pathname.split("/").pop() + location.search;
  location.replace(`login.html?expired=1&next=${encodeURIComponent(next)}`);
}

function askForPassword() {
  const dialog = document.getElementById("reauthDialog");
  if (!dialog || typeof dialog.showModal !== "function") {
    const value = window.prompt("Confirm your password to continue.");
    return Promise.resolve(value || null);
  }
  const form = document.getElementById("reauthForm");
  const input = document.getElementById("reauthPassword");
  const msg = document.getElementById("reauthMsg");
  const cancel = document.getElementById("reauthCancel");
  input.value = "";
  msg.textContent = "";
  return new Promise((resolve) => {
    const finish = (value) => {
      form.removeEventListener("submit", onSubmit);
      cancel.removeEventListener("click", onCancel);
      dialog.removeEventListener("cancel", onCancel);
      if (dialog.open) dialog.close();
      resolve(value);
    };
    const onSubmit = (event) => {
      event.preventDefault();
      const value = input.value;
      if (!value) {
        msg.textContent = "Enter your password.";
        return;
      }
      finish(value);
    };
    const onCancel = () => finish(null);
    form.addEventListener("submit", onSubmit);
    cancel.addEventListener("click", onCancel);
    dialog.addEventListener("cancel", onCancel);
    dialog.showModal();
    input.focus();
  });
}

async function reauthenticate(password) {
  try {
    const res = await fetch(`${API_BASE}/auth/reauth/`, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-CSRFToken": csrfToken() },
      body: JSON.stringify({ password }),
    });
    return res.ok;
  } catch (error) {
    console.warn("Could not confirm the password.", error);
    return false;
  }
}

async function apiFetch(path, options = {}) {
  const send = () =>
    fetch(`${API_BASE}${path}`, {
      credentials: "same-origin",
      ...options,
      headers: {
        ...(options.body instanceof FormData ? {} : { "Content-Type": "application/json" }),
        "X-CSRFToken": csrfToken(),
        ...(options.headers || {}),
      },
    });
  const res = await send();
  if (res.redirected && new URL(res.url).pathname === "/login.html") {
    handleExpiredSession();
  }
  if (res.status === 401) {
    const data = await res.clone().json().catch(() => null);
    if (data && data.expired) handleExpiredSession();
  }
  if (res.status === 403 && !options._reauthRetried) {
    const data = await res.clone().json().catch(() => null);
    if (data && data.reauth) {
      const password = await askForPassword();
      if (password && (await reauthenticate(password))) {
        const { _reauthRetried, ...rest } = options;
        return apiFetch(path, { ...rest, _reauthRetried: true });
      }
    }
  }
  return res;
}

async function fetchSession() {
  try {
    const res = await apiFetchWithLoading("/auth/me/", { cache: "no-store" }, "session");
    if (!res.ok) {
      if (res.status === 401) {
        const data = await res.json().catch(() => null);
        if (data && data.expired) handleExpiredSession();
      }
      SESSION = null;
      return;
    }
    if (!(res.headers.get("content-type") || "").includes("application/json")) {
      SESSION = null;
      return;
    }
    const data = await res.json();
    SESSION = data.user || null;
  } catch (error) {
    console.warn("Could not load the session.", error);
    SESSION = null;
  }
}

async function fetchWatchlist() {
  if (!SESSION) {
    WATCHLIST = [];
    return;
  }
  try {
    const res = await apiFetchWithLoading("/watchlist/", {}, "watchlist");
    WATCHLIST = res.ok ? await res.json() : [];
  } catch (error) {
    console.warn("Could not load the watchlist.", error);
    WATCHLIST = [];
  }
}

function getSession() {
  return SESSION;
}

function timeAgo(iso) {
  const then = new Date(iso).getTime();
  if (!Number.isFinite(then)) return "";
  const seconds = Math.max(0, Math.round((Date.now() - then) / 1000));
  const units = [
    ["year", 31536000],
    ["month", 2592000],
    ["week", 604800],
    ["day", 86400],
    ["hour", 3600],
    ["minute", 60],
  ];
  for (const [unit, size] of units) {
    if (seconds >= size) {
      const value = Math.floor(seconds / size);
      return `${value} ${unit}${value === 1 ? "" : "s"} ago`;
    }
  }
  return "just now";
}

function renderNotificationBadge(count) {
  const badge = document.getElementById("notifBadge");
  if (!badge) return;
  badge.textContent = count > 9 ? "9+" : String(count);
  badge.hidden = !count;
}

function notificationItem(item) {
  const poster = safeUrl(item.poster);
  const kind = item.type === "series" ? "Series" : "Movie";
  return `
    <a class="notif-item" href="details.html?id=${encodeURIComponent(item.id)}">
      ${poster ? `<img src="${poster}" alt="" loading="lazy" decoding="async">` : `<span class="notif-thumb"><i class="fas fa-film"></i></span>`}
      <span class="notif-copy">
        <strong>${escapeHtml(item.title)}</strong>
        ${item.desc ? `<span class="notif-desc">${escapeHtml(item.desc)}</span>` : ""}
        ${item.vj ? `<span class="notif-vj"><i class="fas fa-microphone-alt"></i>${escapeHtml(item.vj)}</span>` : ""}
        <span class="notif-meta">${item.year} · ${kind} · ${escapeHtml(timeAgo(item.added_at))}</span>
      </span>
      <span class="notif-tag">New</span>
    </a>`;
}

function renderNotificationList(items) {
  const list = document.getElementById("notifList");
  if (!list) return;
  list.innerHTML = items.length
    ? items.map(notificationItem).join("")
    : `<p class="notif-empty">No new releases yet. Check back soon.</p>`;
}

async function loadNotifications() {
  if (!getSession()) return;
  try {
    const res = await apiFetch("/notifications/");
    if (!res.ok) return;
    const data = await res.json();
    renderNotificationBadge(data.unread || 0);
    renderNotificationList(data.items || []);
  } catch (error) {
    console.warn("Could not load new releases.", error);
  }
}

function watchlistIds() {
  return WATCHLIST.map((m) => m.id);
}

function avatarUrl(name, photoUrl = "") {
  if (typeof photoUrl === "string" && photoUrl) return photoUrl;
  const initials =
    (name || "Guest")
      .trim()
      .split(/\s+/)
      .slice(0, 2)
      .map((part) => part.replace(/[^A-Za-z0-9]/g, "").charAt(0).toUpperCase())
      .join("") || "G";
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><rect width="64" height="64" rx="32" fill="#4dbf00"/><text x="32" y="41" font-family="Roboto,Arial,sans-serif" font-size="26" font-weight="700" fill="#fff" text-anchor="middle">${initials}</text></svg>`;
  return `data:image/svg+xml,${encodeURIComponent(svg)}`;
}

function hasAccess() {
  const user = getSession();
  return Boolean(user && user.access && user.access.access);
}

function accessSummary() {
  const access = (getSession() || {}).access;
  if (!access || !access.access) {
    return { active: false, unlimited: false, days: 0, plan: "No active plan", until: "", label: "Access ended" };
  }
  if (access.unlimited) {
    return {
      active: true,
      unlimited: true,
      trial: false,
      days: null,
      plan: access.plan || "Admin access",
      until: "",
      label: "No expiry",
    };
  }
  const days = access.days_left;
  return {
    active: true,
    unlimited: false,
    trial: access.status === "trialing",
    days,
    plan: access.plan || "Your plan",
    until: new Date(access.expires_at).toLocaleDateString(),
    label: `${days} day${days === 1 ? "" : "s"} left`,
  };
}

function paywallMarkup(title) {
  return `
    <div class="page">
      <div class="paywall">
        <i class="fas fa-lock paywall-icon"></i>
        <h1 class="page-title">${title ? `${title} needs an active plan` : "Pick a plan to watch"}</h1>
        <p class="page-sub">Your Fena Tulabe access is not active right now. New accounts get 7 free days.</p>
        <a class="btn" href="plans.html">See plans</a>
      </div>
    </div>`;
}

function movieCard(movie) {
  const saved = watchlistIds().includes(movie.id);
  const poster = safeUrl(movie.poster);
  const typeLabel = movie.type === "series" ? "Series" : "Movie";
  const vjName = movie.vj ? movie.vj.name : "";
  const pill = movie.vj
    ? /^vj\b/i.test(vjName)
      ? vjName
      : `VJ ${vjName}`
    : typeLabel;
  return `
    <div class="card">
      <a class="card-link" href="details.html?id=${encodeURIComponent(movie.id)}">
        <div class="card-media">
          <img src="${poster}" alt="${escapeHtml(movie.title)}" loading="lazy" decoding="async">
          <span class="card-overlay">
            <span class="card-cta"><i class="fas fa-play"></i> Watch</span>
          </span>
        </div>
        <div class="card-body">
          <h3 class="card-title">${escapeHtml(movie.title)}</h3>
          <span class="card-pill">${escapeHtml(pill)}</span>
          <span class="card-year">${escapeHtml(movie.year)}</span>
        </div>
      </a>
      <button type="button" class="card-save ${saved ? "saved" : ""}" data-save="${escapeHtml(movie.id)}"
              aria-label="${saved ? "Remove from watchlist" : "Add to watchlist"}"
              title="${saved ? "In watchlist" : "Add to watchlist"}">
        <i class="${saved ? "fas" : "far"} fa-bookmark"></i>
      </button>
    </div>`;
}

function updateWatchlistCount() {
  document.querySelectorAll("[data-watch-count]").forEach((el) => {
    el.textContent = WATCHLIST.length;
    el.hidden = !WATCHLIST.length;
  });
}

function refreshSaveButtons() {
  document.querySelectorAll("[data-save]").forEach((btn) => {
    const saved = watchlistIds().includes(btn.dataset.save);
    btn.classList.toggle("saved", saved);
    const icon = btn.querySelector("i");
    if (icon) icon.className = `${saved ? "fas" : "far"} fa-bookmark`;
    btn.title = saved ? "In watchlist" : "Add to watchlist";
    btn.setAttribute("aria-label", btn.title);
  });
  updateWatchlistCount();
}

function bindCardSaves() {
  document.addEventListener("click", async (e) => {
    const btn = e.target.closest("[data-save]");
    if (!btn) return;
    e.preventDefault();
    if (!getSession()) {
      location.href = `login.html?next=${encodeURIComponent("details.html?id=" + btn.dataset.save)}`;
      return;
    }
    btn.disabled = true;
    const id = btn.dataset.save;
    const saved = watchlistIds().includes(id);
    const res = saved
      ? await apiFetch(`/watchlist/${encodeURIComponent(id)}/`, { method: "DELETE" })
      : await apiFetch("/watchlist/add/", { method: "POST", body: JSON.stringify({ id }) });
    btn.disabled = false;
    if (!res.ok) return;
    await fetchWatchlist();
    refreshSaveButtons();
    if (document.body.dataset.page === "watchlist") renderWatchlist();
  });
}

function vjCard(vj) {
  const photo = safeUrl(vj.photo);
  const languages = (vj.languages || [])
    .map((language) => `<span class="vj-lang">${escapeHtml(language)}</span>`)
    .join("");
  return `
    <a class="vj-card" href="vj.html?id=${encodeURIComponent(vj.id)}">
      <div class="vj-card-top">
        <span class="vj-avatar">${photo ? `<img src="${photo}" alt="">` : escapeHtml((vj.name || "V").charAt(0))}</span>
        <div>
          <h3>${escapeHtml(vj.name)}</h3>
          <p class="muted">${escapeHtml(vj.location) || "Fena Tulabe VJ"}</p>
        </div>
      </div>
      <p>${escapeHtml(vj.bio) || "Translation and narration for Fena Tulabe titles."}</p>
      <div class="vj-langs">${languages}</div>
      <div class="vj-card-footer">
        <span>${vj.movie_count} title${vj.movie_count === 1 ? "" : "s"}</span>
        <span>View profile <i class="fas fa-arrow-right"></i></span>
      </div>
    </a>`;
}

function castCard(member) {
  const photo = safeUrl(member.photo);
  return `
    <div class="cast-card">
      <span class="cast-avatar">${photo ? `<img src="${photo}" alt="">` : escapeHtml((member.name || "?").charAt(0))}</span>
      <strong>${escapeHtml(member.name)}</strong>
      ${member.role ? `<span class="muted">${escapeHtml(member.role)}</span>` : ""}
    </div>`;
}

function renderNavbar(page) {
  const user = getSession();
  const access = accessSummary();
  const links = [
    ["index.html", "home", "Home"],
    ["movies.html", "movies", "Movies"],
    ["series.html", "series", "Series"],
    ["vjs.html", "vjs", "VJs"],
    ["popular.html", "popular", "Popular"],
    ["trends.html", "trends", "Trends"],
    ["plans.html", "plans", "Plans"],
  ];
  // The auth screens already are the log-in/sign-up destination, so the bar
  // offers the way back to the marketing page instead of duplicating them.
  const isAuthPage = page === "login" || page === "signup";
  const notifications = user
    ? `<div class="notif" id="notifWrap">
        <button type="button" class="notif-btn" id="notifToggle" aria-label="New releases" aria-expanded="false" aria-controls="notifPanel">
          <i class="fas fa-bell"></i>
          <span class="notif-badge" id="notifBadge" hidden></span>
        </button>
        <div class="notif-panel" id="notifPanel" hidden>
          <div class="notif-head">
            <strong>New releases</strong>
            <span>Latest on Fena Tulabe</span>
          </div>
          <div class="notif-list" id="notifList"><p class="notif-empty">Loading…</p></div>
          <a class="notif-all" href="movies.html?tag=new">Browse all new releases <i class="fas fa-arrow-right"></i></a>
        </div>
      </div>`
    : "";
  const auth = user
    ? `
      <span class="days-pill ${access.active ? "" : "expired"}" title="${access.plan} — ${access.label}">
        <i class="fas fa-clock"></i> ${access.unlimited ? "∞" : access.days ? `${access.days}d` : "0d"}
      </span>
      <div class="profile-account">
        <button class="profile-trigger" type="button" id="profileToggle" aria-label="Account menu for ${escapeHtml(user.name)}" aria-haspopup="menu" aria-expanded="false" aria-controls="profileMenuItems">
          <span class="profile-avatar-wrap">
            <img class="profile-picture" src="${avatarUrl(user.name, user.profile_picture)}" alt="">
            <span class="profile-status-dot" aria-hidden="true"></span>
          </span>
          <span class="profile-text">${escapeHtml(user.name.split(" ")[0])}</span>
          <i class="fas fa-chevron-down profile-chevron" aria-hidden="true"></i>
        </button>
        <div class="profile-menu" id="profileMenu">
          <div class="profile-menu-header">
            <img class="profile-menu-avatar" src="${avatarUrl(user.name, user.profile_picture)}" alt="">
            <div class="profile-menu-user">
              <strong>${escapeHtml(user.name)}</strong>
              <span>${escapeHtml(user.email || "")}</span>
            </div>
          </div>
          <div class="menu-access ${access.active ? "" : "expired"}">
            <i class="fas fa-crown" aria-hidden="true"></i>
            <div>
              <strong>${escapeHtml(access.label)}</strong>
              <span>${escapeHtml(access.plan)}${access.until ? ` · until ${escapeHtml(access.until)}` : ""}</span>
            </div>
          </div>
          <div class="profile-menu-divider"></div>
          <div class="profile-menu-group" id="profileMenuItems" role="menu" aria-label="Account">
            <a href="profile.html" role="menuitem" class="profile-menu-item active"><i class="fas fa-user-circle" aria-hidden="true"></i><span>My profile</span><i class="fas fa-chevron-right menu-row-arrow" aria-hidden="true"></i></a>
            <a href="watchlist.html" role="menuitem" class="profile-menu-item"><i class="fas fa-bookmark" aria-hidden="true"></i><span>Watchlist</span>
              <span class="menu-count" data-watch-count ${WATCHLIST.length ? "" : "hidden"}>${WATCHLIST.length}</span>
            </a>
            <a href="plans.html" role="menuitem" class="profile-menu-item"><i class="fas fa-credit-card" aria-hidden="true"></i><span>Plans &amp; billing</span><i class="fas fa-chevron-right menu-row-arrow" aria-hidden="true"></i></a>
            <a href="/legal/agreements/" role="menuitem" class="profile-menu-item"><i class="fas fa-file-contract" aria-hidden="true"></i><span>Agreements</span>${user.legal?.pending_required?.length ? `<span class="menu-count">${user.legal.pending_required.length}</span>` : `<i class="fas fa-chevron-right menu-row-arrow" aria-hidden="true"></i>`}</a>
            <a href="contact.html" role="menuitem" class="profile-menu-item"><i class="fas fa-question-circle" aria-hidden="true"></i><span>Help &amp; support</span><i class="fas fa-chevron-right menu-row-arrow" aria-hidden="true"></i></a>
          </div>
          <div class="profile-menu-divider"></div>
          <div class="profile-menu-danger">
            <button class="profile-logout" type="button" id="logoutBtn" role="menuitem"><i class="fas fa-arrow-right-from-bracket" aria-hidden="true"></i><span>Log out</span></button>
          </div>
        </div>
      </div>`
    : isAuthPage
    ? `
      <div class="auth-links">
        <a class="btn ghost btn-sm auth-home" href="index.html" aria-label="Back to home" title="Back to home"><i class="fas fa-arrow-left"></i> <span class="auth-home-text">Back home</span></a>
        <a class="btn btn-sm" href="${page === "signup" ? "login.html" : "signup.html"}">${page === "signup" ? "Log in" : "Sign up"}</a>
      </div>`
    : `
      <div class="auth-links">
        <a class="btn ghost btn-sm" href="login.html">Log in</a>
        <a class="btn btn-sm" href="signup.html">Sign up</a>
      </div>`;

  const searchForm = `
    <form class="nav-search" action="search.html">
      <input name="q" type="search" maxlength="100" placeholder="Search titles" value="${escapeHtml(page === "search" ? qs("q") || "" : "")}">
      <button type="submit" aria-label="Search"><i class="fas fa-search"></i></button>
    </form>`;

  // Signed-out visitors on the landing page get section links instead of the
  // app menu, and the logo keeps them on the page instead of bouncing to login.
  const marketingLinks = `
    <ul class="menu-list landing-menu">
      <li class="menu-list-item"><a href="#features">Features</a></li>
      <li class="menu-list-item"><a href="#how">How it works</a></li>
      <li class="menu-list-item"><a href="#plans">Plans</a></li>
      <li class="menu-list-item"><a href="#faq">FAQ</a></li>
    </ul>`;

  return `
    <div class="navbar">
      <div class="navbar-container">
        <button class="menu-toggle" id="menuToggle" aria-label="Open menu" aria-expanded="false" aria-controls="menuContainer"><i class="fas fa-bars"></i></button>
        <div class="logo-container">
          <a href="${user || page === "landing" || isAuthPage ? "index.html" : "login.html"}"><h1 class="logo">fena <span>tulabe</span></h1></a>
        </div>
        <div class="menu-container" id="menuContainer">
          ${
            user
              ? `<ul class="menu-list">
            ${links
              .map(
                ([href, id, label]) =>
                  `<li class="menu-list-item ${page === id ? "active" : ""}"><a href="${href}">${label}</a></li>`
              )
              .join("")}
          </ul>`
              : page === "landing"
              ? marketingLinks
              : ""
          }
          ${user ? searchForm : ""}
        </div>
        <div class="profile-container">
          ${notifications}
          ${auth}
          <div class="toggle">
            <i class="fas fa-moon toggle-icon"></i>
            <i class="fas fa-sun toggle-icon"></i>
            <div class="toggle-ball"></div>
          </div>
        </div>
      </div>
    </div>`;
}

function renderSidebar(page) {
  const items = [
    ["index.html", "home", "fa-home", "Home"],
    ["movies.html", "movies", "fa-film", "Movies"],
    ["series.html", "series", "fa-tv", "Series"],
    ["vjs.html", "vjs", "fa-microphone", "VJs"],
    ["popular.html", "popular", "fa-star", "Popular"],
    ["trends.html", "trends", "fa-fire", "Trends"],
    ["watchlist.html", "watchlist", "fa-bookmark", "Watchlist"],
    ["plans.html", "plans", "fa-credit-card", "Plans"],
  ];
  return `
    <aside class="sidebar">
      <nav class="sidebar-nav" aria-label="Main navigation">
        <span class="sidebar-heading">Browse</span>
        ${items
          .map(
            ([href, id, icon, label]) =>
              `<a class="left-menu-icon ${page === id ? "active" : ""}" href="${href}" title="${label}">
                <span class="side-icon"><i class="fas ${icon}"></i></span>
                <span class="side-label">${label}</span>
                ${
                  id === "watchlist"
                    ? `<span class="side-count" data-watch-count ${WATCHLIST.length ? "" : "hidden"}>${WATCHLIST.length}</span>`
                    : ""
                }
              </a>`
          )
          .join("")}
      </nav>
      <div class="sidebar-foot">
        <a class="left-menu-icon" href="contact.html" title="Help and support">
          <span class="side-icon"><i class="fas fa-question-circle"></i></span>
          <span class="side-label">Help</span>
        </a>
      </div>
    </aside>`;
}

function renderBottomNav(page) {
  const alias = {
    details: "movies",
    watch: "movies",
    search: "movies",
    vj: "vjs",
    "become-a-vj": "profile",
    "payment-return": "profile",
  };
  const current = alias[page] || page;
  const items = [
    ["index.html", "home", "fa-home", "Home"],
    ["movies.html", "movies", "fa-film", "Movies"],
    ["series.html", "series", "fa-tv", "Series"],
    ["watchlist.html", "watchlist", "fa-bookmark", "Watchlist"],
    ["profile.html", "profile", "fa-user", "Profile"],
  ];
  return `
    <nav class="bottom-nav" aria-label="Primary navigation">
      ${items
        .map(
          ([href, id, icon, label]) => `
        <a class="bottom-nav-item ${current === id ? "is-active" : ""}" href="${href}" ${current === id ? 'aria-current="page"' : ""}>
          <span class="bottom-nav-icon">
            <i class="fas ${icon}"></i>
            ${
              id === "watchlist"
                ? `<span class="bottom-nav-count" data-watch-count ${WATCHLIST.length ? "" : "hidden"}>${WATCHLIST.length}</span>`
                : ""
            }
          </span>
          <span class="bottom-nav-label">${label}</span>
        </a>`
        )
        .join("")}
    </nav>`;
}

function renderFooter() {
  const shareUrl = encodeURIComponent(`${location.origin}/index.html`);
  const shareText = encodeURIComponent("Watch films, series and VJ-translated stories on Fena Tulabe");
  return `
    <footer class="site-footer">
      <div class="footer-grid">
        <div class="footer-brand">
          <a class="footer-logo" href="index.html">fena <span>tulabe</span></a>
          <p>Films, series, and VJ-translated stories for everyone. Stream the titles you love, in the language you love.</p>
          <div class="footer-social">
            <a href="https://wa.me/?text=${shareText}%20${shareUrl}" target="_blank" rel="noopener" aria-label="Share on WhatsApp" title="Share on WhatsApp"><i class="fab fa-whatsapp"></i></a>
            <a href="https://www.facebook.com/sharer/sharer.php?u=${shareUrl}" target="_blank" rel="noopener" aria-label="Share on Facebook" title="Share on Facebook"><i class="fab fa-facebook-f"></i></a>
            <a href="https://twitter.com/intent/tweet?text=${shareText}&amp;url=${shareUrl}" target="_blank" rel="noopener" aria-label="Share on Twitter" title="Share on Twitter"><i class="fab fa-twitter"></i></a>
          </div>
        </div>
        <div class="footer-col">
          <h4>Browse</h4>
          <a href="movies.html">Movies</a>
          <a href="series.html">Series</a>
          <a href="vjs.html">VJs</a>
          <a href="popular.html">Popular</a>
          <a href="trends.html">Trends</a>
        </div>
        <div class="footer-col">
          <h4>Account</h4>
          <a href="login.html">Log in</a>
          <a href="signup.html">Sign up</a>
          <a href="watchlist.html">Watchlist</a>
          <a href="plans.html">Plans &amp; billing</a>
        </div>
        <div class="footer-col">
          <h4>Company</h4>
          <a href="about.html">About</a>
          <a href="contact.html">Contact</a>
          <a href="become-a-vj.html">Become a VJ</a>
          <a href="forgot-password.html">Help</a>
        </div>
      </div>
      <details class="footer-legal">
        <summary>Legal &amp; policies <i class="fas fa-chevron-down"></i></summary>
        <nav aria-label="Legal agreements">
          <a href="/legal/terms/">Terms &amp; Conditions</a>
          <a href="/legal/privacy/">Privacy Policy</a>
          <a href="/legal/copyright/">Copyright Policy</a>
          <a href="/legal/subscriptions/">Subscription &amp; Payment</a>
          <a href="/legal/refunds/">Refund &amp; Cancellation</a>
          <a href="/legal/cookies/">Cookie Policy</a>
          <a href="/legal/acceptable-use/">Acceptable Use</a>
          <a href="/legal/age-policy/">Age Restrictions</a>
          <a href="/legal/parental-guidance/">Parental Guidance</a>
          <a href="/legal/account-sharing/">Account Sharing</a>
          <a href="/legal/content-removal/">Content Removal</a>
          <a href="/legal/service-availability/">Service Availability</a>
          <a href="/legal/copyright-complaint/">Copyright complaint</a>
          <a href="/legal/request/">Privacy &amp; refund requests</a>
        </nav>
      </details>
      <div class="footer-bottom">
        <span>© ${new Date().getFullYear()} Fena Tulabe. All rights reserved.</span>
        <span class="footer-made">Developed by Kalegga M for the love of code <i class="fas fa-code"></i></span>
        <button type="button" class="footer-top-btn" id="backToTop">Back to top <i class="fas fa-arrow-up"></i></button>
      </div>
    </footer>`;
}

function bindProfileMenuInteractions() {
  if (accountMenuInteractionsBound) return;
  accountMenuInteractionsBound = true;

  const setOpen = (open) => {
    const trigger = document.getElementById("profileToggle");
    const menu = document.getElementById("profileMenu");
    if (!trigger || !menu) return;
    menu.classList.toggle("open", open);
    trigger.classList.toggle("open", open);
    trigger.setAttribute("aria-expanded", String(open));
    trigger.closest(".navbar")?.classList.toggle("profile-menu-open", open);
  };

  document.addEventListener("click", (event) => {
    const target = event.target;
    if (!(target instanceof Element)) return;
    const trigger = target.closest("#profileToggle");
    const menu = document.getElementById("profileMenu");
    if (trigger && menu) {
      const opening = !menu.classList.contains("open");
      setOpen(opening);
      if (opening && event.detail === 0) {
        menu.querySelector('[role="menuitem"]')?.focus();
      }
      return;
    }
    if (menu?.classList.contains("open") && (target.closest('[role="menuitem"]') || !menu.contains(target))) {
      setOpen(false);
    }
  });

  document.addEventListener("pointerover", (event) => {
    if (event.pointerType === "touch" || !(event.target instanceof Element)) return;
    if (event.target.closest(".profile-account")) {
      window.clearTimeout(accountMenuCloseTimer);
    }
  });

  document.addEventListener("pointerout", (event) => {
    if (event.pointerType === "touch" || !(event.target instanceof Element)) return;
    const account = event.target.closest(".profile-account");
    const nextAccount =
      event.relatedTarget instanceof Element ? event.relatedTarget.closest(".profile-account") : null;
    if (!account || account === nextAccount) return;

    window.clearTimeout(accountMenuCloseTimer);
    accountMenuCloseTimer = window.setTimeout(() => {
      const currentAccount = document.querySelector(".profile-account");
      if (!currentAccount?.matches(":hover")) setOpen(false);
    }, 200);
  });

  document.addEventListener("keydown", (event) => {
    const trigger = document.getElementById("profileToggle");
    const menu = document.getElementById("profileMenu");
    if (!trigger || !menu) return;

    const items = Array.from(menu.querySelectorAll('[role="menuitem"]'));
    if (!items.length) return;
    const activeIndex = items.indexOf(document.activeElement);
    const isOpen = menu.classList.contains("open");

    if (event.key === "Escape" && isOpen) {
      event.preventDefault();
      setOpen(false);
      trigger.focus();
      return;
    }

    if (
      (event.key === "ArrowDown" || event.key === "ArrowUp") &&
      (document.activeElement === trigger || menu.contains(document.activeElement))
    ) {
      event.preventDefault();
      if (!isOpen) setOpen(true);
      let nextIndex;
      if (document.activeElement === trigger) {
        nextIndex = event.key === "ArrowUp" ? items.length - 1 : 0;
      } else if (event.key === "ArrowDown") {
        nextIndex = (activeIndex + 1 + items.length) % items.length;
      } else {
        nextIndex = (activeIndex - 1 + items.length) % items.length;
      }
      items[nextIndex]?.focus();
      return;
    }

    if ((event.key === "Home" || event.key === "End") && menu.contains(document.activeElement)) {
      event.preventDefault();
      items[event.key === "Home" ? 0 : items.length - 1]?.focus();
      return;
    }

    if (event.key === "Tab" && isOpen) {
      window.setTimeout(() => {
        const account = document.querySelector(".profile-account");
        if (!account?.contains(document.activeElement)) setOpen(false);
      }, 0);
    }
  });
}

function bindChrome() {
  bindProfileMenuInteractions();

  const menuToggle = document.getElementById("menuToggle");
  const menuContainer = document.getElementById("menuContainer");
  if (menuToggle && menuContainer) {
    // Guests on app pages have no menu links, so the button would open nothing.
    if (!menuContainer.children.length) menuToggle.style.display = "none";
    const setMenuOpen = (open) => {
      menuContainer.classList.toggle("open", open);
      menuToggle.setAttribute("aria-expanded", String(open));
    };
    menuToggle.addEventListener("click", () => setMenuOpen(!menuContainer.classList.contains("open")));
    menuContainer.addEventListener("click", (e) => {
      if (e.target.closest("a")) setMenuOpen(false);
    });
    document.addEventListener("click", (e) => {
      if (!menuContainer.contains(e.target) && !menuToggle.contains(e.target)) {
        setMenuOpen(false);
      }
    });
  }

  const backTop = document.getElementById("backToTop");
  if (backTop) {
    backTop.addEventListener("click", () => window.scrollTo({ top: 0, behavior: "smooth" }));
  }

  const notifToggle = document.getElementById("notifToggle");
  const notifPanel = document.getElementById("notifPanel");
  const notifBadge = document.getElementById("notifBadge");
  if (notifToggle && notifPanel) {
    const closeNotifs = () => {
      notifPanel.hidden = true;
      notifToggle.setAttribute("aria-expanded", "false");
    };
    notifToggle.addEventListener("click", async (e) => {
      e.stopPropagation();
      const opening = notifPanel.hidden;
      notifPanel.hidden = !opening;
      notifToggle.setAttribute("aria-expanded", String(opening));
      if (!opening) return;
      if (notifBadge) notifBadge.hidden = true;
      try {
        await apiFetch("/notifications/seen/", { method: "POST" });
      } catch (error) {
        console.warn("Could not mark new releases as seen.", error);
      }
    });
    notifPanel.addEventListener("click", (e) => e.stopPropagation());
    document.addEventListener("click", closeNotifs);
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") closeNotifs();
    });
    loadNotifications();
  }

  const logoutBtn = document.getElementById("logoutBtn");
  if (logoutBtn) {
    logoutBtn.addEventListener("click", async () => {
      logoutBtn.disabled = true;
      try {
        const res = await apiFetch("/auth/logout/", { method: "POST" });
        if (!res.ok) throw new Error(`logout failed (${res.status})`);
      } catch (error) {
        console.warn("Could not log out.", error);
        logoutBtn.disabled = false;
        alert("Could not log out. Check your connection and try again.");
        return;
      }
      SESSION = null;
      WATCHLIST = [];
      // replace() keeps the signed-in page out of history, so Back can't restore it.
      location.replace("login.html");
    });
  }

  const ball = document.querySelector(".toggle-ball");
  const themed = () =>
    document.querySelectorAll(".container,.movie-list-title,.navbar-container,.sidebar,.left-menu-icon,.toggle,.page-title");
  const applyTheme = (light) => {
    themed().forEach((el) => el.classList.toggle("light", light));
    if (ball) ball.classList.toggle("light", light);
    document.body.classList.toggle("light-mode", light);
  };
  applyTheme(localStorage.getItem(KEYS.theme) === "light");
  if (ball) {
    ball.addEventListener("click", () => {
      const next = localStorage.getItem(KEYS.theme) !== "light";
      localStorage.setItem(KEYS.theme, next ? "light" : "dark");
      applyTheme(next);
    });
  }
}

function bindCarousels() {
  document.querySelectorAll(".movie-list-wrapper").forEach((wrapper) => {
    const list = wrapper.querySelector(".movie-list");
    const leftArrow = wrapper.querySelector(".arrow-left");
    const rightArrow = wrapper.querySelector(".arrow-right");
    if (!list || !leftArrow || !rightArrow) return;

    const updateArrows = () => {
      const maxScroll = list.scrollWidth - list.clientWidth;
      leftArrow.disabled = list.scrollLeft <= 1;
      rightArrow.disabled = maxScroll - list.scrollLeft <= 1;
    };

    leftArrow.addEventListener("click", () => {
      list.scrollBy({ left: -Math.floor(list.clientWidth * 0.9), behavior: "smooth" });
    });
    rightArrow.addEventListener("click", () => {
      list.scrollBy({ left: Math.floor(list.clientWidth * 0.9), behavior: "smooth" });
    });

    list.addEventListener("scroll", updateArrows, { passive: true });
    window.addEventListener("resize", updateArrows);
    updateArrows();
  });
}

function requireAuth(redirect = "login.html") {
  if (!getSession()) {
    if (!expiredHandled) {
      location.href = `${redirect}?next=${encodeURIComponent(location.pathname.split("/").pop() + location.search)}`;
    }
    return null;
  }
  return getSession();
}

function showMessage(id, text, type) {
  const el = document.getElementById(id);
  if (!el) return;
  el.style.display = "block";
  el.className = type === "success" ? "form-success" : type === "notice" ? "form-notice" : "form-error";
  el.textContent = text;
}

const FEATURED_INTERVAL_MS = 7000;

function featuredSlides() {
  const slides = [];
  const add = (list) => {
    list.forEach((movie) => {
      if (slides.length >= 5) return;
      if (!movie.backdrop || slides.some((s) => s.id === movie.id)) return;
      slides.push(movie);
    });
  };
  add(MOVIES.filter((m) => m.featured));
  add(moviesByTag("popular"));
  add(moviesByTag("new"));
  add(MOVIES);
  return slides;
}

function featuredSlideMarkup(movie) {
  return `
    <div class="featured-kicker">Now on Fena Tulabe</div>
    <h2 class="featured-heading">${escapeHtml(movie.title)}</h2>
    <div class="featured-meta"><span>${escapeHtml(String(movie.year))}</span><span>${escapeHtml(movie.runtime)}</span>${starRatingMarkup(movie.rating)}</div>
    <p class="featured-desc">${escapeHtml(movie.desc)}</p>
    <div class="featured-actions">
      <a class="featured-button" href="watch.html?id=${movie.id}">WATCH</a>
      <a class="btn ghost" href="details.html?id=${movie.id}">Details</a>
    </div>`;
}

function renderFeatured() {
  const el = document.getElementById("featured");
  if (!el) return;
  if (el._featuredStop) {
    el._featuredStop();
    el._featuredStop = null;
  }
  const slides = featuredSlides();
  if (!slides.length) {
    el.innerHTML = `<div class="featured-inner"><div class="featured-kicker">Fena Tulabe</div><h2 class="featured-heading">No titles yet</h2><p class="featured-desc">Add a movie in Django Admin to populate this page.</p></div>`;
    return;
  }
  const backdropCss = (movie) => {
    const url = String(movie.backdrop || "");
    if (!/^(https?:\/\/|\/)/i.test(url)) return "";
    const safe = url.replace(/\\/g, "\\\\").replace(/'/g, "\\'");
    return `linear-gradient(to right, rgba(0,0,0,0.82) 0%, rgba(0,0,0,0.5) 45%, rgba(0,0,0,0.12) 78%), linear-gradient(to top, #151515 0%, rgba(21,21,21,0) 55%), url('${safe}')`;
  };

  el.innerHTML = `
    <div class="featured-bg" aria-hidden="true"></div>
    <div class="featured-bg" aria-hidden="true"></div>
    <div class="featured-inner">
      <div class="featured-copy">${featuredSlideMarkup(slides[0])}</div>
      ${
        slides.length > 1
          ? `<div class="featured-controls">
              <div class="featured-dots" role="group" aria-label="Featured titles">
                ${slides
                  .map(
                    (movie, i) =>
                      `<button type="button" class="featured-dot ${i === 0 ? "is-active" : ""}" data-slide="${i}" aria-label="Show ${escapeHtml(movie.title)}" ${
                        i === 0 ? 'aria-current="true"' : ""
                      }></button>`
                  )
                  .join("")}
              </div>
            </div>`
          : ""
      }
    </div>`;

  const layers = [...el.querySelectorAll(".featured-bg")];
  const copy = el.querySelector(".featured-copy");
  const dots = [...el.querySelectorAll(".featured-dot")];
  const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  let index = 0;
  let timer = null;
  let copyTimer = null;

  layers[0].style.background = backdropCss(slides[0]);
  layers[0].classList.add("is-active");

  const applyCopy = () => {
    clearTimeout(copyTimer);
    copyTimer = null;
    copy.innerHTML = featuredSlideMarkup(slides[index]);
    copy.classList.remove("is-leaving");
  };

  const go = (next) => {
    if (next === index) return;
    index = (next + slides.length) % slides.length;
    const active = layers.find((layer) => layer.classList.contains("is-active"));
    const idle = layers.find((layer) => layer !== active);
    idle.style.background = backdropCss(slides[index]);
    idle.classList.add("is-active");
    active.classList.remove("is-active");
    dots.forEach((dot, i) => {
      dot.classList.toggle("is-active", i === index);
      if (i === index) dot.setAttribute("aria-current", "true");
      else dot.removeAttribute("aria-current");
    });
    if (reduced) {
      applyCopy();
    } else {
      copy.classList.add("is-leaving");
      copyTimer = setTimeout(applyCopy, 220);
    }
  };

  const schedule = () => {
    clearInterval(timer);
    if (slides.length < 2) return;
    timer = setInterval(() => {
      if (!document.hidden) go(index + 1);
    }, FEATURED_INTERVAL_MS);
  };

  const onVisibilityChange = () => {
    if (!document.hidden) schedule();
  };
  document.addEventListener("visibilitychange", onVisibilityChange);

  el._featuredStop = () => {
    clearInterval(timer);
    clearTimeout(copyTimer);
    document.removeEventListener("visibilitychange", onVisibilityChange);
  };

  dots.forEach((dot) => {
    dot.addEventListener("click", () => {
      go(Number(dot.dataset.slide));
      schedule();
    });
  });

  schedule();
}

function renderHome() {
  renderFeatured();

  const rows = [
    ["New releases", moviesByTag("new"), "movies.html?tag=new"],
    ["Popular on Fena Tulabe", moviesByTag("popular"), "popular.html"],
    ["Trending now", moviesByTag("trends"), "trends.html"],
    ["Series to binge", moviesByType("series"), "series.html"],
  ];
  const mount = document.getElementById("homeRows");
  if (!mount) return;
  mount.innerHTML = rows
    .filter(([, items]) => items.length)
    .map(
      ([title, items, href]) => `
      <div class="movie-list-container">
        <div class="rail-head">
          <h1 class="movie-list-title">${title}</h1>
          <a class="view-all" href="${href}">View all <i class="fas fa-arrow-right"></i></a>
        </div>
        <div class="movie-list-wrapper">
          <div class="movie-list">${items.slice(0, 14).map((m) => movieCard(m)).join("")}</div>
          <button type="button" class="arrow arrow-left" aria-label="Scroll movies left">
            <i class="fas fa-chevron-left" aria-hidden="true"></i>
          </button>
          <button type="button" class="arrow arrow-right" aria-label="Scroll movies right">
            <i class="fas fa-chevron-right" aria-hidden="true"></i>
          </button>
        </div>
      </div>`
    )
    .join("");
}

function renderCatalog(list, options = {}) {
  const grid = document.getElementById("catalog");
  if (!grid) return;
  renderPagedGrid(grid, list, options.reset ? 1 : options.page || readPageParam(), movieCard, {
    empty: `<div class="empty-state">No titles match these filters yet.</div>`,
    scroll: Boolean(options.scroll),
  });
}

function bindFilters(source) {
  const chips = document.querySelectorAll(".chip");
  chips.forEach((chip) => {
    chip.addEventListener("click", () => {
      chips.forEach((c) => c.classList.remove("active"));
      chip.classList.add("active");
      const genre = chip.dataset.genre;
      const filtered = genre === "all" ? source : source.filter((m) => m.genre.includes(genre));
      renderCatalog(filtered, { reset: true });
    });
  });
}

function episodeRows(movie, activeId) {
  const eps = movie.episodes || [];
  const seasons = [...new Set(eps.map((e) => e.season))].sort((a, b) => a - b);
  return seasons
    .map(
      (season) => `
      <div class="episode-season">Season ${season}</div>
      ${eps
        .filter((e) => e.season === season)
        .map(
          (e) => `
        <a class="episode-row ${e.id === activeId ? "active" : ""}" href="watch.html?id=${movie.id}&ep=${e.id}">
          <span class="episode-num">E${e.number}</span>
          <span class="episode-info">
            <strong>${e.title}</strong>
            <small>${e.runtime ? e.runtime + " · " : ""}${e.stream_ready ? "Ready" : e.stream_status}</small>
          </span>
          <i class="fas fa-play"></i>
        </a>`
        )
        .join("")}`
    )
    .join("");
}

function renderEpisodes(movie) {
  const mount = document.getElementById("episodes");
  if (!mount) return;
  if (!(movie.episodes || []).length) {
    mount.innerHTML = "";
    return;
  }
  mount.innerHTML = `
    <div class="page">
      <h2 class="page-title">Episodes</h2>
      <div class="episode-list">${episodeRows(movie, null)}</div>
    </div>`;
}

function downloadLabel(download) {
  if (!download.available) return "Download unavailable";
  if (!download.allowed) return "Download limit reached";
  return download.remaining == null ? "Download" : `Download (${download.remaining} left)`;
}

async function renderDetails() {
  const movie = getMovie(qs("id"));
  const hero = document.getElementById("detailsHero");
  const related = document.getElementById("related");
  const relatedSection = document.getElementById("relatedSection");
  if (!hero) return;
  if (!movie) {
    hero.removeAttribute("aria-busy");
    if (relatedSection) relatedSection.hidden = true;
    hero.innerHTML = `<div><h1 class="featured-heading">Title not found</h1><p class="featured-desc">Add it in Django Admin first.</p></div>`;
    return;
  }
  // The catalogue payload is lean, so the detail endpoint adds cast, episodes
  // and the viewer's download allowance.
  if (hasAccess()) {
    try {
      const res = await apiFetch(`/movies/${encodeURIComponent(movie.id)}/`);
      if (res.ok) Object.assign(movie, await res.json());
    } catch (error) {
      // Keep the catalogue card usable if the detail call fails.
    }
  }
  hero.removeAttribute("aria-busy");
  const saved = watchlistIds().includes(movie.id);
  const download = movie.download || {};
  hero.style.background = `linear-gradient(to right, rgba(0,0,0,.85), rgba(0,0,0,.35)), url('${movie.backdrop}')`;
  hero.innerHTML = `
    <img class="details-poster" src="${movie.poster}" alt="${movie.title}">
    <div>
      <div class="featured-kicker">${movie.type}</div>
      <h1 class="featured-heading">${movie.title}</h1>
      <div class="featured-meta"><span>${movie.year}</span><span>${movie.runtime}</span><span>${movie.age}</span>${starRatingMarkup(movie.rating)}</div>
      <div class="info-pills">${movie.genre.map((g) => `<span class="pill">${g}</span>`).join("")}</div>
      ${movie.vj ? `<p class="vj-credit">Translated &amp; narrated by <a href="vj.html?id=${encodeURIComponent(movie.vj.id)}">${escapeHtml(movie.vj.name)}</a></p>` : ""}
      <p class="featured-desc">${movie.desc}</p>
      <div class="featured-actions">
        ${
          hasAccess()
            ? `<a class="btn" href="watch.html?id=${movie.id}"><i class="fas fa-play"></i> Play</a>`
            : `<a class="btn" href="plans.html"><i class="fas fa-lock"></i> Choose a plan to watch</a>`
        }
        ${
          download.enabled
            ? `<button class="btn ghost" id="downloadBtn"${download.allowed ? "" : " disabled"} title="Opens the MP4 in a new tab">
                <i class="fas fa-download"></i> ${downloadLabel(download)}
              </button>`
            : ""
        }
        <button class="btn ghost" id="saveBtn">${saved ? "In watchlist" : "Add to watchlist"}</button>
        <a class="btn ghost" target="_blank" rel="noopener" href="${whatsappShareUrl(movie.title, pageUrl("details.html", { id: movie.id }))}">
          <i class="fab fa-whatsapp"></i> Share
        </a>
        <span class="download-status" id="downloadStatus" role="status" aria-live="polite" hidden></span>
      </div>
    </div>`;
  const castMount = document.getElementById("cast");
  if (castMount) {
    const cast = movie.cast || [];
    castMount.innerHTML = cast.length
      ? `<div class="page" style="padding-top:0">
          <h2 class="page-title">Cast</h2>
          <div class="cast-grid">${cast.map(castCard).join("")}</div>
        </div>`
      : "";
  }

  document.getElementById("saveBtn").addEventListener("click", async () => {
    if (!requireAuth("login.html")) {
      location.href = "login.html?next=" + encodeURIComponent("details.html?id=" + movie.id);
      return;
    }
    const inList = watchlistIds().includes(movie.id);
    const res = inList
      ? await apiFetch(`/watchlist/${encodeURIComponent(movie.id)}/`, { method: "DELETE" })
      : await apiFetch("/watchlist/add/", { method: "POST", body: JSON.stringify({ id: movie.id }) });
    if (!res.ok) return;
    await fetchWatchlist();
    refreshSaveButtons();
    document.getElementById("saveBtn").textContent = watchlistIds().includes(movie.id)
      ? "In watchlist"
      : "Add to watchlist";
  });

  const downloadBtn = document.getElementById("downloadBtn");
  if (downloadBtn) {
    downloadBtn.addEventListener("click", async () => {
      if (!requireAuth("login.html")) {
        location.href = "login.html?next=" + encodeURIComponent("details.html?id=" + movie.id);
        return;
      }
      const status = document.getElementById("downloadStatus");
      const original = downloadBtn.innerHTML;
      const setStatus = (message, isError = false) => {
        if (!status) return;
        status.textContent = message;
        status.hidden = !message;
        status.classList.toggle("is-error", Boolean(message) && isError);
      };
      const syncButton = (next) => {
        if (!next) return;
        downloadBtn.disabled = !next.allowed;
        downloadBtn.innerHTML = `<i class="fas fa-download"></i> ${downloadLabel(next)}`;
      };
      const fail = (message, next) => {
        setStatus(message, true);
        if (next) syncButton(next);
        else {
          downloadBtn.disabled = false;
          downloadBtn.innerHTML = original;
        }
      };
      downloadBtn.disabled = true;
      downloadBtn.innerHTML = `<i class="fas fa-circle-notch fa-spin"></i> Preparing…`;
      setStatus("Preparing your download…");
      // Open the tab now, while the click still counts as a user gesture.
      const tab = window.open("", "_blank");
      if (tab) tab.opener = null;
      try {
        const res = await apiFetch(`/movies/${encodeURIComponent(movie.id)}/download/`, {
          method: "POST",
          body: "{}",
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) {
          if (tab) tab.close();
          fail(data.error || "This download could not be prepared.", data.download);
          return;
        }
        setStatus("Download opened in a new tab. If it starts playing, use your browser's save option.");
        syncButton(data.download);
        if (tab && !tab.closed) tab.location.href = data.url;
        else location.href = data.url;
      } catch (error) {
        if (tab) tab.close();
        fail("Could not reach the server. Please try again.", null);
      }
    });
  }

  if (related) {
    const matches = MOVIES.filter((m) => m.id !== movie.id && m.genre.some((g) => movie.genre.includes(g))).slice(0, 8);
    related.innerHTML = matches.map((m) => movieCard(m)).join("");
    if (relatedSection) relatedSection.hidden = !matches.length;
  }
  if (movie.type === "series") renderEpisodes(movie);
}

async function renderWatch() {
  const box = document.getElementById("player");
  if (!box) return;
  const id = qs("id");
  if (!hasAccess()) {
    const preview = MOVIES.find((m) => m.id === id);
    box.innerHTML = paywallMarkup(preview && preview.title);
    return;
  }
  let movie = getMovie(id);
  try {
    const res = await fetch(`${API_BASE}/movies/${encodeURIComponent(id)}/`);
    if (res.ok) movie = await res.json();
  } catch (error) {
    console.warn("Could not refresh this title from the API.", error);
  }
  if (!movie) {
    box.innerHTML = `<div class="page"><h1>Title not found</h1><p class="muted">Add it in Django Admin, then refresh.</p></div>`;
    return;
  }

  let target = movie;
  let episode = null;
  let picker = "";
  const eps = movie.episodes || [];
  if (movie.type === "series" && eps.length) {
    const wanted = Number(qs("ep"));
    episode = eps.find((e) => e.id === wanted) || eps.find((e) => e.stream_ready) || eps[0];
    try {
      const res = await fetch(`${API_BASE}/episodes/${episode.id}/`);
      if (res.ok) episode = { ...episode, ...(await res.json()) };
    } catch (error) {
      console.warn("Could not refresh this episode from the API.", error);
    }
    target = {
      ...movie,
      embed_url: episode.embed_url,
      hls_url: episode.hls_url,
      stream_ready: episode.stream_ready,
      stream_status: episode.stream_status,
      encode_progress: episode.encode_progress,
    };
    picker = `
      <div class="page" style="padding-top:20px">
        <h2 class="page-title">Episodes</h2>
        <div class="episode-list">${episodeRows(movie, episode.id)}</div>
      </div>`;
  }

  const heading = episode
    ? `${movie.title} — S${episode.season} E${episode.number}: ${episode.title}`
    : movie.title;
  const subRuntime = episode ? episode.runtime || movie.runtime : movie.runtime;
  const desc = episode && episode.desc ? episode.desc : movie.desc;

  const cast = movie.cast || [];
  box.innerHTML = `
    ${FenaPlayer.markup(target)}
    <div class="page" style="padding-top:20px">
      <h1>${heading}</h1>
      <p class="page-sub">${movie.year} · ${subRuntime} · ${starRatingMarkup(movie.rating)}</p>
      ${movie.vj ? `<p class="vj-credit">Translated &amp; narrated by <a href="vj.html?id=${encodeURIComponent(movie.vj.id)}">${escapeHtml(movie.vj.name)}</a></p>` : ""}
      <p>${desc}</p>
      <div class="featured-actions" style="margin-top:14px">
        <a class="btn ghost btn-sm" target="_blank" rel="noopener"
           href="${whatsappShareUrl(heading, pageUrl("watch.html", { id: movie.id, ep: episode ? episode.id : "" }))}">
          <i class="fab fa-whatsapp"></i> Share on WhatsApp
        </a>
      </div>
      ${
        cast.length
          ? `<h2 class="page-title" style="font-size:22px;margin-top:24px">Cast</h2>
             <div class="cast-grid">${cast.map(castCard).join("")}</div>`
          : ""
      }
    </div>
    ${picker}`;
  FenaPlayer.mount(box);
}

function renderSearch() {
  const q = qs("q") || "";
  const results = searchMovies(q);
  const title = document.getElementById("searchTitle");
  if (title) title.textContent = q ? `Results for “${q}”` : "Search Fena Tulabe";
  renderCatalog(q ? results : MOVIES);
}

function renderWatchlist() {
  if (!requireAuth()) return;
  const items = WATCHLIST;
  const empty = document.getElementById("emptyWatchlist");
  const grid = document.getElementById("catalog");
  const countEl = document.getElementById("watchlistCount");
  if (countEl) countEl.textContent = items.length ? ` · ${items.length} saved` : "";
  if (empty) empty.style.display = items.length ? "none" : "";
  if (!items.length) {
    if (grid) {
      grid.innerHTML = "";
      mountPager(grid, null);
    }
    return;
  }
  renderCatalog(items);
  refreshSaveButtons();
}

async function renderVjs() {
  const grid = document.getElementById("vjsGrid");
  const empty = document.getElementById("vjEmpty");
  if (!grid) return;
  let vjs = [];
  try {
    const res = await fetch(`${API_BASE}/vjs/`);
    vjs = res.ok ? await res.json() : [];
  } catch (error) {
    console.warn("Could not load VJs.", error);
  }
  const draw = (list, page = 1) => {
    renderPagedGrid(grid, list, page, vjCard);
    if (empty) empty.style.display = list.length ? "none" : "block";
  };
  draw(vjs, readPageParam());

  const search = document.getElementById("vjSearch");
  if (search) {
    search.addEventListener("input", () => {
      const query = search.value.trim().toLowerCase();
      draw(
        !query
          ? vjs
          : vjs.filter((vj) =>
              [vj.name, vj.bio, vj.location, ...(vj.languages || [])].join(" ").toLowerCase().includes(query)
            )
      );
    });
  }
}

async function renderVj() {
  const mount = document.getElementById("vjProfile");
  const films = document.getElementById("vjFilms");
  if (!mount) return;
  let vj = null;
  try {
    const res = await fetch(`${API_BASE}/vjs/${encodeURIComponent(qs("id") || "")}/`);
    if (res.ok) vj = await res.json();
  } catch (error) {
    console.warn("Could not load this VJ.", error);
  }
  if (!vj) {
    mount.innerHTML = `
      <div class="page">
        <h1 class="page-title">VJ not found</h1>
        <p class="page-sub">This profile may not exist or is still under review.</p>
        <a class="btn" href="vjs.html">Browse VJs</a>
      </div>`;
    if (films) films.innerHTML = "";
    return;
  }

  const photo = safeUrl(vj.photo);
  const languages = (vj.languages || [])
    .map((language) => `<span class="vj-lang">${escapeHtml(language)}</span>`)
    .join("");
  mount.innerHTML = `
    <div class="vj-hero" ${
      photo ? `style="background: linear-gradient(to bottom, rgba(0,0,0,.45), #151515), url('${photo}') center/cover"` : ""
    }>
      <span class="vj-avatar">${photo ? `<img src="${photo}" alt="">` : escapeHtml((vj.name || "V").charAt(0))}</span>
      <div>
        <div class="featured-kicker">${vj.featured ? "Featured VJ" : "VJ"}</div>
        <h1>${escapeHtml(vj.name)}</h1>
        <p class="page-sub">${escapeHtml(vj.location) || "Fena Tulabe"} · ${vj.movie_count} title${vj.movie_count === 1 ? "" : "s"}</p>
        <div class="vj-langs">${languages}</div>
        <p class="vj-bio">${escapeHtml(vj.bio) || "This VJ has not added a bio yet."}</p>
        <div class="featured-actions">
          <a class="btn" href="movies.html"><i class="fas fa-film"></i> Browse titles</a>
          <a class="btn ghost" target="_blank" rel="noopener"
             href="${whatsappShareUrl(`${vj.name}, a Fena Tulabe VJ`, pageUrl("vj.html", { id: vj.id }))}">
            <i class="fab fa-whatsapp"></i> Share
          </a>
        </div>
      </div>
    </div>`;

  if (films) {
    const list = vj.movies || [];
    films.innerHTML = `
      <div class="page" style="padding-top:20px">
        <h2 class="page-title">Films by ${escapeHtml(vj.name)}</h2>
        <div class="catalog-grid" id="vjFilmsGrid"></div>
      </div>`;
    const grid = document.getElementById("vjFilmsGrid");
    renderPagedGrid(grid, list, readPageParam(), movieCard, {
      empty: `<div class="empty-state"><p>No published titles from this VJ yet.</p></div>`,
    });
  }
}

async function renderBecomeVj() {
  const form = document.getElementById("vjForm");
  if (!form) return;
  const statusBox = document.getElementById("vjStatus");
  const fields = {
    name: document.getElementById("vjName"),
    location: document.getElementById("vjLocation"),
    languages: document.getElementById("vjLanguages"),
    bio: document.getElementById("vjBio"),
    photo: document.getElementById("vjPhoto"),
  };
  const submit = form.querySelector('button[type="submit"]');

  let current = null;
  try {
    const res = await apiFetch("/vjs/me/");
    if (res.ok) current = (await res.json()).vj;
  } catch (error) {
    console.warn("Could not load your VJ application.", error);
  }

  if (current) {
    fields.name.value = current.name || "";
    fields.location.value = current.location || "";
    fields.languages.value = (current.languages || []).join(", ");
    fields.bio.value = current.bio || "";
    fields.photo.value = current.photo || "";
    if (current.status === "approved") {
      statusBox.innerHTML = `
        <div class="info-box vj-status">
          <strong>You are a Fena Tulabe VJ.</strong>
          <a href="vj.html?id=${encodeURIComponent(current.id)}">View your public profile</a>.
        </div>`;
      form.hidden = true;
      return;
    }
    statusBox.innerHTML =
      current.status === "pending"
        ? `<div class="info-box vj-status">Your application is <strong>pending review</strong>. You can update the details below and resubmit.</div>`
        : `<div class="info-box vj-status">Your last application was <strong>not approved</strong>. Update the details below and resubmit.</div>`;
    if (submit) submit.textContent = "Update application";
  } else {
    fields.name.value = (getSession() || {}).name || "";
  }

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const languages = fields.languages.value
      .split(",")
      .map((language) => language.trim())
      .filter(Boolean);
    const name = fields.name.value.trim();
    const location = fields.location.value.trim();
    const bio = fields.bio.value.trim();
    const photo = fields.photo.value.trim();
    if (name.length < 2 || name.length > 120) {
      showMessage("vjMsg", "Enter a display name between 2 and 120 characters.", "error");
      fields.name.focus();
      return;
    }
    if (!languages.length) {
      showMessage("vjMsg", "Add at least one language you work in.", "error");
      fields.languages.focus();
      return;
    }
    if (languages.length > 8 || languages.some((language) => language.length > 40)) {
      showMessage("vjMsg", "Add up to 8 languages, each no longer than 40 characters.", "error");
      fields.languages.focus();
      return;
    }
    if (photo) {
      let validPhoto = false;
      try {
        const photoUrl = new URL(photo);
        validPhoto = photoUrl.protocol === "http:" || photoUrl.protocol === "https:";
      } catch (_) {
        validPhoto = false;
      }
      if (!validPhoto || photo.length > 200) {
        showMessage("vjMsg", "Enter a full http(s) photo URL no longer than 200 characters.", "error");
        fields.photo.focus();
        return;
      }
    }
    const res = await apiFetch("/vjs/apply/", {
      method: "POST",
      body: JSON.stringify({
        name,
        location,
        languages,
        bio,
        photo,
      }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      showMessage("vjMsg", data.error || "Could not submit your application.");
      return;
    }
    current = data.vj;
    statusBox.innerHTML = `
      <div class="info-box vj-status">
        <strong>Application received.</strong> We review new VJ profiles before they appear on the site.
      </div>`;
    showMessage("vjMsg", "Saved. You can update these details until the review is complete.", "success");
    if (submit) submit.textContent = "Update application";
  });
}

const PAYMENT_STATUS_LABEL = {
  pending: "Pending",
  complete: "Paid",
  failed: "Failed",
  reversed: "Reversed",
};

function renderPaymentHistory(payments) {
  const mount = document.getElementById("paymentHistory");
  if (!mount) return;
  if (!payments.length) {
    mount.innerHTML = `<p class="muted">No payments yet. Your receipts will appear here after checkout.</p>`;
    return;
  }
  mount.innerHTML = `
    <div class="payment-table-wrap">
      <table class="payment-table">
        <thead><tr><th>Date</th><th>Plan</th><th>Amount</th><th>Status</th></tr></thead>
        <tbody>
          ${payments
            .map(
              (payment) => `
            <tr>
              <td>${new Date(payment.created_at).toLocaleDateString()}</td>
              <td>${escapeHtml(payment.plan_name)}</td>
              <td>
                $${Number(payment.amount).toFixed(2)} ${escapeHtml(payment.currency)}
                ${
                  payment.discount
                    ? `<span class="payment-discount">Invite discount −$${Number(payment.discount).toFixed(2)}</span>`
                    : ""
                }
              </td>
              <td><span class="status-pill ${escapeHtml(payment.status)}">${escapeHtml(
                PAYMENT_STATUS_LABEL[payment.status] || payment.status
              )}</span></td>
            </tr>`
            )
            .join("")}
        </tbody>
      </table>
    </div>`;
}

function renderDevices(devices) {
  const mount = document.getElementById("deviceList");
  if (!mount) return;
  const icon = { mobile: "fa-mobile-alt", tablet: "fa-tablet-alt", desktop: "fa-laptop" };
  if (!devices.length) {
    mount.innerHTML = `<p class="muted">No signed-in devices found.</p>`;
    return;
  }
  mount.innerHTML = devices
    .map(
      (device) => `
      <div class="device-row">
        <span class="device-icon"><i class="fas ${icon[device.kind] || "fa-laptop"}"></i></span>
        <div class="device-info">
          <strong>${escapeHtml(device.name)}</strong>
          <span class="muted">${
            device.is_current ? "This device" : `Last active ${new Date(device.last_seen).toLocaleString()}`
          }</span>
        </div>
        ${
          device.is_current
            ? `<span class="pill">Current</span>`
            : `<button type="button" class="btn ghost btn-sm" data-device="${device.id}">Sign out</button>`
        }
      </div>`
    )
    .join("");

  mount.querySelectorAll("[data-device]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      btn.disabled = true;
      const res = await apiFetch(`/auth/devices/${btn.dataset.device}/revoke/`, { method: "POST" });
      if (!res.ok) {
        btn.disabled = false;
        return;
      }
      const row = btn.closest(".device-row");
      if (row) row.remove();
      if (!mount.querySelector(".device-row")) {
        mount.innerHTML = `<p class="muted">No other devices are signed in.</p>`;
      }
    });
  });
}

function renderReferral(referral) {
  const mount = document.getElementById("referralPanel");
  if (!mount) return;
  const link = pageUrl("signup.html", { ref: referral.code });
  const percent = Math.min(100, Math.round((referral.progress / referral.required) * 100));
  const earned = referral.rewards_earned
    ? ` · ${referral.rewards_earned} free month${referral.rewards_earned === 1 ? "" : "s"} earned`
    : "";
  const used = referral.invited || 0;
  const limit = referral.max_invites || 20;
  const remaining = typeof referral.remaining === "number" ? referral.remaining : Math.max(0, limit - used);
  const discount = referral.discount_percent || 20;
  const progressBlock = `
    <div class="referral-progress"><span style="width:${percent}%"></span></div>
    <p class="muted">${referral.progress}/${referral.required} subscribed friends towards your next free month${earned}</p>`;
  const usage = `<p class="muted referral-usage">${used} of ${limit} invites used · ${remaining} left</p>`;

  if (referral.limit_reached) {
    mount.innerHTML = `
      <p class="muted">Friends you invite get ${discount}% off their first month.</p>
      ${usage}
      <div class="info-box">
        <i class="fas fa-user-friends"></i>
        <span><strong>Invite limit reached.</strong> You've invited the maximum ${limit} friends,
          so your code can no longer be used for new signups.</span>
      </div>
      ${progressBlock}`;
    return;
  }

  mount.innerHTML = `
    <p class="muted">Friends you invite get ${discount}% off their first month.
      Every 5 who subscribe earn you a full free month.</p>
    <div class="referral-code">
      <code>${escapeHtml(referral.code)}</code>
      <button type="button" class="btn ghost btn-sm" id="copyReferral">Copy code</button>
    </div>
    ${usage}
    ${progressBlock}
    <div class="featured-actions">
      <a class="btn" target="_blank" rel="noopener"
         href="${whatsappShareUrl(
           `Join me on Fena Tulabe with my invite code ${referral.code}`,
           link
         )}">
        <i class="fab fa-whatsapp"></i> Invite on WhatsApp
      </a>
      <a class="btn ghost" href="${link}">Preview invite</a>
    </div>`;
  const copy = document.getElementById("copyReferral");
  if (copy) {
    copy.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(referral.code);
        copy.textContent = "Copied";
      } catch (error) {
        copy.textContent = referral.code;
      }
    });
  }
}

async function renderProfile() {
  const user = requireAuth();
  if (!user) return;
  document.getElementById("profileName").value = user.name || "";
  document.getElementById("profileEmail").value = user.email || "";
  document.getElementById("profileMarketing").checked = user.legal?.preferences?.marketing_emails === true;

  const repaint = () => {
    const banner = document.getElementById("accessBanner");
    if (banner) banner.innerHTML = accessBannerMarkup();
    const nav = document.getElementById("chrome-nav");
    if (nav) nav.innerHTML = renderNavbar("profile");
    bindChrome();
  };
  const pictureInput = document.getElementById("profilePictureInput");
  const picturePreview = document.getElementById("profilePicturePreview");
  const pictureUpload = document.getElementById("uploadProfilePicture");
  const pictureMessage = document.getElementById("profilePictureMsg");
  let previewObjectUrl = "";
  const setPictureMessage = (message, type = "") => {
    pictureMessage.textContent = message;
    pictureMessage.className = `profile-picture-message${type ? ` ${type}` : ""}`;
  };
  picturePreview.src = avatarUrl(user.name, user.profile_picture);
  pictureInput.addEventListener("change", () => {
    const file = pictureInput.files[0];
    pictureUpload.disabled = !file;
    setPictureMessage("");
    if (!file) return;
    if (file.size > 5 * 1024 * 1024) {
      pictureInput.value = "";
      pictureUpload.disabled = true;
      setPictureMessage("Choose an image smaller than 5 MB.", "error");
      return;
    }
    if (!["image/jpeg", "image/png", "image/webp"].includes(file.type)) {
      pictureInput.value = "";
      pictureUpload.disabled = true;
      setPictureMessage("Choose a JPG, PNG or WebP image.", "error");
      return;
    }
    if (previewObjectUrl) URL.revokeObjectURL(previewObjectUrl);
    previewObjectUrl = URL.createObjectURL(file);
    picturePreview.src = previewObjectUrl;
    const removeBtn = document.getElementById("removeProfilePicture");
    if (removeBtn) removeBtn.style.display = "inline-flex";
  });

  const removeBtn = document.getElementById("removeProfilePicture");
  if (removeBtn && picturePreview.src) {
    removeBtn.style.display = "inline-flex";
    removeBtn.addEventListener("click", () => {
      pictureInput.value = "";
      pictureUpload.disabled = true;
      previewObjectUrl = "";
      picturePreview.src = avatarUrl(user.name, "");
      removeBtn.style.display = "none";
      setPictureMessage("Profile picture removed.", "success");
    });
  }

  document.getElementById("profilePictureForm").addEventListener("submit", async (event) => {
    event.preventDefault();
    const file = pictureInput.files[0];
    if (!file) return;
    pictureUpload.disabled = true;
    pictureUpload.textContent = "Uploading…";
    setPictureMessage("");
    const formData = new FormData();
    formData.append("image", file);
    try {
      const response = await apiFetchWithLoading("/profile/picture/", {
        method: "POST",
        body: formData,
      }, "profile-picture");
      const data = await response.json().catch(() => ({}));
      if (!response.ok) {
        setPictureMessage(data.error || "Could not upload your profile picture.", "error");
        return;
      }
      SESSION = data;
      pictureInput.value = "";
      if (previewObjectUrl) URL.revokeObjectURL(previewObjectUrl);
      previewObjectUrl = "";
      picturePreview.src = avatarUrl(data.name, data.profile_picture);
      setPictureMessage("Profile picture updated.", "success");
      repaint();
    } catch (error) {
      console.warn("Could not upload profile picture.", error);
      setPictureMessage("Could not reach the server. Please try again.", "error");
    } finally {
      pictureUpload.disabled = !pictureInput.files.length;
      pictureUpload.textContent = "Upload photo";
    }
  });
  repaint();

  // Days left can change while this tab is open (a payment lands in another tab), so re-read it.
  try {
    const [billingRes, deviceRes, referralRes] = await Promise.all([
      apiFetch("/billing/me/"),
      apiFetch("/auth/devices/"),
      apiFetch("/referrals/"),
    ]);
    if (billingRes.ok) {
      const data = await billingRes.json();
      SESSION = { ...(SESSION || {}), access: data.access };
      renderPaymentHistory(data.payments || []);
      repaint();
    }
    if (deviceRes.ok) renderDevices(await deviceRes.json());
    if (referralRes.ok) renderReferral(await referralRes.json());
  } catch (error) {
    console.warn("Could not refresh account details.", error);
  }

  document.getElementById("profileForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const nameInput = document.getElementById("profileName");
    const emailInput = document.getElementById("profileEmail");
    const name = nameInput.value.trim();
    const email = emailInput.value.trim();
    if (!name || name.length > 150) {
      showMessage("profileMsg", "Enter a name no longer than 150 characters.", "error");
      nameInput.focus();
      return;
    }
    if (!validEmail(email) || email.length > 254) {
      showMessage("profileMsg", "Enter a valid email address, like you@example.com.", "error");
      emailInput.focus();
      return;
    }
    const res = await apiFetch("/profile/", {
      method: "POST",
      body: JSON.stringify({
        name,
        email,
        marketing_emails: document.getElementById("profileMarketing").checked,
      }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      showMessage("profileMsg", data.error || "Could not save your profile.", "error");
      return;
    }
    SESSION = data;
    showMessage("profileMsg", "Profile saved.", "success");
    repaint();
  });

  const deleteDialog = document.getElementById("deleteAccountDialog");
  const deleteForm = document.getElementById("deleteAccountForm");
  const deleteButton = document.getElementById("openDeleteAccount");
  const cancelDelete = document.getElementById("cancelDeleteAccount");
  if (deleteDialog && deleteForm && deleteButton && cancelDelete) {
    deleteButton.addEventListener("click", () => {
      deleteForm.reset();
      document.getElementById("deleteAccountMsg").textContent = "";
      deleteDialog.showModal();
    });
    cancelDelete.addEventListener("click", () => deleteDialog.close());
    deleteForm.addEventListener("submit", async (event) => {
      event.preventDefault();
      const confirmation = document.getElementById("deleteConfirmation").value;
      const acknowledge = document.getElementById("deleteAcknowledge").checked;
      if (confirmation !== "DELETE" || !acknowledge) {
        document.getElementById("deleteAccountMsg").textContent = "Type DELETE and confirm that you understand the consequences.";
        return;
      }
      const submit = deleteForm.querySelector('button[type="submit"]');
      submit.disabled = true;
      try {
        const res = await apiFetch("/legal/account/deletion/", {
          method: "POST",
          body: JSON.stringify({ confirmation, acknowledge }),
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) {
          document.getElementById("deleteAccountMsg").textContent = data.error || "Could not delete the account.";
          submit.disabled = false;
          return;
        }
        SESSION = null;
        location.replace("/login.html?deleted=1");
      } catch (error) {
        document.getElementById("deleteAccountMsg").textContent = "Could not reach the server. Please try again.";
        submit.disabled = false;
      }
    });
  }
}

const CYCLE_LABEL = {
  weekly: "per week",
  monthly: "per month",
  half_yearly: "for 6 months",
  yearly: "per year",
};

function planCard(plan, offer) {
  const featured = plan.cycle === "monthly";
  const discount = offer && offer.plan === plan.id ? offer : null;
  const price = discount ? discount.price : plan.price_usd;
  return `
    <div class="plan ${featured ? "featured" : ""}">
      ${discount ? `<span class="plan-offer">${discount.percent}% off first month</span>` : ""}
      <h3>${plan.name}</h3>
      <p class="muted">${plan.tagline || ""}</p>
      <div class="price">$${price.toFixed(2)}${
        discount ? `<span class="price-was">$${plan.price_usd.toFixed(2)}</span>` : ""
      }</div>
      <p class="muted plan-cycle">${CYCLE_LABEL[plan.cycle] || `every ${plan.duration_days} days`}</p>
      <ul>${(plan.perks || []).map((perk) => `<li>${perk}</li>`).join("")}</ul>
      <button type="button" class="btn ${featured ? "" : "dark"}" data-plan="${plan.id}">Choose ${plan.name}</button>
    </div>`;
}

async function startCheckout(code, btn) {
  if (!requireAuth()) return;
  const label = btn.textContent;
  btn.disabled = true;
  btn.textContent = "Opening Pesapal…";
  try {
    const consent = await openCheckoutLegal();
    if (!consent) {
      btn.disabled = false;
      btn.textContent = label;
      return;
    }
    const res = await apiFetch("/billing/checkout/", {
      method: "POST",
      body: JSON.stringify({ plan: code, ...consent }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || !data.redirect_url) {
      const unavailable = data.code === "payments_unavailable";
      showMessage(
        "plansMsg",
        unavailable
          ? "Pesapal payments are still being set up. Online payments will be enabled once our Pesapal account is approved."
          : data.error || "Could not start the payment. Please try again.",
        unavailable ? "notice" : "error",
      );
    } else {
      location.href = data.redirect_url;
      return;
    }
  } catch (error) {
    console.warn("Checkout failed.", error);
    showMessage("plansMsg", "Could not reach the payment server. Please try again.");
  }
  btn.disabled = false;
  btn.textContent = label;
}

function accessBannerMarkup() {
  const access = accessSummary();
  if (!getSession()) {
    return `
      <div class="info-box access-box">
        <i class="fas fa-info-circle"></i>
        <span><strong>You're browsing as a guest.</strong> Create an account to choose a plan and start watching.
          <a href="signup.html">Sign up</a></span>
      </div>`;
  }
  if (!access.active) {
    return `
      <div class="info-box access-box expired">
        <i class="fas fa-lock"></i>
        <span><strong>No active access.</strong> Pick a plan to start watching again.
          <a href="plans.html">See plans</a></span>
      </div>`;
  }
  if (access.unlimited) {
    return `
      <div class="info-box access-box">
        <i class="fas fa-check-circle"></i>
        <span><strong>${access.plan}</strong> — this account never expires, so plans are optional.</span>
      </div>`;
  }
  return `
    <div class="info-box access-box">
      <i class="fas fa-check-circle"></i>
      <span><strong>${access.label}</strong> on <strong>${access.plan}</strong> — active until ${access.until}.
        ${
          access.trial
            ? "Choose a plan to keep watching when the trial ends."
            : "Paying again adds time on top of what you have left."
        }
        <a href="plans.html">${access.trial ? "See plans" : "Renew or upgrade"}</a></span>
    </div>`;
}

async function renderPlans() {
  const grid = document.getElementById("plansGrid");
  if (!grid) return;
  const banner = document.getElementById("accessBanner");
  if (banner) banner.innerHTML = accessBannerMarkup();
  let plans = [];
  try {
    const res = await apiFetch("/billing/plans/");
    plans = res.ok ? await res.json() : [];
  } catch (error) {
    console.warn("Could not load plans.", error);
  }
  if (!plans.length) {
    grid.innerHTML = `<p class="muted">No plans are on sale yet. Run <code>python manage.py seed_plans</code> or add them in Django Admin.</p>`;
    return;
  }
  const offer = (getSession() || {}).invite_offer || null;
  const notice = document.getElementById("inviteOffer");
  if (notice) {
    notice.innerHTML = offer
      ? `<div class="info-box">
          <i class="fas fa-gift"></i>
          <span><strong>${offer.percent}% off your first month.</strong>
            Your invite discount is applied automatically on the ${escapeHtml(offer.plan_name)} plan.</span>
        </div>`
      : "";
  }
  grid.innerHTML = plans.map((plan) => planCard(plan, offer)).join("");
  grid.querySelectorAll("[data-plan]").forEach((btn) => {
    btn.addEventListener("click", () => startCheckout(btn.dataset.plan, btn));
  });
}

async function renderLandingPlans() {
  const grid = document.getElementById("landingPlans");
  if (!grid) return;
  let plans = [];
  try {
    const res = await apiFetch("/billing/plans/");
    plans = res.ok ? await res.json() : [];
  } catch (error) {
    console.warn("Could not load plans.", error);
  }
  if (!plans.length) {
    grid.innerHTML = `<p class="muted">Plans are being updated. <a class="landing-inline-link" href="signup.html">Create an account</a> and check back shortly.</p>`;
    return;
  }
  grid.innerHTML = plans
    .map((plan) => {
      const featured = plan.cycle === "monthly";
      const label = CYCLE_LABEL[plan.cycle] || `every ${plan.duration_days} days`;
      return `
        <div class="plan ${featured ? "featured" : ""}">
          <h3>${escapeHtml(plan.name)}</h3>
          <p class="muted">${escapeHtml(plan.tagline || "")}</p>
          <div class="price">$${plan.price_usd.toFixed(2)}</div>
          <p class="muted plan-cycle">${label}</p>
          <ul>${(plan.perks || []).map((perk) => `<li>${perk}</li>`).join("")}</ul>
          <a class="btn ${featured ? "" : "dark"}" href="signup.html">Get started</a>
        </div>`;
    })
    .join("");
}

// Gentle pointer parallax for the landing collage. Pointer devices only, and
// skipped entirely when the visitor prefers reduced motion.
function bindLandingArt() {
  const hero = document.querySelector(".landing-hero");
  const art = hero && hero.querySelector(".landing-hero-art");
  if (!art) return;
  if (!window.matchMedia("(hover: hover) and (pointer: fine)").matches) return;
  if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  hero.addEventListener("pointermove", (e) => {
    const box = hero.getBoundingClientRect();
    const x = (e.clientX - box.left) / box.width - 0.5;
    const y = (e.clientY - box.top) / box.height - 0.5;
    art.style.transform = `translate3d(${(x * 16).toFixed(1)}px, ${(y * 12).toFixed(1)}px, 0)`;
  });
  hero.addEventListener("pointerleave", () => {
    art.style.transform = "";
  });
}

function paymentPanel(icon, iconClass, title, body, actions) {
  return `
    <i class="fas ${icon} payment-icon ${iconClass}"></i>
    <h1 class="page-title">${title}</h1>
    <p class="page-sub">${body}</p>
    <div class="featured-actions">${actions}</div>`;
}

function bindRecheck(box) {
  const btn = document.getElementById("recheckBtn");
  if (btn) btn.addEventListener("click", () => location.reload());
}

async function renderPaymentReturn() {
  const box = document.getElementById("paymentResult");
  if (!box) return;
  if (!requireAuth()) return;
  const tracking = qs("OrderTrackingId") || qs("order_tracking_id");
  const reference = qs("MerchantReference") || qs("merchant_reference");
  if (!tracking && !reference) {
    box.innerHTML = paymentPanel(
      "fa-exclamation-triangle",
      "bad",
      "Nothing to confirm",
      "Pesapal did not send a payment reference back to this page.",
      `<a class="btn" href="plans.html">Back to plans</a>`,
    );
    return;
  }
  const params = new URLSearchParams();
  if (tracking) params.set("order_tracking_id", tracking);
  if (reference) params.set("merchant_reference", reference);
  let res;
  let data;
  try {
    res = await apiFetch(`/billing/verify/?${params}`);
    data = await res.json().catch(() => ({}));
  } catch (error) {
    console.warn("Could not verify the payment.", error);
    box.innerHTML = paymentPanel(
      "fa-exclamation-triangle",
      "bad",
      "Could not reach the server",
      "Please check again in a moment.",
      `<button type="button" class="btn" id="recheckBtn">Check again</button>`,
    );
    bindRecheck(box);
    return;
  }
  if (!res.ok) {
    box.innerHTML = paymentPanel(
      "fa-exclamation-triangle",
      "bad",
      "Could not confirm that payment",
      data.error || "Please check again in a moment.",
      `<button type="button" class="btn" id="recheckBtn">Check again</button>
       <a class="btn ghost" href="plans.html">Back to plans</a>`,
    );
    bindRecheck(box);
    return;
  }

  const payment = data.payment;
  SESSION = { ...(SESSION || {}), access: data.access };
  if (payment.status === "complete") {
    box.innerHTML = paymentPanel(
      "fa-check-circle",
      "ok",
      "Payment received",
      `${payment.plan_name} is active until ${new Date(data.access.expires_at).toLocaleDateString()}. Enjoy the show.`,
      `<a class="btn" href="index.html">Start watching</a>`,
    );
    return;
  }
  if (payment.status === "pending") {
    box.innerHTML = paymentPanel(
      "fa-clock",
      "",
      "Still processing",
      `Pesapal has not confirmed the ${payment.plan_name} payment yet. Approve any mobile-money prompt on your phone, then check again.`,
      `<button type="button" class="btn" id="recheckBtn">Check again</button>
       <a class="btn ghost" href="plans.html">Back to plans</a>`,
    );
    bindRecheck(box);
    return;
  }
  box.innerHTML = paymentPanel(
    payment.status === "reversed" ? "fa-undo" : "fa-times-circle",
    "bad",
    `Payment ${payment.status}`,
    `We could not confirm your ${payment.plan_name} payment. You can try again or pick another plan.`,
    `<a class="btn" href="plans.html">See plans</a>`,
  );
}

function bindAuthForms() {
  if (qs("deleted") === "1") {
    showMessage("authMsg", "Your account has been deleted and your sessions have ended.", "success");
  } else if (qs("verified") === "1") {
    showMessage(
      "authMsg",
      "Email verified. Log in to start watching — your free trial starts now.",
      "success",
    );
  } else if (qs("expired") === "1") {
    showMessage(
      "authMsg",
      "You were signed out after a period without activity. Log in to continue where you left off.",
      "notice",
    );
  } else if (qs("error") === "google") {
    showMessage(
      "authMsg",
      "Google sign-in could not be completed. Please try again or use your username or email and password.",
    );
  }
  const login = document.getElementById("loginForm");
  if (login) {
    const google = document.querySelector('.auth-card a.btn-google');
    const remember = document.getElementById("remember");
    const submitButton = login.querySelector('button[type="submit"]');
    let lockTimer = null;
    const formatRetry = (seconds) => `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
    if (google && remember) {
      const updateGoogleRemember = () => {
        const url = new URL(google.href, location.href);
        url.searchParams.set("remember", remember.checked ? "1" : "0");
        google.href = url.href;
      };
      remember.addEventListener("change", updateGoogleRemember);
      updateGoogleRemember();
    }
    login.addEventListener("submit", async (e) => {
      e.preventDefault();
      const identifierInput = document.getElementById("identifier");
      const passwordInput = document.getElementById("password");
      const identifier = identifierInput.value.trim();
      if (!identifier) {
        showMessage("authMsg", "Enter your username or email address.");
        identifierInput.focus();
        return;
      }
      if (identifier.length > 254) {
        showMessage("authMsg", "Enter a valid username or email address.");
        identifierInput.focus();
        return;
      }
      if (!passwordInput.value) {
        showMessage("authMsg", "Enter your password.");
        passwordInput.focus();
        return;
      }
      const res = await apiFetch("/auth/login/", {
        method: "POST",
        body: JSON.stringify({
          identifier,
          password: passwordInput.value,
          remember: document.getElementById("remember").checked,
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        if (res.status === 429 && data.code === "login_locked") {
          let retryAfter = Number(data.retry_after);
          if (!Number.isFinite(retryAfter) || retryAfter < 0) {
            const retryTime = new Date(data.locked_until).getTime();
            retryAfter = Number.isFinite(retryTime)
              ? Math.max(0, Math.ceil((retryTime - Date.now()) / 1000))
              : 0;
          }
          retryAfter = Math.max(0, Math.ceil(retryAfter));
          submitButton.disabled = true;
          clearInterval(lockTimer);
          const renderLock = () => {
            if (retryAfter <= 0) {
              clearInterval(lockTimer);
              lockTimer = null;
              submitButton.disabled = false;
              submitButton.textContent = "Log in";
              showMessage("authMsg", "You can try signing in again.", "notice");
              return;
            }
            const remaining = formatRetry(retryAfter);
            showMessage("authMsg", `Sign-in is temporarily locked. Try again in ${remaining} or reset your password.`);
            submitButton.textContent = `Locked · ${remaining}`;
            retryAfter -= 1;
          };
          renderLock();
          lockTimer = setInterval(renderLock, 1000);
          return;
        }
        if (res.status === 403 && data.needs_verification) {
          location.href = `verify-email.html?email=${encodeURIComponent(data.email || identifier)}`;
          return;
        }
        showMessage("authMsg", data.error || "Could not log you in.");
        return;
      }
      SESSION = data;
      if (data.legal?.pending_required?.length) {
        location.replace(`/legal/agreements/?next=${encodeURIComponent(safeNext())}`);
      } else {
        location.replace(safeNext());
      }
    });
  }

  const signup = document.getElementById("signupForm");
  if (signup) {
    const nameInput = document.getElementById("name");
    const refInput = document.getElementById("ref");
    const emailInput = document.getElementById("email");
    const passwordInput = document.getElementById("password");
    const confirmInput = document.getElementById("confirm");
    const emailHint = document.getElementById("emailHint");
    const sendButton = document.getElementById("signupSendCode");
    const codeInput = document.getElementById("signupVerifyCode");
    const codeStatus = document.getElementById("signupCodeStatus");
    const signupButton = document.getElementById("signupCreate");
    const baseHint = emailHint.textContent;
    const cooldownValue = Number(sendButton.dataset.cooldown);
    const cooldownSeconds = Number.isFinite(cooldownValue) && cooldownValue >= 0 ? cooldownValue : 60;

    let codeSent = false;
    let codeVerified = false;
    let codeLocked = false;
    let completed = false;
    let sending = false;
    let checkingCode = false;
    let submitting = false;
    let pendingEmail = "";
    let generation = 0;
    let cooldownUntil = 0;
    let cooldownTimer = null;
    let emailState = "idle";
    let emailTimer = null;
    let emailCheckSeq = 0;
    let lastCheckedEmail = "";
    let codeCheckTimer = null;
    let codeCheckSeq = 0;

    refInput.value = qs("ref") || "";
    const registrationAcceptance = () => {
      const agreements = {};
      signup.querySelectorAll('input[name^="agreement_"]').forEach((input) => {
        if (input.checked) agreements[input.name.slice("agreement_".length)] = input.value;
      });
      return {
        agreements,
        age_confirmed: document.getElementById("signup_age-policy")?.checked === true,
        marketing_emails: document.getElementById("signupMarketing")?.checked === true,
      };
    };
    const validateRegistrationConsent = () => {
      const unchecked = [...signup.querySelectorAll('input[name^="agreement_"]')].find((input) => !input.checked);
      if (unchecked) {
        showMessage("signupDetailsMsg", "Accept the required agreements and confirm your age before continuing.");
        unchecked.focus();
        return false;
      }
      return true;
    };

    const clearMessage = (id) => {
      const message = document.getElementById(id);
      message.textContent = "";
      message.style.display = "none";
    };
    const setCodeStatus = (state, text) => {
      codeStatus.hidden = !state;
      codeStatus.textContent = text;
      codeStatus.className = "code-status" + (state ? ` is-${state}` : "");
    };
    const syncSubmit = () => {
      signupButton.disabled = completed || submitting || checkingCode || !codeVerified;
      signupButton.textContent = submitting ? "Signing up…" : "Sign up";
    };
    const syncSend = () => {
      clearTimeout(cooldownTimer);
      cooldownTimer = null;
      const remaining = Math.max(0, Math.ceil((cooldownUntil - Date.now()) / 1000));
      sendButton.disabled = sending || codeLocked || !validEmail(emailInput.value.trim()) ||
        emailState === "checking" || emailState === "bad" || remaining > 0;
      sendButton.textContent = sending ? "Sending…" : remaining > 0
        ? `Resend in ${remaining}s`
        : codeSent ? "Resend code" : "Send verification code";
      if (remaining > 0) cooldownTimer = setTimeout(syncSend, 1000);
    };
    const syncButtons = () => {
      syncSend();
      syncSubmit();
    };
    const setEmailHint = (state, message) => {
      emailState = state;
      emailHint.textContent = message;
      emailHint.className = "form-hint" +
        (state === "bad" ? " is-error" : state === "ok" ? " is-ok" : "");
      syncSend();
    };
    const startCooldown = () => {
      cooldownUntil = Date.now() + cooldownSeconds * 1000;
      syncSend();
    };
    const resetCodeState = () => {
      generation += 1;
      codeCheckSeq += 1;
      clearTimeout(codeCheckTimer);
      codeCheckTimer = null;
      pendingEmail = "";
      codeSent = false;
      codeVerified = false;
      codeLocked = false;
      checkingCode = false;
      sending = false;
      submitting = false;
      emailInput.readOnly = false;
      codeInput.readOnly = false;
      codeInput.value = "";
      setCodeStatus("", "");
      clearMessage("signupCodeMsg");
      cooldownUntil = 0;
      clearTimeout(cooldownTimer);
      cooldownTimer = null;
      syncButtons();
    };
    const checkEmail = async (email) => {
      const seq = ++emailCheckSeq;
      try {
        const res = await apiFetch("/auth/email-check/", {
          method: "POST",
          body: JSON.stringify({ email }),
        });
        const data = await res.json().catch(() => ({}));
        if (seq !== emailCheckSeq || emailInput.value.trim() !== email) return;
        if (res.ok && data.ok) {
          lastCheckedEmail = email;
          setEmailHint("ok", "Address looks good.");
        } else if (res.status === 429) {
          setEmailHint("unknown", data.error || "Too many checks right now — try again in a moment.");
        } else {
          setEmailHint("bad", data.error || "That address can't receive email.");
        }
      } catch (error) {
        if (seq === emailCheckSeq && emailInput.value.trim() === email) {
          setEmailHint("unknown", "We couldn't check that address right now — you can still continue.");
        }
      }
    };
    const checkCode = async (code) => {
      const email = pendingEmail;
      if (!email) return;
      const seq = ++codeCheckSeq;
      checkingCode = true;
      setCodeStatus("checking", "Checking…");
      syncSubmit();
      try {
        const res = await apiFetch("/auth/verify-code/", {
          method: "POST",
          body: JSON.stringify({ email, code }),
        });
        const data = await res.json().catch(() => ({}));
        if (seq !== codeCheckSeq || email !== pendingEmail || codeInput.value.trim() !== code) return;
        if (!res.ok) {
          codeVerified = false;
          setCodeStatus("failed", "Failed");
          showMessage("signupCodeMsg", data.error || "Could not check that code. Try again.");
          return;
        }
        if (data.verified) {
          codeVerified = true;
          codeLocked = false;
          setCodeStatus("verified", "Verified");
          clearMessage("signupCodeMsg");
        } else {
          codeVerified = false;
          codeLocked = Boolean(data.locked);
          setCodeStatus("failed", "Failed");
          showMessage("signupCodeMsg", data.error || "That code is invalid or expired.");
        }
      } catch (error) {
        if (seq === codeCheckSeq) {
          codeVerified = false;
          setCodeStatus("failed", "Failed");
          showMessage("signupCodeMsg", "Could not reach the server. Please try again.");
        }
      } finally {
        if (seq === codeCheckSeq) {
          checkingCode = false;
          syncButtons();
        }
      }
    };

    emailInput.addEventListener("input", () => {
      clearMessage("authMsg");
      lastCheckedEmail = "";
      emailCheckSeq += 1;
      clearTimeout(emailTimer);
      const email = emailInput.value.trim();
      if (codeSent && email !== pendingEmail) resetCodeState();
      if (!email) {
        setEmailHint("idle", baseHint);
        return;
      }
      if (!validEmail(email)) {
        setEmailHint("bad", "Enter a valid email address, like you@example.com.");
        return;
      }
      setEmailHint("checking", "Checking that address…");
      emailTimer = setTimeout(() => checkEmail(email), 500);
    });
    emailInput.addEventListener("blur", () => {
      clearTimeout(emailTimer);
      const email = emailInput.value.trim();
      if (validEmail(email) && lastCheckedEmail !== email && emailState === "checking") {
        checkEmail(email);
      }
    });
    codeInput.addEventListener("input", () => {
      const code = codeInput.value.trim();
      codeCheckSeq += 1;
      clearTimeout(codeCheckTimer);
      codeCheckTimer = null;
      codeVerified = false;
      setCodeStatus("", "");
      clearMessage("signupCodeMsg");
      syncSubmit();
      if (codeSent && pendingEmail && emailInput.value.trim() === pendingEmail && /^\d{6}$/.test(code)) {
        codeCheckTimer = setTimeout(() => checkCode(code), 350);
      }
    });

    sendButton.addEventListener("click", async () => {
      const email = emailInput.value.trim();
      if (sending || codeLocked) return;
      if (codeSent && Date.now() < cooldownUntil) return;
      if (!validateRegistrationConsent()) return;
      if (!validEmail(email)) {
        showMessage("authMsg", "Enter a valid email address, like you@example.com.");
        emailInput.focus();
        return;
      }
      if (emailState === "bad") {
        showMessage("authMsg", emailHint.textContent || "Fix the email address first.");
        emailInput.focus();
        return;
      }
      if (emailState === "checking") {
        showMessage("authMsg", "Still checking that address — give it a moment.", "notice");
        return;
      }
      const current = generation;
      const resending = codeSent && pendingEmail === email;
      sending = true;
      clearMessage("authMsg");
      clearMessage("signupCodeMsg");
      syncSend();
      try {
        const res = await apiFetch("/auth/signup/", {
          method: "POST",
          body: JSON.stringify({ email, ...registrationAcceptance() }),
        });
        const data = await res.json().catch(() => ({}));
        if (current !== generation) return;
        if (res.status !== 202) {
          if (res.status === 400 && data.error) setEmailHint("bad", data.error);
          showMessage("authMsg", data.error || "Could not send a verification code. Please try again.");
          return;
        }
        pendingEmail = email;
        codeSent = true;
        codeVerified = false;
        codeLocked = false;
        codeInput.value = "";
        setCodeStatus("", "");
        clearMessage("signupCodeMsg");
        startCooldown();
        syncButtons();
        showMessage(
          "authMsg",
          resending ? "A new code is on its way. Enter it above." : "Code sent. Check your inbox and spam folder.",
          "notice",
        );
        codeInput.focus();
      } catch (error) {
        if (current === generation) {
          showMessage("authMsg", "Could not reach the server. Please try again.");
        }
      } finally {
        if (current === generation) {
          sending = false;
          syncButtons();
        }
      }
    });

    signup.addEventListener("submit", async (e) => {
      e.preventDefault();
      if (completed || submitting) return;
      if (!validateRegistrationConsent()) return;
      const email = emailInput.value.trim();
      const code = codeInput.value.trim();
      if (!codeSent || pendingEmail !== email) {
        showMessage("authMsg", "Send the verification code first.");
        sendButton.focus();
        return;
      }
      if (!/^\d{6}$/.test(code)) {
        showMessage("signupCodeMsg", "Enter the 6-digit code from the email.");
        codeInput.focus();
        return;
      }
      if (checkingCode) {
        showMessage("signupCodeMsg", "Still checking that code — give it a moment.", "notice");
        return;
      }
      if (!codeVerified) {
        showMessage("signupCodeMsg", "Verify the code before signing up.");
        checkCode(code);
        return;
      }
      const name = nameInput.value.trim();
      const password = passwordInput.value;
      if (!name) {
        showMessage("signupDetailsMsg", "Enter your full name.");
        nameInput.focus();
        return;
      }
      if (name.length > 150) {
        showMessage("signupDetailsMsg", "Name must be 150 characters or fewer.");
        nameInput.focus();
        return;
      }
      if (refInput.value.trim().length > 16) {
        showMessage("signupDetailsMsg", "Invite codes must be 16 characters or fewer.");
        refInput.focus();
        return;
      }
      if (password.length < 6) {
        showMessage("signupDetailsMsg", "Password must be at least 6 characters.");
        passwordInput.focus();
        return;
      }
      if (password !== confirmInput.value) {
        showMessage("signupDetailsMsg", "Passwords do not match.");
        confirmInput.focus();
        return;
      }
      const current = generation;
      submitting = true;
      emailInput.readOnly = true;
      codeInput.readOnly = true;
      clearMessage("signupDetailsMsg");
      clearMessage("authMsg");
      syncSubmit();
      try {
        const res = await apiFetch("/auth/verify-email/", {
          method: "POST",
          body: JSON.stringify({
            email: pendingEmail,
            code,
            name,
            password,
            ref: refInput.value.trim(),
            ...registrationAcceptance(),
          }),
        });
        const data = await res.json().catch(() => ({}));
        if (current !== generation) return;
        if (!res.ok) {
          const message = data.error || "Could not verify that code. Try again.";
          if (/code/i.test(message)) {
            codeVerified = false;
            setCodeStatus("failed", "Failed");
            showMessage("signupCodeMsg", message);
          } else {
            showMessage("signupDetailsMsg", message);
          }
          return;
        }
        completed = true;
        passwordInput.value = "";
        confirmInput.value = "";
        showMessage("signupCodeMsg", "Email verified. Taking you to log in…", "success");
        syncSubmit();
        setTimeout(() => location.replace("login.html?verified=1"), 900);
      } catch (error) {
        if (current === generation) {
          showMessage("signupCodeMsg", "Could not reach the server. Please try again.");
        }
      } finally {
        if (current === generation) {
          submitting = false;
          if (!completed) {
            emailInput.readOnly = false;
            codeInput.readOnly = false;
          }
          syncSubmit();
        }
      }
    });

    syncButtons();
  }

  const verifyForm = document.getElementById("verifyForm");
  if (verifyForm) {
    const emailInput = document.getElementById("verifyEmail");
    const codeInput = document.getElementById("verifyCode");
    const label = document.getElementById("verifyEmailLabel");
    const preset = qs("email");
    if (preset) emailInput.value = preset;
    const syncEmail = () => {
      label.textContent = emailInput.value.trim() || "your address";
    };
    syncEmail();
    emailInput.addEventListener("input", syncEmail);

    verifyForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const email = emailInput.value.trim();
      const code = codeInput.value.trim();
      if (!validEmail(email)) {
        showMessage("verifyMsg", "Enter a valid email address, like you@example.com.");
        emailInput.focus();
        return;
      }
      if (!/^\d{6}$/.test(code)) {
        showMessage("verifyMsg", "Enter the 6-digit code from the email.");
        codeInput.focus();
        return;
      }
      const res = await apiFetch("/auth/verify-email/", {
        method: "POST",
        body: JSON.stringify({ email, code }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        showMessage("verifyMsg", data.error || "Could not verify that code. Try again.");
        return;
      }
      SESSION = null;
      showMessage("verifyMsg", "Email verified. Taking you to log in…", "success");
      setTimeout(() => location.replace("login.html?verified=1"), 900);
    });

    const resend = document.getElementById("resendCode");
    if (resend) {
      let remaining = 0;
      const updateResend = () => {
        if (remaining <= 0) {
          resend.disabled = false;
          resend.textContent = "Resend code";
          return;
        }
        resend.disabled = true;
        resend.textContent = `Resend in ${remaining}s`;
        remaining -= 1;
        setTimeout(updateResend, 1000);
      };
      resend.addEventListener("click", async () => {
        const email = emailInput.value.trim();
        if (!validEmail(email)) {
          showMessage("verifyMsg", "Enter a valid email address first.");
          emailInput.focus();
          return;
        }
        const res = await apiFetch("/auth/verify-email/resend/", {
          method: "POST",
          body: JSON.stringify({ email }),
        });
        const data = await res.json().catch(() => ({}));
        showMessage(
          "verifyMsg",
          data.message || "If that address still needs verification, a new code is on its way.",
          res.ok ? "notice" : "error",
        );
        if (res.ok) {
          remaining = Number(resend.dataset.cooldown || 60);
          updateResend();
        }
      });
    }
  }

  const forgot = document.getElementById("forgotForm");
  if (forgot) {
    forgot.addEventListener("submit", async (e) => {
      e.preventDefault();
      const emailInput = document.getElementById("email");
      const email = emailInput.value.trim();
      if (!validEmail(email) || email.length > 254) {
        showMessage("authMsg", "Enter a valid email address, like you@example.com.", "error");
        emailInput.focus();
        return;
      }
      const res = await apiFetch("/auth/password-reset/", {
        method: "POST",
        body: JSON.stringify({ email }),
      });
      if (!res.ok) {
        const data = await res.json().catch(() => ({}));
        showMessage("authMsg", data.error || "Could not send the reset link.");
        return;
      }
      showMessage(
        "authMsg",
        "If that email has an account, a reset link is on its way. Check your inbox.",
        "success",
      );
    });
  }

  const reset = document.getElementById("resetPasswordForm");
  if (reset) {
    reset.addEventListener("submit", async (e) => {
      e.preventDefault();
      const password = document.getElementById("password").value;
      const confirm = document.getElementById("confirm").value;
      const uid = qs("uid");
      const token = qs("token");
      if (!uid || !token) {
        showMessage("authMsg", "This reset link is missing its token. Request a new one.");
        return;
      }
      if (password.length < 6) {
        showMessage("authMsg", "Password must be at least 6 characters.");
        return;
      }
      if (password !== confirm) {
        showMessage("authMsg", "Passwords do not match.");
        return;
      }
      const res = await apiFetch("/auth/password-reset-confirm/", {
        method: "POST",
        body: JSON.stringify({ uid, token, password }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        showMessage("authMsg", data.error || "Could not reset your password.");
        return;
      }
      showMessage("authMsg", "Password updated. Taking you to log in…", "success");
      setTimeout(() => {
        location.href = "login.html";
      }, 1200);
    });
  }

  const contact = document.getElementById("contactForm");
  if (contact) {
    contact.addEventListener("submit", (e) => {
      e.preventDefault();
      showMessage("contactMsg", "Thanks. The Fena Tulabe team would reply from this form in a live site.", "success");
      contact.reset();
    });
  }
}

function boot() {
  const page = document.body.dataset.page || "home";
  const isAuth = document.body.classList.contains("auth-body");
  // A signed-in visitor should never see the auth screens (or their own details on them).
  if ((page === "login" || page === "signup" || page === "verify-email") && getSession()) {
    location.replace("index.html");
    return;
  }
  document.title = document.title.includes("Fena Tulabe") ? document.title : `${document.title} | Fena Tulabe`;
  const nav = document.getElementById("chrome-nav");
  if (nav) nav.innerHTML = renderNavbar(page);
  if (!isAuth) {
    const side = document.getElementById("chrome-side");
    const footer = document.getElementById("chrome-footer");
    const bottomNav = document.getElementById("chrome-bottomnav");
    // The left sidebar is only for signed-in users; without it the content and
    // footer must span the page instead of leaving an empty strip on the left.
    const hasSidebar = Boolean(side && getSession());
    if (side) side.innerHTML = hasSidebar ? renderSidebar(page) : "";
    document.body.classList.toggle("no-sidebar", !hasSidebar);
    const hasBottomNav = Boolean(bottomNav && getSession());
    if (bottomNav) bottomNav.innerHTML = hasBottomNav ? renderBottomNav(page) : "";
    document.body.classList.toggle("has-bottomnav", hasBottomNav);
    if (footer) footer.innerHTML = renderFooter();
  }
  bindChrome();
  bindAuthForms();
  bindCardSaves();
  updateWatchlistCount();

  if (page === "home") renderHome();
  if (page === "landing") {
    renderLandingPlans();
    bindLandingArt();
  }
  if (page === "movies") {
    const tag = qs("tag");
    const base = tag ? moviesByTag(tag) : moviesByType("movie");
    if (tag === "new") {
      const heading = document.getElementById("moviesTitle");
      const sub = document.getElementById("moviesSub");
      if (heading) heading.textContent = "New releases";
      if (sub) sub.textContent = "The newest additions to Fena Tulabe.";
    }
    renderCatalog(base);
    bindFilters(base);
  }
  if (page === "series") {
    renderCatalog(moviesByType("series"));
    bindFilters(moviesByType("series"));
  }
  if (page === "popular") renderCatalog(moviesByTag("popular"));
  if (page === "trends") renderCatalog(moviesByTag("trends"));
  if (page === "details") renderDetails();
  if (page === "watch") renderWatch();
  if (page === "search") renderSearch();
  if (page === "watchlist") renderWatchlist();
  if (page === "vjs") renderVjs();
  if (page === "vj") renderVj();
  if (page === "become-a-vj") renderBecomeVj();
  if (page === "profile") renderProfile();
  if (page === "plans") renderPlans();
  if (page === "payment-return") renderPaymentReturn();
  bindCarousels();
}

// Back/forward can restore a pre-login page from cache; force a fresh session read.
window.addEventListener("pageshow", (event) => {
  if (event.persisted) location.reload();
});

// Pages whose renderers read the catalogue from MOVIES. Everything else
// (landing, auth, plans, profile) skips that request entirely.
const PAGES_WITH_MOVIES = new Set(["home", "movies", "series", "popular", "trends", "search", "details", "watch"]);

document.addEventListener("DOMContentLoaded", async () => {
  const page = document.body.dataset.page || "home";
  await Promise.all([
    PAGES_WITH_MOVIES.has(page) ? fetchMovies(readPageParam()) : Promise.resolve(),
    fetchSession(),
  ]);
  if (SESSION?.legal?.pending_required?.length && !location.pathname.startsWith("/legal/")) {
    const next = `${location.pathname}${location.search}${location.hash}`;
    location.replace(`/legal/agreements/?next=${encodeURIComponent(next)}`);
    return;
  }
  await fetchWatchlist();
  boot();
});
