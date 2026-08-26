# backend/tests/test_prod1_postgres_integration.py
"""
PROD-1 PostgreSQL Live Integration Test Suite:
- Runs only when a live PostgreSQL database is provided (via POSTGRES_TEST_URL or PostgreSQL DATABASE_URL).
- In local development without Postgres: skips cleanly reporting POSTGRES_RUNTIME: NOT EXECUTED.
- In CI with the PostgreSQL service container: executes full schema creation, double migration,
  and row persistence verification for interventions and revoked_tokens.
"""
import os
from datetime import datetime, timedelta
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

import models
import migrate_schema
from database import _normalize_url, _engine_kwargs


def _get_postgres_test_url() -> str | None:
    """Return the configured PostgreSQL test URL, or None if SQLite/unset."""
    for key in ("POSTGRES_TEST_URL", "DATABASE_URL"):
        val = os.getenv(key, "").strip()
        if val.startswith("postgres://") or val.startswith("postgresql://"):
            return _normalize_url(val)
    return None


@pytest.fixture(scope="module")
def postgres_engine():
    pg_url = _get_postgres_test_url()
    if not pg_url:
        pytest.skip("POSTGRES_RUNTIME: NOT EXECUTED (No PostgreSQL database available. Set POSTGRES_TEST_URL to execute.)")

    try:
        engine = create_engine(pg_url, **_engine_kwargs(pg_url))
        with engine.connect() as conn:
            pass
        return engine
    except Exception as e:
        pytest.skip(f"POSTGRES_RUNTIME: NOT EXECUTED (Connection to {pg_url} failed: {type(e).__name__})")


def test_postgres_runtime_migration_and_row_durability(postgres_engine):
    """Verify schema creation, double migration idempotency, and row durability across sessions."""
    pg_url = _get_postgres_test_url()
    assert pg_url is not None

    # 1. Run migration against PostgreSQL
    migrate_schema.run(pg_url)

    Session = sessionmaker(bind=postgres_engine)
    session = Session()

    unique_jti = f"ci-revoked-jti-{int(datetime.utcnow().timestamp())}"
    now = datetime.utcnow()
    exp = now + timedelta(hours=1)

    try:
        # Create base student, course, lecturer if needed for foreign keys
        lecturer = session.query(models.User).filter_by(email="ci-pg-lecturer@example.com").first()
        if not lecturer:
            lecturer = models.User(
                name="PG CI Lecturer",
                email="ci-pg-lecturer@example.com",
                password_hash="pbkdf2_sha256$29000$fakepghash",
                role="lecturer"
            )
            session.add(lecturer)
            session.flush()

        student = session.query(models.User).filter_by(email="ci-pg-student@example.com").first()
        if not student:
            student = models.User(
                name="PG CI Student",
                email="ci-pg-student@example.com",
                password_hash="pbkdf2_sha256$29000$fakepghash",
                role="student"
            )
            session.add(student)
            session.flush()

        course = session.query(models.Course).filter_by(code="PG_CI_101").first()
        if not course:
            course = models.Course(
                name="PostgreSQL CI Integration",
                code="PG_CI_101",
                lecturer_id=lecturer.id
            )
            session.add(course)
            session.flush()

        # 2. Add an intervention and a revoked token
        intervention = models.Intervention(
            student_id=student.id,
            course_id=course.id,
            created_by=lecturer.id,
            intervention_type="academic_support",
            internal_note="CI PostgreSQL Persistence Note",
            student_message="CI PostgreSQL Student Message",
            status="open",
            frozen_risk_score=0.75,
            frozen_risk_level="High",
            frozen_cutoff_day=28,
        )
        session.add(intervention)

        revoked = models.RevokedToken(
            jti=unique_jti,
            user_id=student.id,
            expires_at=exp,
            revoked_at=now,
        )
        session.add(revoked)
        session.commit()
        intervention_id = intervention.id
    finally:
        session.close()

    # 3. Fresh DB session verification
    new_session = Session()
    try:
        saved_intervention = new_session.query(models.Intervention).filter_by(id=intervention_id).first()
        assert saved_intervention is not None
        assert saved_intervention.internal_note == "CI PostgreSQL Persistence Note"
        assert saved_intervention.status == "open"
        assert saved_intervention.frozen_risk_score == 0.75

        saved_token = new_session.query(models.RevokedToken).filter_by(jti=unique_jti).first()
        assert saved_token is not None
        assert saved_token.jti == unique_jti
    finally:
        new_session.close()

    # 4. Run migration a second time (must be completely idempotent and preserve rows)
    migrate_schema.run(pg_url)

    # 5. Verify rows survive the second migration
    post_migration_session = Session()
    try:
        survived_intervention = post_migration_session.query(models.Intervention).filter_by(id=intervention_id).first()
        assert survived_intervention is not None
        assert survived_intervention.internal_note == "CI PostgreSQL Persistence Note"

        survived_token = post_migration_session.query(models.RevokedToken).filter_by(jti=unique_jti).first()
        assert survived_token is not None
        assert survived_token.jti == unique_jti
    finally:
        post_migration_session.close()
