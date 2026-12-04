"""
routes/admin_data.py - the data the timetable is built from.

Each class below describes one kind of data (see routes/crud.py for how they
become pages): departments, teachers, classrooms, time slots, sections, courses.
"""
import json
import re

from flask import flash, redirect, render_template, request, url_for

from audit import record
from extensions import db
from models import (DAYS, MAX_SEMESTER, ROOM_TYPES, Classroom, Course, Department,
                    Section, Teacher, TimeSlot, TimetableEntry, User)
from routes.admin import admin_bp
from routes.crud import Resource, field, option, register_resource
from routes.crud_helpers import (as_int, clean_choice, clean_fk, clean_int, clean_text,
                                 clean_time, is_taken)
from slot_tools import add_slots, build_week_pattern


# --------------------------------------------------------------------------
# Small shared helpers
# --------------------------------------------------------------------------
def department_options():
    return [option(d.id, f"{d.code} - {d.name}") for d in Department.query.order_by(Department.code)]


def semester_options():
    return [option(n, f"Semester {n}") for n in range(1, MAX_SEMESTER + 1)]


def room_type_options():
    return [option(t, t.capitalize()) for t in ROOM_TYPES]


def _plural(count, word):
    return f"{count} {word}{'' if count == 1 else 's'}"


def build_slot_grid():
    """Arrange all time slots as a table: one row per period, one column per day."""
    slots = TimeSlot.query.all()
    days = [d for d in DAYS if any(s.day == d for s in slots)]
    lookup = {(s.day, s.slot_index): s for s in slots}
    periods = []
    for index in sorted({s.slot_index for s in slots}):
        cells = {d: lookup.get((d, index)) for d in days}
        first = next(s for s in cells.values() if s)
        periods.append({"index": index, "time": f"{first.start_time:%H:%M}", "cells": cells})
    return {"days": days, "periods": periods, "ids": [s.id for s in slots]}


# --------------------------------------------------------------------------
# Departments
# --------------------------------------------------------------------------
class DepartmentResource(Resource):
    key, singular, plural, icon = "departments", "department", "departments", "building-2"
    invalidates_timetable = True
    model = Department
    headers = ["Code", "Name", "Courses", "Teachers", "Sections", "Students"]
    intro = ("Departments group courses, teachers and student sections. A department that only "
             "teaches other departments (for example Mathematics) is fine.")

    def query(self, filters):
        return Department.query.order_by(Department.code)

    def row(self, d):
        students = User.query.filter_by(department_id=d.id, role="student").count()
        return [d.code, d.name, len(d.courses), len(d.teachers), len(d.sections), students]

    def label_of(self, d):
        return f"{d.code} ({d.name})"

    def form_fields(self, obj):
        return [
            field("name", "Department name", hint="For example: Computer Science and Engineering"),
            field("code", "Short code", hint="2 to 10 letters or digits, for example CSE"),
        ]

    def initial(self, obj):
        return {"name": obj.name, "code": obj.code} if obj else {}

    def validate(self, form, obj):
        errors = {}
        name = clean_text(form, "name", "Department name", errors, max_len=120)
        code = clean_text(form, "code", "Short code", errors, max_len=10)
        if code:
            code = code.upper()
            if not re.fullmatch(r"[A-Z0-9]{2,10}", code):
                errors["code"] = "Use 2 to 10 letters or digits, with no spaces."
        if name and is_taken(Department, Department.name, name, obj):
            errors["name"] = "A department with this name already exists."
        if code and "code" not in errors and is_taken(Department, Department.code, code, obj):
            errors["code"] = "This code is already used by another department."
        return {"name": name, "code": code}, errors

    def apply(self, obj, values):
        obj.name, obj.code = values["name"], values["code"]

    def delete_blockers(self, d):
        parts = []
        for count, word in [(len(d.courses), "course"), (len(d.teachers), "teacher"),
                            (len(d.sections), "section"), (len(d.users), "user")]:
            if count:
                parts.append(_plural(count, word))
        if parts:
            return ["It still has " + ", ".join(parts) + ". Move or delete them first."]
        return []


# --------------------------------------------------------------------------
# Teachers
# --------------------------------------------------------------------------
class TeacherResource(Resource):
    key, singular, plural, icon = "teachers", "teacher", "teachers", "users"
    invalidates_timetable = True
    model = Teacher
    headers = ["Name", "Email", "Department", "Availability", "Preferred slots", "Courses"]
    intro = ("Set when each teacher can teach. The solver never schedules a teacher outside "
             "their available slots and tries to use their preferred slots.")

    def query(self, filters):
        query = Teacher.query.order_by(Teacher.name)
        dept = as_int(filters.get("department"))
        return query.filter_by(department_id=dept) if dept else query

    def filter_fields(self):
        return [{"name": "department", "label": "All departments", "options": department_options()}]

    def row(self, t):
        total = TimeSlot.query.count()
        available = t.get_availability()
        if available is None:
            availability = {"text": "All slots", "tone": "ok"}
        else:
            availability = {"text": f"{len(available)} of {total} slots", "tone": "warn"}
        return [t.name, t.email or "-", t.department.code, availability,
                len(t.get_preferred_slots()) or "-", len(t.courses)]

    def form_fields(self, obj):
        return [
            field("name", "Full name", autocomplete="off"),
            field("email", "Email", "email", required=False, hint="Optional. Must be unique."),
            field("department_id", "Department", "select", options=department_options()),
            field("availability", "Available slots", "slots",
                  hint="Tick every slot when this teacher can teach. Leave all ticked if there are no limits."),
            field("preferred", "Preferred slots", "slots", required=False,
                  hint="Optional. Slots this teacher would like. The optimiser tries to place their classes here."),
        ]

    def extra_context(self):
        return {"slot_grid": build_slot_grid()}

    def describe_value(self, f, value):
        """Availability/preferred slots read as '40 of 40 slots' or 'None' in the audit log,
        matching what the list page already shows, instead of a bare count."""
        if f["name"] in ("availability", "preferred"):
            total = len(build_slot_grid()["ids"])
            n = len(value or [])
            if f["name"] == "availability" and n == total:
                return "All slots"
            if n == 0:
                return "None"
            return f"{n} of {total} slots"
        return super().describe_value(f, value)

    def initial(self, t):
        all_ids = [str(i) for i in build_slot_grid()["ids"]]
        if t is None:
            return {"availability": all_ids, "preferred": []}
        availability = t.get_availability()
        return {
            "name": t.name, "email": t.email or "", "department_id": t.department_id,
            "availability": all_ids if availability is None else [str(i) for i in availability],
            "preferred": [str(i) for i in t.get_preferred_slots()],
        }

    def validate(self, form, obj):
        errors = {}
        name = clean_text(form, "name", "Name", errors)
        email = clean_text(form, "email", "Email", errors, required=False, max_len=120)
        if email:
            email = email.lower()
            if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
                errors["email"] = "Enter a valid email address."
            elif is_taken(Teacher, Teacher.email, email, obj):
                errors["email"] = "Another teacher already uses this email."
        department_id = clean_fk(form, "department_id", "Department", errors, Department)

        valid_ids = set(build_slot_grid()["ids"])
        chosen = {as_int(v) for v in form.getlist("availability")} - {None}
        preferred = {as_int(v) for v in form.getlist("preferred")} - {None}
        availability = None                       # None means "available in every slot"
        if valid_ids:
            if not chosen <= valid_ids or not preferred <= valid_ids:
                errors["availability"] = "A time slot in the form no longer exists. Reload the page."
            elif not chosen:
                errors["availability"] = "Tick at least one slot, or the teacher can never be scheduled."
            elif chosen != valid_ids:
                availability = sorted(chosen)
            allowed = valid_ids if availability is None else set(availability)
            if "availability" not in errors and not preferred <= allowed:
                errors["preferred"] = "Preferred slots must also be available slots."
        else:
            preferred = set()
        return {"name": name, "email": email, "department_id": department_id,
                "availability": availability, "preferred": sorted(preferred)}, errors

    def apply(self, t, values):
        t.name, t.email, t.department_id = values["name"], values["email"], values["department_id"]
        t.set_availability(values["availability"])
        t.set_preferred_slots(values["preferred"])

    def delete_blockers(self, t):
        if t.courses:
            return [f"They teach {_plural(len(t.courses), 'course')}. Assign another teacher first."]
        used = TimetableEntry.query.filter_by(teacher_id=t.id).count()
        if used:
            return [f"They appear in {_plural(used, 'timetable entry')}."]
        return []


# --------------------------------------------------------------------------
# Classrooms
# --------------------------------------------------------------------------
class ClassroomResource(Resource):
    key, singular, plural, icon = "classrooms", "classroom", "classrooms", "door-open"
    invalidates_timetable = True
    model = Classroom
    headers = ["Room", "Building", "Capacity", "Type", "Status"]
    intro = "Rooms are matched to courses by type and capacity. Mark a room out of service to keep it out of new timetables."

    def query(self, filters):
        query = Classroom.query.order_by(Classroom.room_number)
        room_type = filters.get("room_type")
        return query.filter_by(room_type=room_type) if room_type in ROOM_TYPES else query

    def filter_fields(self):
        return [{"name": "room_type", "label": "All types",
                 "options": [option(t, t.capitalize()) for t in ROOM_TYPES]}]

    def row(self, r):
        status = ({"text": "In service", "tone": "ok"} if r.available
                  else {"text": "Out of service", "tone": "warn"})
        return [r.room_number, r.building, r.capacity, r.room_type.capitalize(), status]

    def label_of(self, r):
        return f"room {r.room_number}"

    def form_fields(self, obj):
        return [
            field("room_number", "Room number", hint="For example: LH-101"),
            field("building", "Building"),
            field("capacity", "Seats", "number", min=1, max=1000),
            field("room_type", "Room type", "select", options=room_type_options()),
            field("available", "In service", "checkbox", required=False,
                  hint="Untick if the room is closed for repairs."),
        ]

    def initial(self, r):
        if r is None:
            return {"building": "Main Block", "room_type": "lecture", "available": True}
        return {"room_number": r.room_number, "building": r.building, "capacity": r.capacity,
                "room_type": r.room_type, "available": r.available}

    def validate(self, form, obj):
        errors = {}
        number = clean_text(form, "room_number", "Room number", errors, max_len=30)
        building = clean_text(form, "building", "Building", errors, max_len=60)
        capacity = clean_int(form, "capacity", "Seats", errors, minimum=1, maximum=1000)
        room_type = clean_choice(form, "room_type", "Room type", errors, ROOM_TYPES)
        if number and is_taken(Classroom, Classroom.room_number, number, obj):
            errors["room_number"] = "This room number already exists."
        return {"room_number": number, "building": building, "capacity": capacity,
                "room_type": room_type, "available": form.get("available") == "1"}, errors

    def apply(self, r, values):
        for name, value in values.items():
            setattr(r, name, value)

    def delete_blockers(self, r):
        used = TimetableEntry.query.filter_by(classroom_id=r.id).count()
        if used:
            return [f"It is used in {_plural(used, 'timetable entry')}. "
                    "Mark it out of service instead."]
        return []


# --------------------------------------------------------------------------
# Time slots
# --------------------------------------------------------------------------
class TimeSlotResource(Resource):
    key, singular, plural, icon = "timeslots", "time slot", "time slots", "clock"
    invalidates_timetable = True
    model = TimeSlot
    headers = ["Day", "Period", "Starts", "Ends"]
    intro = ("One slot is one class period. Use 'Add a whole week' to create them all at once. "
             "Period 0 is the first period of the day.")
    header_actions = [("Add a whole week", "admin.timeslots_bulk")]

    def query(self, filters):
        day = filters.get("day")
        return TimeSlot.query.filter_by(day=day) if day in DAYS else TimeSlot.query

    def order(self, slots):
        return sorted(slots, key=lambda s: (DAYS.index(s.day), s.slot_index))

    def filter_fields(self):
        return [{"name": "day", "label": "All days", "options": [option(d, d) for d in DAYS]}]

    def row(self, s):
        return [s.day, s.slot_index, f"{s.start_time:%H:%M}", f"{s.end_time:%H:%M}"]

    def label_of(self, s):
        return f"the slot {s.label}"

    def form_fields(self, obj):
        return [
            field("day", "Day", "select", options=[option(d, d) for d in DAYS]),
            field("slot_index", "Period number", "number", min=0, max=20,
                  hint="0 is the first period of the day, 1 the second, and so on."),
            field("start_time", "Start time", "time"),
            field("end_time", "End time", "time"),
        ]

    def initial(self, s):
        if s is None:
            return {"day": "Monday"}
        return {"day": s.day, "slot_index": s.slot_index,
                "start_time": f"{s.start_time:%H:%M}", "end_time": f"{s.end_time:%H:%M}"}

    def validate(self, form, obj):
        errors = {}
        day = clean_choice(form, "day", "Day", errors, DAYS)
        index = clean_int(form, "slot_index", "Period number", errors, minimum=0, maximum=20)
        start = clean_time(form, "start_time", "Start time", errors)
        end = clean_time(form, "end_time", "End time", errors)
        if start and end and end <= start:
            errors["end_time"] = "The end time must be after the start time."
        if day and not errors:
            others = TimeSlot.query.filter_by(day=day)
            if obj is not None:
                others = others.filter(TimeSlot.id != obj.id)
            for other in others:
                if other.slot_index == index:
                    errors["slot_index"] = f"{day} already has a period {index}."
                    break
                if start < other.end_time and other.start_time < end:
                    errors["start_time"] = (f"This overlaps period {other.slot_index} "
                                            f"({other.start_time:%H:%M}-{other.end_time:%H:%M}).")
                    break
        return {"day": day, "slot_index": index, "start_time": start, "end_time": end}, errors

    def apply(self, s, values):
        for name, value in values.items():
            setattr(s, name, value)

    def delete_blockers(self, s):
        used = TimetableEntry.query.filter_by(timeslot_id=s.id).count()
        if used:
            return [f"It is used in {_plural(used, 'timetable entry')}."]
        return []

    def before_delete(self, s):
        """Remove the deleted slot from every teacher's saved availability and preferences."""
        for teacher in Teacher.query.all():
            touched = False
            for column in ("availability", "preferred_slots"):
                raw = getattr(teacher, column)
                if raw:
                    ids = json.loads(raw)
                    if s.id in ids:
                        ids.remove(s.id)
                        setattr(teacher, column, json.dumps(ids))
                        touched = True
            if touched:
                record("update", "cascade", "teachers", teacher.name, entity_id=teacher.id,
                      summary=f"Removed the deleted slot {s.label} from {teacher.name}'s availability",
                      field="availability", old_value=s.label, new_value="(removed)")


# --------------------------------------------------------------------------
# Sections
# --------------------------------------------------------------------------
class SectionResource(Resource):
    key, singular, plural, icon = "sections", "section", "sections", "graduation-cap"
    invalidates_timetable = True
    model = Section
    headers = ["Section", "Department", "Semester", "Students", "Signed-in students"]
    intro = ("A section is a group of students who attend all their classes together, "
             "for example CSE semester 3, section A. Sections cannot have two classes at once.")

    def query(self, filters):
        query = Section.query.order_by(Section.department_id, Section.semester, Section.name)
        dept, sem = as_int(filters.get("department")), as_int(filters.get("semester"))
        if dept:
            query = query.filter_by(department_id=dept)
        if sem:
            query = query.filter_by(semester=sem)
        return query

    def filter_fields(self):
        return [{"name": "department", "label": "All departments", "options": department_options()},
                {"name": "semester", "label": "All semesters", "options": semester_options()}]

    def row(self, s):
        return [s.label, s.department.name, s.semester, s.student_count, len(s.students)]

    def label_of(self, s):
        return f"section {s.label}"

    def form_fields(self, obj):
        return [
            field("name", "Section name", hint="For example: A"),
            field("department_id", "Department", "select", options=department_options()),
            field("semester", "Semester", "select", options=semester_options()),
            field("student_count", "Number of students", "number", min=0, max=500),
        ]

    def initial(self, s):
        if s is None:
            return {}
        return {"name": s.name, "department_id": s.department_id, "semester": s.semester,
                "student_count": s.student_count}

    def validate(self, form, obj):
        errors = {}
        name = clean_text(form, "name", "Section name", errors, max_len=30)
        dept = clean_fk(form, "department_id", "Department", errors, Department)
        semester = clean_int(form, "semester", "Semester", errors, minimum=1, maximum=MAX_SEMESTER)
        count = clean_int(form, "student_count", "Number of students", errors, minimum=0, maximum=500)
        if name and dept and semester:
            clash = Section.query.filter_by(department_id=dept, semester=semester, name=name)
            if obj is not None:
                clash = clash.filter(Section.id != obj.id)
            if clash.first():
                errors["name"] = "This department and semester already has a section with that name."
        return {"name": name, "department_id": dept, "semester": semester,
                "student_count": count}, errors

    def apply(self, s, values):
        for name, value in values.items():
            setattr(s, name, value)

    def delete_blockers(self, s):
        used = TimetableEntry.query.filter_by(section_id=s.id).count()
        if used:
            return [f"It is used in {_plural(used, 'timetable entry')}."]
        return []

    def before_delete(self, s):
        User.query.filter_by(section_id=s.id).update({"section_id": None})


# --------------------------------------------------------------------------
# Courses
# --------------------------------------------------------------------------
class CourseResource(Resource):
    key, singular, plural, icon = "courses", "course", "courses", "book-open"
    invalidates_timetable = True
    model = Course
    headers = ["Code", "Course", "Department", "Sem", "Teacher", "Room type", "Per week", "Students"]
    intro = ("Every course is scheduled for each section of its department and semester. "
             "'Per week' is how many one-period classes it needs.")

    def query(self, filters):
        query = Course.query.order_by(Course.department_id, Course.semester, Course.code)
        dept, sem = as_int(filters.get("department")), as_int(filters.get("semester"))
        if dept:
            query = query.filter_by(department_id=dept)
        if sem:
            query = query.filter_by(semester=sem)
        return query

    def filter_fields(self):
        return [{"name": "department", "label": "All departments", "options": department_options()},
                {"name": "semester", "label": "All semesters", "options": semester_options()}]

    def row(self, c):
        teacher = c.teacher.name if c.teacher else {"text": "No teacher", "tone": "warn"}
        return [c.code, c.name, c.department.code, c.semester, teacher,
                c.room_type.capitalize(), c.weekly_classes, c.student_count]

    def label_of(self, c):
        return f"course {c.code}"

    def form_fields(self, obj):
        teachers = [option(t.id, f"{t.name} ({t.department.code})")
                    for t in Teacher.query.order_by(Teacher.name)]
        return [
            field("code", "Course code", hint="For example: CS301"),
            field("name", "Course name"),
            field("department_id", "Department", "select", options=department_options()),
            field("semester", "Semester", "select", options=semester_options()),
            field("teacher_id", "Teacher", "select", options=teachers, required=False,
                  blank="No teacher yet",
                  hint="The teacher may come from another department. A course without a teacher cannot be scheduled."),
            field("room_type", "Room type needed", "select", options=room_type_options()),
            field("weekly_classes", "Classes per week", "number", min=1, max=10,
                  hint="Each class takes one time slot."),
            field("student_count", "Students attending", "number", min=0, max=500,
                  hint="The room must have at least this many seats. Use the size of the largest section."),
        ]

    def initial(self, c):
        if c is None:
            return {"room_type": "lecture", "weekly_classes": 3}
        return {"code": c.code, "name": c.name, "department_id": c.department_id,
                "semester": c.semester, "teacher_id": c.teacher_id or "", "room_type": c.room_type,
                "weekly_classes": c.weekly_classes, "student_count": c.student_count}

    def validate(self, form, obj):
        errors = {}
        code = clean_text(form, "code", "Course code", errors, max_len=20)
        name = clean_text(form, "name", "Course name", errors, max_len=150)
        dept = clean_fk(form, "department_id", "Department", errors, Department)
        semester = clean_int(form, "semester", "Semester", errors, minimum=1, maximum=MAX_SEMESTER)
        teacher = clean_fk(form, "teacher_id", "Teacher", errors, Teacher, required=False)
        room_type = clean_choice(form, "room_type", "Room type", errors, ROOM_TYPES)
        weekly = clean_int(form, "weekly_classes", "Classes per week", errors, minimum=1, maximum=10)
        students = clean_int(form, "student_count", "Students attending", errors, minimum=0, maximum=500)
        if code:
            code = code.upper()
            if not re.fullmatch(r"[A-Z0-9-]{2,20}", code):
                errors["code"] = "Use letters, digits or hyphens only, with no spaces."
            elif is_taken(Course, Course.code, code, obj):
                errors["code"] = "Another course already uses this code."
        return {"code": code, "name": name, "department_id": dept, "semester": semester,
                "teacher_id": teacher, "room_type": room_type, "weekly_classes": weekly,
                "student_count": students}, errors

    def apply(self, c, values):
        for name, value in values.items():
            setattr(c, name, value)

    def after_save(self, c):
        """Warn about things that will make this course impossible to schedule."""
        warnings = []
        if c.teacher_id is None:
            warnings.append(f"{c.code} has no teacher yet, so it cannot be scheduled.")
        rooms = Classroom.query.filter_by(room_type=c.room_type, available=True)
        biggest = max((r.capacity for r in rooms), default=0)
        if biggest < c.student_count:
            if biggest == 0:
                warnings.append(f"There is no {c.room_type} room in service for {c.code}.")
            else:
                warnings.append(f"No {c.room_type} room can seat {c.student_count} students "
                                f"(the largest has {biggest} seats).")
        return warnings

    def delete_blockers(self, c):
        used = TimetableEntry.query.filter_by(course_id=c.id).count()
        if used:
            return [f"It is used in {_plural(used, 'timetable entry')}."]
        return []


# --------------------------------------------------------------------------
# Register everything (creates the URLs)
# --------------------------------------------------------------------------
RESOURCES = {r.key: r for r in (DepartmentResource(), TeacherResource(), ClassroomResource(),
                                TimeSlotResource(), SectionResource(), CourseResource())}
for _resource in RESOURCES.values():
    register_resource(admin_bp, _resource)


# --------------------------------------------------------------------------
# Time slots: create a whole week at once
# --------------------------------------------------------------------------
@admin_bp.route("/timeslots/bulk", methods=["GET", "POST"])
def timeslots_bulk():
    errors = {}
    form = {"days": ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"], "first_start": "09:00",
            "period_minutes": "60", "periods": "6", "break_after": "4", "break_minutes": "60"}

    if request.method == "POST":
        form = {
            "days": request.form.getlist("days"),
            "first_start": request.form.get("first_start", ""),
            "period_minutes": request.form.get("period_minutes", ""),
            "periods": request.form.get("periods", ""),
            "break_after": request.form.get("break_after", ""),
            "break_minutes": request.form.get("break_minutes", ""),
        }
        days = [d for d in DAYS if d in form["days"]]
        if not days:
            errors["days"] = "Choose at least one day."
        first = clean_time(request.form, "first_start", "First period starts at", errors)
        length = clean_int(request.form, "period_minutes", "Period length", errors, minimum=15, maximum=240)
        periods = clean_int(request.form, "periods", "Periods per day", errors, minimum=1, maximum=12)
        break_after = clean_int(request.form, "break_after", "Break after period", errors,
                                minimum=0, maximum=12)
        break_minutes = clean_int(request.form, "break_minutes", "Break length", errors,
                                  minimum=0, maximum=240)

        if not errors:
            try:
                pattern = build_week_pattern(days, first, length, periods, break_after, break_minutes)
            except ValueError as problem:
                errors["periods"] = str(problem)
            else:
                created, skipped = add_slots(pattern)
                db.session.commit()
                message = f"Created {_plural(created, 'time slot')}."
                if skipped:
                    message += f" Skipped {skipped} that already existed or overlapped."
                flash(message, "success" if created else "warning")
                if created:
                    record("create", "form", "timeslots", f"{_plural(created, 'time slot')}",
                          summary=f"Added a whole week: {_plural(created, 'time slot')} "
                                  f"({', '.join(days)}, {periods} periods/day from {first:%H:%M})",
                          details={"days": days, "created": created, "skipped": skipped})
                    db.session.commit()
                return redirect(url_for("admin.timeslots_list"))

    return render_template("admin/timeslots_bulk.html", form=form, errors=errors, all_days=DAYS), \
        (400 if errors else 200)
