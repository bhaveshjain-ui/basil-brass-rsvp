"""Generates docs/component_map.svg (the component map with explicit human checkpoints)."""
import textwrap
from html import escape
from pathlib import Path

W, H = 1640, 1220
COLS = ["TRIGGER", "INPUT", "PROCESSING", "API / SERVICES", "OUTPUT"]
COL_COLORS = ["#4f46e5", "#7c3aed", "#c026d3", "#0e7490", "#15803d"]
COL_BG = ["#eef2ff", "#f5f3ff", "#fdf4ff", "#ecfeff", "#f0fdf4"]
X0, CW, GAP = 30, 290, 20
Y0, BH, BG = 178, 98, 22

# (title, detail, human_check_number or None)
ROWS = [
    ("1  SET UP THE EVENT", [
        ("Host uploads the roster", "Excel .xlsx, one event per file", None),
        ("Roster file", "Guests sheet + Event sheet (official template columns)", None),
        ("Validate the file", "Headers, emails, VIP yes/no, capacity, duplicate IDs. Bad file = rejected with reasons", 1),
        ("POST /api/validate, /api/events", "FastAPI on Vercel  >  Neon Postgres", None),
        ("Event + guests saved", "All guests PENDING. Nothing emailed yet", None),
    ]),
    ("2  INVITE", [
        ("Host clicks Send invitations", "Manual start, never automatic", 2),
        ("Saved guests + event settings", "RSVP window, reminder gap, capacity", None),
        ("Build one invitation per guest", "Claim-then-send, so nobody is emailed twice", None),
        ("POST /api/event/invitations", "Resend API sends the email (allow-list while testing)", None),
        ("Invitation emails + email log", "Subject starts [EVENT_ID]. RSVP window starts", None),
    ]),
    ("3  COLLECT REPLIES", [
        ("Guest replies by email", "Any time inside the RSVP window", None),
        ("Free-text reply", "'Yes, bringing my wife, vegetarian'  (English / Hinglish)", None),
        ("Match, then interpret", "Match by thread or [EVENT_ID] + sender. Rules + safety guards: YES / NO / UNCLEAR / STOP, +1, dietary", 3),
        ("Inbox: simulated now, IMAP later", "POST /api/inbox/simulate. Neon stores replies", None),
        ("Guest status + Replies tab", "Unmatched replies listed, applied to nobody", None),
    ]),
    ("4  FOLLOW UP", [
        ("Scheduler tick every 5 minutes", "GitHub Actions calls /api/cron/tick (Bearer secret)", None),
        ("Guest statuses + app clock", "Who is silent, unclear, how many sent", None),
        ("Reminders and clarification", "Max 2 reminders, 1 clarification, never repeated", None),
        ("Resend API  +  Neon", "Rows claimed first, so repeat runs are safe", None),
        ("Reminder / clarification emails", "Unclear after clarification = Declined (tagged)", None),
    ]),
    ("5  CLOSE THE WINDOW", [
        ("RSVP window closes", "Decided by the clock, not by a person", None),
        ("Final replies + capacity", "Plus-ones take seats; VIP flags", None),
        ("Allocate seats (final, stored)", "VIPs first, then by first YES. Party that does not fit = waitlisted whole", None),
        ("Resend API, host only", "Caterer is never contacted", None),
        ("[ID] Final headcount + [ID] ESCALATION [GUEST_ID]", "Plus waitlist notices to guests", None),
    ]),
    ("6  AFTER THE CLOSE", [
        ("Host receives the report", "Email to the host's inbox", 4),
        ("Final headcount email", "G001 | ATTENDING | 2, total, dietary counts", None),
        ("Human reviews and acts", "Check numbers. Chase silent VIPs. Send final count to the caterer", 5),
        ("No system action", "By design the system never emails the caterer", None),
        ("Caterer informed by the host", "Manual hand-off", 6),
    ]),
]

HUMAN = [
    (1, "Host reviews the validation result", "Reads the summary or error list and only then presses Create event."),
    (2, "Host decides when invitations go out", "Nothing is sent until the host presses Send invitations."),
    (3, "Host checks flagged and unmatched replies", "Unmatched emails and safety-flagged replies are shown for a person to read; they are applied to nobody."),
    (4, "Host reads the Final headcount report", "Confirms the lines, total and dietary counts before using them."),
    (5, "Host acts on escalations and unclear guests", "Contacts silent VIPs (ESCALATION email); can follow up Declined-unclear guests."),
    (6, "Host passes the final count to the caterer", "The system never contacts the caterer; this step is always manual."),
    (7, "Owner approves real-email go-live", "Verify a Resend domain, set the sender, remove the allow-list. Until then only the test address receives mail."),
]


def wrap(text, n):
    return textwrap.wrap(text, n) or [""]


def box(x, y, title, detail, human, fill):
    out = []
    stroke = "#ea580c" if human else "#cbd5e1"
    sw = 3 if human else 1.5
    out.append(f'<rect x="{x}" y="{y}" width="{CW}" height="{BH}" rx="14" fill="{fill}" stroke="{stroke}" stroke-width="{sw}"/>')
    ty = y + 24
    for i, line in enumerate(wrap(title, 30)[:2]):
        out.append(f'<text x="{x + 14}" y="{ty}" class="bt">{escape(line)}</text>')
        ty += 17
    for line in wrap(detail, 40)[:3 if len(wrap(title, 30)) == 1 else 2]:
        out.append(f'<text x="{x + 14}" y="{ty + 2}" class="bd">{escape(line)}</text>')
        ty += 14
    if human:
        out.append(f'<rect x="{x + CW - 112}" y="{y - 11}" width="104" height="24" rx="12" fill="#ea580c"/>')
        out.append(f'<text x="{x + CW - 60}" y="{y + 5}" text-anchor="middle" class="hb">HUMAN CHECK {human}</text>')
    return "\n".join(out)


def build():
    p = []
    p.append(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" font-family="Poppins, Segoe UI, Arial, sans-serif">')
    p.append("""<defs>
<style>
.bt{font-size:13.5px;font-weight:700;fill:#0b1020}
.bd{font-size:11.5px;fill:#475569}
.hb{font-size:10.5px;font-weight:700;fill:#fff}
.ch{font-size:15px;font-weight:800;fill:#fff;letter-spacing:.08em}
.rl{font-size:12px;font-weight:700;fill:#64748b;letter-spacing:.06em}
.lt{font-size:13px;font-weight:700;fill:#0b1020}
.ld{font-size:11.5px;fill:#475569}
</style>
<marker id="ar" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto"><path d="M0 0L10 5L0 10z" fill="#94a3b8"/></marker>
<linearGradient id="bg" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#4338ca"/><stop offset=".5" stop-color="#7c3aed"/><stop offset="1" stop-color="#be185d"/></linearGradient>
</defs>""")
    p.append(f'<rect width="{W}" height="{H}" fill="#ffffff"/>')
    p.append(f'<rect x="0" y="0" width="{W}" height="78" fill="url(#bg)"/>')
    p.append('<text x="30" y="36" style="font-size:24px;font-weight:800;fill:#fff">Basil &amp; Brass RSVP: component map</text>')
    p.append('<text x="30" y="60" style="font-size:13px;fill:#e0e7ff">Trigger &#8594; Input &#8594; Processing &#8594; API / services &#8594; Output, with every point where a person must check or act</text>')
    p.append(f'<rect x="{W - 250}" y="22" width="220" height="34" rx="17" fill="#fff"/>')
    p.append(f'<rect x="{W - 240}" y="31" width="16" height="16" rx="5" fill="#ea580c"/>')
    p.append(f'<text x="{W - 214}" y="44" style="font-size:12.5px;font-weight:700;fill:#0b1020">= human must check / act</text>')
    # column heads
    for i, name in enumerate(COLS):
        x = X0 + i * (CW + GAP)
        p.append(f'<rect x="{x}" y="96" width="{CW}" height="38" rx="12" fill="{COL_COLORS[i]}"/>')
        p.append(f'<text x="{x + CW / 2}" y="121" text-anchor="middle" class="ch">{name}</text>')
        if i < 4:
            p.append(f'<path d="M{x + CW + 3} 115 L{x + CW + GAP - 3} 115" stroke="#94a3b8" stroke-width="2" marker-end="url(#ar)"/>')
    # rows
    for r, (label, cells) in enumerate(ROWS):
        y = Y0 + r * (BH + BG + 6)
        p.append(f'<text x="{X0}" y="{y - 12}" class="rl">{escape(label)}</text>')
        for c, (t, d, h) in enumerate(cells):
            x = X0 + c * (CW + GAP)
            p.append(box(x, y, t, d, h, COL_BG[c]))
            if c < 4:
                p.append(f'<path d="M{x + CW + 1} {y + BH / 2} L{x + CW + GAP - 1} {y + BH / 2}" stroke="#94a3b8" stroke-width="2" marker-end="url(#ar)"/>')
    # human checkpoint panel
    py = Y0 + len(ROWS) * (BH + BG + 6) + 6
    ph = H - py - 20
    p.append(f'<rect x="{X0}" y="{py}" width="{W - 2 * X0}" height="{ph}" rx="16" fill="#fff7ed" stroke="#ea580c" stroke-width="2.5"/>')
    p.append(f'<text x="{X0 + 18}" y="{py + 26}" style="font-size:15px;font-weight:800;fill:#9a3412">HUMAN CHECKPOINTS: where a person is needed</text>')
    half = (len(HUMAN) + 1) // 2
    colx = [X0 + 18, X0 + 18 + (W - 2 * X0) / 2]
    for i, (n, t, d) in enumerate(HUMAN):
        cx = colx[0] if i < half else colx[1]
        cy = py + 52 + (i if i < half else i - half) * 50
        p.append(f'<circle cx="{cx + 11}" cy="{cy}" r="11" fill="#ea580c"/>')
        p.append(f'<text x="{cx + 11}" y="{cy + 4}" text-anchor="middle" class="hb" style="font-size:12px">{n}</text>')
        p.append(f'<text x="{cx + 32}" y="{cy - 2}" class="lt">{escape(t)}</text>')
        for j, line in enumerate(wrap(d, 112)[:2]):
            p.append(f'<text x="{cx + 32}" y="{cy + 13 + j * 13}" class="ld">{escape(line)}</text>')
    p.append("</svg>")
    return "\n".join(p)


if __name__ == "__main__":
    out = Path(__file__).with_name("component_map.svg")
    out.write_text(build(), encoding="utf-8")
    print("wrote", out)
