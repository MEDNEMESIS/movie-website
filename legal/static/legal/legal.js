const LEGAL_COOKIE_NAME = "fena_cookie_consent";

function legalCookieValue() {
  const match = document.cookie.match(new RegExp(`(?:^|;\\s*)${LEGAL_COOKIE_NAME}=([^;]*)`));
  if (!match) return null;
  try {
    return JSON.parse(decodeURIComponent(match[1]));
  } catch (error) {
    return null;
  }
}

function legalRequest(path, options = {}) {
  return fetch(`/api/legal/${path}`, {
    credentials: "same-origin",
    ...options,
    headers: {
      "Content-Type": "application/json",
      "X-CSRFToken": typeof csrfToken === "function" ? csrfToken() : "",
      ...(options.headers || {}),
    },
  });
}

function removeCookieBanner() {
  document.getElementById("cookieBanner")?.remove();
}

function showCookieBanner() {
  if (document.getElementById("cookieBanner") || legalCookieValue()) return;
  const banner = document.createElement("section");
  banner.id = "cookieBanner";
  banner.className = "cookie-banner";
  banner.setAttribute("aria-label", "Cookie choices");
  banner.innerHTML = `
    <p>We use essential cookies for sign-in, security and checkout. Optional analytics and marketing cookies stay off unless you allow them. <a href="/legal/cookies/">Cookie Policy</a></p>
    <div class="cookie-banner-actions">
      <button class="btn dark btn-sm" type="button" data-cookie-choice="reject">Reject optional</button>
      <button class="btn ghost btn-sm" type="button" data-cookie-choice="custom">Customise</button>
      <button class="btn btn-sm" type="button" data-cookie-choice="accept">Allow optional</button>
    </div>`;
  document.body.appendChild(banner);
  banner.querySelectorAll("[data-cookie-choice]").forEach((button) => {
    button.addEventListener("click", async () => {
      const choice = button.dataset.cookieChoice;
      if (choice === "custom") {
        openCookieSettings();
        return;
      }
      button.disabled = true;
      const ok = await saveCookiePreferences({ analytics: choice === "accept", marketing: choice === "accept" });
      if (!ok) button.disabled = false;
    });
  });
}

async function saveCookiePreferences(values) {
  try {
    const response = await legalRequest("cookies/", {
      method: "POST",
      body: JSON.stringify(values),
    });
    if (!response.ok) return false;
    removeCookieBanner();
    document.getElementById("cookieSettingsDialog")?.remove();
    window.dispatchEvent(new CustomEvent("fena:cookiechange", { detail: values }));
    return true;
  } catch (error) {
    return false;
  }
}

async function openCookieSettings() {
  document.getElementById("cookieSettingsDialog")?.remove();
  let preferences = legalCookieValue() || { analytics: false, marketing: false };
  try {
    const response = await legalRequest("cookies/");
    if (response.ok) {
      const payload = await response.json();
      preferences = payload.preferences || payload;
    }
  } catch (error) {
    // The locally stored choice remains usable if the status request fails.
  }
  const dialog = document.createElement("dialog");
  dialog.id = "cookieSettingsDialog";
  dialog.className = "cookie-dialog";
  dialog.innerHTML = `
    <form method="dialog">
      <h2>Cookie settings</h2>
      <p class="muted">Essential cookies are always on because they keep your account secure and core features working. Optional categories are your choice.</p>
      <label class="cookie-option essential">
        <span><strong>Essential</strong><p>Sign-in, CSRF protection, security, remembered sessions and this consent record.</p></span>
        <input type="checkbox" checked disabled>
      </label>
      <label class="cookie-option">
        <span><strong>Analytics</strong><p>Allow optional product analytics if and when they are enabled.</p></span>
        <input id="cookieAnalytics" type="checkbox" ${preferences.analytics ? "checked" : ""}>
      </label>
      <label class="cookie-option">
        <span><strong>Marketing</strong><p>Allow optional marketing technologies. This does not subscribe you to emails.</p></span>
        <input id="cookieMarketing" type="checkbox" ${preferences.marketing ? "checked" : ""}>
      </label>
      <div class="cookie-actions">
        <button class="btn dark" type="button" data-cookie-close>Cancel</button>
        <button class="btn" type="submit">Save choices</button>
      </div>
    </form>`;
  document.body.appendChild(dialog);
  const form = dialog.querySelector("form");
  dialog.querySelector("[data-cookie-close]").addEventListener("click", () => dialog.close());
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = form.querySelector('button[type="submit"]');
    button.disabled = true;
    const ok = await saveCookiePreferences({
      analytics: dialog.querySelector("#cookieAnalytics").checked,
      marketing: dialog.querySelector("#cookieMarketing").checked,
    });
    if (!ok) {
      button.disabled = false;
      dialog.close();
      showCookieBanner();
    }
  });
  dialog.addEventListener("cancel", () => dialog.remove());
  dialog.showModal();
}

function checkoutDocuments() {
  const node = document.getElementById("checkoutLegalData");
  if (!node) return [];
  try {
    return JSON.parse(node.textContent);
  } catch (error) {
    return [];
  }
}

async function openCheckoutLegal() {
  const documents = checkoutDocuments();
  const agreements = Object.fromEntries(documents.map((document) => [document.code, document.version]));
  const pendingCodes = new Set((SESSION?.legal?.pending_checkout || []).map((document) => document.code));
  const pending = documents.filter((document) => pendingCodes.has(document.code));
  if (!pending.length) return { agreements, age_confirmed: true };

  return new Promise((resolve) => {
    const dialog = document.createElement("dialog");
    dialog.className = "checkout-legal-dialog";
    dialog.innerHTML = `
      <form method="dialog">
        <h2>Review before payment</h2>
        <p class="muted">Your payment authorisation covers the selected plan and fixed term. These plans do not auto-renew.</p>
        <div class="checkout-legal-list">
          ${pending.map((document) => `<a href="${escapeHtml(document.url)}" target="_blank" rel="noopener"><span>${escapeHtml(document.name)} · v${escapeHtml(document.version)}</span><i class="fas fa-external-link-alt"></i></a>`).join("")}
        </div>
        <label class="legal-checkbox" for="checkoutAccept">
          <input id="checkoutAccept" type="checkbox" required>
          <span>I have read and accept the current agreements linked above.</span>
        </label>
        <label class="legal-checkbox" for="checkoutAge">
          <input id="checkoutAge" type="checkbox" required>
          <span>I confirm that I am at least 18 years old.</span>
        </label>
        <div class="checkout-actions">
          <button class="btn dark" type="button" data-checkout-cancel>Cancel</button>
          <button class="btn" type="submit">Continue to Pesapal</button>
        </div>
      </form>`;
    document.body.appendChild(dialog);
    const form = dialog.querySelector("form");
    const finish = (value) => {
      dialog.removeEventListener("cancel", onCancel);
      dialog.remove();
      resolve(value);
    };
    const onCancel = () => finish(null);
    dialog.querySelector("[data-checkout-cancel]").addEventListener("click", () => finish(null));
    dialog.addEventListener("cancel", onCancel);
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      if (!form.reportValidity()) return;
      finish({
        agreements,
        age_confirmed: dialog.querySelector("#checkoutAge").checked,
      });
    });
    dialog.showModal();
  });
}

function initLegalDirectory() {
  const search = document.getElementById("legalSearch");
  const cards = [...document.querySelectorAll("[data-legal-card]")];
  const filters = [...document.querySelectorAll("[data-legal-filter]")];
  const status = document.getElementById("legalResultsStatus");
  const empty = document.getElementById("legalEmptyState");
  if (!search || !cards.length) return;
  let category = "all";

  const applyFilters = () => {
    const term = search.value.trim().toLowerCase();
    let visible = 0;
    cards.forEach((card) => {
      const matchesCategory = category === "all" || card.dataset.category === category;
      const matchesSearch = !term || card.dataset.search.includes(term);
      const show = matchesCategory && matchesSearch;
      card.hidden = !show;
      if (show) visible += 1;
    });
    if (status) {
      status.textContent = visible === cards.length && !term && category === "all"
        ? `Showing all ${cards.length} policies`
        : `Showing ${visible} of ${cards.length} policies`;
    }
    if (empty) empty.hidden = visible !== 0;
  };

  search.addEventListener("input", applyFilters);
  filters.forEach((button) => {
    button.addEventListener("click", () => {
      category = button.dataset.legalFilter;
      filters.forEach((filter) => {
        const active = filter === button;
        filter.classList.toggle("is-active", active);
        filter.setAttribute("aria-pressed", String(active));
      });
      applyFilters();
    });
  });
  document.querySelector("[data-legal-reset]")?.addEventListener("click", () => {
    search.value = "";
    filters[0]?.click();
    search.focus();
  });
}

function initLegalReadingTools() {
  const article = document.getElementById("legalArticle");
  const toc = document.getElementById("legalToc");
  if (!article || !toc) return;
  const headings = [...article.querySelectorAll(".legal-prose h2")];
  const slugCounts = new Map();
  const links = headings.map((heading) => {
    const base = heading.textContent.trim().toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "") || "section";
    const count = (slugCounts.get(base) || 0) + 1;
    slugCounts.set(base, count);
    heading.id = count === 1 ? base : `${base}-${count}`;
    const link = document.createElement("a");
    link.href = `${location.pathname}${location.search}#${heading.id}`;
    link.textContent = heading.textContent;
    toc.appendChild(link);
    return link;
  });
  toc.closest(".legal-toc-card")?.toggleAttribute("hidden", headings.length < 2);

  const progress = document.createElement("div");
  progress.className = "legal-reading-progress";
  progress.setAttribute("aria-hidden", "true");
  const bar = document.createElement("span");
  progress.appendChild(bar);
  document.body.appendChild(progress);
  let scheduled = false;

  const update = () => {
    scheduled = false;
    const top = article.getBoundingClientRect().top + window.scrollY;
    const distance = Math.max(1, article.offsetHeight - window.innerHeight);
    const amount = Math.min(1, Math.max(0, (window.scrollY - top + 120) / distance));
    bar.style.width = `${amount * 100}%`;
    let activeIndex = 0;
    headings.forEach((heading, index) => {
      if (heading.getBoundingClientRect().top <= 150) activeIndex = index;
    });
    links.forEach((link, index) => link.classList.toggle("is-active", index === activeIndex));
  };
  const scheduleUpdate = () => {
    if (scheduled) return;
    scheduled = true;
    window.requestAnimationFrame(update);
  };
  window.addEventListener("scroll", scheduleUpdate, { passive: true });
  window.addEventListener("resize", scheduleUpdate);
  update();
}

document.addEventListener("DOMContentLoaded", () => {
  initLegalDirectory();
  initLegalReadingTools();
  showCookieBanner();
  document.addEventListener("click", (event) => {
    if (event.target.closest("[data-cookie-settings]")) openCookieSettings();
    if (event.target.closest("[data-print-legal]")) window.print();
  });
});
