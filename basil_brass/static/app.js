(function () {
  const form = document.getElementById("form");
  const fileInput = document.getElementById("file");
  const button = document.getElementById("submit");
  const out = document.getElementById("result");
  const eventsBox = document.getElementById("events");

  function formData() {
    const fd = new FormData();
    if (fileInput.files[0]) fd.append("roster", fileInput.files[0]);
    return fd;
  }

  function validCard(data) {
    const s = data.summary;
    const card = el("section", "card ok");
    card.appendChild(el("h2", null, "✓ File is valid"));
    card.appendChild(el("p", "muted", data.filename));
    card.appendChild(el("h3", null, "Event summary"));
    card.appendChild(detailList([
      ["Event name", s.event_name],
      ["Event ID", s.event_id],
      ["Host email", s.host_email],
      ["Venue capacity", String(s.venue_capacity)],
      ["RSVP window", duration(s.rsvp_window_minutes)],
      ["Reminder interval", duration(s.reminder_gap_minutes)],
    ]));
    card.appendChild(el("h3", null, "Guests"));
    card.appendChild(statTiles([["Total guests", s.total_guests], ["VIPs", s.vip_count], ["Non-VIPs", s.non_vip_count]]));
    const actions = el("div", "actions");
    const create = el("button", null, "Create event");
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
        const note = el("p", null, "The event cannot proceed. Please fix the problems above and upload again.");
        out.lastChild.insertBefore(note, out.lastChild.querySelector("ul"));
      }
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
      if (!data.events.length) {
        eventsBox.appendChild(el("p", "muted", "No events yet. Upload a roster and create one."));
        return;
      }
      const table = el("table");
      const head = el("tr");
      ["Event", "Name", "Guests", "Pending", "Capacity"].forEach(function (h) { head.appendChild(el("th", null, h)); });
      table.appendChild(head);
      data.events.forEach(function (e) {
        const tr = el("tr");
        const td = el("td");
        const a = el("a", null, e.event_id);
        a.href = "/event?id=" + encodeURIComponent(e.event_id);
        td.appendChild(a);
        tr.appendChild(td);
        [e.event_name, e.total_guests, e.pending_count, e.venue_capacity].forEach(function (v) {
          tr.appendChild(el("td", null, String(v)));
        });
        table.appendChild(tr);
      });
      eventsBox.appendChild(table);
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
      const list = document.getElementById("unmatched");
      list.replaceChildren();
      data.messages.forEach(function (m) {
        const d = el("details", "mail");
        const s = el("summary");
        s.appendChild(el("span", "tag bad", "UNMATCHED"));
        s.appendChild(document.createTextNode(" " + m.from_address + " – " + m.subject));
        d.appendChild(s);
        d.appendChild(el("p", "warn small", "Why: " + (REASONS[m.detail] || m.detail || "unknown")));
        d.appendChild(el("pre", null, m.body));
        list.appendChild(d);
      });
    } catch (err) { /* this list is optional */ }
  }

  loadEvents();
  loadUnmatched();
})();
