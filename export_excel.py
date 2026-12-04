"""
export_excel.py - builds the Excel timetables.

Five kinds of workbook, all with the same look:
    university   every section, plus one flat list of all classes
    department   the sections of one department
    teacher      one teacher's week
    room         one classroom's week (and how full it is)
    section      one student section's week

Every workbook starts with an "Overview" sheet (which run, when, how good), then a
"Classes" sheet (a flat, filterable list), then one weekly-grid sheet per section,
teacher or room.
"""
import re
from datetime import datetime, timezone
from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.properties import PageSetupProperties

from models import DAYS, TimeSlot
from timetable_view import COLOR_COUNT

HEADER_FILL = PatternFill("solid", fgColor="3B3FCF")
HEADER_FONT = Font(bold=True, color="FFFFFF", size=11)
TITLE_FONT = Font(bold=True, size=15, color="26286B")
LABEL_FONT = Font(bold=True, color="26286B")
THIN = Side(style="thin", color="B8BBD9")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
# Soft colours, one per department colour number (the same order as the web pages).
DEPT_FILLS = [PatternFill("solid", fgColor=c) for c in
              ("D6E0FF", "E5D9FF", "CDEFE9", "FFEBC7", "FFD9E6", "E2E8F0")]
CLASH_FILL = PatternFill("solid", fgColor="FFC9C9")

KINDS = ("university", "department", "teacher", "room", "section")


def write_text(cell, value):
    """
    Put text in a cell as TEXT. A value such as "=HYPERLINK(...)" typed into a course name
    would otherwise become a live formula when the file is opened (spreadsheet injection).
    """
    cell.value = value
    if cell.data_type == "f":
        cell.data_type = "s"
    return cell


def safe_sheet_title(base, used):
    """Excel sheet names: at most 31 characters, none of []:*?/\\, and unique in the workbook."""
    title = re.sub(r"[\[\]:*?/\\]", " ", str(base)).strip().strip("'") or "Sheet"
    title = title[:31]
    candidate, n = title, 2
    while candidate.lower() in used:
        suffix = f" ({n})"
        candidate = title[:31 - len(suffix)] + suffix
        n += 1
    used.add(candidate.lower())
    return candidate


def safe_filename(text):
    return re.sub(r"[^A-Za-z0-9._-]+", "_", text).strip("_") or "timetable"


def _fit_to_page(ws):
    """Print landscape, one page wide, so the grid is not cut in half when printed."""
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr = PageSetupProperties(fitToPage=True)


def _style_header(row_cells):
    for cell in row_cells:
        cell.fill, cell.font, cell.border = HEADER_FILL, HEADER_FONT, BORDER
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)


def _overview_sheet(ws, generation, scope, card_count):
    report = generation.get_report()
    soft = report.get("soft", {})
    ws["A1"] = "University timetable"
    ws["A1"].font = TITLE_FONT
    rows = [
        ("Scope", scope),
        ("Run number", f"#{generation.id}"),
        ("Generated (UTC)", f"{generation.generated_at:%Y-%m-%d %H:%M}"),
        ("Exported (UTC)", f"{datetime.now(timezone.utc):%Y-%m-%d %H:%M}"),
        ("Classes in this file", card_count),
        ("Hard-constraint violations", generation.hard_constraint_violations),
        ("Soft penalty (lower is better)",
         "not scored" if generation.soft_constraint_score is None else round(generation.soft_constraint_score, 2)),
        ("Optimised with Simulated Annealing", "yes" if soft.get("optimizer", {}).get("enabled") else "no"),
        ("Solver run time (seconds)", generation.runtime_seconds),
        ("Random seed", report.get("settings", {}).get("seed", "")),
    ]
    for i, (label, value) in enumerate(rows, start=3):
        write_text(ws.cell(row=i, column=1), label).font = LABEL_FONT
        value_cell = ws.cell(row=i, column=2)
        if isinstance(value, str):
            write_text(value_cell, value)
        else:
            value_cell.value = value
        value_cell.alignment = Alignment(horizontal="left")
    ws.column_dimensions["A"].width = 38
    ws.column_dimensions["B"].width = 34


def _list_sheet(ws, cards):
    headers = ["Section", "Department", "Semester", "Day", "Period", "Start", "End",
               "Course code", "Course", "Teacher", "Room", "Room type"]
    ws.append(headers)
    _style_header(ws[1])
    ordered = sorted(cards, key=lambda c: (c.section_label, DAYS.index(c.day), c.period))
    for c in ordered:
        row = [c.section_label, c.department_code, c.semester, c.day, c.period, c.start, c.end,
               c.course_code, c.course_name, c.teacher_name, c.room_number, c.room_type]
        ws.append(row)
        for cell in ws[ws.max_row]:
            if isinstance(cell.value, str):
                write_text(cell, cell.value)
            cell.border = BORDER
            if c.conflict:
                cell.fill = CLASH_FILL
    for i, width in enumerate([18, 12, 10, 12, 8, 8, 8, 13, 30, 24, 10, 11], start=1):
        ws.column_dimensions[get_column_letter(i)].width = width
    ws.freeze_panes = "A2"
    _fit_to_page(ws)
    if ordered:
        ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{ws.max_row}"


def _grid_sheet(ws, title, cards, slots, show_section=True, show_teacher=True, show_room=True):
    """A weekly grid: periods down the side, days across the top."""
    days = [d for d in DAYS if any(s.day == d for s in slots)]
    write_text(ws.cell(row=1, column=1), title).font = TITLE_FONT
    ws.append([])
    ws.append(["Time"] + days)
    _style_header(ws[3])

    by_cell = {}
    for c in cards:
        by_cell.setdefault((c.day, c.period), []).append(c)

    for index in sorted({s.slot_index for s in slots}):
        first = min((s for s in slots if s.slot_index == index), key=lambda s: DAYS.index(s.day))
        row_number = ws.max_row + 1
        time_cell = write_text(ws.cell(row=row_number, column=1), f"P{index}\n{first.start_time:%H:%M}-{first.end_time:%H:%M}")
        time_cell.font, time_cell.border = LABEL_FONT, BORDER
        time_cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        tallest = 2
        for col, day in enumerate(days, start=2):
            here = by_cell.get((day, index), [])
            lines = []
            for c in here:
                block = [f"{c.course_code} {c.course_name}"]
                if show_teacher:
                    block.append(c.teacher_name)
                if show_room:
                    block.append(f"Room {c.room_number}")
                if show_section:
                    block.append(c.section_label)
                lines.append("\n".join(block))
            cell = write_text(ws.cell(row=row_number, column=col), "\n\n".join(lines))
            cell.border = BORDER
            cell.alignment = Alignment(vertical="top", wrap_text=True)
            if here:
                cell.fill = CLASH_FILL if any(c.conflict for c in here) else DEPT_FILLS[here[0].color % COLOR_COUNT]
            tallest = max(tallest, sum(block.count("\n") + 1 for block in lines) + max(len(lines) - 1, 0))
        ws.row_dimensions[row_number].height = max(34, 15 * tallest)

    ws.column_dimensions["A"].width = 14
    for col in range(2, len(days) + 2):
        ws.column_dimensions[get_column_letter(col)].width = 30
    ws.freeze_panes = "B4"
    ws.sheet_view.showGridLines = False
    _fit_to_page(ws)


def build_workbook(kind, generation, all_cards, target=None):
    """
    Build an Excel file and return (BytesIO, suggested file name).

    kind     one of KINDS
    all_cards every class of the generation (from timetable_view.load_cards)
    target   the Department / Teacher / Classroom / Section the export is about
             (not needed for "university")
    """
    if kind not in KINDS:
        raise ValueError(f"Unknown export kind: {kind}")
    slots = TimeSlot.query.all()
    used_titles = set()
    wb = Workbook()
    overview = wb.active
    overview.title = safe_sheet_title("Overview", used_titles)

    if kind == "university":
        cards, scope, name = all_cards, "Whole university", "university"
    elif kind == "department":
        cards = [c for c in all_cards if c.department_id == target.id]
        scope, name = f"Department: {target.code} ({target.name})", f"department_{target.code}"
    elif kind == "teacher":
        cards = [c for c in all_cards if c.teacher_id == target.id]
        scope, name = f"Teacher: {target.name}", f"teacher_{target.name}"
    elif kind == "room":
        cards = [c for c in all_cards if c.room_id == target.id]
        used = len(cards)
        scope = f"Room: {target.room_number} ({used} of {len(slots)} slots used, " \
                f"{round(100 * used / len(slots)) if slots else 0}%)"
        name = f"room_{target.room_number}"
    else:
        cards = [c for c in all_cards if c.section_id == target.id]
        scope, name = f"Section: {target.label}", f"section_{target.label}"

    _overview_sheet(overview, generation, scope, len(cards))
    _list_sheet(wb.create_sheet(safe_sheet_title("Classes", used_titles)), cards)

    if kind in ("university", "department", "section"):
        section_ids = sorted({c.section_id for c in cards}, key=lambda i: next(
            c.section_label for c in cards if c.section_id == i))
        for section_id in section_ids:
            mine = [c for c in cards if c.section_id == section_id]
            label = mine[0].section_label
            ws = wb.create_sheet(safe_sheet_title(label, used_titles))
            _grid_sheet(ws, f"{label} - weekly timetable", mine, slots, show_section=False)
    elif kind == "teacher":
        ws = wb.create_sheet(safe_sheet_title(target.name, used_titles))
        _grid_sheet(ws, f"{target.name} - weekly timetable", cards, slots, show_teacher=False)
    else:
        ws = wb.create_sheet(safe_sheet_title(f"Room {target.room_number}", used_titles))
        _grid_sheet(ws, f"Room {target.room_number} - weekly timetable", cards, slots, show_room=False)

    buffer = BytesIO()
    wb.save(buffer)
    buffer.seek(0)
    return buffer, f"timetable_{safe_filename(name)}_run{generation.id}.xlsx"
