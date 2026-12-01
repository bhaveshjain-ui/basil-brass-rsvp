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

  async function loadEvents() {
    try {
      const res = await fetch("/api/events");
      const data = await res.json();
      eventsBox.replaceChildren();
      const badge = document.getElementById("nav-count");
      badge.hidden = !data.events.length;
      badge.textContent = String(data.events.length);
      if (!data.events.length) {
        const empty = el("div", "empty");
        empty.appendChild(el("b", null, "No events yet"));
        empty.appendChild(el("span", null, "Upload a roster above and create your first event."));
        eventsBox.appendChild(empty);
        return;
      }
      const grid = el("div", "events-grid");
      data.events.forEach(function (e) {
        const a = el("a", "event-card");
        a.href = "/event?id=" + encodeURIComponent(e.event_id);
        const top = el("div", "top");
        const t = el("div");
        t.appendChild(el("h3", null, e.event_name));
        t.appendChild(el("span", "small muted", e.event_id));
        top.appendChild(t);
        top.appendChild(chip(e.pending_count + " pending", e.pending_count ? "warn" : "ok"));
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
        grid.appendChild(a);
      });
      eventsBox.appendChild(grid);
    } catch (err) {
      eventsBox.replaceChildren(el("p", "muted", "Could not load saved events."));
    }
  }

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
      document.getElementById("unmatched-card").hidden = data.messages.length === 0;
      document.getElementById("nav-unmatched").hidden = data.messages.length === 0;
      const list = document.getElementById("unmatched");
      list.replaceChildren();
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

  loadEvents();
  loadUnmatched();
})();
