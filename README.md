# TimetableAI: Hybrid Metaheuristic Solver for Autonomous University Timetabling

A Flask web application that will generate conflict-free university timetables with
Google OR-Tools CP-SAT (hard rules) and Simulated Annealing (soft preferences).

**Current status: Phase 6 of 6 (complete).** Data management, CSV/Excel import, CP-SAT generation, Simulated Annealing,
the weekly timetable grid, Excel export, analytics, an accessibility pass and a solver edge-case sweep are all in place.

## Run it on Windows

You need Python 3.10 or newer from https://www.python.org/downloads/.
During installation, tick **"Add python.exe to PATH"**.

Open **Command Prompt** or **PowerShell** in the project folder and run:

```
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
python seed.py
python app.py
```

Then open http://127.0.0.1:5000 in your browser.

(The first `pip install` downloads OR-Tools and pandas and can take a few minutes.)

### Demo accounts (local testing only)

| Role    | Email               | Password    |
|---------|---------------------|-------------|
| Admin   | admin@college.com   | Admin@123   |
| Student | student@college.com | Student@123 |

These passwords are public because they are written here. The dashboard shows a warning
until you change them. For any real deployment, change them from **Change password**,
and set `SHOW_DEMO_CREDENTIALS=0` so the login page stops displaying them.

### Try the solver

1. `python seed.py`, sign in as admin, open **Generate timetable**, press the button. The progress steps run and the
   result page shows the 10 hard rules all passing.
2. Sign in as the demo student (CSE, semester 3, section A) to see the same timetable as a list of classes.
3. Open **Constraint settings**, raise one weight (for example Student gaps to 30) or switch a constraint off, and generate
   again. Compare the two runs in **Run history** (soft penalty column) and on each run's quality table.
4. Open **Timetable preview**, filter by teacher, print it, and use **Export Excel** to download a section or the whole college.
5. Open **Analytics**. Then try **Import data**: download the sample CSVs and upload them, on a database made with
   `python seed.py --reset --accounts-only`, in the order departments, time slots, teachers, classrooms, sections, courses.
6. `python seed.py --infeasible`, then open **Generate timetable** again. The two deliberate mistakes are explained in
   plain language and generation is blocked.

### Run the tests

```
pytest
```

### Seed options

```
python seed.py                  demo accounts + a sample college (safe to run twice)
python seed.py --accounts-only  demo accounts only, so you can type in your own college
python seed.py --reset          DELETE everything, then seed again
python seed.py --infeasible     DELETE everything, then load a college that cannot be scheduled
```

### The sample college

3 departments (CSE, ECE, and Applied Mathematics, whose teachers teach the maths courses of the other two),
10 teachers, 10 rooms (6 lecture halls, 4 labs), 5 student sections, 17 courses and 30 time slots
(Monday to Friday, 6 periods a day, lunch after period 4). Some teachers are free only on some days,
and some have preferred slots. The demo student is placed in CSE semester 3, section A.

`python seed.py --infeasible` loads the same college with two deliberate mistakes, so you can show
how the solver reports impossible input in Phase 3:

1. Ms. Neha Gupta is free for only 2 slots, but her course MA501 needs 3 classes a week.
2. Course CS590 needs a lab for 120 students, but the largest lab has 50 seats.

The tests prove that the normal sample college is schedulable, that each mistake on its own is
enough to make it impossible, and that fixing both makes it schedulable again.

## Architecture

```
Browser (HTML, CSS, vanilla JS)
   |  HTTP
Flask app (app.py)
   |-- routes/        main (public), auth, admin, student   -> what URL does what
   |-- models/        SQLAlchemy tables                     -> what is stored
   |-- solver/        CP-SAT + Simulated Annealing          -> Phases 3 and 4
   |-- templates/     Jinja2 pages
   |-- static/        CSS, JS, images
SQLite file (database.db)
```

| File | Purpose |
|------|---------|
| `app.py` | Creates the app, registers routes, error pages, security headers |
| `config.py` | All settings. The secret key is generated once and kept in `instance/` |
| `extensions.py` | Shared `db`, `login_manager`, `csrf` objects (avoids circular imports) |
| `utils.py` | Email and password validation, safe redirects |
| `models/models.py` | All database tables |
| `routes/auth.py` | Login, logout, optional registration, change password |
| `routes/admin.py` | Admin dashboard. Every admin route is protected by one `before_request` check |
| `routes/crud.py` | One reusable list / add / edit / delete engine (see below) |
| `routes/admin_data.py` | Departments, teachers, classrooms, time slots, sections, courses |
| `routes/admin_users.py` | User management |
| `routes/student.py` | Student dashboard, profile and course search |
| `solver/problem.py` | The scheduling problem as plain Python objects (no database inside the solver) |
| `solver/constraints.py` | The 10 hard rules, written once, plus which rooms and slots are allowed |
| `solver/precheck.py` | "Input validation": counting checks that explain impossible data in plain language |
| `solver/cp_sat_solver.py` | The OR-Tools CP-SAT model, and the "which classes conflict?" diagnosis |
| `solver/objective.py` | The 7 soft constraints, their weights, and the score of a timetable |
| `solver/simulated_annealing.py` | The Simulated Annealing optimiser |
| `solver/validator.py` | Independent re-check of a finished timetable against all 10 rules |
| `solver/runner.py` | Runs a whole generation (validate, solve, verify, save) and reports progress |
| `routes/admin_constraints.py` | Constraint Settings page (soft-constraint weights) |
| `routes/admin_timetable.py` | Generate page, progress, run history, result and re-check pages |
| `models/migrate.py` | Adds new columns to an existing database file automatically |
| `timetable_view.py` | Turns saved entries into cards, filters, a weekly grid and clash marks (used by pages and exports) |
| `export_excel.py` | Builds the Excel workbooks with openpyxl |
| `import_data.py` | Reads, checks and imports the CSV/Excel files (six kinds of data) |
| `routes/admin_preview.py` | Timetable preview grid and Excel downloads |
| `routes/admin_import.py` | Upload, preview, confirm and cancel for imports |
| `routes/admin_analytics.py` | Analytics page data |
| `slot_tools.py` | Creates a whole week of time slots from one description |
| `demo_data.py` | The sample college (feasible and infeasible versions) |
| `seed.py` | Demo accounts, default soft-constraint weights, sample college |

### How a timetable is generated

1. **Input validation** (`precheck.py`). Counting checks: a course with no teacher, a lab bigger than any lab room,
   a teacher with more classes than free slots, a section with more classes than time slots, and so on. Each problem
   is explained in plain language with a suggested fix. Errors switch the Generate button off.
2. **CP-SAT** (`cp_sat_solver.py`) finds ANY timetable that obeys the hard rules. The model only decides *when*
   each class happens (one yes/no variable per class and allowed slot). Rooms are not variables: inside a room type,
   the rooms a class may use are "all rooms with at least this many seats", and for such nested sets a counting rule
   ("in every slot, classes needing at least k seats never outnumber rooms with at least k seats") is exactly
   equivalent to "everyone can be given a room". Rooms are handed out afterwards, biggest need first. A test checks
   this against the plain room-by-room model on 150 random problems.
3. **Simulated Annealing** (`simulated_annealing.py`) improves the timetable (details below).
4. **Verification** (`validator.py`). Written separately from the model: it does not trust the solver or the
   optimiser. If the optimiser's result ever broke a rule it is thrown away and CP-SAT's timetable is used. Only a
   timetable with zero violations is saved as "completed".
5. **If it is impossible**, nothing is saved as a timetable. The run is kept in Run history with the reasons. When
   CP-SAT proves no solution exists, it is asked again with "assumptions" to name a small group of classes that
   cannot fit together, which is where to look first.

Every run, successful or not, is kept in **Run history**. Editing data afterwards (for example putting a room out
of service) does not change an old timetable, but **Re-check against current data** will show which rules it now
breaks, and students stop seeing a timetable that no longer passes.

### Timetable grid (admin and students)

**Timetable preview** (admin) shows a weekly grid: days across, periods down, one coloured card per class (colour = department)
with course, teacher and room. Filter by run, section, teacher, room, department or semester, and search by text. With no filter it
opens on one section so the grid is readable; "Show all" shows the whole college (several cards per cell). Cards for classes that
clash (same teacher, room or section at the same time) are outlined in red and labelled "Clash". Print uses a clean landscape layout.
On phones the grid becomes a day-by-day list.

Students open **My timetable** on their own section (from their profile), and can pick any department, semester and
section, search, print, and download that section as Excel. Students only ever see the newest timetable that still passes all hard rules.

### Excel export

**Export Excel** (admin) downloads a whole-university, department, teacher, classroom or section workbook. **Timetable preview**
has an "Export ... to Excel" button that follows the current filter. Each file has an Overview sheet (run, date, hard violations,
soft penalty, solver time, seed), a Classes sheet (a flat list with filters and a frozen header) and colour-coded weekly grids, with
borders, wrapped text, sensible widths and landscape one-page-wide print settings. Files are created on the fly (the `exports/`
folder is not used). Text is always written as text, so a course named `=HYPERLINK(...)` cannot become a live formula.

### CSV / Excel import

**Import data** has one card per kind: departments, time slots, teachers, classrooms, sections, courses. Import them in that
order (later kinds refer to earlier ones by department code or teacher email). For each kind you can download a sample CSV.

1. **Upload** a `.csv` or `.xlsx` (up to 5 MB and 5 000 rows). Header names are forgiving (`Room Number` = `room_number`), `;` or tab
   separators and Excel's UTF-8/Latin-1 text are understood, and extra columns are ignored with a note.
2. **Preview.** The whole import is run inside a database transaction and then rolled back, so the preview shows exactly what
   will happen: rows to add, update or skip, and errors by spreadsheet row number. Every row goes through the same validation as the
   web forms, including clashes between rows of the same file (duplicates, overlapping time slots).
3. **Confirm.** The file is read again and imported for real. If any row has an error, nothing at all is saved.

If a row already exists (same code, email, room number, ...), choose to **skip** it (default) or **update** it. Teachers can have an
optional `available_days` column (for example `Monday;Tuesday`); preferred slots are set on the teacher's page.

### Analytics

Room utilisation, teacher workload, course distribution, classes per day, the before/after soft-penalty breakdown, solver time per run
(CP-SAT, annealing, other) and the history of every run, all drawn with Chart.js from stored data only. The chart library loads from a CDN;
without internet the page still shows the same numbers as tables under each chart.

### Soft constraints and Simulated Annealing

Hard rules decide whether a timetable is *allowed*; soft constraints decide how *good* it is. Each soft constraint
counts bad things, and the score is `sum of (weight x count)`. Lower is better. Edit the weights, or switch a
constraint off, under **Constraint settings**.

| Soft constraint | What is counted |
|-----------------|-----------------|
| Teacher preferences | Classes outside the teacher's preferred slots (only for teachers who set preferences) |
| Student gaps | Empty periods between a section's first and last class of a day |
| Balanced days | For each section, the sum of squared distances of each day's class count from the weekly average |
| Early and late classes | Classes in the first or last period of a day |
| Teacher idle time | Empty periods between a teacher's first and last class of a day |
| Room changes | Times a section changes room between consecutive classes on a day |
| Weekly spread | Extra classes of one course on the same day (a course with 3 classes and 5 days should not need 2 on one day) |

The optimiser starts from CP-SAT's timetable and repeats: propose a small change (move a class to another free slot,
swap the slots of two classes, or move a class to another free room), compute how the score changes, keep it if
better, and keep it *with probability exp(-delta / T)* if worse. The temperature T starts at a value where about half
of the worsening moves are accepted and cools geometrically. The best timetable seen is returned. A proposed change is
only considered if it keeps every hard rule, so the search never visits an invalid timetable, and only the
parts a change touches are re-scored, which makes it fast (tens of thousands of steps a second here). On the sample college
the score typically falls from about 450 to about 30 in under two seconds. The run page shows the before and after
score for each constraint and a chart of the search.

Simulated Annealing (the default suggested in the project brief) was chosen over Tabu Search because it is
easier to explain. Same seed and same number of steps give the same result, unless the time limit stops the search
first.

### How the admin pages work

Departments, teachers, rooms and the rest all need the same four pages, so each one is described by a
small `Resource` class in `routes/admin_data.py` (its form fields, its validation, what blocks a delete)
and `routes/crud.py` turns that description into the pages. To manage a new kind of data later, write
one more `Resource` class and register it.

Deleting is blocked, with a clear message, when other data still uses the row (for example a
department that still has courses). Deleting a time slot also removes it from every teacher's saved
availability.

### Security in Phase 1

- Passwords are hashed with Werkzeug (salted, never stored as plain text).
- Every form has a CSRF token; logout is POST-only.
- Session cookies are HttpOnly and SameSite=Lax; set `SESSION_COOKIE_SECURE=1` when using HTTPS.
- Admin and student areas check the role on the server for every request (students get 403 on `/admin/...`).
- The `next` redirect after login only accepts same-site paths.
- Registration is off unless you set `ALLOW_REGISTRATION=1`, and it can only create student accounts.
- Database constraints (unique emails, valid roles, positive capacities, and unique room, teacher and section per time slot) act as a last line of defence.

## Design decisions and known solver limitations

These affect Phases 3 and 4, so they are decided now:

1. **Feasibility is not guaranteed.** CP-SAT can prove a problem has no solution. In that case
   the app will say so and explain why (for example, more class hours than available slots),
   and will never save an invalid timetable.
2. **One class is one time slot.** Every session takes exactly one period. Two-hour labs are
   modelled as two sessions for now.
3. **Sections were added.** The requirements list a `section` on timetable entries, so a
   `Section` table exists (for example "CSE Sem 3 - A"). The solver schedules every
   (course, section) pair, and the "students cannot overlap" rule applies per section.
4. **Timeouts.** If CP-SAT cannot find any valid timetable within the time limit, the run is recorded
   as failed with advice (raise the limit, add rooms or slots) and nothing is saved. The optimiser's time
   limit is different: it just stops early and returns the best timetable found so far.
5. **Simulated Annealing gives good, not perfect.** It is a randomised search. Runs use seed 42
   by default, so results can be repeated for demonstrations.
6. **ITC benchmark files** use their own XML formats and many extra rules, so they will not be
   imported directly. The app has its own CSV/Excel import (see above).
7. **SQLite** suits one college on one machine. Many people generating timetables at
   the same time would need a server database.
8. **Room capacity uses the course's "Students attending" number.** Set it to the size of the
   largest section that takes the course. Section sizes are used for information and for the
   student's own section choice.
9. **Lists are not paginated.** They are meant for one college's data (hundreds of rows, not
   hundreds of thousands).
10. **Database upgrades.** `models/migrate.py` adds new columns to an existing `database.db`
    automatically when the app starts (Phase 3 added two to `generations`), so you keep your data.
    It cannot rename or delete columns; for those you would use `python seed.py --reset`.
11. **Size.** The sample college (58 classes) solves in about 0.2 s. Synthetic colleges of 170, 340 and 600 classes
    (up to 60 teachers, 31 rooms, 40 slots) solved in 0.09 s, 0.2 s and 0.4 s with one thread (an earlier
    room-by-room model needed 2.7 s, 21 s and over 60 s). Feasibility is not the bottleneck any more; real
    difficulty comes from very tight data (rooms or teachers almost fully booked), which can still take long or
    time out. The optimiser cost grows with the number of steps, not the size of the college. Results are exactly
    repeatable with one thread, which is used up to about 1000 classes.
12. **Import and export limits.** Only `.csv` and `.xlsx` are accepted (old `.xls` files: open in Excel and save as `.xlsx`).
    Uploads wait in `uploads/` under random names until confirmed or cancelled; files older than a day are deleted on the next
    upload. Import and export are meant for one college's data, not millions of rows.
13. **Students can view any section's timetable** (they choose department, semester and section), but only administrators can change data.
14. **A run cannot be cancelled** once started; it ends when it finishes or reaches its time limit.
15. **Background threads need one server process.** The `python app.py` server is fine. If you ever
    deploy with several worker processes, move generation to a proper job queue.
16. **Restarting the app during a run** marks that run as failed ("interrupted") instead of leaving it stuck.
17. **One class = one slot, one teacher per course.** Because of this, "a course cannot have two classes at the
    same time" also stops two sections of the same course being taught simultaneously.

## Roadmap

| Phase | Content | Status |
|-------|---------|--------|
| 1 | Architecture, database, authentication, landing page | Done |
| 2 | Admin CRUD pages, student profile and course search, sample college | Done |
| 3 | Input checks, CP-SAT solver, hard constraints, validator, infeasibility report | Done |
| 4 | Simulated Annealing, soft-constraint scoring, weights screen | Done |
| 5 | Timetable grid, CSV/Excel import, Excel export, analytics | Done |
| 6 | Polish, more tests, final documentation | Done |

## Project checklist

Where each of the original requirements ended up:

| Area | Where |
|------|-------|
| Landing page, animations, dark/light mode | `templates/index.html`, `static/css/style.css`, `static/js/main.js` |
| Admin / student authentication, roles | `routes/auth.py`, `routes/admin.py`, `routes/student.py`, Flask-Login |
| Departments, courses, teachers, classrooms, time slots, sections, users | `routes/admin_data.py`, `routes/admin_users.py`, `routes/crud.py` |
| Database design (all the listed models, plus `Section`, see note 3 in Limitations) | `models/models.py` |
| CP-SAT hard-constraint solver | `solver/cp_sat_solver.py`, `solver/constraints.py` |
| Simulated Annealing soft-constraint optimiser | `solver/simulated_annealing.py`, `solver/objective.py` |
| Solver workflow with progress animation | `solver/runner.py`, `routes/admin_timetable.py`, `templates/admin/generation.html` |
| Infeasibility handling and explanations | `solver/precheck.py`, `solver/cp_sat_solver.py` (core diagnosis) |
| Admin and student timetable views, conflict highlighting, print | `timetable_view.py`, `templates/admin/timetable.html`, `templates/student_timetable.html` |
| CSV / Excel import with preview | `import_data.py`, `routes/admin_import.py` |
| Excel export | `export_excel.py`, `routes/admin_preview.py` |
| Analytics dashboard (Chart.js) | `routes/admin_analytics.py`, `templates/admin/analytics.html`, `static/js/analytics.js` |
| Security and validation | password hashing, CSRF, role checks, database constraints, file-size/row limits, formula-injection-safe Excel (see "Security in Phase 1" and "CSV / Excel import" above) |
| Demo data, including an intentionally infeasible scenario | `demo_data.py`, `python seed.py --infeasible` |
| Tests (348 at last count) | `pytest`, all files under `tests/` |
| Installation, running, troubleshooting | this file |

Checked in Phase 6 and not repeated per phase: every admin and student page passes an automated WCAG 2.0/2.1 A and AA
accessibility scan (axe-core) with zero violations, in both themes; the app was reinstalled from scratch into a fresh
virtual environment following exactly the steps below; and the solver was run against edge cases (an empty database,
a college with a single class, every soft-constraint weight at zero, one weight at the maximum, every teacher
unavailable, zero rooms in service, and a dangling foreign key) to confirm each is reported cleanly rather than
crashing (see `tests/test_edge_cases.py`).

## Troubleshooting

| Problem | Fix |
|---------|-----|
| `python` is not recognised | Reinstall Python and tick "Add python.exe to PATH", or try `py` instead of `python` |
| PowerShell says running scripts is disabled | Run `Set-ExecutionPolicy -Scope Process Bypass`, then activate again. Or use Command Prompt |
| `ModuleNotFoundError: flask` | The virtual environment is not active. Run `venv\Scripts\activate` first |
| `Address already in use` | Another program uses port 5000. Change `port=5000` at the bottom of `app.py` |
| Icons or fonts look plain | The page loads them from the internet. Everything still works offline |
| `no such table` | Run `python seed.py` (it also creates the tables) |
| Forgot the admin password | `python seed.py --reset` (deletes all data) |
| Cannot delete a department, teacher or room | It is still used by other data. The message says by what |
| "Your form expired" message | Reload the page and submit again |
