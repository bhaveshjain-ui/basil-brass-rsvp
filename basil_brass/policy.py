"""The single source of truth for statuses and the rules about them.

Guest RSVP status (guests.status), as the system knows it during the RSVP window:
  PENDING                      no reply yet
  YES / NO                     clear answers (the latest clear answer wins)
  UNCLEAR                      replied, but not clearly; one clarification email will be sent
  UNCLEAR_AFTER_CLARIFICATION  still unclear after the clarification; counts as NOT attending
  STOP                         asked not to be contacted; overrides everything, permanent

Final report statuses (used later, when the window closes) are only these four:
  ATTENDING, DECLINED, WAITLISTED, NO_REPLY
Reasons are kept internally so the final report can say DECLINED while the database,
dashboard and logs still know WHY.

Decided by the owner (see project notes): a guest who is unclear after the clarification is shown as
DECLINED in the final report and tagged UNCLEAR_AFTER_CLARIFICATION internally.
"""

PENDING = "PENDING"
YES = "YES"
NO = "NO"
UNCLEAR = "UNCLEAR"
UNCLEAR_AFTER_CLARIFICATION = "UNCLEAR_AFTER_CLARIFICATION"
STOP = "STOP"

FINAL_ATTENDING = "ATTENDING"
FINAL_DECLINED = "DECLINED"
FINAL_WAITLISTED = "WAITLISTED"
FINAL_NO_REPLY = "NO_REPLY"

# reasons stored internally next to a final status
REASON_EXPLICIT_NO = "EXPLICIT_NO"
REASON_STOP = "STOP"
REASON_UNCLEAR_AFTER_CLARIFICATION = "UNCLEAR_AFTER_CLARIFICATION"

# Clarification email progress (guests.clarification_status)
CLARIFICATION_NONE = "NONE"              # not needed or not sent yet
CLARIFICATION_SENT = "SENT"              # sent, waiting for the guest
CLARIFICATION_ANSWERED = "ANSWERED"      # the guest then gave a clear YES / NO / STOP
CLARIFICATION_UNRESOLVED = "UNRESOLVED"  # the guest's answer was still unclear

# Why a guest is WAITLISTED
REASON_PARTY_DOES_NOT_FIT = "PARTY_DOES_NOT_FIT"

# Follow-up email kinds (email_logs.kind)
KIND_REMINDER_1 = "REMINDER_1"
KIND_REMINDER_2 = "REMINDER_2"
KIND_CLARIFICATION = "CLARIFICATION"
KIND_WAITLIST_NOTICE = "WAITLIST_NOTICE"
KIND_FINAL_HEADCOUNT = "FINAL_HEADCOUNT"   # the one report to the host
KIND_ESCALATION = "ESCALATION"             # one per VIP who never replied, to the host
MAX_HOST_EMAIL_ATTEMPTS = 10               # host emails matter more than guest emails: keep trying
FOLLOWUP_KINDS = (KIND_REMINDER_1, KIND_REMINDER_2, KIND_CLARIFICATION)
MAX_REMINDERS = 2

# Never email these guests again.
NO_CONTACT_STATUSES = (STOP,)


def outcome_at_close(status: str) -> tuple[str, str | None] | None:
    """(final status, internal reason) for a guest when the RSVP window closes.

    Returns None for YES: those guests are placed by the allocation (ATTENDING or WAITLISTED).
      NO                          -> DECLINED, EXPLICIT_NO
      STOP                        -> DECLINED, STOP
      UNCLEAR_AFTER_CLARIFICATION -> DECLINED, UNCLEAR_AFTER_CLARIFICATION
      UNCLEAR (still unresolved)  -> DECLINED, UNCLEAR_AFTER_CLARIFICATION  (owner-confirmed: same tag)
      PENDING (never replied)     -> NO_REPLY
    """
    if status == YES:
        return None
    if status == UNCLEAR:
        return FINAL_DECLINED, REASON_UNCLEAR_AFTER_CLARIFICATION
    if status == PENDING:
        return FINAL_NO_REPLY, None
    return decided_outcome(status)


def decided_outcome(status: str) -> tuple[str, str] | None:
    """(final status, internal reason) for guests whose outcome is already settled as not attending.

    YES is decided by the allocation (seats), and PENDING/UNCLEAR only at window close,
    so those return None here.
    """
    return {
        NO: (FINAL_DECLINED, REASON_EXPLICIT_NO),
        STOP: (FINAL_DECLINED, REASON_STOP),
        UNCLEAR_AFTER_CLARIFICATION: (FINAL_DECLINED, REASON_UNCLEAR_AFTER_CLARIFICATION),
    }.get(status)
