"""Additive schema migration + backfill for the normalized academic model.

Safe by design:
  * Only CREATE TABLE (new tables) and ALTER TABLE ADD COLUMN — never drops or
    deletes rows.
  * Idempotent: guarded by column/row existence checks, so running it twice is a
    no-op.
  * Row counts of existing tables are preserved (verified by tests/QA).

Run:  python migrate_schema.py            # migrate the configured DATABASE_URL
Always back up backend/edusmart.db first (a *.bak copy) and test on a copy.
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent

# Deterministic human codes for known departments; anything else gets DEPT{n}.
# The stored department NAME always stays the original legacy string so the
# backfill join and idempotency lookup match on re-runs.
_KNOWN_DEPT_CODES = {
    "علوم الحاسوب": "CS",
    "إدارة النظام": "ADMIN",
}


def _columns(cur, table: str) -> set[str]:
    return {row[1] for row in cur.execute(f"PRAGMA table_info({table})")}


def _add_column(cur, table: str, column: str, ddl: str) -> None:
    if column not in _columns(cur, table):
        cur.execute(f"ALTER TABLE {table} ADD COLUMN {ddl}")
        print(f"  + {table}.{column}")


def _create_new_tables(cur) -> None:
    cur.execute(
        """CREATE TABLE IF NOT EXISTS departments (
            id INTEGER PRIMARY KEY,
            department_id VARCHAR(20) UNIQUE NOT NULL,
            name VARCHAR(120) NOT NULL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )"""
    )
    cur.execute(
        """CREATE TABLE IF NOT EXISTS semesters (
            id INTEGER PRIMARY KEY,
            name VARCHAR(60) NOT NULL,
            year INTEGER NOT NULL,
            start_date DATE,
            end_date DATE,
            is_current INTEGER DEFAULT 0,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )"""
    )
    cur.execute(
        """CREATE TABLE IF NOT EXISTS notifications (
            id INTEGER PRIMARY KEY,
            user_id INTEGER NOT NULL,
            title VARCHAR(160),
            message TEXT,
            course_id INTEGER,
            is_read INTEGER DEFAULT 0,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )"""
    )
    cur.execute(
        """CREATE TABLE IF NOT EXISTS interventions (
            id INTEGER PRIMARY KEY,
            student_id INTEGER NOT NULL,
            course_id INTEGER NOT NULL,
            created_by INTEGER NOT NULL,
            intervention_type VARCHAR(50) NOT NULL,
            internal_note TEXT,
            student_message TEXT,
            status VARCHAR(20) NOT NULL DEFAULT 'open',
            opened_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            closed_at DATETIME,
            outcome TEXT,
            frozen_risk_score FLOAT,
            frozen_risk_level VARCHAR(20),
            frozen_cutoff_day INTEGER,
            frozen_features_snapshot TEXT,
            frozen_explanation_snapshot TEXT,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )"""
    )
    cur.execute(
        """CREATE TABLE IF NOT EXISTS revoked_tokens (
            id INTEGER PRIMARY KEY,
            jti VARCHAR(64) UNIQUE NOT NULL,
            user_id INTEGER,
            expires_at DATETIME NOT NULL,
            revoked_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )"""
    )
    print("  new tables ensured: departments, semesters, notifications, interventions, revoked_tokens")


def _add_columns(cur) -> None:
    _add_column(cur, "users", "student_number", "student_number VARCHAR(30)")
    _add_column(cur, "users", "lecturer_number", "lecturer_number VARCHAR(30)")
    _add_column(cur, "users", "department_id", "department_id INTEGER")
    _add_column(cur, "users", "gpa", "gpa FLOAT")
    _add_column(cur, "users", "region", "region VARCHAR(80)")
    _add_column(cur, "users", "highest_education", "highest_education VARCHAR(80)")
    _add_column(cur, "users", "is_active", "is_active INTEGER DEFAULT 1")

    _add_column(cur, "courses", "department_id", "department_id INTEGER")
    _add_column(cur, "courses", "semester_id", "semester_id INTEGER")
    _add_column(cur, "courses", "days_and_times", "days_and_times TEXT")
    _add_column(cur, "courses", "start_date", "start_date DATE")
    _add_column(cur, "courses", "is_archived", "is_archived INTEGER DEFAULT 0")

    _add_column(cur, "grades", "due_day", "due_day INTEGER")
    _add_column(cur, "grades", "submitted_day", "submitted_day INTEGER")

    _add_column(cur, "enrollments", "semester_id", "semester_id INTEGER")
    _add_column(cur, "enrollments", "final_grade", "final_grade FLOAT")

    _add_column(cur, "course_materials", "files_json", "files_json TEXT")

    # quizzes table only exists after the ORM tables are created (first run may skip)
    if cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='quizzes'").fetchone():
        _add_column(cur, "quizzes", "is_test_data", "is_test_data INTEGER DEFAULT 0")


def _ensure_departments(cur) -> dict[str, int]:
    """Create Department rows from distinct legacy strings; return name->id map."""
    names = set()
    if "department" in _columns(cur, "users"):
        for (val,) in cur.execute("SELECT DISTINCT department FROM users WHERE department IS NOT NULL"):
            names.add(val)
    if "department" in _columns(cur, "courses"):
        for (val,) in cur.execute("SELECT DISTINCT department FROM courses WHERE department IS NOT NULL"):
            names.add(val)

    name_to_id: dict[str, int] = {}
    fallback_n = 1
    for name in sorted(names):
        # Idempotent: reuse an existing department with the same (original) name.
        row = cur.execute("SELECT id FROM departments WHERE name = ?", (name,)).fetchone()
        if row:
            name_to_id[name] = row[0]
            continue
        code = _KNOWN_DEPT_CODES.get(name)
        if code is None:
            code = f"DEPT{fallback_n}"
            fallback_n += 1
        # Ensure code uniqueness across whatever already exists.
        while cur.execute("SELECT 1 FROM departments WHERE department_id = ?", (code,)).fetchone():
            code = f"{code}{fallback_n}"
            fallback_n += 1
        cur.execute(
            "INSERT INTO departments (department_id, name) VALUES (?, ?)", (code, name)
        )
        name_to_id[name] = cur.lastrowid
        print(f"  department: {name} -> {code} (id={cur.lastrowid})")
    return name_to_id


def _ensure_semester(cur) -> int:
    """Ensure a single current semester exists; return its id."""
    row = cur.execute("SELECT id FROM semesters ORDER BY is_current DESC, id LIMIT 1").fetchone()
    if row:
        return row[0]
    # Derive from legacy enrollment string like "Fall 2024" when possible.
    legacy = None
    if "semester" in _columns(cur, "enrollments"):
        legacy = cur.execute(
            "SELECT semester FROM enrollments WHERE semester IS NOT NULL LIMIT 1"
        ).fetchone()
    name, year = "Fall", 2024
    if legacy and legacy[0]:
        parts = str(legacy[0]).split()
        if parts:
            name = parts[0]
        for p in parts:
            if p.isdigit():
                year = int(p)
    cur.execute(
        "INSERT INTO semesters (name, year, is_current) VALUES (?, ?, 1)", (name, year)
    )
    print(f"  semester: {name} {year} (id={cur.lastrowid})")
    return cur.lastrowid


def _backfill(cur, dept_map: dict[str, int], semester_id: int) -> None:
    # student_number / lecturer_number (only where empty).
    # Materialize first: reusing `cur` for UPDATEs mid-iteration would clobber
    # the SELECT cursor and skip most rows.
    users = cur.execute("SELECT id, role FROM users").fetchall()
    for uid, role in users:
        if role == "student":
            cur.execute(
                "UPDATE users SET student_number = ? WHERE id = ? AND (student_number IS NULL OR student_number = '')",
                (f"STU{uid:04d}", uid),
            )
        elif role == "lecturer":
            cur.execute(
                "UPDATE users SET lecturer_number = ? WHERE id = ? AND (lecturer_number IS NULL OR lecturer_number = '')",
                (f"LEC{uid:04d}", uid),
            )

    # users.department_id from legacy string
    if "department" in _columns(cur, "users"):
        for name, did in dept_map.items():
            cur.execute(
                "UPDATE users SET department_id = ? WHERE department = ? AND department_id IS NULL",
                (did, name),
            )
    if "department" in _columns(cur, "courses"):
        for name, did in dept_map.items():
            cur.execute(
                "UPDATE courses SET department_id = ? WHERE department = ? AND department_id IS NULL",
                (did, name),
            )

    # courses.semester_id
    cur.execute("UPDATE courses SET semester_id = ? WHERE semester_id IS NULL", (semester_id,))
    # enrollments.semester_id
    cur.execute("UPDATE enrollments SET semester_id = ? WHERE semester_id IS NULL", (semester_id,))

    # Soft-delete flags default to "live" for all existing rows.
    cur.execute("UPDATE users SET is_active = 1 WHERE is_active IS NULL")
    cur.execute("UPDATE courses SET is_archived = 0 WHERE is_archived IS NULL")

    # enrollments.final_grade from a 'Final' grade when present (best-effort)
    cur.execute(
        """
        UPDATE enrollments
           SET final_grade = (
               SELECT g.score FROM grades g
                WHERE g.student_id = enrollments.student_id
                  AND g.course_id = enrollments.course_id
                  AND LOWER(g.assessment_type) = 'final'
                LIMIT 1
           )
         WHERE final_grade IS NULL
        """
    )
    print("  backfill complete (student/lecturer numbers, dept links, semester, final grades)")


def _create_orm_tables(url: str) -> None:
    """Create any table declared in models.py that does not exist yet.

    Dialect-agnostic: `create_all` issues the right DDL for SQLite or Postgres
    and never touches a table that already exists, so this is safe to re-run.
    """
    from sqlalchemy import create_engine

    sys.path.insert(0, str(BASE_DIR))
    import models  # noqa: F401  (registers every table on Base.metadata)

    engine = create_engine(url)
    try:
        models.Base.metadata.create_all(bind=engine)
    finally:
        engine.dispose()


def _literal_default_sql(col, dialect):
    """Return this column's default as a dialect-rendered SQL literal, or None.

    Rendering goes through SQLAlchemy's own literal compiler with the column's
    type attached, so quoting and boolean/numeric spelling are the dialect's
    problem, not ours — no hand-built string interpolation of values into DDL.
    """
    from sqlalchemy import literal

    value = None

    server_default = col.server_default
    if server_default is not None:
        arg = getattr(server_default, "arg", None)
        if isinstance(arg, str):
            # Already SQL text (e.g. "0"); the legacy path emitted it verbatim.
            return arg
        return None

    default = col.default
    if default is not None and not getattr(default, "is_callable", False):
        value = getattr(default, "arg", None)

    if not isinstance(value, (int, float, str, bool)):
        return None

    return literal(value, type_=col.type).compile(
        dialect=dialect, compile_kwargs={"literal_binds": True}
    ).string


def _backfill_default_sql(col, dialect):
    """Return SQL usable in `UPDATE ... SET col = <this>`, or None.

    Wider than `_literal_default_sql` on purpose. A DEFAULT clause inside ADD
    COLUMN has to be a constant — SQLite flatly rejects CURRENT_TIMESTAMP or any
    expression there — but an UPDATE has no such restriction. So a function
    server_default (`server_default=func.now()`, used by every `created_at` and
    by the non-nullable `sessions.opened_at` / `token_revocations.revoked_at`)
    can still be honoured here even though it cannot ride along in the DDL.
    """
    literal_default = _literal_default_sql(col, dialect)
    if literal_default is not None:
        return literal_default

    server_default = col.server_default
    arg = getattr(server_default, "arg", None) if server_default is not None else None
    if arg is None or isinstance(arg, str):
        return None

    try:
        return str(
            arg.compile(dialect=dialect, compile_kwargs={"literal_binds": True})
        )
    except Exception:
        # An expression this dialect cannot render as standalone SQL; leaving the
        # column NULL is the non-destructive outcome.
        return None


def _add_column_ddl(table_name: str, col, dialect, preparer) -> str:
    """Render `ALTER TABLE ... ADD COLUMN` for one column, dialect-correctly.

    The column type is compiled by the dialect itself, so SQLite gets SQLite
    types and PostgreSQL gets PostgreSQL types without any hand-written mapping.

    Deliberately conservative in two ways:

      * **NOT NULL is never emitted.** Adding a non-nullable column to a table
        that already holds rows fails on both SQLite and PostgreSQL unless every
        existing row can be given a value. Leaving it nullable is the
        non-destructive choice, and it is what the legacy SQLite path already
        did.
      * **FOREIGN KEY clauses are omitted**, matching the existing SQLite path
        (`_add_columns` adds a bare `department_id INTEGER`). SQLite cannot add
        a column carrying a REFERENCES clause to a populated table at all.

    A DEFAULT clause *is* carried over when the model declares a plain scalar
    one, because it is what keeps existing rows meaningful. Both dialects
    backfill every existing row with the default as part of ADD COLUMN, so
    `is_archived INTEGER DEFAULT 0` lands as 0 on legacy rows rather than NULL —
    the same end state the legacy SQLite path produced via `DEFAULT 0` plus an
    `UPDATE ... WHERE is_archived IS NULL`. Without it a column the model calls
    `nullable=False` would sit full of NULLs and `filter(is_archived == 0)`
    would silently hide every pre-existing row.

    Two default sources count as scalar: a `server_default` whose `arg` is a
    literal SQL string, and a Python-side `default` holding a constant. A
    SQL-function default (`server_default=func.now()`) is *not* emitted here,
    because SQLite rejects CURRENT_TIMESTAMP — or any expression — as the
    DEFAULT of an added column. Those columns are handled by the backfill pass
    in `_sync_missing_columns` instead, where an UPDATE carries no such
    restriction; see `_backfill_default_sql`.
    """
    parts = [preparer.quote(col.name), col.type.compile(dialect=dialect)]

    literal_default = _literal_default_sql(col, dialect)
    if literal_default is not None:
        parts.append(f"DEFAULT {literal_default}")

    return f"ALTER TABLE {preparer.quote(table_name)} ADD COLUMN {' '.join(parts)}"


def _sync_missing_columns(url: str) -> list[str]:
    """Add any column declared in models.py that an existing table is missing.

    This is the additive path for databases that already exist. `create_all`
    only ever creates whole tables that are absent — it never alters a table
    that is already there — so without this step a PostgreSQL deployment would
    silently keep an outdated schema after a model change, and reads of the new
    columns would fail at runtime.

    Dialect-agnostic by construction: the live schema is read through
    SQLAlchemy's Inspector and the DDL is compiled by the target dialect. Only
    ADD COLUMN is ever issued — nothing is dropped, renamed or rewritten — so
    the pass is safe to run repeatedly and preserves every existing row.

    A second pass then repairs NULLs in columns the model declares
    `nullable=False` but that carry a resolvable default. It covers two cases:
    a column added by an *earlier* revision of this migration without a DEFAULT
    (which would leave `filter(is_archived == 0)` matching none of the legacy
    rows), and a column whose default is a SQL function that ADD COLUMN cannot
    legally carry on SQLite. It only ever writes over NULL, so no real value is
    overwritten, and it reports nothing when it changes nothing.

    Returns the list of changes applied — `table.column` for an added column and
    `table.column [backfill]` for a NULL repair. Empty means the schema was
    already current, which makes the re-run no-op assertable.
    """
    from sqlalchemy import create_engine, inspect, text

    sys.path.insert(0, str(BASE_DIR))
    import models  # noqa: F401  (registers every table on Base.metadata)

    engine = create_engine(url)
    added: list[str] = []
    try:
        inspector = inspect(engine)
        live_tables = set(inspector.get_table_names())
        preparer = engine.dialect.identifier_preparer

        for table in models.Base.metadata.sorted_tables:
            if table.name not in live_tables:
                # Absent entirely: create_all already built it with every column.
                continue

            live_columns = {c["name"]: c for c in inspector.get_columns(table.name)}
            for col in table.columns:
                if col.name in live_columns or col.primary_key:
                    continue

                statement = _add_column_ddl(table.name, col, engine.dialect, preparer)
                try:
                    with engine.begin() as conn:
                        conn.execute(text(statement))
                except Exception as exc:
                    raise RuntimeError(
                        f"Failed to add missing column {table.name}.{col.name}: "
                        f"{type(exc).__name__}"
                    ) from exc

                added.append(f"{table.name}.{col.name}")
                print(f"  + {table.name}.{col.name}")

            for col in table.columns:
                if col.nullable or col.primary_key:
                    continue

                live = live_columns.get(col.name)
                if live is not None and live.get("nullable") is False:
                    # The database itself forbids NULL here, so there is
                    # provably nothing to repair; skip the scan.
                    continue

                literal_default = _backfill_default_sql(col, engine.dialect)
                if literal_default is None:
                    continue

                quoted = f"{preparer.quote(table.name)}.{preparer.quote(col.name)}"
                with engine.begin() as conn:
                    result = conn.execute(
                        text(
                            f"UPDATE {preparer.quote(table.name)} "
                            f"SET {preparer.quote(col.name)} = {literal_default} "
                            f"WHERE {preparer.quote(col.name)} IS NULL"
                        )
                    )
                    repaired = result.rowcount or 0

                if repaired:
                    added.append(f"{table.name}.{col.name} [backfill]")
                    print(f"  ~ {quoted} backfilled {repaired} NULL row(s)")
    finally:
        engine.dispose()

    return added


def _sqlite_path_from_url(url: str):
    """Return the file path for a SQLite URL, or None for any other dialect."""
    if not url.startswith("sqlite"):
        return None
    tail = url.split("///", 1)[-1] if "///" in url else ""
    if not tail or tail == ":memory:":
        return None
    return Path(tail)


def migrate(db_path: Path) -> None:
    """Apply the legacy SQLite migration to an existing local database.

    This is the pre-existing-database path: additive ALTER TABLE plus backfills
    for rows that predate the newer columns. It requires the base tables to
    already exist, which is why `run()` creates them first.
    """
    print(f"Migrating: {db_path}")
    conn = sqlite3.connect(str(db_path))
    try:
        cur = conn.cursor()
        _create_new_tables(cur)
        _add_columns(cur)
        dept_map = _ensure_departments(cur)
        semester_id = _ensure_semester(cur)
        _backfill(cur, dept_map, semester_id)
        conn.commit()
        print("Migration committed successfully.")
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def run(url: str) -> None:
    """Bring any target database up to date, fresh or existing.

    Ordering matters: the ORM tables are created FIRST. The legacy step below
    runs `ALTER TABLE users ADD COLUMN ...`, which fails with "no such table:
    users" on an empty database — exactly the state a new deployment starts in.

    The legacy SQLite step still runs first on a SQLite target: it owns the
    backfills (department links, student/lecturer numbers, final grades) and the
    column defaults that the generic pass below deliberately does not guess at.

    `_sync_missing_columns` then runs for every dialect as the additive
    catch-all. On SQLite it finds nothing left to do after the legacy step; on
    PostgreSQL it is the only thing that can add a column to a table that
    already exists, since `create_all` creates whole tables and never alters
    one.
    """
    _create_orm_tables(url)
    print("ORM tables ensured.")

    sqlite_path = _sqlite_path_from_url(url)
    if sqlite_path is not None:
        migrate(sqlite_path)
    else:
        print("Non-SQLite target: schema created; legacy SQLite backfill skipped.")

    added = _sync_missing_columns(url)
    if added:
        print(f"Additive column sync added {len(added)}: {', '.join(added)}")
    else:
        print("Additive column sync: schema already current.")


if __name__ == "__main__":
    if len(sys.argv) > 1:
        target_url = f"sqlite:///{sys.argv[1]}"
    else:
        from config import DATABASE_URL as _configured

        target_url = _configured
    run(target_url)
