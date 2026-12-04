"""
ml - Machine Learning subsystem for University Timetabler.

Provides adaptive data ingestion, schema mapping, multi-file joins,
data-readiness gates, reproducible local training/evaluation CLI scripts,
and safe fallback inference services integrated with the OR-Tools CP-SAT
and Simulated Annealing timetable engine.

NOTE: Model training is strictly a local CLI operation (`python -m ml.cli train`).
Importing this package or serving Flask requests never starts training.
"""

__all__ = ["config"]
