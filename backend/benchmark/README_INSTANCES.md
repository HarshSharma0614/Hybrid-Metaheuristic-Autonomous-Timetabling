# Benchmark instances

This directory is where real ITC2007/ITC2019 instance files should be placed
before running `run_benchmark.py` against them. No instance files are
redistributed in this repository -- only the loader and harness code.

## ITC2007 track 3 (Curriculum-based Course Timetabling)

Real ITC2007 instance files are available from
<http://tabu.diegm.uniud.it/ctt/> -- the 21 real instances derived from the
University of Udine are split into three sets:

* **Early** (comp01-comp07) -- released before the competition deadline;
  these have the most complete published best-known soft-penalty scores, so
  `run_benchmark.py` (and any batch script built on top of it) should
  exercise these first.
* **Late** (comp08-comp14) -- released as a second round.
* **Hidden** (comp15-comp21) -- withheld until after the competition, used
  for the final ranking.

Download the `.ctt` text files and place them directly in this directory
(`benchmark/instances/`), e.g. `benchmark/instances/comp01.ctt`. Then run:

```
python benchmark/run_benchmark.py benchmark/instances/comp01.ctt --best-known <score>
```

Published best-known soft-penalty scores for the Early set are listed on the
same site and can be passed via `--best-known` to get a measured
`pct_gap_to_best_known`.

## ITC2019

ITC2019 instances are harder and more realistic -- collected via the
UniTime system from roughly 30 real institutions, and notable for combining
student sectioning with time/room assignment (rather than the
curriculum-based conflict model ITC2007 uses). They are available from
<https://www.itc2019.org>. `itc_loader.py` currently only parses the
ITC2007 track-3 format; an ITC2019 loader is a natural follow-up but is out
of scope for this stage.

## Format reference

The ITC2007 track-3 text format is documented at
<http://tabu.diegm.uniud.it/ctt/index.php> and
<https://www.eeecs.qub.ac.uk/itc2007/curriculmcourse/course_curriculm_index_files/Inputformat.htm>.
See the module docstring in `itc_loader.py` for exactly how each section
maps onto this project's solver types.
