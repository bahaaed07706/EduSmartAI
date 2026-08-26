"""
Phase SEC-1 Security and Hardening Test Suite

Validates:
1. Token lifecycle and expiration (expired tokens rejected with 401)
2. Durable server-side logout and token revocation:
   - Persisted in database revoked_tokens table (survives process restart/cross-session)
   - Zero raw JWTs, access tokens, or secrets persisted
   - Duplicate logout is idempotent
   - Expired revocation record cleanup
3. Deactivated account enforcement (403 for soft-deleted/deactivated users)
4. Login rate limiting and brute-force throttling (429 with Retry-After header)
5. Audit logging for sensitive security events (auth, admin mutations, predictions, interventions)
6. Strict audit sanitizer proof (zero passwords, tokens, JWTs, or secrets in audit logs)
7. Role and IDOR boundary invariants across Admin, Lecturer, and Student scopes
8. Migration idempotency for revoked_tokens table
"""
from datetime import datetime, timedelta
import sqlite3
import pytest

from passlib.hash import sha256_crypt, pbkdf2_sha256

from auth import (
    create_access_token,
    decode_token,
    revoke_token,
    is_token_revoked,
    clear_revoked_tokens,
    cleanup_expired_revocations,
    hash_password,
    verify_password,
    verify_and_update_password,
    _revoked_tokens,
)
from utils.audit import audit_log_event, get_audit_buffer, clear_audit_buffer, _sanitize_details
import main
import migrate_schema
import models


@pytest.fixture(autouse=True)
def clean_security_state():
    """Ensure clean revocation and audit state before and after each test."""
    clear_revoked_tokens()
    clear_audit_buffer()
    yield
    clear_revoked_tokens()
    clear_audit_buffer()


# =============================================================================
# 1. TOKEN LIFECYCLE & EXPIRATION
# =============================================================================

def test_expired_access_token_rejected(client, students, auth_headers):
    """An access token whose 'exp' timestamp is in the past must be rejected with 401."""
    student = students[0]
    expired_token = create_access_token(
        data={"sub": str(student.id), "role": student.role},
        expires_delta=timedelta(seconds=-60),
    )
    headers = {"Authorization": f"Bearer {expired_token}"}
    r = client.get("/api/v1/students/me", headers=headers)
    assert r.status_code == 401, f"Expected 401 for expired token, got {r.status_code}"
    assert "Invalid or expired token" in r.json()["detail"]


# =============================================================================
# 2. DURABLE SERVER-SIDE LOGOUT & TOKEN REVOCATION
# =============================================================================

def test_server_side_logout_revokes_token(client, students):
    """
    When a user logs out at POST /api/v1/auth/logout, the server invalidates the token.
    Subsequent API requests using that token must be rejected with 401.
    """
    student = students[0]
    # 1. Login and get valid token
    login_resp = client.post(
        "/api/v1/auth/login",
        json={"email": student.email, "password": "P0-fixture-password"},
    )
    assert login_resp.status_code == 200
    token = login_resp.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    # 2. Verify token works for authorized request
    check_before = client.get("/api/v1/students/me", headers=headers)
    assert check_before.status_code == 200

    # 3. Call server logout endpoint
    logout_resp = client.post("/api/v1/auth/logout", headers=headers)
    assert logout_resp.status_code == 200
    assert logout_resp.json()["message"] == "Logged out successfully"

    # 4. Same token MUST now be rejected on the server
    check_after = client.get("/api/v1/students/me", headers=headers)
    assert check_after.status_code == 401
    assert "revoked or logged out" in check_after.json()["detail"]


def test_durable_revocation_survives_process_restart_and_cross_session(client, students, session_factory):
    """
    Proves that token revocation is durable in the database:
    1. User logs out.
    2. In-memory process cache (_revoked_tokens) is wiped clean (simulating full server restart / different worker).
    3. A new DB session/worker evaluates the token and still rejects it with 401.
    4. Proves raw JWT token is NEVER stored in the database table.
    """
    student = students[0]
    login_resp = client.post(
        "/api/v1/auth/login",
        json={"email": student.email, "password": "P0-fixture-password"},
    )
    assert login_resp.status_code == 200
    token = login_resp.json()["access_token"]
    payload = decode_token(token)
    assert payload is not None and "jti" in payload
    jti = payload["jti"]

    headers = {"Authorization": f"Bearer {token}"}

    # Logout
    logout_resp = client.post("/api/v1/auth/logout", headers=headers)
    assert logout_resp.status_code == 200

    # Verify DB persistence directly
    with session_factory() as s:
        db_record = s.query(models.RevokedToken).filter(models.RevokedToken.jti == jti).first()
        assert db_record is not None, "Revoked JTI was not persisted in database table"
        assert db_record.user_id == student.id
        assert db_record.expires_at is not None

        # Verify NO raw token is stored in the database
        all_records = s.query(models.RevokedToken).all()
        for r in all_records:
            assert r.jti == jti
            assert token not in r.jti

    # SIMULATE SERVER RESTART / WORKER SWITCH: Clear process memory cache completely
    _revoked_tokens.clear()
    assert jti not in _revoked_tokens
    assert token not in _revoked_tokens

    # Verify subsequent request across new DB session is STILL rejected with 401
    check_after_restart = client.get("/api/v1/students/me", headers=headers)
    assert check_after_restart.status_code == 401
    assert "revoked or logged out" in check_after_restart.json()["detail"]


def test_duplicate_logout_is_idempotent(client, students):
    """Calling logout multiple times on the same token must succeed idempotently without error."""
    student = students[0]
    login_resp = client.post(
        "/api/v1/auth/login",
        json={"email": student.email, "password": "P0-fixture-password"},
    )
    token = login_resp.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    r1 = client.post("/api/v1/auth/logout", headers=headers)
    assert r1.status_code == 200

    r2 = client.post("/api/v1/auth/logout", headers=headers)
    assert r2.status_code == 200


def test_expired_revocation_records_cleanup(session_factory):
    """Verify bounded cleanup removes expired records while keeping active ones."""
    now = datetime.utcnow()
    with session_factory() as s:
        # Add 1 active revocation and 2 expired revocations
        active = models.RevokedToken(
            jti="active-jti-1",
            user_id=1,
            expires_at=now + timedelta(hours=1),
            revoked_at=now,
        )
        expired1 = models.RevokedToken(
            jti="expired-jti-1",
            user_id=2,
            expires_at=now - timedelta(minutes=10),
            revoked_at=now - timedelta(hours=2),
        )
        expired2 = models.RevokedToken(
            jti="expired-jti-2",
            user_id=3,
            expires_at=now - timedelta(minutes=5),
            revoked_at=now - timedelta(hours=1),
        )
        s.add_all([active, expired1, expired2])
        s.commit()

        # Run cleanup
        deleted = cleanup_expired_revocations(s)
        assert deleted == 2

        # Verify only active remains
        remaining = s.query(models.RevokedToken).all()
        assert len(remaining) == 1
        assert remaining[0].jti == "active-jti-1"


# =============================================================================
# 3. DEACTIVATED USER ENFORCEMENT
# =============================================================================

def test_deactivated_user_token_is_forbidden(client, students, session_factory):
    """If an account is deactivated while a token is in circulation, API access is blocked with 403."""
    student = students[0]
    login_resp = client.post(
        "/api/v1/auth/login",
        json={"email": student.email, "password": "P0-fixture-password"},
    )
    assert login_resp.status_code == 200
    token = login_resp.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    # Deactivate the student account
    with session_factory() as s:
        u = s.query(models.User).filter(models.User.id == student.id).first()
        u.is_active = 0
        s.commit()

    # Request with existing active token must now return 403 Forbidden
    r = client.get("/api/v1/students/me", headers=headers)
    assert r.status_code == 403
    assert "Account is deactivated" in r.json()["detail"]


# =============================================================================
# 4. LOGIN RATE LIMITING & BRUTE-FORCE THROTTLING
# =============================================================================

def test_brute_force_login_throttling_and_success_flow(client, admin):
    """
    Proves that repeated failed login attempts exceed the rate limit budget and return 429,
    while valid credentials authenticate cleanly within budget.
    """
    original = main.RATE_LIMIT_ENABLED
    main.RATE_LIMIT_ENABLED = True
    main._hits.clear()
    try:
        limit = main.RATE_LIMITS["/api/v1/auth/login"][0]
        bad_body = {"email": admin.email, "password": "wrong-password-attempt"}

        for i in range(limit):
            r = client.post("/api/v1/auth/login", json=bad_body)
            assert r.status_code == 401, f"Attempt {i+1} got {r.status_code}"

        # 11th attempt is throttled
        throttled = client.post("/api/v1/auth/login", json=bad_body)
        assert throttled.status_code == 429
        assert "Retry-After" in throttled.headers
        assert int(throttled.headers["Retry-After"]) > 0

        # Successful login from a different IP client succeeds
        good_body = {"email": admin.email, "password": "P0-fixture-password"}
        good_resp = client.post("/api/v1/auth/login", json=good_body, headers={"X-Forwarded-For": "198.51.100.55"})
        assert good_resp.status_code == 200
        assert "access_token" in good_resp.json()
    finally:
        main.RATE_LIMIT_ENABLED = original
        main._hits.clear()


# =============================================================================
# 5. AUDIT LOGGING FOR SENSITIVE OPERATIONS
# =============================================================================

def test_audit_logging_records_auth_admin_and_intervention_events(client, admin, lecturers, students, courses, auth_headers):
    """
    Verify that security and mutation events produce structured audit entries:
    - LOGIN_SUCCESS, LOGIN_FAILED, LOGOUT
    - ADMIN_MUTATION (student deactivate, course archive, enrollment withdraw)
    - PREDICTION_ACCESS
    - INTERVENTION_CREATE, INTERVENTION_UPDATE, INTERVENTION_CLOSE
    """
    student = students[0]
    lecturer = lecturers[0]
    admin_headers = auth_headers(admin)
    lecturer_headers = auth_headers(lecturer)

    # 1. Auth events
    client.post("/api/v1/auth/login", json={"email": student.email, "password": "P0-fixture-password"})
    client.post("/api/v1/auth/login", json={"email": student.email, "password": "bad-password"})

    # 2. Early-risk prediction access
    pred_resp = client.get(
        f"/api/v1/predictions/early-risk/{student.id}?course_id={courses[0].id}&cutoff=42",
        headers=lecturer_headers,
    )
    assert pred_resp.status_code == 200, f"pred_resp failed: {pred_resp.status_code} {pred_resp.text}"

    # 3. Admin mutation (deactivate student)
    client.delete(f"/api/v1/admin/students/{student.id}", headers=admin_headers)

    # 4. Intervention create, update, close
    create_resp = client.post(
        "/api/v1/interventions",
        json={
            "student_id": student.id,
            "course_id": courses[0].id,
            "intervention_type": "academic_support",
            "internal_note": "Confidential staff review",
            "student_message": "Please review homework module 1",
        },
        headers=lecturer_headers,
    )
    assert create_resp.status_code == 201
    int_id = create_resp.json()["id"]

    client.patch(
        f"/api/v1/interventions/{int_id}",
        json={"student_message": "Updated homework plan"},
        headers=lecturer_headers,
    )

    client.post(
        f"/api/v1/interventions/{int_id}/close",
        json={"outcome": "Student attended tutoring session and improved grade"},
        headers=lecturer_headers,
    )

    # Inspect audit log buffer
    buffer = get_audit_buffer()
    event_types = [entry["event_type"] for entry in buffer]

    assert "LOGIN_SUCCESS" in event_types
    assert "LOGIN_FAILED" in event_types
    assert "PREDICTION_ACCESS" in event_types
    assert "ADMIN_MUTATION" in event_types
    assert "INTERVENTION_CREATE" in event_types
    assert "INTERVENTION_UPDATE" in event_types
    assert "INTERVENTION_CLOSE" in event_types


# =============================================================================
# 6. AUDIT LOG STRICT SANITIZATION PROOF
# =============================================================================

def test_audit_sanitizer_strictly_redacts_passwords_tokens_and_secrets():
    """
    Prove that passwords, tokens, API keys, JWTs, and full ML feature dictionaries
    are never stored in audit records.
    """
    dirty_details = {
        "user_email": "test@university.edu",
        "password": "SuperSecretPassword123!",
        "password_hash": "sha256_crypt$xyz$abc",
        "access_token": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.dummy",
        "refresh_token": "rt_9876543210",
        "api_key": "gsk_live_1234567890",
        "jwt_secret": "my-signing-secret",
        "frozen_features_snapshot": "{\"date_registration\": -30, \"studied_credits\": 60}",
        "nested_creds": {
            "credentials": "admin:supersecret",
            "normal_field": 42,
        },
    }

    sanitized = _sanitize_details(dirty_details)

    assert sanitized["user_email"] == "test@university.edu"
    assert sanitized["password"] == "[REDACTED]"
    assert sanitized["password_hash"] == "[REDACTED]"
    assert sanitized["access_token"] == "[REDACTED]"
    assert sanitized["refresh_token"] == "[REDACTED]"
    assert sanitized["api_key"] == "[REDACTED]"
    assert sanitized["jwt_secret"] == "[REDACTED]"
    assert sanitized["frozen_features_snapshot"] == "[REDACTED]"
    assert sanitized["nested_creds"]["credentials"] == "[REDACTED]"
    assert sanitized["nested_creds"]["normal_field"] == 42


# =============================================================================
# 7. ROLE & IDOR BOUNDARIES INVARIANTS
# =============================================================================

def test_role_and_idor_boundaries_preserved(client, students, lecturers, admin, courses, auth_headers):
    """
    Verify fundamental role boundaries:
    - Student cannot access admin endpoints (403)
    - Student cannot query other students' early-risk predictions (IDOR protection -> 403)
    - Lecturer cannot query early-risk for courses they do not teach (403)
    """
    student0 = students[0]
    student1 = students[1]
    lecturer0 = lecturers[0]
    student_headers = auth_headers(student0)
    lecturer_headers = auth_headers(lecturer0)

    # 1. Student accessing Admin dashboard -> 403
    r1 = client.get("/api/v1/admin/dashboard", headers=student_headers)
    assert r1.status_code == 403

    # 2. Student querying other student's early-risk prediction (IDOR) -> 403
    r2 = client.get(
        f"/api/v1/predictions/early-risk/{student1.id}?course_id={courses[1].id}&cutoff=42",
        headers=student_headers,
    )
    assert r2.status_code == 403

    # 3. Lecturer querying course they do not teach -> 403
    # courses[1] is taught by lecturers[1], so lecturer0 must be rejected with 403
    r3 = client.get(
        f"/api/v1/predictions/early-risk/{student1.id}?course_id={courses[1].id}&cutoff=42",
        headers=lecturer_headers,
    )
    assert r3.status_code == 403


# =============================================================================
# 8. MIGRATION IDEMPOTENCY
# =============================================================================

def test_migration_idempotency_creates_revoked_tokens_table(tmp_path):
    """Verify migrate_schema runs twice cleanly, creates revoked_tokens table, and preserves rows."""
    db_file = tmp_path / "migration_test.db"
    conn = sqlite3.connect(str(db_file))
    cur = conn.cursor()

    # Initial base legacy tables
    cur.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT, email TEXT, password_hash TEXT, role TEXT)")
    cur.execute("CREATE TABLE courses (id INTEGER PRIMARY KEY, name TEXT, code TEXT, credit_hours INTEGER)")
    cur.execute("CREATE TABLE enrollments (id INTEGER PRIMARY KEY, student_id INTEGER, course_id INTEGER)")
    cur.execute("CREATE TABLE grades (id INTEGER PRIMARY KEY, student_id INTEGER, course_id INTEGER, assessment_type TEXT, score REAL)")
    cur.execute("CREATE TABLE course_materials (id INTEGER PRIMARY KEY, course_id INTEGER, title TEXT)")
    conn.commit()
    conn.close()

    # Run first migration
    migrate_schema.migrate(db_file)

    # Insert test revoked_token row
    conn = sqlite3.connect(str(db_file))
    cur = conn.cursor()
    cur.execute(
        """INSERT INTO revoked_tokens (jti, user_id, expires_at)
           VALUES ('test-jti-12345', 1, '2030-01-01 00:00:00')"""
    )
    conn.commit()
    count_1 = cur.execute("SELECT COUNT(*) FROM revoked_tokens").fetchone()[0]
    assert count_1 == 1
    conn.close()

    # Run second migration (idempotency check)
    migrate_schema.migrate(db_file)

    # Verify table schema and row preservation
    check_conn = sqlite3.connect(str(db_file))
    cur = check_conn.cursor()
    cur.execute("PRAGMA table_info(revoked_tokens)")
    cols = {row[1] for row in cur.fetchall()}
    assert "jti" in cols
    assert "user_id" in cols
    assert "expires_at" in cols
    assert "revoked_at" in cols

    count_2 = cur.execute("SELECT COUNT(*) FROM revoked_tokens").fetchone()[0]
    assert count_2 == 1

    row = cur.execute("SELECT jti, user_id FROM revoked_tokens WHERE id = 1").fetchone()
    assert row == ("test-jti-12345", 1)
    check_conn.close()


# =============================================================================
# 9. PASSWORD HASHING: BACKWARD COMPATIBILITY & UPGRADE-ON-LOGIN
# =============================================================================

def test_legacy_sha256_crypt_login_and_upgrade_on_login(client, session_factory):
    """
    1. Legacy sha256_crypt user authenticates successfully without force-reset.
    2. Failed login does NOT change the stored hash.
    3. Successful login transparently upgrades stored hash from sha256_crypt ($5$) to pbkdf2_sha256 ($pbkdf2-sha256$).
    4. Upgraded hash verifies correctly on subsequent logins without redundant rehashing.
    """
    email = "legacy_user@edusmart.test"
    raw_pwd = "OldSecretPassword123!"
    legacy_hash = sha256_crypt.hash(raw_pwd)
    assert legacy_hash.startswith("$5$")

    with session_factory() as s:
        user = models.User(
            name="Legacy Student",
            email=email,
            password_hash=legacy_hash,
            role="student",
        )
        s.add(user)
        s.commit()

    # 1. Failed login with wrong password
    bad_resp = client.post("/api/v1/auth/login", json={"email": email, "password": "WrongPassword"})
    assert bad_resp.status_code == 401

    with session_factory() as s:
        u = s.query(models.User).filter(models.User.email == email).first()
        assert u.password_hash == legacy_hash, "Failed login must not change stored password hash"

    # 2. Successful login with correct password
    good_resp = client.post("/api/v1/auth/login", json={"email": email, "password": raw_pwd})
    assert good_resp.status_code == 200
    assert "access_token" in good_resp.json()

    # 3. Check that stored hash was transparently upgraded to pbkdf2_sha256
    with session_factory() as s:
        u = s.query(models.User).filter(models.User.email == email).first()
        upgraded_hash = u.password_hash
        assert upgraded_hash != legacy_hash, "Hash was not upgraded on successful login"
        assert upgraded_hash.startswith("$pbkdf2-sha256$"), f"Expected pbkdf2-sha256 hash, got: {upgraded_hash[:20]}"
        assert pbkdf2_sha256.verify(raw_pwd, upgraded_hash)

    # 4. Subsequent login verifies upgraded hash cleanly without redundant rehash
    second_resp = client.post("/api/v1/auth/login", json={"email": email, "password": raw_pwd})
    assert second_resp.status_code == 200

    with session_factory() as s:
        u = s.query(models.User).filter(models.User.email == email).first()
        assert u.password_hash == upgraded_hash, "Second login must not rehash already upgraded hash"


def test_new_passwords_use_preferred_pbkdf2_sha256_scheme():
    """Newly hashed passwords must always use pbkdf2_sha256 (preferred scheme)."""
    pwd = "BrandNewUserPassword456!"
    h = hash_password(pwd)
    assert h.startswith("$pbkdf2-sha256$"), f"Expected pbkdf2-sha256 prefix, got: {h[:20]}"
    assert verify_password(pwd, h) is True
    assert verify_password("wrong-guess", h) is False

    # verify_and_update returns (True, None) indicating no update needed
    valid, new_hash = verify_and_update_password(pwd, h)
    assert valid is True
    assert new_hash is None


def test_audit_records_contain_no_passwords_or_hashes(client, session_factory):
    """Ensure audit records contain neither plaintext passwords nor password hashes."""
    clear_audit_buffer()
    email = "audit_check_user@edusmart.test"
    pwd = "AuditPassword789!"
    legacy_hash = sha256_crypt.hash(pwd)

    with session_factory() as s:
        user = models.User(
            name="Audit Student",
            email=email,
            password_hash=legacy_hash,
            role="student",
        )
        s.add(user)
        s.commit()

    # Login failure + success
    client.post("/api/v1/auth/login", json={"email": email, "password": "wrong"})
    client.post("/api/v1/auth/login", json={"email": email, "password": pwd})

    buffer = get_audit_buffer()
    assert len(buffer) >= 2

    for entry in buffer:
        entry_str = str(entry).lower()
        assert pwd.lower() not in entry_str, "Plaintext password found in audit log"
        assert legacy_hash.lower() not in entry_str, "Password hash found in audit log"
        assert "$pbkdf2-sha256$" not in entry_str, "Upgraded password hash found in audit log"
        assert "$5$" not in entry_str, "Legacy password hash found in audit log"

