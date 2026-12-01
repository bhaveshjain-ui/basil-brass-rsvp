# Controlled real-email test: step by step

**Goal:** prove that the system works with a *real* mailbox: real sending, real replies from a normal mail app, real reminders, a real close. Small and safe: one throw-away mailbox, three test addresses you control, one 20-minute event. About 60 minutes in total, of which about 25 are waiting.

**What this test proves:** SMTP sending works, IMAP reading works, replies written in a real mail app are understood and matched, reminders / clarification / waitlist / final report arrive on time.
**What it does not cover:** the Claude API (the built-in rules read replies), large guest lists, spam-filter behaviour at scale.

> This plan was audited against the code and rehearsed in real-email mode against fake mail servers (`tests/test_smtp_imap_rehearsal.py`). The rehearsal shows what the app does; it cannot show how your provider behaves.

## Safety rules (please read)

1. **Use a brand-new throw-away mailbox (the *system mailbox*), never your real inbox.** The app reads **every unread message** in it, stores it in the local database (including its text), and marks it as read. Anything that is not a guest reply is kept as "Unmatched" and ignored: the app never answers it.
2. **None of the guests (A, B, C) and not the host may be the system mailbox itself.** The system would receive its own invitation and read it as the guest's reply.
3. **Use only your own addresses as guests** (or people who agreed). Real emails are really sent and cannot be recalled.
4. **Nothing is saved on disk by these instructions.** Passwords live only in the PowerShell window you start the app from; closing it forgets them.
5. In real-email mode the time-travel buttons and the "Simulate a guest reply" box are switched off (the app refuses them), so the test takes real time (about 25 minutes).
6. Stop at any time with `Ctrl+C` in the window running the app.
7. **The app cannot quietly switch itself back to simulated mode.** If it is in real mode and anything is wrong (a typo in the mode, a missing setting, a wrong password, an unreachable mailbox), it sends nothing and shows an error. The only way to end up in simulated mode is to *not set* the mode at all (for example, pasting the settings into a different window); the dashboard then says **SIMULATED**, and Step 3 tells you to check that.

## What you need

- A new free mailbox for the system, with SMTP and IMAP access and an **app password** (usually requires 2-step verification; look for "app password" and "IMAP" in the provider's help). Gmail, Outlook.com and Yahoo are known to the check script; other providers work if you know their server names.
- **Three guest addresses you can reply from**, call them **A**, **B**, **C**. Replies must come from exactly these addresses (Gmail "+tag" aliases do not work, because your reply then comes from the base address).
- **A host address** that receives the reports (it may be one of A, B, C, but a fourth address is clearer).

## Step 1: check the system mailbox (10 minutes)

In PowerShell, in the project folder (`C:\Users\ACER\Desktop\Mesa\Basil&Brass`), run:

```powershell
python -m scripts.check_mailbox --send-test
```

It asks for the system mailbox address and its app password (typed hidden, never printed or saved), checks that sending and reading both log in, and **reads the mailbox without changing anything** (it never marks mail as read). It stops with a PROBLEM if the mailbox already contains unread mail. Then it sends **one** test email to the mailbox itself and finds it again.

Pass: every line says `OK`, including `Round trip works`. At the end it prints 13 lines starting with `$env:`. **Keep them** for Step 3.

**Important:** the test email stays in the mailbox. Open the mailbox and **delete it** (subject starts `[TEST] Basil & Brass mailbox check`) before Step 3; otherwise the app will list it under "Unmatched replies" (harmless, but confusing). If you have to run the check again, leftover test emails give only a warning, not a failure.

If a line says `PROBLEM`, fix that first; it explains what to do. Do not go on until it passes.

## Step 2: prepare the roster (10 minutes)

Make your own copy, so the sample stays untouched:

```powershell
Copy-Item sample_data\valid_roster.xlsx real_test_roster.xlsx
```

Open `real_test_roster.xlsx` in Excel and edit it. **The sample contains 6 guests with `@example.com` addresses. You must delete 3 of those rows and replace the other 3 with your own addresses, or real emails will go to `example.com`.**

**Event sheet** (one row, keep the headers):

| Event ID | Event Name | Venue Capacity | Host Email | Reminder Gap (minutes) | RSVP Window (minutes) |
|---|---|---|---|---|---|
| EV-LIVE1 | Live Test | 2 | *host address* | 5 | 20 |

**Guests sheet** (exactly 3 guests, keep the headers):

| ID | Name | Email | VIP |
|---|---|---|---|
| G001 | Guest A | *address A* | Yes |
| G002 | Guest B | *address B* | Yes |
| G003 | Guest C | *address C* | No |

Why this shape: capacity 2 forces a waitlist; B is a **silent VIP** (reminders, then an escalation); C says "maybe" first (clarification) and ends waitlisted.

## Step 3: start the app in real-email mode (5 minutes)

Open **one** PowerShell window in the project folder. Paste the 13 `$env:` lines from Step 1. In the two password lines replace `PASTE-THE-APP-PASSWORD-HERE` with the app password: **keep the single quotes and type the password without spaces**. Then:

```powershell
python app.py
```

Open http://127.0.0.1:8000, upload `real_test_roster.xlsx` and click **Validate file**. **Stop if the summary is not exactly:** 3 guests, 2 VIPs, 1 non-VIP, venue capacity 2, RSVP window 20 minutes, reminder interval 5 minutes. Then **Create event**.

On the event page check two things **before** sending anything:
- The Invitations card says **"Email mode: SMTP. Real emails will be sent to guests."** If it says SIMULATED, the settings did not reach the app: stop (`Ctrl+C`) and redo this step in the same window.
- The **Guests** table lists exactly your three addresses and nothing else.

## Step 4: the 25-minute run

The dashboard does **not refresh by itself**: reload the page (F5) to see changes. The app checks the mailbox and sends due emails every 15 seconds; the **Run scheduler now** button does the same immediately.

Click **Send invitations** and note the time (this is minute 0). Then:

| Minute | You do | You should see |
|---|---|---|
| 0 | Click **Send invitations** | Each of A, B, C gets `[EV-LIVE1] RSVP Confirmation – Live Test` within about a minute (check the spam folder too). The Email log shows 3 emails `SENT`, "Sent via: SMTP". |
| 1-3 | From **A**, press normal **Reply** (keep the subject) and write: `Yes, bringing my wife. We are both vegetarian` | After a refresh: A is YES, +1, Vegetarian. |
| 1-3 | From **C**, reply: `Maybe, let me check` | C is UNCLEAR. |
| about 4 | C receives `[EV-LIVE1] RSVP Clarification – Live Test`. Reply from C: `Yes, count me in` | C becomes YES. **Do not reply from B.** |
| about 5-6 | Wait | B receives `[EV-LIVE1] RSVP Reminder – Live Test`. A and C get no reminder. |
| about 10-11 | Wait | B receives `[EV-LIVE1] Final RSVP Reminder – Live Test`. Nobody gets a third. |
| about 20 | Wait (the pass after minute 20, within 15 s) | **Host** receives two emails, in this order: `[EV-LIVE1] ESCALATION [G002]` then `[EV-LIVE1] Final headcount`. **C** receives `[EV-LIVE1] Waitlist – Live Test`. |

The `Final headcount` email must read exactly:

```
Final headcount for Live Test (EV-LIVE1)

G001 | ATTENDING | 2
G002 | NO_REPLY | 0
G003 | WAITLISTED | 0

Total confirmed headcount (including plus-ones): 2

Dietary requirements:
Vegetarian: 1
```

After the close, wait 5 more minutes and refresh: **nothing else** may arrive for anyone.

## Pass checklist

- [ ] A, B, C each got **exactly one** invitation.
- [ ] A and C got **no** reminders; B got **exactly two** (about 5 minutes apart).
- [ ] C got **exactly one** clarification.
- [ ] A's real reply (from a normal mail app) was read as YES, +1, vegetarian.
- [ ] Host got **exactly one** `Final headcount` with the text above, and **exactly one** escalation for G002.
- [ ] C got **exactly one** waitlist email; A and B got nothing at close.
- [ ] No email arrived after the close.
- [ ] Dashboard: the Email log shows every email as `SENT` and "Sent via: SMTP" (none "SIMULATED", none `FAILED`); "Report to the host" shows the report and the escalation as SENT.
- [ ] On the **Guest replies** panel, A's reply shows **Matched by** `message-id…` or `subject+sender`. Both are fine: some providers replace the message identifier, in which case the **subject line** does the matching.

## Optional extras (10 more minutes, with a new event ID such as EV-LIVE2)

- Reply from a **phone** mail app and from a **web** mail app (HTML replies, signatures, quoted text).
- From one address, send `Please stop emailing me`, then check that address gets nothing more.
- Send a message to the system mailbox from an address that is **not** a guest: it should appear under **Unmatched replies** and nothing else should happen.
- Reply to an invitation but **change the subject**. This only works if your provider kept the message identifier; if it replaced it, the reply is listed as Unmatched (`no_event_info`). So **always keep the subject when replying**, and tell your real guests to do the same.

## If something goes wrong

Stop the app (`Ctrl+C`). Look at the dashboard first: the **Email log** shows any `FAILED` email with its error, and **Unmatched replies** (home page) shows any reply that could not be matched, and why.

| Symptom | Likely cause |
|---|---|
| Dashboard says SIMULATED | The `$env:` lines were pasted into a different window than the one running `python app.py` |
| Dashboard says "INVALID" or invitations say "Email is not configured" | A setting is missing or misspelt (read the message); nothing was sent |
| Invitations show `FAILED` | Wrong app password or sender (read the error in the Email log); SMTP access not enabled; nothing is lost, click **Retry** after fixing |
| Invitation never arrives but shows SENT | Spam folder, or the provider delayed it |
| Replies are not read and nothing shows as Unmatched | IMAP access not enabled, or the reply did not reach the system mailbox. The scheduler then reports "Could not read the inbox, so nothing was sent" (visible after **Run scheduler now**) and sends **no** reminders until reading works |
| A reply shows under Unmatched | It came from a different address than the guest's, or the subject was changed and the provider replaced the message identifier |
| Reply read as UNCLEAR | Unusual wording; expected sometimes, and a clarification follows |

## Clean-up

1. Close the PowerShell window (this forgets the passwords).
2. Delete the throw-away mailbox, or at least revoke its app password.
3. Delete the project's `data` folder (it holds the test replies, and any unrelated mail the app read) and `real_test_roster.xlsx` if you want a clean start.

## Known gaps (not verified against a real provider)

- The app does not add a `Date` header to the emails it sends. Gmail and most providers add one themselves, but this has not been confirmed with a real server. If invitations are rejected or land in spam, tell me.
- Providers that replace the message identifier turn thread-matching off; the subject line then does the matching (see the checklist).
- Replies from many real mail apps and languages have only been tested in synthetic form (plain text and a simple HTML example).

## What "passed" means, and what next

If every box is ticked, the real mail connection works for a small event. The next step is a **rehearsal with 5 to 10 trusted people** and a window of a few hours, still with a throw-away mailbox. Only then use a real guest list.
