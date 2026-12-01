// Shared helpers. Text is always set with textContent so file contents are never parsed as HTML.
function el(tag, cls, text) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text !== undefined) n.textContent = text;
  return n;
}

function duration(min) {
  const h = Math.floor(min / 60), m = min % 60;
  if (h && m) return min + " minutes (" + h + " h " + m + " min)";
  if (h) return min + " minutes (" + h + " h)";
  return min + " minutes";
}

function detailList(pairs) {
  const dl = el("dl", "dl");
  pairs.forEach(function (p) {
    dl.appendChild(el("dt", null, p[0]));
    dl.appendChild(el("dd", null, p[1]));
  });
  return dl;
}

// pairs: [label, value] or [label, value, tone] where tone is ok | warn | bad | mute
function statTiles(pairs) {
  const stats = el("div", "kpi-grid");
  pairs.forEach(function (p) {
    const d = el("div", "kpi" + (p[2] ? " " + p[2] : ""));
    d.appendChild(el("b", null, String(p[1])));
    d.appendChild(el("span", null, p[0]));
    stats.appendChild(d);
  });
  return stats;
}

// Static, trusted icon paths (never built from user data).
const ICON_PATHS = {
  calendar: '<rect x="3" y="5" width="18" height="16" rx="3"/><path d="M8 3v4M16 3v4M3 10h18"/>',
  mail: '<rect x="3" y="5" width="18" height="14" rx="3"/><path d="m3 8 9 6 9-6"/>',
  clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
  chat: '<path d="M21 12a8 8 0 0 1-11.6 7.1L4 20l1-4.6A8 8 0 1 1 21 12z"/>',
  chart: '<path d="M4 20V10m6 10V4m6 16v-7m4 7H2"/>',
  file: '<path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8zM14 3v5h5M9 13h6M9 17h4"/>',
  users: '<circle cx="9" cy="8" r="3.5"/><path d="M2.5 20a6.5 6.5 0 0 1 13 0M16 4.5a3.5 3.5 0 0 1 0 7M18 14a6 6 0 0 1 3.5 6"/>',
  flask: '<path d="M9 3h6M10 3v6l-5.5 9.5A2 2 0 0 0 6.2 21h11.6a2 2 0 0 0 1.7-2.5L14 9V3"/>',
  alert: '<path d="M12 4 2.5 20h19zM12 10v4m0 3h.01"/>',
  check: '<path d="m5 12 4.5 4.5L19 7"/>',
  send: '<path d="m21 3-9.5 18-2.5-7.5L1.5 11zM9 13.5 21 3"/>',
};

function icon(name) {
  const s = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  s.setAttribute("viewBox", "0 0 24 24");
  s.setAttribute("aria-hidden", "true");
  s.innerHTML = ICON_PATHS[name] || ""; // constant strings above only
  return s;
}

function cardHead(title, sub, iconName, right) {
  const head = el("div", "card-head");
  const left = el("div");
  const t = el("h2", "card-title");
  if (iconName) {
    const i = el("span", "ico");
    i.appendChild(icon(iconName));
    t.appendChild(i);
  }
  t.appendChild(el("span", null, title));
  left.appendChild(t);
  if (sub) left.appendChild(el("p", "card-sub", sub));
  head.appendChild(left);
  if (right) head.appendChild(right);
  return head;
}

function chip(text, tone) {
  return el("span", "chip" + (tone ? " " + tone : ""), text);
}

function notice(cls, text) {
  const map = { good: "good", warn: "warn", muted: "muted", caution: "caution" };
  return el("p", "notice " + (map[cls] || ""), text);
}

function errorCard(data, heading) {
  const card = el("section", "card bad");
  card.appendChild(cardHead("✗ " + heading, data.filename || null, "alert"));
  const ul = el("ul");
  ul.style.margin = "0";
  ul.style.paddingLeft = "20px";
  data.errors.forEach(function (e) { ul.appendChild(el("li", null, e)); });
  card.appendChild(ul);
  return card;
}

// Marks the environment in the sidebar card (simulated vs real email).
function setEnvMode(mode) {
  const c = document.getElementById("env-card");
  if (!c) return;
  const live = mode && mode !== "simulated";
  c.classList.toggle("live", !!live);
  const text = c.querySelector(".env-text");
  text.replaceChildren(el("strong", null, live ? "Real email ON" : "Simulated email"),
    el("span", null, live ? mode.toUpperCase() : "No real emails sent"));
}

// Mobile drawer + keep nav highlight in sync with the section being read.
(function () {
  const btn = document.getElementById("menu-btn");
  const back = document.getElementById("backdrop");
  function set(open) {
    document.body.classList.toggle("menu-open", open);
    if (btn) btn.setAttribute("aria-expanded", open ? "true" : "false");
  }
  if (btn) btn.addEventListener("click", function () { set(!document.body.classList.contains("menu-open")); });
  if (back) back.addEventListener("click", function () { set(false); });
  document.addEventListener("keydown", function (e) { if (e.key === "Escape") set(false); });
  document.querySelectorAll(".nav a").forEach(function (a) {
    a.addEventListener("click", function () {
      set(false);
      if (a.getAttribute("href") && a.getAttribute("href").charAt(0) === "#") {
        document.querySelectorAll(".nav a").forEach(function (x) { x.classList.remove("active"); });
        a.classList.add("active");
      }
    });
  });
})();
