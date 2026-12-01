"""The final report for the host, built ONLY from the stored allocation result.

It reads what the allocation saved (guests.final_status and guests.seats) and the dietary notes of the
guests who are attending, so the email, the dashboard and the database cannot disagree.

  * one line per guest:  G001 | ATTENDING | 2     (the number is the people attending: the guest plus
    their plus-ones; 0 for DECLINED, WAITLISTED and NO_REPLY)
  * the total headcount, including plus-ones: the sum of those numbers
  * a count of each dietary requirement among the ATTENDING parties. A requirement is counted once per
    attending guest record (a guest's reply may also cover their plus-ones; the number of people with the
    same requirement inside one party is not known).
"""
import json
import re
from dataclasses import dataclass, field

from . import policy


@dataclass(frozen=True)
class ReportLine:
    guest_id: str
    final_status: str
    headcount: int

    def text(self) -> str:
        return f"{self.guest_id} | {self.final_status} | {self.headcount}"


@dataclass
class FinalReport:
    lines: list[ReportLine] = field(default_factory=list)
    total_headcount: int = 0
    dietary: list[tuple[str, int]] = field(default_factory=list)   # (requirement, number of attending guests)

    def as_dict(self) -> dict:
        return {
            "lines": [{"guest_id": l.guest_id, "final_status": l.final_status, "headcount": l.headcount}
                      for l in self.lines],
            "total_headcount": self.total_headcount,
            "dietary": [{"requirement": r, "count": c} for r, c in self.dietary],
        }


class ReportNotReady(Exception):
    """The allocation has not been stored for every guest yet."""


def requirement_key(text: str) -> str:
    """Same requirement written differently ('Gluten-free', 'gluten free') counts as one."""
    return re.sub(r"[\s_\-]+", " ", text.strip().lower())


def build_report(rows) -> FinalReport:
    """rows: guests of one event in roster order, with guest_id, final_status, seats, dietary (JSON text)."""
    report = FinalReport()
    counts: dict[str, int] = {}
    labels: dict[str, str] = {}
    for r in rows:
        status = r["final_status"]
        if status is None:
            raise ReportNotReady(f"guest {r['guest_id']} has no final status yet")
        headcount = r["seats"] if status == policy.FINAL_ATTENDING else 0
        report.lines.append(ReportLine(r["guest_id"], status, headcount))
        report.total_headcount += headcount
        if status == policy.FINAL_ATTENDING:
            for item in {requirement_key(d): d for d in json.loads(r["dietary"] or "[]")}.items():
                key, label = item
                counts[key] = counts.get(key, 0) + 1
                labels.setdefault(key, " ".join(label.split()))
    report.dietary = sorted(((labels[k], n) for k, n in counts.items()), key=lambda x: (-x[1], x[0].lower()))
    return report
