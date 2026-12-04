"""
import_data.py - CSV / Excel import for the six kinds of data.

How it works
------------
1. The admin uploads a file. It is saved under a random name in `uploads/`.
2. PREVIEW: the whole import is run inside a database transaction and then rolled
   back. Because it is the same code that will run for real, the preview shows
   exactly what will happen (including clashes between rows of the same file).
3. CONFIRM: the file is read again and the same import is run and committed.
   If any row has an error nothing at all is saved (all or nothing).

Every row is checked by the SAME validation the web forms use (the `Resource`
classes in routes/admin_data.py), so imported data can never be worse than typed data.
"""
import os
import re
import secrets
import time
from dataclasses import dataclass, field

import pandas as pd
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError

from extensions import db
from models import (DAYS, Classroom, Course, Department, Section, Teacher, TimeSlot, User)

MAX_ROWS = 5000
MAX_COLUMNS = 40
ALLOWED_EXTENSIONS = (".csv", ".xlsx")
TOKEN_PATTERN = re.compile(r"^[0-9a-f]{32}$")


class ImportProblem(Exception):
    """A whole-file problem (wrong type, missing column, ...). The message is shown to the admin."""


class FormLike:
    """Lets a plain dict be handed to Resource.validate(), which expects a web form."""

    def __init__(self, data):
        self.data = data

    def get(self, key, default=None):
        value = self.data.get(key, default)
        return default if isinstance(value, list) else value

    def getlist(self, key):
        value = self.data.get(key, [])
        return list(value) if isinstance(value, (list, tuple)) else ([value] if value not in ("", None) else [])


@dataclass
class RowResult:
    row: int                 # row number in the spreadsheet (the header is row 1)
    action: str              # create | update | skip | error
    label: str = ""
    messages: list = field(default_factory=list)


# ---------------------------------------------------------------- helpers
def normalize_day(text):
    """'mon', 'Monday' and 'MONDAY' all become 'Monday'. Returns None if unknown."""
    t = (text or "").strip().lower()
    for day in DAYS:
        if t == day.lower() or (len(t) >= 3 and day.lower().startswith(t)):
            return day
    return None


def parse_yes_no(text, default=True):
    t = (text or "").strip().lower()
    if t == "":
        return default
    if t in ("yes", "y", "true", "1"):
        return True
    if t in ("no", "n", "false", "0"):
        return False
    return None


def clean_time_text(text):
    """Accept 09:00, 9:00, 09:00:00 and Excel's 1900-01-01 09:00:00."""
    t = (text or "").strip()
    match = re.search(r"(\d{1,2}):(\d{2})(?::\d{2})?$", t)
    return f"{int(match.group(1)):02d}:{match.group(2)}" if match else t


def find_department(text):
    """Look a department up by code or by full name (any capitals)."""
    t = (text or "").strip().lower()
    if not t:
        return None
    return Department.query.filter(
        (func.lower(Department.code) == t) | (func.lower(Department.name) == t)).first()


# ------------------------------------------------------------ the 6 kinds
class Kind:
    key = ""
    label = ""
    help = ""
    required = []
    optional = []
    example = []                  # rows shown in the downloadable template
    field_columns = {}            # form field name -> spreadsheet column, where they differ

    def resource(self):
        # Imported here (not at the top) to avoid a circular import with the routes package.
        from routes.admin_data import RESOURCES
        return RESOURCES[self.key]

    def natural_key(self, row):
        raise NotImplementedError

    def find_existing(self, row):
        raise NotImplementedError

    def to_form(self, row):
        """Translate a spreadsheet row into the dict the web form would have posted."""
        raise NotImplementedError

    def display(self, row):
        return row.get(self.required[0], "")


class DepartmentsKind(Kind):
    key, label = "departments", "Departments"
    help = "One row per department."
    required, example = ["name", "code"], [
        {"name": "Mechanical Engineering", "code": "ME"}, {"name": "Civil Engineering", "code": "CE"}]

    def natural_key(self, row):
        return row["code"].strip().upper()

    def find_existing(self, row):
        return Department.query.filter(func.lower(Department.code) == row["code"].strip().lower()).first()

    def to_form(self, row):
        return {"name": row["name"], "code": row["code"]}, []

    def display(self, row):
        return f"{row['code']} - {row['name']}"


class TeachersKind(Kind):
    key, label = "teachers", "Teachers"
    field_columns = {"department_id": "department", "availability": "available_days"}
    help = ("One row per teacher. 'department' is a department code or name. Optional 'available_days' lists the "
            "days the teacher can teach, separated by semicolons (leave empty for every day). Time slots must exist first.")
    required, optional = ["name", "department"], ["email", "available_days"]
    example = [{"name": "Dr. Asha Rao", "email": "asha.rao@college.com", "department": "ME", "available_days": ""},
               {"name": "Prof. Ravi Kumar", "email": "ravi.kumar@college.com", "department": "ME",
                "available_days": "Monday;Tuesday;Wednesday"}]

    def natural_key(self, row):
        return (row.get("email") or row["name"]).strip().lower()

    def find_existing(self, row):
        email = (row.get("email") or "").strip().lower()
        if email:
            return Teacher.query.filter(func.lower(Teacher.email) == email).first()
        dept = find_department(row["department"])
        if dept is None:
            return None
        return Teacher.query.filter(func.lower(Teacher.name) == row["name"].strip().lower(),
                                    Teacher.department_id == dept.id).first()

    def to_form(self, row):
        dept = find_department(row["department"])
        if dept is None:
            return None, [f"Department '{row['department']}' does not exist. Import departments first."]
        slots = TimeSlot.query.all()
        chosen = [s.id for s in slots]
        raw_days = (row.get("available_days") or "").strip()
        if raw_days:
            days, unknown = set(), []
            for part in re.split(r"[;,|]", raw_days):
                if part.strip():
                    day = normalize_day(part)
                    days.add(day) if day else unknown.append(part.strip())
            if unknown:
                return None, [f"Unknown day: {', '.join(unknown)}. Use Monday to Friday."]
            chosen = [s.id for s in slots if s.day in days]
            if not chosen:
                return None, ["There are no time slots on those days yet. Import or create time slots first."]
        return {"name": row["name"], "email": row.get("email", ""), "department_id": str(dept.id),
                "availability": [str(i) for i in chosen], "preferred": []}, []


class ClassroomsKind(Kind):
    key, label = "classrooms", "Classrooms"
    help = "One row per room. room_type is lecture, lab or seminar. 'available' is yes or no (default yes)."
    required, optional = ["room_number", "capacity", "room_type"], ["building", "available"]
    example = [{"room_number": "LH-301", "building": "Main Block", "capacity": "60", "room_type": "lecture", "available": "yes"},
               {"room_number": "CLAB-3", "building": "Tech Block", "capacity": "45", "room_type": "lab", "available": "yes"}]

    def natural_key(self, row):
        return row["room_number"].strip().lower()

    def find_existing(self, row):
        return Classroom.query.filter(func.lower(Classroom.room_number) == row["room_number"].strip().lower()).first()

    def to_form(self, row):
        available = parse_yes_no(row.get("available"))
        if available is None:
            return None, ["'available' must be yes or no."]
        return {"room_number": row["room_number"], "building": row.get("building") or "Main Block",
                "capacity": row["capacity"], "room_type": row["room_type"].strip().lower(),
                "available": "1" if available else ""}, []


class TimeSlotsKind(Kind):
    key, label = "timeslots", "Time slots"
    help = "One row per class period. day is Monday to Friday. slot_index 0 is the first period of the day."
    required = ["day", "slot_index", "start_time", "end_time"]
    example = [{"day": "Monday", "slot_index": "0", "start_time": "09:00", "end_time": "10:00"},
               {"day": "Monday", "slot_index": "1", "start_time": "10:00", "end_time": "11:00"}]

    def natural_key(self, row):
        return (normalize_day(row["day"]) or row["day"].strip().lower(), row["slot_index"].strip())

    def find_existing(self, row):
        day = normalize_day(row["day"])
        try:
            index = int(row["slot_index"].strip())
        except ValueError:
            return None
        return TimeSlot.query.filter_by(day=day, slot_index=index).first() if day else None

    def to_form(self, row):
        day = normalize_day(row["day"])
        if day is None:
            return None, [f"'{row['day']}' is not a day. Use Monday to Friday."]
        return {"day": day, "slot_index": row["slot_index"], "start_time": clean_time_text(row["start_time"]),
                "end_time": clean_time_text(row["end_time"])}, []

    def display(self, row):
        return f"{row['day']} period {row['slot_index']}"


class SectionsKind(Kind):
    key, label = "sections", "Student sections"
    field_columns = {"department_id": "department"}
    help = "One row per section, for example CSE semester 3, section A."
    required = ["name", "department", "semester", "student_count"]
    example = [{"name": "A", "department": "ME", "semester": "3", "student_count": "40"},
               {"name": "B", "department": "ME", "semester": "3", "student_count": "38"}]

    def natural_key(self, row):
        return (row["department"].strip().lower(), row["semester"].strip(), row["name"].strip().lower())

    def find_existing(self, row):
        dept = find_department(row["department"])
        try:
            semester = int(row["semester"].strip())
        except ValueError:
            return None
        if dept is None:
            return None
        return Section.query.filter(Section.department_id == dept.id, Section.semester == semester,
                                    func.lower(Section.name) == row["name"].strip().lower()).first()

    def to_form(self, row):
        dept = find_department(row["department"])
        if dept is None:
            return None, [f"Department '{row['department']}' does not exist. Import departments first."]
        return {"name": row["name"], "department_id": str(dept.id), "semester": row["semester"],
                "student_count": row["student_count"]}, []

    def display(self, row):
        return f"{row['department']} sem {row['semester']} - {row['name']}"


class CoursesKind(Kind):
    key, label = "courses", "Courses"
    field_columns = {"department_id": "department", "teacher_id": "teacher_email", "student_count": "students"}
    help = ("One row per course. 'department' is a department code or name. Optional 'teacher_email' must belong to an "
            "existing teacher. 'students' is how many students attend (the room must have at least that many seats).")
    required = ["code", "name", "department", "semester", "room_type", "weekly_classes", "students"]
    optional = ["teacher_email"]
    example = [{"code": "ME301", "name": "Thermodynamics", "department": "ME", "semester": "3",
                "teacher_email": "asha.rao@college.com", "room_type": "lecture", "weekly_classes": "3", "students": "40"},
               {"code": "ME302", "name": "Thermodynamics Lab", "department": "ME", "semester": "3",
                "teacher_email": "", "room_type": "lab", "weekly_classes": "2", "students": "40"}]

    def natural_key(self, row):
        return row["code"].strip().upper()

    def find_existing(self, row):
        return Course.query.filter(func.lower(Course.code) == row["code"].strip().lower()).first()

    def to_form(self, row):
        dept = find_department(row["department"])
        if dept is None:
            return None, [f"Department '{row['department']}' does not exist. Import departments first."]
        teacher_id = ""
        email = (row.get("teacher_email") or "").strip().lower()
        if email:
            teacher = Teacher.query.filter(func.lower(Teacher.email) == email).first()
            if teacher is None:
                return None, [f"No teacher has the email '{email}'. Import teachers first."]
            teacher_id = str(teacher.id)
        return {"code": row["code"], "name": row["name"], "department_id": str(dept.id),
                "semester": row["semester"], "teacher_id": teacher_id,
                "room_type": row["room_type"].strip().lower(), "weekly_classes": row["weekly_classes"],
                "student_count": row["students"]}, []


class StudentsKind(Kind):
    key, label = "students", "Students"
    field_columns = {"department_id": "department", "section_id": "section"}
    help = ("One row per student. Optional 'department', 'semester', 'section' assign the student to a cohort; "
            "if 'password' is empty for a new student, a secure temporary password is generated.")
    required = ["name", "email"]
    optional = ["roll_number", "department", "semester", "section", "password"]
    example = [{"name": "Ananya Roy", "email": "ananya.roy@university.edu", "roll_number": "2026CSE01",
                "department": "CSE", "semester": "3", "section": "A", "password": "StudentPass1"},
               {"name": "Rohan Das", "email": "rohan.das@university.edu", "roll_number": "2026ME01",
                "department": "ME", "semester": "3", "section": "A", "password": ""}]

    def resource(self):
        from routes.admin_users import UserResource
        return UserResource()

    def natural_key(self, row):
        return row["email"].strip().lower()

    def find_existing(self, row):
        return User.query.filter(func.lower(User.email) == row["email"].strip().lower()).first()

    def to_form(self, row):
        dept_id, sem, sec_id = "", (row.get("semester") or "").strip(), ""
        dept_raw = (row.get("department") or "").strip()
        sec_raw = (row.get("section") or "").strip()
        if dept_raw:
            dept = find_department(dept_raw)
            if dept is None:
                return None, [f"Department '{dept_raw}' does not exist."]
            dept_id = str(dept.id)
            if sec_raw:
                if not sem:
                    return None, ["Provide 'semester' when specifying 'section'."]
                try:
                    sem_int = int(sem)
                except ValueError:
                    return None, [f"Invalid semester '{sem}'."]
                sec = Section.query.filter(
                    Section.department_id == dept.id, Section.semester == sem_int,
                    func.lower(Section.name) == sec_raw.lower()
                ).first()
                if sec is None:
                    return None, [f"Section '{sec_raw}' not found in {dept.code} semester {sem_int}."]
                sec_id = str(sec.id)
        elif sec_raw:
            return None, ["Provide 'department' and 'semester' when specifying 'section'."]

        pw = (row.get("password") or "").strip()
        if not pw and self.find_existing(row) is None:
            pw = f"Temp{secrets.token_hex(4)}1"

        return {
            "name": row["name"],
            "email": row["email"],
            "role": "student",
            "department_id": dept_id,
            "semester": sem,
            "section_id": sec_id,
            "roll_number": (row.get("roll_number") or "").strip(),
            "account_active": "1",
            "password": pw,
        }, []

    def display(self, row):
        return row["email"]


KINDS = {k.key: k for k in (DepartmentsKind(), TimeSlotsKind(), TeachersKind(), ClassroomsKind(),
                            SectionsKind(), CoursesKind(), StudentsKind())}


# ---------------------------------------------------------------- reading
def normalise_column(name):
    return re.sub(r"[^a-z0-9]+", "_", str(name).strip().lower()).strip("_")


def guess_delimiter(path, encoding):
    """Pick , or ; or tab by counting them in the header line (Excel in some countries saves with ;)."""
    with open(path, encoding=encoding, newline="") as handle:
        header = handle.readline()
    counts = {d: header.count(d) for d in (",", ";", "\t")}
    best = max(counts, key=counts.get)
    return best if counts[best] else ","


def read_table(path, extension):
    """Read a CSV or Excel file into a DataFrame of text. Raises ImportProblem with a clear message."""
    try:
        if extension == ".csv":
            frame = None
            for encoding in ("utf-8-sig", "latin-1"):
                try:
                    frame = pd.read_csv(path, dtype=str, keep_default_na=False, encoding=encoding,
                                        sep=guess_delimiter(path, encoding), skipinitialspace=True)
                    break
                except UnicodeDecodeError:
                    continue
            if frame is None:
                raise ImportProblem("The file's text encoding is not supported. Save it as CSV UTF-8 and try again.")
        else:
            frame = pd.read_excel(path, dtype=str, keep_default_na=False, engine="openpyxl")
    except ImportProblem:
        raise
    except pd.errors.EmptyDataError:
        raise ImportProblem("The file is empty.")
    except Exception:
        raise ImportProblem("The file could not be read. Check that it is a real .csv or .xlsx file "
                            "(not a renamed file of another type).")
    if len(frame.columns) > MAX_COLUMNS:
        raise ImportProblem(f"The file has too many columns (more than {MAX_COLUMNS}).")
    if len(frame) > MAX_ROWS:
        raise ImportProblem(f"The file has {len(frame):,} rows. The limit is {MAX_ROWS:,} per import; split it into parts.")
    return frame


def prepare_rows(frame, kind):
    """Check the columns and return (rows as dicts, list of notes about ignored columns)."""
    raw = [str(c) for c in frame.columns]
    # pandas renames a repeated header "name" to "name.1"; spot that and refuse the file.
    repeated = [c for c in raw if re.fullmatch(r"(.+)\.\d+", c) and re.fullmatch(r"(.+)\.\d+", c).group(1) in raw]
    columns = [normalise_column(c) for c in raw]
    if repeated or len(set(columns)) != len(columns):
        raise ImportProblem("Two columns have the same name. Each column name must appear once.")
    missing = [c for c in kind.required if c not in columns]
    if missing:
        raise ImportProblem("Required column(s) missing: " + ", ".join(missing) +
                            ". Expected columns: " + ", ".join(kind.required + kind.optional) +
                            ". Download the template to see the format.")
    notes = [f"Ignored column '{c}'." for c in columns if c not in kind.required + kind.optional]
    frame = frame.copy()
    frame.columns = columns
    rows = []
    for record in frame.to_dict("records"):
        row = {}
        for key, value in record.items():
            text = str(value).strip()
            if re.fullmatch(r"-?\d+\.0+", text):          # Excel stores 60 as 60.0
                text = text.split(".")[0]
            row[key] = text
        rows.append(row)
    return rows, notes


# ---------------------------------------------------------------- running
def run_import(kind, rows, mode="skip", commit=False):
    """
    Import the rows. With commit=False nothing is kept (used for the preview).
    With commit=True the data is saved, but only if there are no errors at all.
    Returns a list of RowResult.
    """
    resource = kind.resource()
    results, seen = [], {}
    db.session.rollback()                                    # start from a clean slate
    try:
        for number, row in enumerate(rows, start=2):
            if not any(row.get(c) for c in kind.required + kind.optional):
                continue                                     # a completely blank line
            result = RowResult(number, "error", kind.display(row))
            results.append(result)

            empty = [c for c in kind.required if not row.get(c)]
            if empty:
                result.messages.append("Missing value for: " + ", ".join(empty) + ".")
                continue
            key = kind.natural_key(row)
            if key in seen:
                result.messages.append(f"Duplicate of row {seen[key]} in this file.")
                continue
            seen[key] = number

            form, problems = kind.to_form(row)
            if problems:
                result.messages.extend(problems)
                continue
            existing = kind.find_existing(row)
            if existing is not None and mode == "skip":
                result.action = "skip"
                result.messages.append("Already exists, left unchanged.")
                continue

            values, errors = resource.validate(FormLike(form), existing)
            if errors:
                result.messages.extend(f"Column '{kind.field_columns.get(name, name)}': {text}"
                                       for name, text in errors.items())
                continue

            target = existing if existing is not None else resource.model()
            resource.apply(target, values)
            if existing is None:
                db.session.add(target)
            db.session.flush()                               # later rows now see this one
            result.action = "update" if existing is not None else "create"
    except IntegrityError:
        db.session.rollback()
        results[-1].action = "error"
        results[-1].messages.append("This row clashes with existing data and could not be saved.")

    if commit and not any(r.action == "error" for r in results):
        db.session.commit()
        counts = summarise(results)
        if counts["create"] or counts["update"]:
            from audit import record
            record("update" if counts["update"] and not counts["create"] else "create",
                  "import", kind.key, f"{kind.label} import",
                  summary=(f"Imported {kind.label.lower()}: {counts['create']} added, "
                           f"{counts['update']} updated, {counts['skip']} skipped"),
                  details=counts)
            db.session.commit()
    else:
        db.session.rollback()
    return results


def summarise(results):
    counts = {"create": 0, "update": 0, "skip": 0, "error": 0}
    for r in results:
        counts[r.action] += 1
    return counts


# ------------------------------------------------------------ file storage
def uploads_dir(app_config):
    return app_config["UPLOAD_FOLDER"]


def new_token():
    return secrets.token_hex(16)


def stored_path(app_config, token, kind_key, extension):
    """Where an uploaded file lives. Only validated pieces are used, never a user-supplied name."""
    if not TOKEN_PATTERN.match(token or "") or kind_key not in KINDS or extension not in ALLOWED_EXTENSIONS:
        raise ImportProblem("That upload is not valid any more. Please upload the file again.")
    return os.path.join(uploads_dir(app_config), f"imp_{token}_{kind_key}{extension}")


def remove_old_uploads(app_config, max_age_seconds=24 * 3600):
    """Delete forgotten uploads older than a day."""
    folder = uploads_dir(app_config)
    now = time.time()
    for name in os.listdir(folder):
        path = os.path.join(folder, name)
        if name.startswith("imp_") and os.path.isfile(path) and now - os.path.getmtime(path) > max_age_seconds:
            os.remove(path)


def template_csv(kind):
    """Text of the downloadable sample CSV (header plus two example rows)."""
    import csv
    import io
    columns = kind.required + kind.optional
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=columns, lineterminator="\n")
    writer.writeheader()
    for row in kind.example:
        writer.writerow({c: row.get(c, "") for c in columns})
    return buffer.getvalue()
