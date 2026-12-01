(function () {
  const form = document.getElementById("form");
  const fileInput = document.getElementById("file");
  const button = document.getElementById("submit");
  const out = document.getElementById("result");
  const eventsBox = document.getElementById("events");
  const drop = document.getElementById("drop");
  const fileName = document.getElementById("file-name");

  function formData() {
    const fd = new FormData();
    if (fileInput.files[0]) fd.append("roster", fileInput.files[0]);
    return fd;
  }

  function showFileName() {
    const f = fileInput.files[0];
    fileName.hidden = !f;
    fileName.textContent = f ? f.name : "";
    out.replaceChildren(); // a new file invalidates any earlier result
  }
  fileInput.addEventListener("change", showFileName);
  ["dragenter", "dragover"].forEach(function (t) {
    drop.addEventListener(t, function (e) { e.preventDefault(); drop.classList.add("over"); });
  });
  ["dragleave", "drop"].forEach(function (t) {
    drop.addEventListener(t, function (e) { e.preventDefault(); drop.classList.remove("over"); });
  });
  drop.addEventListener("drop", function (e) {
    if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length) {
      fileInput.files = e.dataTransfer.files;
      showFileName();
    }
  });

  function validCard(data) {
    const s = data.summary;
    const card = el("section", "card good");
    card.appendChild(cardHead("✓ File is valid", data.filename, "check"));
    card.appendChild(statTiles([["Total guests", s.total_guests], ["VIPs", s.vip_count, "warn"], ["Non-VIPs", s.non_vip_count],
      ["Venue capacity", s.venue_capacity, "ok"]]));
    card.appendChild(el("h3", null, "Event summary"));
    card.appendChild(detailList([
      ["Event name", s.event_name],
      ["Event ID", s.event_id],
      ["Host email", s.host_email],
      ["Venue capacity", String(s.venue_capacity)],
      ["RSVP window", duration(s.rsvp_window_minutes)],
      ["Reminder interval", duration(s.reminder_gap_minutes)],
    ]));
    const actions = el("div", "actions");
    const create = el("button", "btn", "Create event");
    create.type = "button";
    create.addEventListener("click", function () { createEvent(create); });
    actions.appendChild(create);
    actions.appendChild(el("span", "muted small", "Saves this event and its guests (status PENDING). No emails are sent."));
    card.appendChild(actions);
    return card;
  }

  async function createEvent(btn) {
    btn.disabled = true;
    btn.textContent = "Saving…";
    try {
      const res = await fetch("/api/events", { method: "POST", body: formData() });
      const data = await res.json();
      if (res.status === 201) {
        window.location.href = "/event?id=" + encodeURIComponent(data.summary.event_id);
        return;
      }
      out.replaceChildren(errorCard(data, data.created === false ? "Event already exists" : "Event not created"));
    } catch (err) {
      out.replaceChildren(errorCard({ errors: ["Could not reach the server. Please try again."] }, "Event not created"));
    }
  }

  form.addEventListener("submit", async function (ev) {
    ev.preventDefault();
    out.replaceChildren();
    button.disabled = true;
    button.textContent = "Validating…";
    try {
      const res = await fetch("/api/validate", { method: "POST", body: formData() });
      const data = await res.json();
      out.appendChild(data.valid ? validCard(data)
        : errorCard(data, "File has problems (" + data.errors.length + ")"));
      if (!data.valid) {
        const note = el("p", "notice warn", "The event cannot proceed. Please fix the problems below and upload again.");
        out.lastChild.insertBefore(note, out.lastChild.querySelector("ul"));
      }
      out.lastChild.scrollIntoView({ behavior: "smooth", block: "nearest" });
    } catch (err) {
      out.appendChild(errorCard({ errors: ["Could not reach the server. Please try again."] }, "File has problems"));
    } finally {
      button.disabled = false;
      button.textContent = "Validate file";
    }
  });

  let allEvents = [];
  let filter = "all";
  const isSample = function (e) { return e.event_id.indexOf("SAMPLE-") === 0; };

  function eventCardEl(e) {
    const a = el("a", "event-card");
    a.href = "/event?id=" + encodeURIComponent(e.event_id);
    const top = el("div", "top");
    const t = el("div");
    t.appendChild(el("h3", null, e.event_name));
    t.appendChild(el("span", "small muted", e.event_id));
    top.appendChild(t);
    const chips = el("div", "chipcol");
    chips.appendChild(chip(e.pending_count + " pending", e.pending_count ? "warn" : "ok"));
    if (isSample(e)) chips.appendChild(chip("Sample", "ink"));
    top.appendChild(chips);
    a.appendChild(top);
    const mini = el("div", "mini");
    [["Guests", e.total_guests], ["Pending", e.pending_count], ["Capacity", e.venue_capacity]].forEach(function (p) {
      const d = el("div");
      d.appendChild(el("b", null, String(p[1])));
      d.appendChild(el("span", null, p[0]));
      mini.appendChild(d);
    });
    a.appendChild(mini);
    a.appendChild(el("span", "open", "Open dashboard →"));
    return a;
  }

  function fillGrid(box, list, emptyTitle, emptyText) {
    box.replaceChildren();
    if (!list.length) {
      const empty = el("div", "empty");
      empty.appendChild(el("b", null, emptyTitle));
      empty.appendChild(el("span", null, emptyText));
      box.appendChild(empty);
      return;
    }
    const grid = el("div", "events-grid");
    list.forEach(function (e) { grid.appendChild(eventCardEl(e)); });
    box.appendChild(grid);
  }

  function renderEvents() {
    const q = document.getElementById("search").value.trim().toLowerCase();
    const list = allEvents.filter(function (e) {
      if (filter === "mine" && isSample(e)) return false;
      if (filter === "sample" && !isSample(e)) return false;
      return !q || (e.event_name + " " + e.event_id).toLowerCase().indexOf(q) !== -1;
    });
    fillGrid(eventsBox, list, allEvents.length ? "No events match" : "No events yet",
      allEvents.length ? "Try a different search or filter." : "Upload a roster, or add the sample events to try the app.");
  }

  function renderHome() {
    const guests = allEvents.reduce(function (n, e) { return n + e.total_guests; }, 0);
    const pending = allEvents.reduce(function (n, e) { return n + e.pending_count; }, 0);
    const k = document.getElementById("home-kpis");
    k.replaceChildren();
    [["Events", allEvents.length], ["Guests", guests], ["Awaiting reply", pending]].forEach(function (p) {
      const d = el("div", "kpi");
      d.appendChild(el("b", null, String(p[1])));
      d.appendChild(el("span", null, p[0]));
      k.appendChild(d);
    });
    fillGrid(document.getElementById("recent-events"), allEvents.slice(0, 3), "No events yet",
      "Upload a roster, or open Sample events to try the app.");
    fillGrid(document.getElementById("sample-events"), allEvents.filter(isSample), "No sample events yet",
      "Press Add sample events above.");
    const sc = allEvents.filter(isSample).length;
    const sb = document.getElementById("nav-samples");
    sb.hidden = !sc;
    sb.textContent = String(sc);
    const badge = document.getElementById("nav-count");
    badge.hidden = !allEvents.length;
    badge.textContent = String(allEvents.length);
  }

  async function loadEvents() {
    try {
      const res = await fetch("/api/events");
      const data = await res.json();
      allEvents = data.events;
      renderEvents();
      renderHome();
    } catch (err) {
      eventsBox.replaceChildren(el("p", "muted", "Could not load saved events."));
    }
  }

  document.getElementById("search").addEventListener("input", renderEvents);
  document.querySelectorAll("#filter button").forEach(function (b) {
    b.addEventListener("click", function () {
      filter = b.getAttribute("data-f");
      document.querySelectorAll("#filter button").forEach(function (x) { x.classList.toggle("on", x === b); });
      renderEvents();
    });
  });

  document.querySelectorAll('[data-action="add-samples"]').forEach(function (b) {
    b.addEventListener("click", async function () {
      b.disabled = true;
      const note = document.getElementById("sample-note");
      try {
        const res = await fetch("/api/samples", { method: "POST" });
        const d = await res.json();
        note.textContent = d.created.length ? "Added " + d.created.length + " sample event(s)." : "The sample events are already there.";
        await loadEvents();
      } catch (err) {
        note.textContent = "Could not add the sample events.";
      }
      b.disabled = false;
    });
  });

  // ---------- scheduler ----------
  function utc(iso) { return iso ? iso.replace("T", " ").replace("+00:00", " UTC") : "-"; }

  async function loadScheduler() {
    const box = document.getElementById("scheduler-info");
    try {
      const d = await (await fetch("/api/scheduler")).json();
      const lt = d.last_tick;
      box.replaceChildren(detailList([
        ["Background thread", d.enabled ? "on (every " + d.interval_seconds + " s)" : "off (on Vercel an outside timer calls the cron endpoint)"],
        ["Automatic sending", d.automatic_sending ? "allowed" : "paused (real-email mode)"],
        ["Last run", lt && lt.ran_at ? utc(lt.ran_at) : "not yet"],
        ["Application time", d.clock && d.clock.now ? utc(d.clock.now) : "-"],
      ]));
    } catch (err) {
      box.replaceChildren(el("p", "muted", "Could not load scheduler status."));
    }
  }

  document.getElementById("run-scheduler").addEventListener("click", async function () {
    const b = this, note = document.getElementById("scheduler-note");
    b.disabled = true;
    try {
      const t = await (await fetch("/api/scheduler/run", { method: "POST" })).json();
      const f = t.followups || {};
      note.replaceChildren(t.error ? notice("warn", t.error)
        : notice("good", "Ran: " + t.replies_processed + " reply(ies) processed; " + (f.reminders_1 || 0) + " first and " +
            (f.reminders_2 || 0) + " second reminder(s), " + (f.clarifications || 0) + " clarification(s) sent."));
    } catch (err) {
      note.replaceChildren(notice("warn", "Could not reach the server."));
    }
    b.disabled = false;
    loadScheduler();
  });

  // ---------- views ----------
  const VIEWS = {
    dashboard: ["Dashboard", "Upload a guest list, send invitations, and watch replies turn into a final headcount."],
    upload: ["Upload roster", "Check an Excel roster, then create the event."],
    events: ["Events", "All your events. Open one to send invitations and follow replies."],
    samples: ["Sample events", "Made-up events to try the whole flow safely."],
    unmatched: ["Unmatched replies", "Emails that could not be matched to an event and guest."],
    scheduler: ["Scheduler", "Follow-ups and window closing."],
    help: ["How it works", "From roster to final headcount."],
  };

  function route() {
    const v = (location.hash || "#dashboard").slice(1);
    const view = VIEWS[v] ? v : "dashboard";
    document.querySelectorAll(".view").forEach(function (s) { s.hidden = s.id !== "view-" + view; });
    document.querySelectorAll(".nav a[data-view]").forEach(function (a) { a.classList.toggle("active", a.getAttribute("data-view") === view); });
    document.getElementById("view-title").textContent = VIEWS[view][0];
    document.getElementById("view-sub").textContent = VIEWS[view][1];
    document.title = VIEWS[view][0] + " · Basil & Brass";
    if (view === "scheduler") loadScheduler();
    window.scrollTo(0, 0);
  }
  window.addEventListener("hashchange", route);

  const REASONS = {
    no_event_info: "no event ID in the subject and no thread reference",
    unknown_event: "the subject names an event that does not exist",
    unknown_sender: "the sender is not a guest of that event",
    ambiguous_sender: "two guests share the sender's address",
    sender_mismatch: "the thread belongs to a guest with a different address",
    conflict: "thread and subject point to different events",
  };

  async function loadUnmatched() {
    try {
      const res = await fetch("/api/inbox?status=UNMATCHED");
      const data = await res.json();
      const nb = document.getElementById("nav-unmatched");
      nb.hidden = data.messages.length === 0;
      nb.textContent = String(data.messages.length);
      const list = document.getElementById("unmatched");
      list.replaceChildren();
      if (!data.messages.length) list.appendChild(el("p", "muted", "Nothing here. Every reply was matched to a guest."));
      data.messages.forEach(function (m) {
        const d = el("details", "mail");
        const s = el("summary");
        s.appendChild(chip("UNMATCHED", "bad"));
        s.appendChild(el("span", null, m.from_address + " – " + m.subject));
        d.appendChild(s);
        const body = el("div", "body");
        body.appendChild(el("p", "warn-ink small", "Why: " + (REASONS[m.detail] || m.detail || "unknown")));
        body.appendChild(el("pre", null, m.body));
        d.appendChild(body);
        list.appendChild(d);
      });
    } catch (err) { /* this list is optional */ }
  }

  route();
  loadEvents();
  loadUnmatched();
})();
