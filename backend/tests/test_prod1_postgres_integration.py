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
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import models
import migrate_schema
from database import _normalize_url, _engine_kwargs


# Recognised PostgreSQL URL schemes.
#
# The driver-qualified form ("postgresql+psycopg://") matters: it is what the CI
# job supplies and what database._normalize_url() produces. Matching only the
# bare "postgres://" / "postgresql://" prefixes silently missed it, so the
# fixture below resolved no URL and skipped on every CI run.
_POSTGRES_SCHEME_PREFIXES = (
    "postgres://",
    "postgresql://",
    "postgres+",
    "postgresql+",
)

_TRUTHY = {"1", "true", "yes", "on"}


def _is_postgres_url(value: str) -> bool:
    """Whether `value` names a PostgreSQL database, driver-qualified or not."""
    return value.startswith(_POSTGRES_SCHEME_PREFIXES)


def _get_postgres_test_url() -> str | None:
    """Return the configured PostgreSQL test URL, or None if SQLite/unset."""
    for key in ("POSTGRES_TEST_URL", "DATABASE_URL"):
        val = os.getenv(key, "").strip()
        if _is_postgres_url(val):
            return _normalize_url(val)
    return None


def _postgres_is_required() -> bool:
    """Whether an unavailable database must fail the run rather than skip it.

    CI sets POSTGRES_REQUIRED=1 on the PostgreSQL job. Without it a missing URL
    or a refused connection turned into a skip, and `pytest` exits 0 on a run
    where every test skipped — so the job reported green having asserted
    nothing. Local runs leave the flag unset and still skip cleanly.
    """
    return os.getenv("POSTGRES_REQUIRED", "").strip().lower() in _TRUTHY


def _unavailable(reason: str, required: bool) -> tuple[str, str]:
    """Decide what an unavailable database means. Returns (action, message).

    Kept pure and separate from pytest so the policy itself is unit-testable
    without a live database — see test_postgres_requirement_policy below.
    """
    if required:
        return (
            "fail",
            f"POSTGRES_REQUIRED=1 but the PostgreSQL runtime did not execute: {reason}. "
            "This job exists to prove live PostgreSQL behaviour; skipping it is not a pass.",
        )
    return ("skip", f"POSTGRES_RUNTIME: NOT EXECUTED ({reason})")


def _apply_unavailable(decision: tuple[str, str]) -> None:
    """Turn an `_unavailable` decision into the matching pytest outcome."""
    action, message = decision
    if action == "fail":
        pytest.fail(message, pytrace=False)
    pytest.skip(message)


@pytest.fixture(scope="module")
def postgres_engine():
    required = _postgres_is_required()
    pg_url = _get_postgres_test_url()

    if not pg_url:
        _apply_unavailable(
            _unavailable(
                "no PostgreSQL URL configured (set POSTGRES_TEST_URL to a "
                "postgres://, postgresql:// or postgresql+psycopg:// URL)",
                required,
            )
        )

    try:
        engine = create_engine(pg_url, **_engine_kwargs(pg_url))
        with engine.connect():
            pass
        return engine
    except Exception as e:
        # The URL carries a password, so it is described by dialect only.
        _apply_unavailable(
            _unavailable(f"connection failed: {type(e).__name__}", required)
        )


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


# ---------------------------------------------------------------------------
# Guard tests for the requirement policy itself.
#
# These need no database, so they run on every job (SQLite matrix included).
# They exist because the failure being guarded against is silent: a PostgreSQL
# job that skips still exits 0, so nothing else in the suite would notice the
# protection being removed or the scheme detection regressing.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "postgres://u:p@h:5432/db",
        "postgresql://u:p@h:5432/db",
        # The form the CI job actually sets, and the one the original prefix
        # check missed — which made every CI run skip.
        "postgresql+psycopg://postgres:pw@localhost:5432/edusmart_ci",
    ],
)
def test_postgres_url_schemes_are_detected(monkeypatch, url):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("POSTGRES_TEST_URL", url)
    assert _get_postgres_test_url() is not None, f"scheme not recognised: {url}"


@pytest.mark.parametrize(
    "url",
    ["sqlite:///./edusmart.db", "sqlite:////tmp/edusmart.db", ""],
)
def test_non_postgres_urls_are_not_detected(monkeypatch, url):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("POSTGRES_TEST_URL", url)
    assert _get_postgres_test_url() is None


@pytest.mark.parametrize(
    "value,expected",
    [("1", True), ("true", True), ("TRUE", True), ("yes", True), ("on", True),
     ("0", False), ("false", False), ("", False)],
)
def test_postgres_required_flag_parsing(monkeypatch, value, expected):
    monkeypatch.setenv("POSTGRES_REQUIRED", value)
    assert _postgres_is_required() is expected


def test_postgres_required_flag_absent_defaults_to_optional(monkeypatch):
    monkeypatch.delenv("POSTGRES_REQUIRED", raising=False)
    assert _postgres_is_required() is False


def test_postgres_requirement_policy():
    """Unavailable PostgreSQL skips locally but fails when required."""
    assert _unavailable("connection failed: OperationalError", required=False)[0] == "skip"
    assert _unavailable("connection failed: OperationalError", required=True)[0] == "fail"
    assert _unavailable("no PostgreSQL URL configured", required=False)[0] == "skip"
    assert _unavailable("no PostgreSQL URL configured", required=True)[0] == "fail"


def test_unavailable_message_never_leaks_the_connection_url():
    """The URL carries a password; failure text must describe the cause only."""
    secret = "postgresql+psycopg://postgres:supersecretpw@localhost:5432/db"
    for required in (True, False):
        _, message = _unavailable("connection failed: OperationalError", required)
        assert secret not in message
        assert "supersecretpw" not in message
