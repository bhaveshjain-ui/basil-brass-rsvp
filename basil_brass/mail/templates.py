"""Email wording. Every subject starts with the event ID, e.g. "[EV-01] RSVP Confirmation – Annual Dinner"."""
from email.utils import make_msgid

from ..roster import format_duration
from .message import OutgoingMessage


def subject_prefix(event_id: str) -> str:
    return f"[{event_id}]"


def new_message_id(from_address: str) -> str:
    domain = from_address.rsplit("@", 1)[-1] if "@" in from_address else None
    return make_msgid(domain=domain)


def build_invitation(*, event_id: str, event_name: str, rsvp_window_minutes: int,
                     guest_name: str, guest_email: str, from_address: str) -> OutgoingMessage:
    subject = f"{subject_prefix(event_id)} RSVP Confirmation – {event_name}"
    body = f"""Dear {guest_name},

You are invited to {event_name}.

To help us plan, please reply directly to this email and tell us:

  1. Are you attending?
  2. Are you bringing anyone? If yes, how many people?
  3. Do you have any dietary requirements?

You can answer in your own words, for example: "Yes, I'll be there with my wife. She is vegetarian."

Please reply within {format_duration(rsvp_window_minutes)} of receiving this email. Just hit Reply and keep the subject line as it is, so we can match your answer to the right event.

Thank you,
Basil & Brass Events
"""
    return OutgoingMessage(to=guest_email, subject=subject, body=body,
                           message_id=new_message_id(from_address))


def _signature() -> str:
    return "Thank you,\nBasil & Brass Events\n"


def build_reminder(*, number: int, event_id: str, event_name: str, minutes_left: int, guest_name: str,
                   guest_email: str, from_address: str, in_reply_to: str | None = None) -> OutgoingMessage:
    """number 1 = first reminder, 2 = second (and last) reminder."""
    left = format_duration(max(minutes_left, 1))
    if number == 1:
        subject = f"{subject_prefix(event_id)} RSVP Reminder \u2013 {event_name}"
        intro = (f"We have not yet heard back from you about {event_name}. "
                 f"We would be grateful for your answer; the RSVP window closes in about {left}.")
    else:
        subject = f"{subject_prefix(event_id)} Final RSVP Reminder \u2013 {event_name}"
        intro = (f"This is our final reminder about {event_name}: we still need your answer, "
                 f"and the RSVP window closes in about {left}. We will not write to you again about this.")
    body = f"""Dear {guest_name},

{intro}

Please reply directly to this email and tell us:

  1. Are you attending?
  2. Are you bringing anyone? If yes, how many people?
  3. Do you have any dietary requirements?

If you cannot make it, a short "No" is enough. Keep the subject line as it is so we can match your answer to the right event.

{_signature()}"""
    return OutgoingMessage(to=guest_email, subject=subject, body=body,
                           message_id=new_message_id(from_address), in_reply_to=in_reply_to)


def build_clarification(*, event_id: str, event_name: str, guest_name: str, guest_email: str,
                        from_address: str, in_reply_to: str | None = None) -> OutgoingMessage:
    subject = f"{subject_prefix(event_id)} RSVP Clarification \u2013 {event_name}"
    body = f"""Dear {guest_name},

Thank you for your reply about {event_name}. We were not able to tell from it whether you will be attending.

Could you please reply directly to this email with a clear answer:

  1. Will you be attending: Yes or No?
  2. If yes, are you bringing anyone, and how many people?
  3. Any dietary requirements?

This is the only clarification we will send. If we cannot confirm your attendance, we will have to note you as not attending.

{_signature()}"""
    return OutgoingMessage(to=guest_email, subject=subject, body=body,
                           message_id=new_message_id(from_address), in_reply_to=in_reply_to)


def build_waitlist_notice(*, event_id: str, event_name: str, guest_name: str, guest_email: str,
                          party_size: int, from_address: str, in_reply_to: str | None = None) -> OutgoingMessage:
    subject = f"{subject_prefix(event_id)} Waitlist \u2013 {event_name}"
    who = "you" if party_size <= 1 else f"you and your party ({party_size} people in total)"
    body = f"""Dear {guest_name},

Thank you for replying to our invitation to {event_name}.

The venue is now at capacity, so we are sorry to say that we cannot confirm a place for {who}. You have been placed on the WAITLIST.

Being on the waitlist does NOT mean you have a seat. Please do not plan to attend unless you hear from us again.

{_signature()}"""
    return OutgoingMessage(to=guest_email, subject=subject, body=body,
                           message_id=new_message_id(from_address), in_reply_to=in_reply_to)


def build_final_headcount(*, event_id: str, event_name: str, host_email: str, report, from_address: str) -> OutgoingMessage:
    """The one email the host receives when the window closes: a line per guest, the total headcount
    including plus-ones, and the count of each dietary requirement."""
    subject = f"{subject_prefix(event_id)} Final headcount"
    guest_lines = "\n".join(line.text() for line in report.lines)
    if report.dietary:
        dietary = "Dietary requirements:\n" + "\n".join(f"{name}: {count}" for name, count in report.dietary)
    else:
        dietary = "Dietary requirements: none"
    body = f"""Final headcount for {event_name} ({event_id})

{guest_lines}

Total headcount: {report.total_headcount}
Total confirmed headcount (including plus-ones): {report.total_headcount}

{dietary}
"""
    return OutgoingMessage(to=host_email, subject=subject, body=body, message_id=new_message_id(from_address))


def build_escalation(*, event_id: str, event_name: str, host_email: str, guest_id: str, guest_name: str,
                     guest_email: str, from_address: str) -> OutgoingMessage:
    subject = f"{subject_prefix(event_id)} ESCALATION [{guest_id}]"
    body = f"""VIP guest did not respond: {guest_name} ({guest_id}, {guest_email})

The RSVP window for {event_name} ({event_id}) has closed and this VIP guest did not respond, even after our reminders.

They have been excluded from the final headcount: they are NOT counted. Whether to include them is your decision; if you want them there, please contact them yourself.
"""
    return OutgoingMessage(to=host_email, subject=subject, body=body, message_id=new_message_id(from_address))
