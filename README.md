# Timetable AI - University Management & Smart Timetable System

A Flask web application that generates conflict-free university timetables (Google OR-Tools CP-SAT + Simulated
Annealing) and also runs the day-to-day life of a university: teacher accounts and timetables, leave,
cancellations and postponements, smart substitute teachers, notifications and an interactive **3D campus map**.

The original solver, data management, import/export, analytics, AI assistant and student features are all still
there (all 386 original tests still pass, plus 13 new ones).

## Run it on Windows

1. Install Python 3.10 or newer from https://www.python.org/downloads/ - tick **"Add python.exe to PATH"**.
2. Open **Command Prompt** or **PowerShell** in this folder and run:

```
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
python app.py
```

3. Open http://127.0.0.1:5000

The ZIP already contains a ready database (`database.db`) with the sample university and a generated timetable,
so the steps above are all you need. To rebuild it from scratch (about one minute, the solver runs):

```
del database.db
python seed.py
```

`python seed.py --no-timetable` skips the solver, `python seed.py --demo` loads the old 3-department sample college.
Running the seed twice never creates duplicates. Databases from older versions are upgraded automatically at
start-up (new columns are added; the users table is rebuilt to allow teacher accounts) without losing data.

### Demo logins (change them before real use - "Change password" in the sidebar)

| Role | Email | Password |
|---|---|---|
| Admin | `admin@university.edu` | `Admin@123` |
| Teacher | `anita.sharma@university.edu` (any teacher: `firstname.lastname@university.edu`) | `Teacher@123` |
| Student | `aarav.cse@university.edu` (also `kabir.me`, `ishita.ece`, `meera.bt`, `sana.pharm`, `riya.law`) | `Student@123` |

On the sign-in page choose the matching tab (Student / Teacher / Admin). You can also create your own admin with
`python create_admin.py`.

## What is included

* **Six programmes** (B.Tech CSE, Mechanical, ECE, Biotechnology, B.Pharm, BA LL.B), each with five subjects spread
  over semesters 3-5; 30 teachers (5 per department, each with login, employee ID, designation, subject expertise
  and weekly workload limit); 36 sections; 13 campus buildings; 49 rooms. Admins add / edit / delete programmes
  (Programs), subjects (Courses), teachers, buildings and rooms.
* **Unique anime-style avatars** for every teacher (generated SVG). Teachers and admins can upload a photo
  (validated and re-encoded to 256x256 PNG) and switch back to the default avatar.
* **Teacher dashboard and timetable** (Monday-Saturday): daily, weekly and upcoming views with subject, course,
  section, room, building/floor, date and time, plus total weekly workload - all computed from database records.
* **Leave management** - apply (type, dates, reason, optional PDF/image/Word document); admin approves or rejects;
  status pills; every class affected by an approved leave is identified automatically.
* **Cancel / postpone / request cover** - with a reason; postponement picks a new date, time and a room that is
  really free (checked live and again on approval). The weekly timetable is **never edited**: each change is a
  date-specific record, so only that one date is affected, and it survives a re-generated timetable.
* **Smart substitutes** - ranked by subject expertise, department, free time and workload, showing avatar, department
  and free periods; teachers on leave, with a clash, or over their weekly limit are excluded and explained. The
  backend re-checks every assignment, so double-booking is impossible even from a stale page.
* **Notifications** (database-backed): bell with unread count, history page with filters, created for leave
  applications and decisions, cancellations, postponements and substitute assignments (students, original teacher,
  substitute and admins).
* **Campus map** (all roles): a **realistic 3D scene** (Three.js bundled locally, works offline) with detailed
  buildings (glass windows, entrances, parapets, landmarks such as a dome, clock tower, portico), asphalt roads with
  sidewalks, lane lines, crosswalks and street lamps, a fountain plaza, a car park, and animated human **students and
  teachers** walking the sidewalks (teachers and students also stand outside buildings that have a class in session);
  clickable buildings and floor-by-floor room pins; a full **2D map** (roads, buildings, trees, moving people, zoom and pan); search for any subject, teacher or room;
  **Find My Classroom** (your upcoming classes + a walking route from the main gate); a time picker to see the campus
  at any moment; a room panel with floor, capacity, occupancy, current subject, teacher and next class.
  Admins manage buildings, floors and room locations under *Buildings* and *Campus manager*.
* **Role-based access** enforced in the backend: `/admin/*` admins only, `/teacher/*` teachers only (a teacher only
  touches their own data), `/student/*` students only; uploaded files are served only to authorised users.
* An extra solver step puts each class into its own department's building when a suitable room is free (hard rules
  are re-verified afterwards).

## Honest notes and limitations

* **No GPS coordinates are invented.** The map is a schematic plan. If you know real coordinates, enter latitude and
  longitude for a building (Buildings > Edit); a "Street map" tab with Leaflet/OpenStreetMap then appears (it needs
  internet for map tiles).
* **"Current occupancy"** is the number of students enrolled in the class in session in that room (the section
  size) - there are no door sensors.
* Substitutes are suggested only from teachers in the database; if every colleague has a clash the page says so and
  you can cancel or postpone the class instead.
* Notifications appear in the app (no e-mail is sent); times in the history are UTC.
* The Lucide icon set and Google Fonts load from a CDN, as in the original project; everything else, including the
  3D engine, works offline.

## Tests

```
python -m pytest -q
```
(about 3 minutes; the new feature tests are in `tests/test_university.py`).
