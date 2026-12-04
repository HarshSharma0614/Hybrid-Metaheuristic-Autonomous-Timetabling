"""
solver/objective.py - how "good" a valid timetable is (soft constraints).

Hard rules decide whether a timetable is ALLOWED. Soft constraints decide how
GOOD an allowed timetable is. Each soft constraint counts "bad things" (its raw
penalty), and the admin chooses a weight for each one:

    score = sum over enabled constraints of (weight x raw penalty)

Lower is better; 0 would be a perfect timetable.

The seven soft constraints
    teacher_preference  a class is outside its teacher's preferred slots
    student_gaps        empty periods between two classes of a section on one day
    balanced_days       a section has very busy and very quiet days
    early_late          a class in the first or last period of the day
    teacher_idle        empty periods between two classes of a teacher on one day
    room_changes        a section changes room between consecutive classes on a day
    weekly_spread       the same course meets more than once on the same day

The small `*_penalty` functions below are used both by `evaluate()` (which scores
a whole timetable from scratch) and by the Simulated Annealing optimiser (which
re-scores only the parts a move touches), so the two always agree.
"""
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from extensions import db
from models import ConstraintSetting

# key, name stored in the database, description, default weight
SOFT_CONSTRAINTS = [
    ("teacher_preference", "Teacher preferences",
     "Penalise classes placed outside a teacher's preferred slots.", 5),
    ("student_gaps", "Student gaps",
     "Penalise empty periods between two classes of the same section on one day.", 4),
    ("balanced_days", "Balanced days",
     "Penalise sections that have very busy days and very quiet days.", 3),
    ("early_late", "Early and late classes",
     "Penalise classes in the first or last period of the day.", 2),
    ("teacher_idle", "Teacher idle time",
     "Penalise empty periods between two classes of the same teacher on one day.", 2),
    ("room_changes", "Room changes",
     "Penalise sections that change room between consecutive classes on a day.", 1),
    ("weekly_spread", "Weekly spread",
     "Penalise a course having more than one class on the same day.", 3),
]
KEYS = [key for key, _, _, _ in SOFT_CONSTRAINTS]
KEY_BY_NAME = {name: key for key, name, _, _ in SOFT_CONSTRAINTS}
DEFAULT_WEIGHTS = {key: weight for key, _, _, weight in SOFT_CONSTRAINTS}


# ---------------------------------------------------------------- settings
def ensure_default_settings():
    """Create any missing rows in the constraint_settings table. Returns how many were added."""
    existing = {s.name for s in ConstraintSetting.query.all()}
    added = 0
    for _, name, description, weight in SOFT_CONSTRAINTS:
        if name not in existing:
            db.session.add(ConstraintSetting(name=name, description=description, enabled=True, weight=weight))
            added += 1
    if added:
        db.session.commit()
    return added


def load_weights():
    """
    The weight to use for each soft constraint: the admin's number, or 0 when it is
    switched off. Returns {key: weight}.
    """
    ensure_default_settings()
    weights = {key: 0 for key in KEYS}
    for setting in ConstraintSetting.query.all():
        key = KEY_BY_NAME.get(setting.name)
        if key:
            weights[key] = setting.weight if setting.enabled else 0
    return weights


# ------------------------------------------------ small penalty functions
def gap_penalty(period_indexes):
    """Empty periods between the first and last class of one day."""
    if len(period_indexes) < 2:
        return 0
    return max(period_indexes) - min(period_indexes) + 1 - len(period_indexes)


def room_change_penalty(period_room_pairs):
    """Number of times consecutive classes (in time order) are in different rooms."""
    ordered = sorted(period_room_pairs)
    return sum(1 for a, b in zip(ordered, ordered[1:]) if a[1] != b[1])


def balance_penalty(day_counts, days):
    """Sum of squared distances of each day's class count from the weekly average."""
    if not day_counts:
        return 0.0
    mean = sum(day_counts.values()) / len(days)
    return sum((day_counts.get(day, 0) - mean) ** 2 for day in days)


def spread_penalty(day_counts):
    """Extra classes of one course on a day beyond the first."""
    return sum(n - 1 for n in day_counts.values() if n > 1)


def teacher_slot_penalty(problem, teacher_id, slot_id):
    """
    Soft preference penalty for placing `teacher_id` in `slot_id`.
    Manual Teacher.preferred_slots is always preserved first. Optional ML
    preference scores contribute ONLY as a soft penalty and never override
    hard availability, clash, or weekly workload constraints.
    """
    teacher = problem.teachers[teacher_id]
    base = 1.0 if (teacher.preferred and slot_id not in teacher.preferred) else 0.0
    ml_scores = getattr(problem, "ml_teacher_slot_penalties", None)
    if ml_scores:
        ml_pen = float(ml_scores.get((teacher_id, slot_id), 0.0))
        if not teacher.preferred:
            return ml_pen
        return base + 0.25 * ml_pen
    return base


# ------------------------------------------------------------- slot facts
@dataclass
class SlotFacts:
    """Facts about time slots that the penalties need (computed once)."""
    day: dict = field(default_factory=dict)          # slot id -> day name
    index: dict = field(default_factory=dict)        # slot id -> period number
    edge: set = field(default_factory=set)           # slot ids that are a first or last period
    days: list = field(default_factory=list)         # day names that have slots


def slot_facts(problem):
    facts = SlotFacts()
    by_day = defaultdict(list)
    for slot in problem.slots.values():
        facts.day[slot.id] = slot.day
        facts.index[slot.id] = slot.index
        by_day[slot.day].append(slot)
    facts.days = sorted(by_day, key=lambda d: min(s.id for s in by_day[d]))
    for slots in by_day.values():
        first, last = min(s.index for s in slots), max(s.index for s in slots)
        facts.edge.update(s.id for s in slots if s.index in (first, last))
    return facts


# ------------------------------------------------------------ full score
@dataclass
class Score:
    raw: dict            # key -> raw penalty (unweighted)
    weighted: dict       # key -> weight x raw
    total: float

    def to_dict(self):
        return {"raw": {k: round(v, 3) for k, v in self.raw.items()},
                "weighted": {k: round(v, 3) for k, v in self.weighted.items()},
                "total": round(self.total, 3)}


def evaluate(problem, assignments, weights, facts=None):
    """Score a whole timetable from scratch. Lower is better."""
    facts = facts or slot_facts(problem)
    raw = {key: 0.0 for key in KEYS}

    by_section_day, by_teacher_day = defaultdict(list), defaultdict(list)
    section_days, course_days = defaultdict(Counter), defaultdict(Counter)

    for a in assignments:
        day, index = facts.day[a.slot_id], facts.index[a.slot_id]
        raw["teacher_preference"] += teacher_slot_penalty(problem, a.teacher_id, a.slot_id)
        if a.slot_id in facts.edge:
            raw["early_late"] += 1
        by_section_day[(a.section_id, day)].append((index, a.room_id))
        by_teacher_day[(a.teacher_id, day)].append(index)
        section_days[a.section_id][day] += 1
        course_days[(a.course_id, a.section_id)][day] += 1

    for pairs in by_section_day.values():
        raw["student_gaps"] += gap_penalty([i for i, _ in pairs])
        raw["room_changes"] += room_change_penalty(pairs)
    for indexes in by_teacher_day.values():
        raw["teacher_idle"] += gap_penalty(indexes)
    for counts in section_days.values():
        raw["balanced_days"] += balance_penalty(counts, facts.days)
    for counts in course_days.values():
        raw["weekly_spread"] += spread_penalty(counts)

    weighted = {key: weights.get(key, 0) * raw[key] for key in KEYS}
    return Score(raw, weighted, sum(weighted.values()))
