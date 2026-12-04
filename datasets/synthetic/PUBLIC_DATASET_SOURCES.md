# Public dataset sources checked (December 2026)

## Real attendance data

**Attendance trends in a higher education institution 2014–2025** (I. Dekker, University of Amsterdam / Amsterdam University of Applied Sciences, Figshare, CC BY 4.0):
https://uvaauas.figshare.com/articles/dataset/Attendance_trends_in_a_higher_education_institution_2014-2025/30694478

The dataset description reports anonymised administrative attendance records from one Dutch university of applied sciences: 8.9 million student-session observations, 27,568 students, 4,896 courses, 2014–2025. The download page lists a 248.09 kB file. Inspect its actual columns before mapping. If it has one row per student-session, aggregate by course/session date: `present_count = sum(attendance==1)`, `enrolled_count = count(expected students)`. It is not Indian university data and has no guarantee of teacher/period fields. Attribute the source under CC BY 4.0.

## Public teacher preference benchmark (sample, not confirmed real survey data)

**Course scheduling optimization sample data** (MIT-licensed repository):
https://github.com/gpizzorno/course-scheduling-optimization

Its README describes `selections.csv` as a faculty preference matrix with ranks 1–10 (1 most preferred, 10 least preferred; 0 unavailable), and says the sample represents 50 courses, 18 faculty and 10 slots. It is a sample/benchmark and does not establish that these are validated, real historical teacher survey responses. Use only for benchmark experiments, after checking the mapping of courses to faculty.

## Public synthetic enrolment sample

**University Enrolments** (DatabaseSample, CC0, explicitly synthetic):
https://databasesample.com/datasets/university-enrolments

The page describes 200 course offerings, 600 enrolment rows and multiple terms from 2020–2025. It is explicitly synthetic, so it can support demo/testing, not real-world claims. Its schema needs transformation to the Timetabler's enrolment template.

## Existing OULAD

The OULAD dataset already in this project supports student engagement/withdrawal modelling. It is not a substitute for teacher preferences, physical attendance, or extensive course-section enrolment history.
