(function () {
  const box = document.getElementById("dashboard");
  const id = new URLSearchParams(window.location.search).get("id");
  let notice_ = null;   // message shown after sending invitations
  let followNotice = null;

  function fail(msg, heading) {
    box.replaceChildren(errorCard({ errors: [msg] }, heading));
  }

  function when(iso) {
    return iso ? iso.replace("T", " ").replace("+00:00", " UTC") : "-";
  }

  function btn(label, cls, onClick) {
    const b = el("button", "btn" + (cls ? " " + cls : ""), label);
    b.type = "button";
    if (onClick) b.addEventListener("click", onClick);
    return b;
  }

  function section(idAttr, extra) {
    const s = el("section", "card" + (extra ? " " + extra : ""));
    if (idAttr) s.id = idAttr;
    return s;
  }

  function note(n) { return notice(n.cls, n.text); }

  // ---------- hero + lifecycle ----------
  function heroCard(e, a) {
    const card = el("section", "hero");
    card.id = "sec-overview";
    const row = el("div", "title-row");
    row.appendChild(el("h2", null, e.event_name));
    const chips = el("div", "chips");
    chips.appendChild(chip(e.event_id, "ink"));
    chips.appendChild(chip(a.final ? "Window closed" : e.window_open ? "RSVP window open" : "Not started", a.final ? "ok" : e.window_open ? "warn" : "mute"));
    row.appendChild(chips);
    card.appendChild(row);
    card.appendChild(el("p", null, "Host " + e.host_email + " · capacity " + e.venue_capacity + " · RSVP window " + duration(e.rsvp_window_minutes)));
    card.appendChild(statTiles([
      ["Total guests", e.total_guests], ["VIPs", e.vip_count], ["Non-VIPs", e.non_vip_count], ["Pending", e.pending_count],
    ]));
    return card;
  }

  function stepperCard(data) {
    const e = data.event, a = data.allocation, f = data.host_report.final_headcount;
    const invited = e.invitations_sent > 0 && e.invitations_pending === 0 && e.invitations_failed === 0;
    const reportSent = f && f.status === "SENT";
    const steps = [
      { t: "Roster loaded", s: e.total_guests + " guests", done: true },
      { t: "Invitations", s: invited ? "all sent" : e.invitations_sent + " of " + e.total_guests + " sent", done: invited },
      { t: "Collecting replies", s: e.responses_received + " received", done: a.final },
      { t: "Window closed", s: a.final ? "seats allocated" : e.rsvp_closes_at ? "closes " + when(e.rsvp_closes_at) : "after invitations", done: a.final },
      { t: "Host report", s: reportSent ? "sent" : a.final ? "sending" : "at close", done: reportSent },
    ];
    let current = steps.findIndex(function (s) { return !s.done; });
    const wrap = el("div", "stepper");
    steps.forEach(function (s, i) {
      const d = el("div", "step" + (s.done ? " done" : i === current ? " current" : ""));
      const t = el("div");
      t.appendChild(document.createTextNode(s.t));
      t.appendChild(el("small", null, s.s));
      d.appendChild(t);
      wrap.appendChild(d);
    });
    return wrap;
  }

  // ---------- invitations ----------
  function invitationCard(e, mode, emails) {
    const card = section("sec-invitations");
    card.appendChild(cardHead("Invitations", mode === "simulated"
      ? "Email mode: SIMULATED. No real emails are sent; each one is recorded in the email log below."
      : null, "send", chip(mode.toUpperCase(), mode === "simulated" ? "ok" : "bad")));
    if (mode !== "simulated") {
      card.appendChild(el("p", "notice warn", "Email mode: " + mode.toUpperCase() + ". Real emails will be sent to guests."));
    }
    card.appendChild(statTiles([
      ["Total guests", e.total_guests], ["Invitations sent", e.invitations_sent, "ok"],
      ["Invitations pending", e.invitations_pending, e.invitations_pending ? "warn" : ""],
      ["Failed invitations", e.invitations_failed, e.invitations_failed ? "bad" : ""],
    ]));
    const actions = el("div", "actions");
    const todo = e.invitations_pending + e.invitations_failed;
    const label = todo === 0 ? "All invitations sent"
      : e.invitations_failed && !e.invitations_pending ? "Retry " + e.invitations_failed + " failed"
      : e.invitations_sent ? "Send remaining (" + todo + ")" : "Send invitations";
    const b = btn(label, null, function () { send(b); });
    b.disabled = todo === 0;
    actions.appendChild(b);
    actions.appendChild(el("span", "muted small", todo === 0
      ? "All guests have been invited. Nobody can be emailed twice."
      : "Sends one invitation to each guest who has not received one."));
    card.appendChild(actions);
    if (notice_) card.appendChild(note(notice_));
    // say WHY invitations failed, right here, instead of only in the email log
    const failed = (emails || []).filter(function (m) { return m.kind === "INVITATION" && m.status === "FAILED"; });
    if (failed.length) {
      const seen = {};
      const lines = [];
      failed.forEach(function (m) {
        if (!seen[m.recipient]) { seen[m.recipient] = 1; lines.push(m.recipient); }
      });
      const test = failed.some(function (m) { return /ALLOWED_TO|Resend error 403/.test(m.error || ""); });
      const box = el("div", "notice warn");
      box.appendChild(el("b", null, lines.length + " guest(s) could not be emailed: "));
      box.appendChild(document.createTextNode(lines.join(", ") + ". "));
      box.appendChild(document.createTextNode(test
        ? "Resend is still in test mode: it only delivers to the address the Resend account was created with. To email other guests, verify a sending domain at resend.com/domains, set the sender address on it, and remove the test allow-list (see DEPLOY.md)."
        : (failed[0].error || "See the email log for the reason.")));
      card.appendChild(box);
    }
    return card;
  }

  // ---------- RSVP responses ----------
  function rsvpCard(e) {
    const card = section("sec-rsvp");
    card.appendChild(cardHead("RSVP responses", "Pending = invited guests who have not replied yet. Counts are per guest, using their latest answer.", "chat"));
    card.appendChild(statTiles([
      ["Invitations sent", e.invitations_sent], ["Responses received", e.responses_received],
      ["YES", e.yes_count, "ok"], ["NO", e.no_count, "bad"], ["UNCLEAR", e.unclear_count, "warn"],
      ["STOP", e.stop_count, "mute"], ["Pending responses", e.responses_pending],
      ["Unclear after clarification", e.unclear_after_clarification_count, "warn"],
    ]));
    return card;
  }

  // ---------- communication tracking ----------
  function followupCard(e, clk, simulated) {
    const card = section("sec-tracking");
    card.appendChild(cardHead("Communication tracking",
      "A scheduler runs in the background and handles new replies before sending anything.", "clock"));
    card.appendChild(statTiles([
      ["Invitations sent", e.invitations_sent], ["First reminders", e.reminders_1_sent],
      ["Second reminders", e.reminders_2_sent], ["Clarifications", e.clarifications_sent],
      // once the window has closed nobody is "awaited" any more: these guests are final (NO_REPLY / DECLINED)
      [e.allocation_final ? "No reply at close" : "Awaiting response", e.responses_pending],
      [e.allocation_final ? "Unclear at close (declined)" : "Unresolved responses", e.unresolved_count],
    ]));
    card.appendChild(el("h3", null, "Timing"));
    card.appendChild(detailList([
      ["RSVP window", e.rsvp_closes_at ? (e.window_open ? "open until " : "closed at ") + when(e.rsvp_closes_at)
        : "starts when invitations are sent"],
      ["Reminder gap", duration(e.reminder_gap_minutes) + ", at most 2 reminders"],
      ["Application time", when(clk.now) + (clk.offset_minutes ? " (simulated +" + clk.offset_minutes + " min)" : "")],
    ]));
    card.appendChild(el("p", "muted small", "Awaiting = invited, no reply yet. Unresolved = replied but unclear, clarification not settled yet."));
    const actions = el("div", "actions");
    const run = btn("Run scheduler now", null, async function () {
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
        const b = btn("Advance " + p[1], "ghost", async function () {
          b.disabled = true;
          await fetch("/api/dev/advance-time", { method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ minutes: p[0] }) });
          followNotice = { cls: "muted", text: "Test clock moved forward " + p[1].slice(1) + ". Run the scheduler to act on it." };
          load();
        });
        actions.appendChild(b);
      });
      if (clk.offset_minutes) {
        actions.appendChild(btn("Reset time", "ghost", async function () {
          await fetch("/api/dev/advance-time", { method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ reset: true }) });
          followNotice = null;
          load();
        }));
      }
    }
    card.appendChild(actions);
    if (followNotice) card.appendChild(note(followNotice));
    return card;
  }

  // ---------- seat allocation ----------
  function allocationCard(a, e) {
    const card = section("sec-allocation", a.final ? "good" : "");
    card.appendChild(cardHead(a.final ? "Seat allocation (FINAL)" : "Seat allocation (preview, not final)",
      a.final ? "The RSVP window closed and seats were allocated on " + when(a.allocated_at) +
        ". This result is stored and will not change. Waitlisted guests have been told." : null,
      "chart", chip(a.final ? "FINAL" : "PREVIEW", a.final ? "ok" : "warn")));
    if (!a.final) {
      card.appendChild(el("p", "notice caution", "Nobody has been given a seat yet. Seats are only decided when the RSVP window closes" +
        (e.rsvp_closes_at ? " (" + when(e.rsvp_closes_at) + ")" : "") + ", so a late VIP can still take priority. " +
        "This preview uses the same rules, but no guest has been told anything."));
    }
    card.appendChild(statTiles([
      ["Capacity", a.capacity], ["Seats requested (YES)", a.seats_requested],
      [a.final ? "Seats taken" : "Seats if closed now", a.seats_taken, "ok"], ["Seats left", a.seats_remaining],
    ]));
    const c = a.counts;
    card.appendChild(el("h3", null, a.final ? "Outcomes" : "Outcomes (preview)"));
    card.appendChild(statTiles([
      [a.final ? "Attending" : "Attending (preview)", c.ATTENDING, "ok"], [a.final ? "Waitlisted" : "Waitlisted (preview)", c.WAITLISTED, "warn"],
      ["Declined", c.DECLINED, "bad"], ["No reply", c.NO_REPLY, "mute"], ["Undecided", c.UNDECIDED, "mute"],
    ]));
    if (a.final && e.vip_no_reply_count) {
      card.appendChild(el("p", "notice warn", e.vip_no_reply_count + " VIP guest(s) never replied and are not counted. The host should be told."));
    }
    card.appendChild(el("p", "muted small", "Rules: VIPs first, then others by the time of their first YES. Plus-ones take seats. A party that does not fit is " +
      "waitlisted whole, and later smaller parties can still fill the remaining seats. Declined = NO, STOP, or still unclear " +
      "after the clarification (tagged UNCLEAR_AFTER_CLARIFICATION). No reply = never answered."));
    return card;
  }

  // ---------- host report ----------
  function hostReportCard(data) {
    const card = section("sec-report", data.allocation.final ? "good" : "");
    card.appendChild(cardHead("Report to the host", null, "file"));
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
    if (f.last_error && !sent) card.appendChild(el("p", "notice warn", "Last error: " + f.last_error));
    const r = data.final_report;
    card.appendChild(el("h3", null, "Report contents"));
    card.appendChild(el("pre", null, r.lines.map(function (l) { return l.guest_id + " | " + l.final_status + " | " + l.headcount; }).join("\n") +
      "\n\nTotal confirmed headcount (including plus-ones): " + r.total_headcount + "\n\n" +
      (r.dietary.length ? "Dietary requirements:\n" + r.dietary.map(function (d) { return d.requirement + ": " + d.count; }).join("\n")
        : "Dietary requirements: none")));
    card.appendChild(el("p", "muted small", "This is built from the stored result, exactly like the email. The email itself is in the Email log below."));
    return card;
  }

  // ---------- simulate a reply ----------
  function field(label, control) {
    const f = el("div", "field");
    f.appendChild(el("label", null, label));
    f.appendChild(control);
    return f;
  }

  function simulateCard(e, guests, aiMode) {
    const card = section("sec-simulate");
    card.appendChild(cardHead("Simulate a guest reply", "Test tool: drops an email into the simulated inbox, then reads it. Interpreter: " +
      (aiMode === "claude" ? "Claude (real API)" : "built-in rules (development stand-in)") + ".", "flask"));
    const form = el("form", "form-narrow");
    const sel = el("select");
    guests.forEach(function (g) {
      const o = el("option", null, g.guest_id + " · " + g.name + " · " + g.email);
      o.value = g.email;
      sel.appendChild(o);
    });
    const subject = el("input");
    subject.type = "text";
    subject.value = "Re: [" + e.event_id + "] RSVP Confirmation – " + e.event_name;
    const body = el("textarea");
    body.rows = 3;
    body.placeholder = "e.g. Yes, I'll be there with my wife. She is vegetarian.";
    body.required = true;
    const submit = el("button", "btn", "Deliver reply");
    submit.type = "submit";
    const result = el("p", "notice warn");
    result.hidden = true;
    form.append(field("From guest", sel), field("Subject", subject), field("Reply text", body), submit, result);
    form.addEventListener("submit", async function (ev) {
      ev.preventDefault();
      submit.disabled = true;
      result.hidden = true;
      try {
        const res = await fetch("/api/inbox/simulate", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ from_address: sel.value, subject: subject.value, body: body.value }),
        });
        const data = await res.json();
        if (!res.ok) {
          result.textContent = data.error || "Could not deliver the reply.";
          result.hidden = false;
          submit.disabled = false;
          return;
        }
        await load();
      } catch (err) {
        result.textContent = "Could not reach the server.";
        result.hidden = false;
        submit.disabled = false;
      }
    });
    card.appendChild(form);
    return card;
  }

  // ---------- replies ----------
  function intentTone(i) {
    return { YES: "ok", NO: "bad", UNCLEAR: "warn", STOP: "mute" }[i] || "";
  }

  function responsesCard(list) {
    const card = section("sec-replies");
    card.appendChild(cardHead("Guest replies (" + list.length + ")", null, "chat"));
    if (!list.length) {
      card.appendChild(el("p", "muted", "No replies yet."));
      return card;
    }
    list.forEach(function (r) {
      const d = el("details", "mail");
      const s = el("summary");
      s.appendChild(chip(r.intent, intentTone(r.intent)));
      s.appendChild(el("span", null, r.guest_id + " (" + r.guest_name + ")" +
        (r.intent === "YES" ? " · +" + r.plus_ones : "") +
        (r.dietary.length ? " · " + r.dietary.join(", ") : "")));
      d.appendChild(s);
      const body = el("div", "body");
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
      body.appendChild(cols);
      d.appendChild(body);
      card.appendChild(d);
    });
    return card;
  }

  // ---------- guests ----------
  function outcomeTone(s) {
    return { ATTENDING: "ok", WAITLISTED: "warn", DECLINED: "bad", NO_REPLY: "mute", UNDECIDED: "mute" }[s] || "mute";
  }

  function outcomeChip(g) {
    const status = g.final_status || g.preview_status;
    if (!status) return el("span", "muted", "-");
    const seats = g.final_status ? g.seats : g.preview_seats;
    const c = chip((g.final_status ? "" : "preview: ") + status + (status === "ATTENDING" ? " (" + seats + ")" : ""),
      outcomeTone(status) + (g.final_status ? "" : " preview"));
    if (g.final_reason) c.title = "Reason: " + g.final_reason;
    return c;
  }

  function guestCard(guests) {
    const card = section("sec-guests");
    card.appendChild(cardHead("Guests (" + guests.length + ")", null, "users"));
    const wrap = el("div", "table-wrap");
    const table = el("table", "table");
    const thead = el("thead");
    const head = el("tr");
    ["ID", "Guest", "VIP", "RSVP", "+1", "Dietary", "Follow-ups", "Outcome", "Invitation"].forEach(function (h) { head.appendChild(el("th", null, h)); });
    thead.appendChild(head);
    table.appendChild(thead);
    const tbody = el("tbody");
    guests.forEach(function (g) {
      const tr = el("tr");
      tr.appendChild(el("td", "id", g.guest_id));
      const who = el("td", null, g.name);
      who.appendChild(el("span", "sub", g.email));
      tr.appendChild(who);
      const vip = el("td");
      vip.appendChild(g.is_vip ? chip("VIP", "ink") : el("span", "muted", "-"));
      tr.appendChild(vip);
      const rsvp = el("td");
      const rc = chip(g.status, intentTone(g.status) || "mute");
      if (g.counts_as) rc.title = "Counts as " + g.counts_as;
      rsvp.appendChild(rc);
      tr.appendChild(rsvp);
      tr.appendChild(el("td", null, g.status === "YES" ? String(g.plus_ones) : "-"));
      tr.appendChild(el("td", null, g.dietary.join(", ") || "-"));
      tr.appendChild(el("td", null, "R" + g.reminder_count + "/2 · C: " + g.clarification_status.toLowerCase()));
      const out = el("td");
      out.appendChild(outcomeChip(g));
      tr.appendChild(out);
      const inv = el("td");
      inv.appendChild(chip(g.invite_status, g.invite_status === "SENT" ? "ok" : g.invite_status === "FAILED" ? "bad" : "mute"));
      tr.appendChild(inv);
      tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    wrap.appendChild(table);
    card.appendChild(wrap);
    return card;
  }

  // ---------- email log ----------
  function emailCard(emails) {
    const card = section("sec-emails");
    card.appendChild(cardHead("Email log (" + emails.length + ")", null, "mail"));
    if (!emails.length) {
      card.appendChild(el("p", "muted", "No emails yet."));
      return card;
    }
    emails.forEach(function (m) {
      const d = el("details", "mail");
      const s = el("summary");
      s.appendChild(chip(m.status, m.status === "SENT" ? "ok" : "bad"));
      s.appendChild(chip(m.kind.replace("_", " ")));
      s.appendChild(el("span", null, m.subject));
      s.appendChild(el("span", "mail-meta", "→ " + m.recipient));
      d.appendChild(s);
      const body = el("div", "body");
      body.appendChild(detailList([
        ["Guest", (m.guest_id || "-") + (m.guest_name ? " (" + m.guest_name + ")" : "")],
        ["Sent via", m.transport || "-"],
        ["Time (UTC)", m.created_at],
      ]));
      if (m.error) body.appendChild(el("p", "notice warn", "Error: " + m.error));
      body.appendChild(el("pre", null, m.body));
      d.appendChild(body);
      card.appendChild(d);
    });
    return card;
  }

  // ---------- load ----------
  function setBadge(idAttr, n) {
    const b = document.getElementById(idAttr);
    if (!b) return;
    b.textContent = String(n);
    b.hidden = !n;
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
      setEnvMode(data.email_mode);
      setBadge("nav-guests", data.guests.length);
      setBadge("nav-replies", (replies.responses || []).length);
      setBadge("nav-emails", (mails.emails || []).length);
      const openState = new Set(Array.prototype.map.call(box.querySelectorAll("details[open]"), function (d) {
        return d.querySelector("summary").textContent;
      }));
      const cards = [heroCard(data.event, data.allocation), stepperCard(data),
        invitationCard(data.event, data.email_mode, mails.emails || []),
        followupCard(data.event, data.clock, data.email_mode === "simulated"), rsvpCard(data.event),
        allocationCard(data.allocation, data.event), hostReportCard(data)];
      if (data.email_mode === "simulated" || data.email_mode === "resend") cards.push(simulateCard(data.event, data.guests, data.ai_mode));
      cards.push(responsesCard(replies.responses || []), guestCard(data.guests), emailCard(mails.emails || []));
      const stack = el("div", "stack");
      stack.append.apply(stack, cards);
      box.replaceChildren(stack);
      // keep any reply/email the user had expanded open after a refresh
      box.querySelectorAll("details").forEach(function (d) {
        if (openState.has(d.querySelector("summary").textContent)) d.open = true;
      });
    } catch (err) {
      fail("Could not reach the server. Please try again.", "Event not loaded");
    }
  }

  async function send(b) {
    b.disabled = true;
    b.textContent = "Sending…";
    try {
      let sent = 0, failed = 0, attempted = 0, data = null, res = null, rounds = 0;
      // a big list is sent in several requests (each one has a time limit); keep going until nobody is left
      do {
        res = await fetch("/api/event/invitations?id=" + encodeURIComponent(id), { method: "POST" });
        data = await res.json();
        if (!res.ok) break;
        sent += data.sent; failed += data.failed; attempted += data.attempted;
        rounds += 1;
        if (data.remaining > 0) b.textContent = "Sending… " + sent + " sent, " + data.remaining + " to go";
      } while (data.remaining > 0 && data.attempted > 0 && rounds < 200);
      if (!res.ok) {
        notice_ = { cls: "warn", text: data.error || "Invitations could not be sent." };
      } else if (attempted === 0) {
        notice_ = { cls: "muted", text: "Nothing to send: every guest already has an invitation." };
      } else {
        notice_ = {
          cls: failed ? "warn" : "good",
          text: sent + " sent, " + failed + " failed" + (failed ? " (see the email log; you can retry)." : "."),
        };
      }
    } catch (err) {
      notice_ = { cls: "warn", text: "Could not reach the server. Please try again." };
    }
    load();
  }

  if (!id) fail("No event ID was given.", "Event not found");
  else load();
})();
