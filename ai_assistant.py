"""
ai_assistant.py - service layer behind the "AI Timetable Assistant" page.

Design:
  1. `gather_facts()` computes real numbers from the currently published
     timetable (or the latest run, if nothing is published): busiest day,
     idle time per teacher, room utilisation, soft-constraint penalties,
     failure reasons. Nothing here is invented.
  2. `answer()` matches the admin's question to the relevant fact(s) and
     returns a plain-language answer built only from those numbers.
  3. If an `ANTHROPIC_API_KEY` environment variable is set, `answer()` asks
     the model to phrase the answer in natural language - but it is only
     ever allowed to use the facts we computed in step 1, so it cannot
     invent data either. Without a key, the deterministic summary from
     step 2 is returned as-is. The key is read from the environment on the
     server only; it is never sent to the browser.
"""
import json
import os
import urllib.error
import urllib.request
from collections import Counter, defaultdict

from models import DAYS, Classroom, Generation, TimeSlot
from solver.objective import SOFT_CONSTRAINTS
from solver.quality import compute_quality
from solver.runner import latest_published
from timetable_view import load_cards

ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
ANTHROPIC_MODEL = "claude-sonnet-4-6"

SUGGESTED_QUESTIONS = [
    "Which day is the most overloaded?",
    "Which teacher has the highest idle time?",
    "Which rooms are underutilized?",
    "Why did the last generation fail?",
    "How can I reduce student gaps?",
    "What is the current timetable quality score?",
]


def _period_gaps(periods):
    """Given sorted period numbers used in one day, count the empty periods between them."""
    if len(periods) < 2:
        return 0
    return (periods[-1] - periods[0] + 1) - len(periods)


def gather_facts():
    """Real numbers about the current timetable, computed fresh from the database."""
    published = latest_published()
    last_generation = Generation.query.order_by(Generation.generated_at.desc()).first()
    facts = {"has_timetable": published is not None, "last_generation": None, "quality": None}

    if last_generation is not None:
        facts["last_generation"] = {
            "id": last_generation.id,
            "status": last_generation.status,
            "message": last_generation.message,
            "hard_violations": last_generation.hard_constraint_violations,
            "runtime_seconds": last_generation.runtime_seconds,
        }

    if published is None:
        return facts

    quality = compute_quality(published)
    facts["quality"] = quality

    cards = load_cards(published.id)
    per_day = Counter(c.day for c in cards)
    facts["classes_per_day"] = [{"day": d, "classes": per_day.get(d, 0)} for d in DAYS if d in per_day or True]
    facts["busiest_day"] = max(per_day.items(), key=lambda kv: kv[1])[0] if per_day else None
    facts["quietest_day"] = min(per_day.items(), key=lambda kv: kv[1])[0] if per_day else None

    # Teacher idle time: empty periods between a teacher's classes, per day.
    by_teacher_day = defaultdict(list)
    for c in cards:
        by_teacher_day[(c.teacher_name, c.day)].append(c.period)
    idle_by_teacher = Counter()
    for (teacher, _day), periods in by_teacher_day.items():
        idle_by_teacher[teacher] += _period_gaps(sorted(periods))
    facts["teacher_idle"] = sorted(
        ({"teacher": t, "idle_periods": n} for t, n in idle_by_teacher.items() if n > 0),
        key=lambda x: -x["idle_periods"])[:5]

    # Room utilisation: % of the week's slots each room is actually used.
    slot_count = TimeSlot.query.count()
    per_room = Counter(c.room_id for c in cards)
    rooms = [{"room": r.room_number, "percent": round(100 * per_room.get(r.id, 0) / slot_count, 1) if slot_count else 0}
             for r in Classroom.query.order_by(Classroom.room_number)]
    facts["room_utilization"] = sorted(rooms, key=lambda r: r["percent"])
    facts["underutilized_rooms"] = [r for r in facts["room_utilization"] if r["percent"] < 25][:5]

    # Soft-constraint penalties (already computed and saved by the solver).
    report = published.get_report()
    raw = report.get("soft", {}).get("after", {}).get("raw", {})
    names = {k: n for k, n, _, _ in SOFT_CONSTRAINTS}
    facts["soft_penalties"] = [{"name": names.get(k, k), "raw": round(v, 2)} for k, v in raw.items() if v]

    return facts


# ---------------------------------------------------------------- deterministic answers
def _fmt_list(items):
    return ", ".join(items) if items else "none"


def _deterministic_answer(question, facts):
    q = question.lower()

    if not facts["has_timetable"]:
        gen = facts["last_generation"]
        if gen and gen["status"] in ("infeasible", "failed"):
            return (f"There is no published timetable. The last run (#{gen['id']}) ended as "
                    f"'{gen['status']}': {gen['message']}")
        return "There is no published timetable yet. Generate one first, then ask me again."

    if any(w in q for w in ("fail", "why did", "infeasible")):
        gen = facts["last_generation"]
        if gen and gen["status"] in ("infeasible", "failed"):
            return f"The last run (#{gen['id']}) ended as '{gen['status']}': {gen['message']}"
        return "The last run completed successfully, with 0 hard-constraint violations."

    if "overload" in q or ("busiest" in q) or ("which day" in q and "most" in q):
        if facts.get("busiest_day"):
            per = {d["day"]: d["classes"] for d in facts["classes_per_day"]}
            return (f"{facts['busiest_day']} is the busiest day, with {per[facts['busiest_day']]} classes "
                    f"scheduled. {facts['quietest_day']} is the quietest, with {per.get(facts['quietest_day'], 0)}.")
        return "I don't have enough scheduled classes to judge which day is busiest."

    if "idle" in q and "teacher" in q:
        top = facts.get("teacher_idle") or []
        if not top:
            return "No teacher currently has idle gaps between classes on the same day - the schedule is tight."
        best = top[0]
        return (f"{best['teacher']} has the highest idle time: {best['idle_periods']} empty period(s) between "
                f"classes on the same day. Next highest: "
                + _fmt_list([f"{t['teacher']} ({t['idle_periods']})" for t in top[1:4]]) + ".")

    if "underutil" in q or ("room" in q and ("free" in q or "empty" in q or "utili" in q)):
        under = facts.get("underutilized_rooms") or []
        if not under:
            return "Every room is used in at least a quarter of the week's slots - none stand out as underutilised."
        return ("Rooms used least: " +
                _fmt_list([f"{r['room']} ({r['percent']}% of slots)" for r in under]) + ".")

    if "gap" in q and "reduce" in q:
        penalties = {p["name"]: p["raw"] for p in facts.get("soft_penalties", [])}
        gap_penalty = penalties.get("Student gaps")
        if not gap_penalty:
            return "Student gaps are already at 0 in the current timetable - there is nothing to reduce."
        return (f"The current timetable carries {gap_penalty:g} raw student-gap penalty points. Two levers help: "
                "raise the 'Student gaps' weight on the Constraint settings page before the next optimisation run, "
                "or run Simulated Annealing for more steps/time so it has more room to close gaps.")

    if "quality" in q or "score" in q:
        quality = facts.get("quality")
        if not quality:
            return "The latest run has no quality score yet (it may not have completed successfully)."
        bad = [b["text"] for b in quality["breakdown"] if b["status"] != "ok"]
        line = f"The current timetable quality score is {quality['score']}/100."
        if bad:
            line += " Points were lost to: " + _fmt_list(bad) + "."
        else:
            line += " Every check passes."
        return line

    if "move" in q and "class" in q:
        under = facts.get("underutilized_rooms") or []
        if under:
            return ("Classes in heavily used rooms could move to " +
                    _fmt_list([r["room"] for r in under]) + ", which have the most free slots this week.")
        return "Room usage is fairly even, so there is no obvious room to move classes into."

    # Fallback: a short state-of-the-timetable summary using only real numbers.
    quality = facts.get("quality")
    parts = []
    if quality:
        parts.append(f"quality score {quality['score']}/100")
    if facts.get("busiest_day"):
        parts.append(f"busiest day {facts['busiest_day']}")
    if facts.get("teacher_idle"):
        parts.append(f"highest teacher idle time: {facts['teacher_idle'][0]['teacher']}")
    if not parts:
        return "I don't have enough data yet to answer that. Try generating a timetable first."
    return ("I can answer questions about conflicts, idle time, room utilisation, day balance and generation "
            "failures using your real data. Right now: " + ", ".join(parts) + ".")


def _call_anthropic(question, facts):
    """Ask a real LLM to phrase the answer, grounded strictly in `facts`. Returns None on any failure."""
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        return None
    system = (
        "You are the AI Timetable Assistant inside a university scheduling tool. "
        "Answer the administrator's question in 2-4 sentences, using ONLY the JSON facts provided. "
        "Never invent numbers that are not in the facts. If the facts don't cover the question, say so."
    )
    body = json.dumps({
        "model": ANTHROPIC_MODEL,
        "max_tokens": 400,
        "system": system,
        "messages": [{"role": "user", "content": f"Facts: {json.dumps(facts, default=str)}\n\nQuestion: {question}"}],
    }).encode("utf-8")
    req = urllib.request.Request(ANTHROPIC_URL, data=body, method="POST", headers={
        "Content-Type": "application/json",
        "x-api-key": api_key,
        "anthropic-version": "2023-06-01",
    })
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        text_blocks = [b["text"] for b in data.get("content", []) if b.get("type") == "text"]
        return "\n".join(text_blocks).strip() or None
    except (urllib.error.URLError, ValueError, KeyError, TimeoutError):
        return None


def answer(question, facts=None):
    """Public entry point used by the /admin/ai-assistant route."""
    facts = facts if facts is not None else gather_facts()
    llm_text = _call_anthropic(question, facts)
    if llm_text:
        return {"text": llm_text, "source": "ai"}
    return {"text": _deterministic_answer(question, facts), "source": "data"}
