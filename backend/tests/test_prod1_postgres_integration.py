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
from sqlalchemy import create_engine, inspect, text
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
# P1-1: additive column migration for databases that already exist.
#
# create_all() only ever creates whole tables that are absent; it never alters a
# table that is already there. Without an additive pass a PostgreSQL deployment
# keeps an outdated schema after a model change, and reads of the new columns
# fail at runtime. These tests prove the upgrade path, not a fresh create.
# ---------------------------------------------------------------------------

# The columns ML-2 serving depends on, and the minimum this migration must cover.
# `is_archived` is included deliberately: it is `nullable=False, default=0`, so it
# also proves the value lands as 0 on legacy rows rather than NULL.
_ADDITIVE_COLUMNS = {
    "courses": ["start_date", "is_archived"],
    "grades": ["due_day", "submitted_day"],
}


def _live_columns(engine, table: str) -> set[str]:
    return {c["name"] for c in inspect(engine).get_columns(table)}


def test_postgres_existing_database_receives_additive_columns(postgres_engine):
    """Upgrade an existing PostgreSQL database, not a fresh one.

    Simulates a database provisioned before courses.start_date /
    grades.due_day / grades.submitted_day existed: those columns are dropped
    from the live tables (test setup only — the migration itself never drops
    anything), rows are left in place, and the migration must add the columns
    back without disturbing the rows.
    """
    pg_url = _get_postgres_test_url()
    assert pg_url is not None

    # Start from a fully current schema.
    migrate_schema.run(pg_url)

    Session = sessionmaker(bind=postgres_engine)
    marker = f"UPG{int(datetime.utcnow().timestamp())}"

    session = Session()
    try:
        lecturer = session.query(models.User).filter_by(email="ci-pg-upgrade-lecturer@example.com").first()
        if not lecturer:
            lecturer = models.User(
                name="PG Upgrade Lecturer",
                email="ci-pg-upgrade-lecturer@example.com",
                password_hash="pbkdf2_sha256$29000$fakepghash",
                role="lecturer",
            )
            session.add(lecturer)
            session.flush()

        student = session.query(models.User).filter_by(email="ci-pg-upgrade-student@example.com").first()
        if not student:
            student = models.User(
                name="PG Upgrade Student",
                email="ci-pg-upgrade-student@example.com",
                password_hash="pbkdf2_sha256$29000$fakepghash",
                role="student",
            )
            session.add(student)
            session.flush()

        course = models.Course(name="Upgrade Scenario", code=marker, lecturer_id=lecturer.id)
        session.add(course)
        session.flush()

        grade = models.Grade(
            student_id=student.id,
            course_id=course.id,
            assessment_type=f"TMA-{marker}",
            score=88.5,
        )
        session.add(grade)
        session.commit()
        course_id, grade_id = course.id, grade.id
    finally:
        session.close()

    # --- Simulate the legacy schema (test setup, never migration behaviour) ---
    with postgres_engine.begin() as conn:
        for table, cols in _ADDITIVE_COLUMNS.items():
            for col in cols:
                conn.execute(text(f"ALTER TABLE {table} DROP COLUMN IF EXISTS {col}"))

    for table, cols in _ADDITIVE_COLUMNS.items():
        live = _live_columns(postgres_engine, table)
        for col in cols:
            assert col not in live, f"setup failed: {table}.{col} still present"

    # --- Run the migration against the now-legacy database ---
    migrate_schema.run(pg_url)

    for table, cols in _ADDITIVE_COLUMNS.items():
        live = _live_columns(postgres_engine, table)
        for col in cols:
            assert col in live, f"{table}.{col} was not added by the migration"

    # --- Pre-existing rows survived the upgrade ---
    verify = Session()
    try:
        saved_course = verify.query(models.Course).filter_by(id=course_id).first()
        assert saved_course is not None, "course row lost during upgrade"
        assert saved_course.code == marker
        assert saved_course.start_date is None  # nullable column, no value for a legacy row
        # Non-nullable flag: the DEFAULT must have populated the legacy row, or
        # `filter(is_archived == 0)` would hide every pre-existing course.
        assert saved_course.is_archived == 0, (
            f"legacy row got is_archived={saved_course.is_archived!r}, expected 0"
        )

        saved_grade = verify.query(models.Grade).filter_by(id=grade_id).first()
        assert saved_grade is not None, "grade row lost during upgrade"
        assert saved_grade.score == 88.5
        assert saved_grade.due_day is None
        assert saved_grade.submitted_day is None
    finally:
        verify.close()

    # --- Idempotency: a second run must add nothing and change nothing ---
    assert migrate_schema._sync_missing_columns(pg_url) == [], "second run was not a no-op"

    migrate_schema.run(pg_url)

    for table, cols in _ADDITIVE_COLUMNS.items():
        live = _live_columns(postgres_engine, table)
        for col in cols:
            assert col in live

    final = Session()
    try:
        assert final.query(models.Course).filter_by(id=course_id).first() is not None
        still = final.query(models.Grade).filter_by(id=grade_id).first()
        assert still is not None and still.score == 88.5
        # The upgraded course is still reachable through the live/archived filter
        # the admin listing uses.
        live = (
            final.query(models.Course)
            .filter(models.Course.id == course_id, models.Course.is_archived == 0)
            .first()
        )
        assert live is not None, "upgraded course invisible to the is_archived filter"
    finally:
        final.close()


def test_additive_sync_upgrades_an_existing_sqlite_database(tmp_path):
    """The same additive path on SQLite, so it is covered without a live server.

    Builds a deliberately outdated `courses` table holding a row, then proves
    the sync adds every missing column, preserves the row, and no-ops on re-run.
    """
    import sqlite3

    db_path = tmp_path / "legacy.db"
    url = f"sqlite:///{db_path.as_posix()}"

    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "CREATE TABLE courses ("
            " id INTEGER PRIMARY KEY,"
            " name VARCHAR(200) NOT NULL,"
            " code VARCHAR(20) NOT NULL)"
        )
        conn.execute("INSERT INTO courses (id, name, code) VALUES (1, 'Legacy Course', 'LEG101')")
        conn.commit()
    finally:
        conn.close()

    engine = create_engine(url)
    try:
        assert "start_date" not in _live_columns(engine, "courses")

        added = migrate_schema._sync_missing_columns(url)
        assert "courses.start_date" in added

        live = _live_columns(engine, "courses")
        for expected in ("start_date", "department_id", "semester_id", "is_archived"):
            assert expected in live, f"courses.{expected} was not added"

        with engine.connect() as c:
            row = c.execute(text("SELECT name, code, start_date FROM courses WHERE id = 1")).fetchone()
        assert row is not None, "existing row was lost"
        assert row[0] == "Legacy Course"
        assert row[1] == "LEG101"
        assert row[2] is None

        assert migrate_schema._sync_missing_columns(url) == [], "second run was not a no-op"

        with engine.connect() as c:
            count = c.execute(text("SELECT COUNT(*) FROM courses")).scalar()
        assert count == 1, "row count changed across migration"
    finally:
        engine.dispose()


def test_additive_sync_fills_not_null_flag_columns_on_existing_rows(tmp_path):
    """A non-nullable flag column must land as its default, not as NULL.

    `courses.is_archived` is `Integer, default=0, nullable=False`. If the
    additive pass adds it bare, every pre-existing row holds NULL and
    `filter(Course.is_archived == 0)` matches none of them, so every legacy
    course silently disappears from the admin list. The column being present is
    not enough — its value has to be right.
    """
    import sqlite3

    db_path = tmp_path / "legacy_flags.db"
    url = f"sqlite:///{db_path.as_posix()}"

    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "CREATE TABLE courses ("
            " id INTEGER PRIMARY KEY,"
            " name VARCHAR(200) NOT NULL,"
            " code VARCHAR(20) NOT NULL)"
        )
        conn.execute("INSERT INTO courses (id, name, code) VALUES (1, 'Legacy', 'LEG1')")
        conn.commit()
    finally:
        conn.close()

    engine = create_engine(url)
    try:
        migrate_schema._sync_missing_columns(url)

        with engine.connect() as c:
            archived = c.execute(text("SELECT is_archived FROM courses WHERE id = 1")).scalar()
        assert archived == 0, f"legacy row got is_archived={archived!r}, expected 0"

        # The ORM's own filter must still see the legacy row.
        Session = sessionmaker(bind=engine)
        session = Session()
        try:
            visible = session.query(models.Course).filter(models.Course.is_archived == 0).all()
            assert len(visible) == 1, "legacy course invisible to the is_archived filter"
        finally:
            session.close()

        assert migrate_schema._sync_missing_columns(url) == [], "second run was not a no-op"
    finally:
        engine.dispose()


def test_additive_sync_repairs_preexisting_nulls_in_not_null_columns(tmp_path):
    """Repair a database where the flag column exists but holds NULL.

    This is the state an earlier revision of this migration could leave behind:
    the column was added without a DEFAULT, so legacy rows kept NULL. The sync
    must heal it, must not touch a row that already has a real value, and must
    then be a no-op.
    """
    import sqlite3

    db_path = tmp_path / "null_flags.db"
    url = f"sqlite:///{db_path.as_posix()}"

    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "CREATE TABLE courses ("
            " id INTEGER PRIMARY KEY,"
            " name VARCHAR(200) NOT NULL,"
            " code VARCHAR(20) NOT NULL,"
            " is_archived INTEGER)"
        )
        conn.execute("INSERT INTO courses (id, name, code, is_archived) VALUES (1, 'A', 'A1', NULL)")
        conn.execute("INSERT INTO courses (id, name, code, is_archived) VALUES (2, 'B', 'B1', 1)")
        conn.commit()
    finally:
        conn.close()

    engine = create_engine(url)
    try:
        changes = migrate_schema._sync_missing_columns(url)
        assert "courses.is_archived [backfill]" in changes

        with engine.connect() as c:
            rows = dict(
                c.execute(text("SELECT id, is_archived FROM courses ORDER BY id")).fetchall()
            )
        assert rows[1] == 0, "NULL flag was not repaired"
        assert rows[2] == 1, "an existing real value was overwritten"

        assert migrate_schema._sync_missing_columns(url) == [], "second run was not a no-op"
    finally:
        engine.dispose()


def test_literal_default_rendering_is_dialect_correct():
    """Defaults are rendered by the dialect, never string-interpolated by hand."""
    import models as _models
    from sqlalchemy.dialects import postgresql
    from sqlalchemy.dialects import sqlite as sqlite_dialect

    courses = _models.Base.metadata.tables["courses"]
    enrollments = _models.Base.metadata.tables["enrollments"]
    users = _models.Base.metadata.tables["users"]

    for dialect in (postgresql.dialect(), sqlite_dialect.dialect()):
        # Integer default -> bare numeric literal.
        assert migrate_schema._literal_default_sql(
            courses.columns["is_archived"], dialect
        ) == "0"

        # String default -> quoted by the dialect, not by us.
        rendered = migrate_schema._literal_default_sql(enrollments.columns["status"], dialect)
        assert rendered == "'active'", rendered

        # No default -> no DEFAULT clause invented.
        assert migrate_schema._literal_default_sql(courses.columns["name"], dialect) is None

        # A SQL-function server_default (users.created_at = func.now()) is
        # skipped rather than guessed at.
        assert migrate_schema._literal_default_sql(
            users.columns["created_at"], dialect
        ) is None

        ddl = migrate_schema._add_column_ddl(
            "courses", courses.columns["is_archived"], dialect, dialect.identifier_preparer
        )
        assert "DEFAULT 0" in ddl, ddl


def test_function_defaults_are_backfilled_but_never_put_in_add_column_ddl():
    """`server_default=func.now()` must be honoured by UPDATE, not by DDL.

    SQLite rejects CURRENT_TIMESTAMP — or any expression — as the DEFAULT of an
    added column, so the function default cannot ride along in ADD COLUMN. The
    backfill renderer must still resolve it, otherwise a non-nullable column
    like `revoked_tokens.revoked_at` would be left full of NULLs.
    """
    import models as _models
    from sqlalchemy.dialects import postgresql
    from sqlalchemy.dialects import sqlite as sqlite_dialect

    revoked = _models.Base.metadata.tables["revoked_tokens"]
    revoked_at = revoked.columns["revoked_at"]
    assert revoked_at.nullable is False, "fixture assumption: column is NOT NULL"

    for dialect in (postgresql.dialect(), sqlite_dialect.dialect()):
        ddl = migrate_schema._add_column_ddl(
            "revoked_tokens", revoked_at, dialect, dialect.identifier_preparer
        )
        assert "DEFAULT" not in ddl.upper(), f"function default leaked into DDL: {ddl}"

        backfill = migrate_schema._backfill_default_sql(revoked_at, dialect)
        assert backfill is not None, "function default was not resolvable for backfill"
        assert backfill.upper() in ("NOW()", "CURRENT_TIMESTAMP"), backfill


def test_additive_sync_backfills_a_not_null_function_default(tmp_path):
    """End-to-end: a NULL in a NOT NULL func.now() column gets a real timestamp."""
    import sqlite3

    db_path = tmp_path / "null_ts.db"
    url = f"sqlite:///{db_path.as_posix()}"

    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "CREATE TABLE revoked_tokens ("
            " id INTEGER PRIMARY KEY,"
            " jti VARCHAR(64) NOT NULL,"
            " revoked_at DATETIME)"
        )
        conn.execute("INSERT INTO revoked_tokens (id, jti, revoked_at) VALUES (1, 'j1', NULL)")
        conn.commit()
    finally:
        conn.close()

    engine = create_engine(url)
    try:
        changes = migrate_schema._sync_missing_columns(url)
        assert "revoked_tokens.revoked_at [backfill]" in changes

        with engine.connect() as c:
            value = c.execute(text("SELECT revoked_at FROM revoked_tokens WHERE id = 1")).scalar()
        assert value is not None, "NOT NULL timestamp was left NULL"

        assert migrate_schema._sync_missing_columns(url) == [], "second run was not a no-op"
    finally:
        engine.dispose()


def test_additive_sync_never_emits_destructive_ddl():
    """The DDL renderer only ever produces ADD COLUMN, on either dialect."""
    import models as _models
    from sqlalchemy.dialects import postgresql
    from sqlalchemy.dialects import sqlite as sqlite_dialect

    courses = _models.Base.metadata.tables["courses"]
    start_date = courses.columns["start_date"]

    for dialect in (postgresql.dialect(), sqlite_dialect.dialect()):
        ddl = migrate_schema._add_column_ddl(
            "courses", start_date, dialect, dialect.identifier_preparer
        )
        assert ddl.upper().startswith("ALTER TABLE")
        assert "ADD COLUMN" in ddl.upper()
        for forbidden in ("DROP", "RENAME", "DELETE", "TRUNCATE", "NOT NULL"):
            assert forbidden not in ddl.upper(), f"{forbidden} rendered in: {ddl}"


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
