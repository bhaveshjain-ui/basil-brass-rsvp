"""Ready-made events, so the dashboard has something to show and every feature can be tried without uploading a file.

They are ordinary events (same tables, same rules); only the Event ID prefix EVENT- marks them. All guest
addresses are @example.com, and email is simulated unless real email was switched on deliberately.
"""
from .repository import EventExistsError, create_event
from .roster import Event, Guest

PREFIX = "EVENT-"


def _guests(rows):
    return [Guest(g, n, e, v == "Yes") for g, n, e, v in rows]


SAMPLES = [
    (
        Event("EVENT-01", "Annual Client Dinner", 60, "host@example.com", 15, 45),
        _guests([
            ("G001", "Neha Joshi", "neha.joshi@example.com", "Yes"),
            ("G002", "Vikram Shah", "vikram@example.com", "No"),
            ("G003", "Meera Iyer", "meera@example.com", "No"),
            ("G004", "Rohan Desai", "rohan@example.com", "Yes"),
            ("G005", "Isha Kulkarni", "isha@example.com", "No"),
            ("G006", "Sameer Joshi", "sameer@example.com", "No"),
        ]),
    ),
    (
        # tight capacity on purpose: shows VIP priority and waitlisting once replies come in
        Event("EVENT-02", "Product Launch Gala", 6, "events@example.com", 30, 120),
        _guests([
            ("L001", "Anika Rao", "anika@example.com", "Yes"),
            ("L002", "Karan Mehta", "karan@example.com", "Yes"),
            ("L003", "Priya Nair", "priya@example.com", "Yes"),
            ("L004", "Arjun Patil", "arjun@example.com", "No"),
            ("L005", "Sana Qureshi", "sana@example.com", "No"),
            ("L006", "Dev Malhotra", "dev@example.com", "No"),
            ("L007", "Tara Bhatt", "tara@example.com", "No"),
            ("L008", "Imran Sheikh", "imran@example.com", "No"),
        ]),
    ),
    (
        Event("EVENT-03", "Wedding Reception", 120, "family@example.com", 60, 240),
        _guests([
            ("W001", "Ritu Agarwal", "ritu@example.com", "Yes"),
            ("W002", "Manish Kapoor", "manish@example.com", "Yes"),
            ("W003", "Kavya Menon", "kavya@example.com", "No"),
            ("W004", "Harsh Vora", "harsh@example.com", "No"),
            ("W005", "Pooja Deshmukh", "pooja@example.com", "No"),
            ("W006", "Nikhil Gupta", "nikhil@example.com", "No"),
            ("W007", "Aditi Sinha", "aditi@example.com", "No"),
            ("W008", "Rahul Verma", "rahul@example.com", "No"),
            ("W009", "Sneha Pillai", "sneha@example.com", "No"),
            ("W010", "Omkar Kale", "omkar@example.com", "No"),
        ]),
    ),
]


def add_samples(conn) -> dict:
    """Create the ready-made events that do not exist yet. Safe to call repeatedly."""
    created, existing = [], []
    for event, guests in SAMPLES:
        try:
            create_event(conn, event, guests)
            created.append(event.event_id)
        except EventExistsError:
            existing.append(event.event_id)
    return {"created": created, "already_there": existing}


def reset_sample(conn, event_id: str) -> bool:
    """Put one sample event back to its fresh state: delete it (its guests, emails and replies go with it), delete the
    inbox messages that were addressed to it, and create it again. Only EVENT-0n events can be reset."""
    wanted = event_id.strip().upper()
    match = next(((e, g) for e, g in SAMPLES if e.event_id.upper() == wanted), None)
    if not match:
        return False
    event, guests = match
    with conn:
        conn.execute("DELETE FROM events WHERE lower(event_id) = lower(?)", (event.event_id,))
        conn.execute("DELETE FROM inbox_messages WHERE subject LIKE ?", (f"%[{event.event_id}]%",))
    create_event(conn, event, guests)
    return True
