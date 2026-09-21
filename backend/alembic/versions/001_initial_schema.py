"""Initial schema — all 12 tables

Revision ID: a1b2c3d4e5f6
Revises:
Create Date: 2026-01-01 00:00:00.000000
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "a1b2c3d4e5f6"
down_revision: Union[str, None] = None
branch_labels: Union[Sequence[str], None] = None
depends_on: Union[Sequence[str], None] = None

NOW_DEFAULT = sa.func.now()


def upgrade() -> None:
    # pgcrypto is a Postgres-only extension; SQLite has no such concept.
    # UUID PKs are generated Python-side (models.py default=uuid.uuid4), so
    # nothing below depends on it -- guard kept only for legacy PG runs.
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute("CREATE EXTENSION IF NOT EXISTS pgcrypto")

    # ------------------------------------------------------------------
    # 1. tenants
    # ------------------------------------------------------------------
    op.create_table(
        "tenants",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("name", sa.String, nullable=False),
        sa.Column("slug", sa.String, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=NOW_DEFAULT),
        sa.UniqueConstraint("slug", name="uq_tenants_slug"),
    )

    # ------------------------------------------------------------------
    # 2. users
    # ------------------------------------------------------------------
    op.create_table(
        "users",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("email", sa.String, nullable=False),
        sa.Column("hashed_password", sa.String, nullable=False),
        sa.Column("role", sa.String, nullable=False),
        sa.Column("is_active", sa.Boolean, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=NOW_DEFAULT),
        sa.UniqueConstraint("tenant_id", "email", name="uq_users_tenant_email"),
        sa.CheckConstraint(
            "role IN ('superadmin','dept_admin','viewer')",
            name="ck_users_role",
        ),
    )

    # ------------------------------------------------------------------
    # 3. courses
    # ------------------------------------------------------------------
    op.create_table(
        "courses",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("code", sa.String, nullable=False),
        sa.Column("title", sa.String, nullable=False),
        sa.Column("credit_hours", sa.Integer),
        sa.UniqueConstraint("tenant_id", "code", name="uq_courses_tenant_code"),
    )

    # ------------------------------------------------------------------
    # 4. rooms
    # ------------------------------------------------------------------
    op.create_table(
        "rooms",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("code", sa.String, nullable=False),
        sa.Column("capacity", sa.Integer, nullable=False),
        sa.Column("equipment", postgresql.ARRAY(sa.String).with_variant(sa.JSON(), "sqlite")),
        sa.Column("building", sa.String),
        sa.UniqueConstraint("tenant_id", "code", name="uq_rooms_tenant_code"),
    )

    # ------------------------------------------------------------------
    # 5. instructors
    # ------------------------------------------------------------------
    op.create_table(
        "instructors",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("name", sa.String, nullable=False),
        sa.Column("email", sa.String),
        sa.Column("available_slot_ids", postgresql.ARRAY(sa.Integer).with_variant(sa.JSON(), "sqlite")),
        sa.Column("preferred_slot_ids", postgresql.ARRAY(sa.Integer).with_variant(sa.JSON(), "sqlite")),
    )

    # ------------------------------------------------------------------
    # 6. timeslots
    # ------------------------------------------------------------------
    op.create_table(
        "timeslots",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("day", sa.String, nullable=False),
        sa.Column("start_time", sa.Time, nullable=False),
        sa.Column("end_time", sa.Time, nullable=False),
        sa.UniqueConstraint(
            "tenant_id", "day", "start_time",
            name="uq_timeslots_tenant_day_start",
        ),
    )

    # ------------------------------------------------------------------
    # 7. schedules  (created_by → users, but users already exists)
    # ------------------------------------------------------------------
    op.create_table(
        "schedules",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("name", sa.String, nullable=False),
        sa.Column("status", sa.String, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=NOW_DEFAULT),
        sa.Column("created_by", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("users.id"), nullable=True),
        sa.CheckConstraint(
            "status IN ('draft','published','archived')",
            name="ck_schedules_status",
        ),
    )

    # ------------------------------------------------------------------
    # 8. schedule_versions
    # ------------------------------------------------------------------
    op.create_table(
        "schedule_versions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("schedule_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("schedules.id"), nullable=False),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("version_number", sa.Integer, nullable=False),
        sa.Column("assignments", sa.JSON, nullable=False),
        sa.Column("soft_penalty", sa.Float),
        sa.Column("hard_violations", sa.Integer, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=NOW_DEFAULT),
        sa.Column("created_by", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("users.id"), nullable=True),
    )

    # ------------------------------------------------------------------
    # 9. sections
    # ------------------------------------------------------------------
    op.create_table(
        "sections",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("course_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("courses.id"), nullable=False),
        sa.Column("instructor_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("instructors.id"), nullable=True),
        sa.Column("enrollment_count", sa.Integer),
        sa.Column("requires_equipment", postgresql.ARRAY(sa.String).with_variant(sa.JSON(), "sqlite")),
    )

    # ------------------------------------------------------------------
    # 10. enrollments
    # ------------------------------------------------------------------
    op.create_table(
        "enrollments",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("student_id", sa.String, nullable=False),
        sa.Column("section_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("sections.id"), nullable=False),
    )

    # ------------------------------------------------------------------
    # 11. schedule_jobs  (two FKs → schedule_versions)
    # ------------------------------------------------------------------
    op.create_table(
        "schedule_jobs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("status", sa.String, nullable=False),
        sa.Column("celery_task_id", sa.String),
        sa.Column("input_snapshot", sa.JSON, nullable=False),
        sa.Column("weight_config", sa.JSON, nullable=False),
        sa.Column(
            "base_schedule_id", postgresql.UUID(as_uuid=True),
            sa.ForeignKey("schedule_versions.id",
                          name="fk_schedule_jobs_base_sv"),
            nullable=True,
        ),
        sa.Column(
            "result_schedule_id", postgresql.UUID(as_uuid=True),
            sa.ForeignKey("schedule_versions.id",
                          name="fk_schedule_jobs_result_sv"),
            nullable=True,
        ),
        sa.Column("progress_pct", sa.Integer, server_default="0"),
        sa.Column("error_message", sa.String),
        # Stage 12: structured extra result data, e.g.
        # {"unfeasible_sections": [...]} for a disruption re-solve.
        sa.Column("result_data", sa.JSON, nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=NOW_DEFAULT),
        sa.Column("created_by", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("users.id"), nullable=True),
        sa.CheckConstraint(
            "status IN ('queued','running','done','failed','cancelled')",
            name="ck_schedule_jobs_status",
        ),
    )

    # ------------------------------------------------------------------
    # 12. audit_logs  — append-only, never UPDATE or DELETE
    # ------------------------------------------------------------------
    op.create_table(
        "audit_logs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("users.id"), nullable=True),
        sa.Column("action", sa.String, nullable=False),
        sa.Column("entity_type", sa.String, nullable=False),
        sa.Column("entity_id", sa.String, nullable=False),
        sa.Column("old_value", sa.JSON),
        sa.Column("new_value", sa.JSON),
        sa.Column("ip_address", sa.String),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=NOW_DEFAULT),
    )

    # ------------------------------------------------------------------
    # Extra indexes
    # ------------------------------------------------------------------
    op.create_index(
        "ix_schedule_versions_schedule_id",
        "schedule_versions", ["schedule_id"],
    )
    op.create_index(
        "ix_schedule_jobs_tenant_status",
        "schedule_jobs", ["tenant_id", "status"],
    )
    op.create_index(
        "ix_audit_logs_tenant_created_at",
        "audit_logs", ["tenant_id", "created_at"],
    )
    op.create_index(
        "ix_enrollments_tenant_section",
        "enrollments", ["tenant_id", "section_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_enrollments_tenant_section", table_name="enrollments")
    op.drop_index("ix_audit_logs_tenant_created_at", table_name="audit_logs")
    op.drop_index("ix_schedule_jobs_tenant_status", table_name="schedule_jobs")
    op.drop_index("ix_schedule_versions_schedule_id", table_name="schedule_versions")

    op.drop_table("audit_logs")
    op.drop_table("schedule_jobs")
    op.drop_table("enrollments")
    op.drop_table("sections")
    op.drop_table("schedule_versions")
    op.drop_table("schedules")
    op.drop_table("timeslots")
    op.drop_table("instructors")
    op.drop_table("rooms")
    op.drop_table("courses")
    op.drop_table("users")
    op.drop_table("tenants")
