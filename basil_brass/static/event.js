(function () {
  const box = document.getElementById("dashboard");
  const id = new URLSearchParams(window.location.search).get("id");
  let notice = null; // message shown after sending invitations

  function fail(msg, heading) {
    box.replaceChildren(errorCard({ errors: [msg] }, heading));
  }

  function eventCard(e) {
    const card = el("section", "card ok");
    card.appendChild(el("h2", null, e.event_name));
    card.appendChild(el("p", "muted", "Event ID " + e.event_id));
    card.appendChild(statTiles([
      ["Total guests", e.total_guests], ["VIPs", e.vip_count],
      ["Non-VIPs", e.non_vip_count], ["Pending", e.pending_count],
    ]));
    card.appendChild(el("h3", null, "Event details"));
    card.appendChild(detailList([
      ["Event capacity", String(e.venue_capacity)],
      ["RSVP window", duration(e.rsvp_window_minutes)],
      ["Reminder interval", duration(e.reminder_gap_minutes)],
      ["Host email", e.host_email],
    ]));
    return card;
  }

  function invitationCard(e, mode) {
    const card = el("section", "card");
    card.appendChild(el("h2", null, "Invitations"));
    if (mode === "simulated") {
      card.appendChild(el("p", "muted small", "Email mode: SIMULATED. No real emails are sent; each one is recorded in the email log below."));
    } else {
      card.appendChild(el("p", "warn small", "Email mode: " + mode.toUpperCase() + ". Real emails will be sent to guests."));
    }
    card.appendChild(statTiles([
      ["Total guests", e.total_guests], ["Invitations sent", e.invitations_sent],
      ["Invitations pending", e.invitations_pending], ["Failed invitations", e.invitations_failed],
    ]));
    const actions = el("div", "actions");
    const todo = e.invitations_pending + e.invitations_failed;
    const label = todo === 0 ? "All invitations sent"
      : e.invitations_failed && !e.invitations_pending ? "Retry " + e.invitations_failed + " failed"
      : e.invitations_sent ? "Send remaining (" + todo + ")" : "Send invitations";
    const btn = el("button", null, label);
    btn.type = "button";
    btn.disabled = todo === 0;
    btn.addEventListener("click", function () { send(btn); });
    actions.appendChild(btn);
    actions.appendChild(el("span", "muted small", todo === 0
      ? "All guests have been invited. Nobody can be emailed twice."
      : "Sends one invitation to each guest who has not received one."));
    card.appendChild(actions);
    if (notice) card.appendChild(el("p", notice.cls, notice.text));
    return card;
  }

  function rsvpCard(e) {
    const card = el("section", "card");
    card.appendChild(el("h2", null, "RSVP responses"));
    card.appendChild(statTiles([
      ["Invitations sent", e.invitations_sent], ["Responses received", e.responses_received],
      ["YES", e.yes_count], ["NO", e.no_count], ["UNCLEAR", e.unclear_count],
      ["STOP", e.stop_count], ["Pending responses", e.responses_pending],
      ["Unclear after clarification", e.unclear_after_clarification_count],
    ]));
    card.appendChild(el("p", "muted small", "Pending = invited guests who have not replied yet. Counts are per guest, using their latest answer."));
    return card;
  }

  let followNotice = null;

  function when(iso) {
    return iso ? iso.replace("T", " ").replace("+00:00", " UTC") : "-";
  }

  function followupCard(e, clk, simulated) {
    const card = el("section", "card");
    card.appendChild(el("h2", null, "Communication tracking"));
    card.appendChild(statTiles([
      ["Invitations sent", e.invitations_sent], ["First reminders", e.reminders_1_sent],
      ["Second reminders", e.reminders_2_sent], ["Clarifications", e.clarifications_sent],
      // once the window has closed nobody is "awaited" any more: these guests are final (NO_REPLY / DECLINED)
      [e.allocation_final ? "No reply at close" : "Awaiting response", e.responses_pending],
      [e.allocation_final ? "Unclear at close (declined)" : "Unresolved responses", e.unresolved_count],
    ]));
    card.appendChild(detailList([
      ["RSVP window", e.rsvp_closes_at ? (e.window_open ? "open until " : "closed at ") + when(e.rsvp_closes_at)
        : "starts when invitations are sent"],
      ["Reminder gap", duration(e.reminder_gap_minutes) + ", at most 2 reminders"],
      ["Application time", when(clk.now) + (clk.offset_minutes ? " (simulated +" + clk.offset_minutes + " min)" : "")],
    ]));
    card.appendChild(el("p", "muted small",
      "Awaiting = invited, no reply yet. Unresolved = replied but unclear, clarification not settled yet. " +
      "A scheduler runs in the background and handles new replies before sending anything."));
    const actions = el("div", "actions");
    const run = el("button", null, "Run scheduler now");
    run.type = "button";
    run.addEventListener("click", async function () {
      run.disabled = true;
      try {
        const res = await fetch("/api/scheduler/run", { method: "POST" });
        const t = await res.json();
        const f = t.followups || {};
        followNotice = t.error ? { cls: "warn", text: t.error }
          : { cls: "good", text: "Scheduler ran: " + t.replies_processed + " new repl" + (t.replies_processed === 1 ? "y" : "ies") +
              " processed; sent " + (f.reminders_1 || 0) + " first reminder(s), " + (f.reminders_2 || 0) +
              " second reminder(s), " + (f.clarifications || 0) + " clarification(s)" + (f.failed ? ", " + f.failed + " failed" : "") + "." };
      } catch (err) {
        followNotice = { cls: "warn", text: "Could not reach the server." };
      }
      load();
    });
    actions.appendChild(run);
    if (simulated && clk.can_advance) {
      [[15, "+15 min"], [60, "+1 hour"], [180, "+3 hours"]].forEach(function (p) {
        const b = el("button", "secondary", "Advance " + p[1]);
        b.type = "button";
        b.addEventListener("click", async function () {
          b.disabled = true;
          await fetch("/api/dev/advance-time", { method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ minutes: p[0] }) });
          followNotice = { cls: "muted", text: "Test clock moved forward " + p[1].slice(1) + ". Run the scheduler to act on it." };
          load();
        });
        actions.appendChild(b);
      });
      if (clk.offset_minutes) {
        const r = el("button", "secondary", "Reset time");
        r.type = "button";
        r.addEventListener("click", async function () {
          await fetch("/api/dev/advance-time", { method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ reset: true }) });
          followNotice = null;
          load();
        });
        actions.appendChild(r);
      }
    }
    card.appendChild(actions);
    if (followNotice) card.appendChild(el("p", followNotice.cls, followNotice.text));
    return card;
  }

  function allocationCard(a, e) {
    const card = el("section", "card" + (a.final ? " ok" : ""));
    card.appendChild(el("h2", null, a.final ? "Seat allocation (FINAL)" : "Seat allocation (preview, not final)"));
    if (a.final) {
      card.appendChild(el("p", "muted small", "The RSVP window closed and seats were allocated on " + when(a.allocated_at) +
        ". This result is stored and will not change. Waitlisted guests have been told."));
    } else {
      card.appendChild(el("p", "warn small", "Nobody has been given a seat yet. Seats are only decided when the RSVP window closes" +
        (e.rsvp_closes_at ? " (" + when(e.rsvp_closes_at) + ")" : "") + ", so a late VIP can still take priority. " +
        "This preview uses the same rules, but no guest has been told anything."));
    }
    card.appendChild(statTiles([
      ["Capacity", a.capacity], ["Seats requested (YES)", a.seats_requested],
      [a.final ? "Seats taken" : "Seats if closed now", a.seats_taken], ["Seats left", a.seats_remaining],
    ]));
    const c = a.counts;
    card.appendChild(statTiles([
      [a.final ? "Attending" : "Attending (preview)", c.ATTENDING], [a.final ? "Waitlisted" : "Waitlisted (preview)", c.WAITLISTED],
      ["Declined", c.DECLINED], ["No reply", c.NO_REPLY], ["Undecided", c.UNDECIDED],
    ]));
    if (a.final && e.vip_no_reply_count) {
      card.appendChild(el("p", "warn small", e.vip_no_reply_count + " VIP guest(s) never replied and are not counted. The host should be told."));
    }
    card.appendChild(el("p", "muted small",
      "Rules: VIPs first, then others by the time of their first YES. Plus-ones take seats. A party that does not fit is " +
      "waitlisted whole, and later smaller parties can still fill the remaining seats. Declined = NO, STOP, or still unclear " +
      "after the clarification (tagged UNCLEAR_AFTER_CLARIFICATION). No reply = never answered."));
    return card;
  }

  function hostReportCard(data) {
    const card = el("section", "card" + (data.allocation.final ? " ok" : ""));
    card.appendChild(el("h2", null, "Report to the host"));
    const hr = data.host_report, f = hr.final_headcount;
    if (!data.allocation.final) {
      card.appendChild(el("p", "muted", "Sent automatically when the RSVP window closes: one \"Final headcount\" email, plus an " +
        "ESCALATION email for each VIP who has not replied. Only the host (" + data.host_email + ") is emailed, never the caterer."));
      return card;
    }
    const sent = f.status === "SENT";
    card.appendChild(detailList([
      ["Sent to", data.host_email],
      ["Final headcount email", sent ? "SENT at " + when(f.sent_at) : f.status + (f.failed_attempts ? " (" + f.failed_attempts + " failed attempt(s), retrying)" : "")],
      ["Escalations (VIPs with no reply)", hr.escalations.length ? hr.escalations.map(function (x) {
        return x.guest_id + " (" + x.name + "): " + x.status; }).join("; ") : "none"],
    ]));
    if (f.last_error && !sent) card.appendChild(el("p", "warn small", "Last error: " + f.last_error));
    const r = data.final_report;
    card.appendChild(el("h3", null, "Report contents"));
    card.appendChild(el("pre", null, r.lines.map(function (l) { return l.guest_id + " | " + l.final_status + " | " + l.headcount; }).join("\n") +
      "\n\nTotal confirmed headcount (including plus-ones): " + r.total_headcount + "\n\n" +
      (r.dietary.length ? "Dietary requirements:\n" + r.dietary.map(function (d) { return d.requirement + ": " + d.count; }).join("\n")
        : "Dietary requirements: none")));
    card.appendChild(el("p", "muted small", "This is built from the stored result, exactly like the email. The email itself is in the Email log below."));
    return card;
  }

  function simulateCard(e, guests, aiMode) {
    const card = el("section", "card");
    card.appendChild(el("h2", null, "Simulate a guest reply"));
    card.appendChild(el("p", "muted small", "Test tool: drops an email into the simulated inbox, then reads it. Interpreter: " +
      (aiMode === "claude" ? "Claude (real API)" : "built-in rules (development stand-in)") + "."));
    const form = el("form", "stack");
    const sel = el("select");
    guests.forEach(function (g) {
      const o = el("option", null, g.guest_id + " · " + g.name + " · " + g.email);
      o.value = g.email;
      sel.appendChild(o);
    });
    const subject = el("input");
    subject.value = "Re: [" + e.event_id + "] RSVP Confirmation – " + e.event_name;
    const body = el("textarea");
    body.rows = 3;
    body.placeholder = "e.g. Yes, I'll be there with my wife. She is vegetarian.";
    body.required = true;
    const btn = el("button", null, "Deliver reply");
    btn.type = "submit";
    const result = el("p", "small");
    form.append(el("label", null, "From guest"), sel, el("label", null, "Subject"), subject,
      el("label", null, "Reply text"), body, btn, result);
    form.addEventListener("submit", async function (ev) {
      ev.preventDefault();
      btn.disabled = true;
      try {
        const res = await fetch("/api/inbox/simulate", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ from_address: sel.value, subject: subject.value, body: body.value }),
        });
        const data = await res.json();
        if (!res.ok) {
          result.className = "warn small";
          result.textContent = data.error || "Could not deliver the reply.";
          btn.disabled = false;
          return;
        }
        await load();
      } catch (err) {
        result.className = "warn small";
        result.textContent = "Could not reach the server.";
        btn.disabled = false;
      }
    });
    card.appendChild(form);
    return card;
  }

  function responsesCard(list) {
    const card = el("section", "card");
    card.appendChild(el("h2", null, "Guest replies (" + list.length + ")"));
    if (!list.length) {
      card.appendChild(el("p", "muted", "No replies yet."));
      return card;
    }
    list.forEach(function (r) {
      const d = el("details", "mail");
      const s = el("summary");
      s.appendChild(el("span", "tag intent-" + r.intent.toLowerCase(), r.intent));
      s.appendChild(document.createTextNode(" " + r.guest_id + " (" + r.guest_name + ")" +
        (r.intent === "YES" ? " · +" + r.plus_ones : "") +
        (r.dietary.length ? " · " + r.dietary.join(", ") : "")));
      d.appendChild(s);
      const cols = el("div", "cols");
      const left = el("div");
      left.appendChild(el("h3", null, "Original reply"));
      left.appendChild(el("pre", null, r.raw_text));
      const right = el("div");
      right.appendChild(el("h3", null, "Interpreted result"));
      const ai = r.ai_result || {}, fin = ai.final || {};
      right.appendChild(detailList([
        ["Attendance", fin.intent || r.intent],
        ["Plus-ones", String(fin.plus_ones === undefined ? r.plus_ones : fin.plus_ones)],
        ["Dietary", (fin.dietary || r.dietary).join(", ") || "none"],
        ["Notes", fin.notes || "-"],
        ["Interpreter", r.interpreter + (ai.model ? " (" + ai.model + ")" : "")],
        ["Valid output", ai.valid === false ? "NO: " + (ai.error || "") : "yes"],
        ["Safety rules", (ai.flags || []).join(", ") || "none"],
        ["Matched by", ai.matched_by || "-"],
        ["From", r.from_address], ["Received (UTC)", r.received_at],
      ]));
      if (ai.raw_output !== undefined && ai.raw_output !== null) {
        right.appendChild(el("p", "muted small", "Raw interpreter output:"));
        right.appendChild(el("pre", null, JSON.stringify(ai.raw_output, null, 1)));
      }
      cols.append(left, right);
      d.appendChild(cols);
      card.appendChild(d);
    });
    return card;
  }

  function outcomeText(g) {
    if (g.final_status) {
      return g.final_status + (g.final_status === "ATTENDING" ? " (" + g.seats + ")" : "");
    }
    if (g.preview_status) return "preview: " + g.preview_status + (g.preview_status === "ATTENDING" ? " (" + g.preview_seats + ")" : "");
    return "-";
  }

  function outcomeClass(g) {
    return (g.final_status || g.preview_status || "none").toLowerCase() + (g.final_status ? "" : " preview");
  }

  function guestCard(guests) {
    const card = el("section", "card");
    card.appendChild(el("h2", null, "Guests"));
    const table = el("table");
    const head = el("tr");
    ["ID", "Name", "Email", "VIP", "RSVP", "+1", "Dietary", "Follow-ups", "Outcome", "Invitation"].forEach(function (h) { head.appendChild(el("th", null, h)); });
    table.appendChild(head);
    guests.forEach(function (g) {
      const tr = el("tr");
      [g.guest_id, g.name, g.email, g.is_vip ? "Yes" : "No", g.status,
        g.status === "YES" ? String(g.plus_ones) : "-", g.dietary.join(", ") || "-",
        "R" + g.reminder_count + "/2 · C: " + g.clarification_status.toLowerCase(), outcomeText(g), g.invite_status].forEach(function (v, i) {
        const td = el("td", i === 9 ? "inv-" + v.toLowerCase() : i === 4 ? "rsvp-" + v.toLowerCase() : i === 8 ? "out-" + outcomeClass(g) : null, v);
        if (i === 8 && g.final_reason) td.title = "Reason: " + g.final_reason;
        if (i === 4 && g.counts_as) td.title = "Counts as " + g.counts_as;
        tr.appendChild(td);
      });
      table.appendChild(tr);
    });
    card.appendChild(table);
    return card;
  }

  function emailCard(emails) {
    const card = el("section", "card");
    card.appendChild(el("h2", null, "Email log (" + emails.length + ")"));
    if (!emails.length) {
      card.appendChild(el("p", "muted", "No emails yet."));
      return card;
    }
    emails.forEach(function (m) {
      const d = el("details", "mail");
      const s = el("summary");
      s.appendChild(el("span", "tag " + (m.status === "SENT" ? "ok" : "bad"), m.status));
      s.appendChild(document.createTextNode(" "));
      s.appendChild(el("span", "tag", m.kind.replace("_", " ")));
      s.appendChild(document.createTextNode(" " + m.subject + " → " + m.recipient));
      d.appendChild(s);
      d.appendChild(detailList([
        ["Guest", (m.guest_id || "-") + (m.guest_name ? " (" + m.guest_name + ")" : "")],
        ["Sent via", m.transport || "-"],
        ["Time (UTC)", m.created_at],
      ]));
      if (m.error) d.appendChild(el("p", "warn small", "Error: " + m.error));
      d.appendChild(el("pre", null, m.body));
      card.appendChild(d);
    });
    return card;
  }

  async function load() {
    try {
      const q = encodeURIComponent(id);
      const [r1, r2, r3] = await Promise.all([
        fetch("/api/event?id=" + q), fetch("/api/event/emails?id=" + q), fetch("/api/event/responses?id=" + q),
      ]);
      const data = await r1.json();
      if (!r1.ok) return fail(data.error || "Could not load the event.", "Event not found");
      const mails = await r2.json();
      const replies = await r3.json();
      document.title = data.event.event_id + " · Basil & Brass";
      const cards = [eventCard(data.event), invitationCard(data.event, data.email_mode),
        followupCard(data.event, data.clock, data.email_mode === "simulated"), rsvpCard(data.event),
        allocationCard(data.allocation, data.event), hostReportCard(data)];
      if (data.email_mode === "simulated") cards.push(simulateCard(data.event, data.guests, data.ai_mode));
      cards.push(responsesCard(replies.responses || []), guestCard(data.guests), emailCard(mails.emails || []));
      box.replaceChildren.apply(box, cards);
    } catch (err) {
      fail("Could not reach the server. Please try again.", "Event not loaded");
    }
  }

  async function send(btn) {
    btn.disabled = true;
    btn.textContent = "Sending…";
    try {
      const res = await fetch("/api/event/invitations?id=" + encodeURIComponent(id), { method: "POST" });
      const data = await res.json();
      if (!res.ok) {
        notice = { cls: "warn", text: data.error || "Invitations could not be sent." };
      } else if (data.attempted === 0) {
        notice = { cls: "muted", text: "Nothing to send: every guest already has an invitation." };
      } else {
        notice = {
          cls: data.failed ? "warn" : "good",
          text: data.sent + " sent, " + data.failed + " failed" + (data.failed ? " (see the email log; you can retry)." : "."),
        };
      }
    } catch (err) {
      notice = { cls: "warn", text: "Could not reach the server. Please try again." };
    }
    load();
  }

  if (!id) fail("No event ID was given.", "Event not found");
  else load();
})();
