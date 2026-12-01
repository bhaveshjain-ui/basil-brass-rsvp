"""The seat allocation engine: a pure function with no database, email or AI.

Rules (owner-confirmed, see policy.py):
  * Plus-ones take seats: a party is the guest plus their plus-ones, and capacity applies to all of them.
  * VIPs are considered first, then everyone else. Within each group, in the order of the guest's first YES.
  * A party either fits entirely in the seats still free, or the WHOLE party is waitlisted. Never split.
  * A party that does not fit is skipped and the allocation carries on, so later, smaller parties can still
    take the remaining seats.
  * The total of seated people never exceeds capacity.

The same function produces the provisional preview before the window closes and the final result at
close, so the two can never follow different rules.
"""
from dataclasses import dataclass

ATTENDING = "ATTENDING"
WAITLISTED = "WAITLISTED"


@dataclass(frozen=True)
class Party:
    key: int            # caller's identifier (the guest's row id)
    is_vip: bool
    seats: int          # the guest plus plus-ones, at least 1
    order: tuple        # place in line within VIP / non-VIP (first YES time, then row id)


@dataclass(frozen=True)
class Placement:
    key: int
    status: str         # ATTENDING or WAITLISTED
    seats: int          # seats granted: the whole party, or 0
    rank: int           # 1-based position in priority order


def priority_order(parties: list[Party]) -> list[Party]:
    return sorted(parties, key=lambda p: (not p.is_vip, p.order))


def allocate(parties: list[Party], capacity: int) -> dict[int, Placement]:
    if capacity < 0:
        raise ValueError("capacity cannot be negative")
    remaining = capacity
    placements: dict[int, Placement] = {}
    for rank, party in enumerate(priority_order(parties), start=1):
        if party.seats < 1:
            raise ValueError("a party has at least one seat")
        if party.seats <= remaining:
            remaining -= party.seats
            placements[party.key] = Placement(party.key, ATTENDING, party.seats, rank)
        else:
            placements[party.key] = Placement(party.key, WAITLISTED, 0, rank)
    return placements
