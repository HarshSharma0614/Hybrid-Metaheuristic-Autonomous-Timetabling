"""
models/ml_models.py - database tables supporting the Admin ML Data Center,
dataset upload manifests/mappings, teacher slot preference feedback,
and ML feature-flag settings.

Raw uploaded dataset files are NEVER stored in the database or in static/;
they live in private server-side storage under instance/ml_uploads/<batch_uid>/
and only metadata, hashes, confirmed mappings, and audit summaries are stored here.
"""
import json

from sqlalchemy import CheckConstraint

from extensions import db
from models.models import utc_now


class MLDatasetBatch(db.Model):
    """One upload batch submitted by an authorised admin via the ML Data Center."""
    __tablename__ = "ml_dataset_batches"

    id = db.Column(db.Integer, primary_key=True)
    batch_uid = db.Column(db.String(40), unique=True, nullable=False, index=True)
    title = db.Column(db.String(160), nullable=False)
    description = db.Column(db.String(500), nullable=True)
    # Comma-separated or single task key: enrollment | teacher-preference | attendance | student-risk | auto
    intended_tasks = db.Column(db.String(120), nullable=False, default="auto")
    status = db.Column(db.String(40), nullable=False, default="UPLOADED")
    uploaded_by_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    uploaded_by_name = db.Column(db.String(120), nullable=False, default="Admin")
    created_at = db.Column(db.DateTime, default=utc_now, nullable=False, index=True)
    updated_at = db.Column(db.DateTime, default=utc_now, nullable=False)
    fingerprint = db.Column(db.String(64), nullable=True)
    # JSON fields (non-sensitive metadata only: no raw rows or PII)
    mapping_json = db.Column(db.Text, nullable=True)
    join_config_json = db.Column(db.Text, nullable=True)
    validation_json = db.Column(db.Text, nullable=True)
    is_deleted = db.Column(db.Boolean, nullable=False, default=False)
    deleted_at = db.Column(db.DateTime, nullable=True)

    files = db.relationship(
        "MLDatasetFile", backref="batch", lazy=True,
        cascade="all, delete-orphan", passive_deletes=True,
    )

    def get_mapping(self):
        return json.loads(self.mapping_json) if self.mapping_json else {}

    def set_mapping(self, data):
        self.mapping_json = json.dumps(data, default=str)

    def get_join_config(self):
        return json.loads(self.join_config_json) if self.join_config_json else {}

    def set_join_config(self, data):
        self.join_config_json = json.dumps(data, default=str)

    def get_validation(self):
        return json.loads(self.validation_json) if self.validation_json else {}

    def set_validation(self, data):
        self.validation_json = json.dumps(data, default=str)


class MLDatasetFile(db.Model):
    """One inspected tabular file inside an MLDatasetBatch (original file stays immutable)."""
    __tablename__ = "ml_dataset_files"

    id = db.Column(db.Integer, primary_key=True)
    batch_id = db.Column(
        db.Integer, db.ForeignKey("ml_dataset_batches.id", ondelete="CASCADE"),
        nullable=False, index=True,
    )
    original_filename = db.Column(db.String(200), nullable=False)
    stored_filename = db.Column(db.String(120), nullable=False)
    file_format = db.Column(db.String(20), nullable=False)      # csv | tsv | xlsx | xls | json | parquet
    file_size_bytes = db.Column(db.Integer, nullable=False, default=0)
    sha256 = db.Column(db.String(64), nullable=False)
    selected_sheet = db.Column(db.String(120), nullable=True)
    status = db.Column(db.String(32), nullable=False, default="INSPECTED")  # INSPECTED | INVALID_FILE
    error_message = db.Column(db.String(500), nullable=True)
    row_count = db.Column(db.Integer, nullable=False, default=0)
    col_count = db.Column(db.Integer, nullable=False, default=0)
    profile_json = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=utc_now, nullable=False)

    def get_profile(self):
        return json.loads(self.profile_json) if self.profile_json else {}

    def set_profile(self, data):
        self.profile_json = json.dumps(data, default=str)


class TeacherSlotFeedback(db.Model):
    """
    Explicit faculty preference ratings for proposed time slots.
    Used to collect genuine supervised training labels for Module C
    (never fabricated from previously assigned timetable slots).
    """
    __tablename__ = "teacher_slot_feedback"
    __table_args__ = (
        CheckConstraint("preference_rating IS NULL OR (preference_rating BETWEEN 1 AND 5)",
                        name="ck_teacher_feedback_rating"),
        CheckConstraint("preference_label IN (0, 1)", name="ck_teacher_feedback_label"),
    )

    id = db.Column(db.Integer, primary_key=True)
    teacher_id = db.Column(db.Integer, db.ForeignKey("teachers.id", ondelete="CASCADE"), nullable=False, index=True)
    teacher_ref = db.Column(db.String(40), nullable=False, index=True)   # pseudonymous hash ref
    timeslot_id = db.Column(db.Integer, db.ForeignKey("timeslots.id", ondelete="SET NULL"), nullable=True)
    academic_year = db.Column(db.String(20), nullable=False, default="2025-26")
    term = db.Column(db.String(30), nullable=False, default="Current")
    day_of_week = db.Column(db.String(12), nullable=False)
    period_index = db.Column(db.Integer, nullable=False)
    start_minute = db.Column(db.Integer, nullable=True)
    preference_label = db.Column(db.Integer, nullable=False)             # 1 = preferred, 0 = not preferred
    preference_rating = db.Column(db.Integer, nullable=True)             # 1..5 Likert rating
    feedback_source = db.Column(db.String(30), nullable=False, default="teacher_portal")
    consent_acknowledged = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime, default=utc_now, nullable=False)

    teacher = db.relationship("Teacher", backref=db.backref("slot_feedbacks", lazy=True,
                                                            cascade="all, delete-orphan", passive_deletes=True))
    timeslot = db.relationship("TimeSlot")


class MLSetting(db.Model):
    """Persistent key/value settings for ML feature flags (all default OFF) and safety buffers."""
    __tablename__ = "ml_settings"

    id = db.Column(db.Integer, primary_key=True)
    key = db.Column(db.String(60), unique=True, nullable=False)
    value = db.Column(db.String(255), nullable=False)
    updated_at = db.Column(db.DateTime, default=utc_now, nullable=False)
