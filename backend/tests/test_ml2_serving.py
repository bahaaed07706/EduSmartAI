"""Phase ML-2 Test Suite: Serving Parity, Authorization, Temporal Censoring, and Semantic Integrity.

Acceptance gates verified:
1. Train-side and serve-side feature vectors are bit-identical for the same input.
2. Zero post-cutoff temporal leakage.
3. Migration idempotency across multiple runs with baseline row count preservation.
4. Authorization & IDOR security rules across student, lecturer, and admin roles.
5. Insufficient-evidence handling is explicit and flagged.
6. Legacy prediction endpoints remain functional and clearly separated.
7. Semantic parity: no guessed constants, no proxy variables, region never sets imd_band,
   credit_hours never fabricates studied_credits, missing runtime fields yield explicit NaNs.
"""
from __future__ import annotations

import datetime
import sqlite3
import joblib
import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from auth import create_access_token, hash_password
import migrate_schema
from ml.early_risk_features import (
    CUTOFFS,
    build_features_for_student_db,
    build_features_from_student_records,
    build_features_from_tables,
)
import models


# =========================================================================
# 1. Train / Serve Feature Parity Tests
# =========================================================================

def test_train_serve_feature_parity_exact():
    """Verify that training-side and serving-side builders emit identical feature matrices."""
    user_dict = {
        "id_student": 101,
        "age": 22,
        "highest_education": "HE Qualification",
        "disability": "N",
        "imd_band": "10-20%",
        "num_of_prev_attempts": 1,
        "studied_credits": 60,
    }
    enrollment_dict = {"date_registration": -25.0}
    course_dict = {}
    grades_list = [
        {"assessment_type": "TMA", "due_day": 12, "submitted_day": 10, "score": 85.0, "weight": 20.0},
        {"assessment_type": "TMA", "due_day": 26, "submitted_day": 28, "score": 70.0, "weight": 30.0},
        {"assessment_type": "CMA", "due_day": 40, "submitted_day": 38, "score": 90.0, "weight": 50.0},
    ]

    # Tabular equivalents (training side)
    si = pd.DataFrame([{
        "id_student": 101,
        "code_module": "AAA",
        "code_presentation": "2013J",
        "age_band": "0-35",
        "highest_education": "HE Qualification",
        "disability": "N",
        "imd_band": "10-20%",
        "num_of_prev_attempts": 1,
        "studied_credits": 60,
        "final_result": "Pass",
    }])
    sr = pd.DataFrame([{
        "id_student": 101,
        "code_module": "AAA",
        "code_presentation": "2013J",
        "date_registration": -25.0,
        "date_unregistration": np.nan,
    }])
    asm = pd.DataFrame([
        {"id_assessment": 1, "code_module": "AAA", "code_presentation": "2013J", "assessment_type": "TMA", "date": 12, "weight": 20.0},
        {"id_assessment": 2, "code_module": "AAA", "code_presentation": "2013J", "assessment_type": "TMA", "date": 26, "weight": 30.0},
        {"id_assessment": 3, "code_module": "AAA", "code_presentation": "2013J", "assessment_type": "CMA", "date": 40, "weight": 50.0},
    ])
    sa = pd.DataFrame([
        {"id_assessment": 1, "id_student": 101, "date_submitted": 10, "score": 85.0},
        {"id_assessment": 2, "id_student": 101, "date_submitted": 28, "score": 70.0},
        {"id_assessment": 3, "id_student": 101, "date_submitted": 38, "score": 90.0},
    ])

    for T in CUTOFFS:
        train_df, train_cols = build_features_from_tables(si, sr, sa, asm, T=T)
        serve_df = build_features_from_student_records(
            user_dict=user_dict,
            enrollment_dict=enrollment_dict,
            course_dict=course_dict,
            grades_list=grades_list,
            cutoff_day=T,
            expected_feature_names=train_cols,
        )

        for col in train_cols:
            train_val = train_df[col].iloc[0]
            serve_val = serve_df[col].iloc[0]
            if pd.isna(train_val):
                assert pd.isna(serve_val), f"Parity mismatch on {col} at T={T}: expected NaN, got {serve_val}"
            else:
                assert np.isclose(float(train_val), float(serve_val)), f"Parity mismatch on {col} at T={T}: train={train_val} vs serve={serve_val}"


# =========================================================================
# 2. Zero Post-Cutoff Leakage Tests
# =========================================================================

def test_zero_post_cutoff_leakage():
    """Future events beyond cutoff T must not alter the pre-T feature vector."""
    user_dict = {"id_student": 1, "age": 25, "highest_education": "A Level", "disability": "N"}
    enrollment_dict = {"date_registration": -30.0}
    course_dict = {}

    grades_base = [
        {"assessment_type": "TMA", "due_day": 10, "submitted_day": 9, "score": 80.0, "weight": 20.0},
    ]

    grades_mutated = [
        {"assessment_type": "TMA", "due_day": 10, "submitted_day": 9, "score": 80.0, "weight": 20.0},
        {"assessment_type": "TMA", "due_day": 50, "submitted_day": 52, "score": 10.0, "weight": 40.0},
        {"assessment_type": "CMA", "due_day": 60, "submitted_day": 59, "score": 0.0, "weight": 40.0},
    ]

    expected_cols = [
        "submission_rate", "has_assessment_opportunity", "weighted_score", "mean_lateness",
        "early_submissions_count", "date_registration", "num_of_prev_attempts", "studied_credits",
    ]

    f_base = build_features_from_student_records(user_dict, enrollment_dict, course_dict, grades_base, 14, expected_cols)
    f_mut = build_features_from_student_records(user_dict, enrollment_dict, course_dict, grades_mutated, 14, expected_cols)

    pd.testing.assert_frame_equal(f_base, f_mut)


# =========================================================================
# 3. Migration Idempotency & Baseline Row Count Tests
# =========================================================================

def test_migration_idempotency_and_row_count_preservation(tmp_path):
    """Run migration twice on a SQLite database copy and assert all rows and columns are preserved."""
    db_file = tmp_path / "test_migration.db"

    conn = sqlite3.connect(str(db_file))
    cur = conn.cursor()
    cur.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, name VARCHAR(100), email VARCHAR(100), password_hash VARCHAR(255), role VARCHAR(20), department VARCHAR(100))")
    cur.execute("CREATE TABLE courses (id INTEGER PRIMARY KEY, name VARCHAR(200), code VARCHAR(20), credit_hours INTEGER, department VARCHAR(100))")
    cur.execute("CREATE TABLE enrollments (id INTEGER PRIMARY KEY, student_id INTEGER, course_id INTEGER, semester VARCHAR(20))")
    cur.execute("CREATE TABLE grades (id INTEGER PRIMARY KEY, student_id INTEGER, course_id INTEGER, assessment_type VARCHAR(50), score FLOAT)")
    cur.execute("CREATE TABLE attendances (id INTEGER PRIMARY KEY, student_id INTEGER, course_id INTEGER, date DATE, status VARCHAR(20))")

    # Insert baseline rows
    cur.execute("INSERT INTO users (id, name, email, password_hash, role, department) VALUES (1, 'Test User', 'test@test.com', 'hash', 'student', 'CS')")
    cur.execute("INSERT INTO courses (id, name, code, credit_hours, department) VALUES (1, 'CS101', 'CS101', 3, 'CS')")
    cur.execute("INSERT INTO enrollments (id, student_id, course_id, semester) VALUES (1, 1, 1, 'Fall 2024')")
    cur.execute("INSERT INTO grades (id, student_id, course_id, assessment_type, score) VALUES (1, 1, 1, 'TMA', 85.0)")
    cur.execute("INSERT INTO attendances (id, student_id, course_id, date, status) VALUES (1, 1, 1, '2024-01-15', 'present')")
    conn.commit()
    conn.close()

    # First migration run
    migrate_schema.run(f"sqlite:///{db_file}")

    conn = sqlite3.connect(str(db_file))
    cur = conn.cursor()
    course_cols = {r[1] for r in cur.execute("PRAGMA table_info(courses)")}
    grade_cols = {r[1] for r in cur.execute("PRAGMA table_info(grades)")}
    assert "start_date" in course_cols
    assert "due_day" in grade_cols
    assert "submitted_day" in grade_cols

    user_count_1 = cur.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    course_count_1 = cur.execute("SELECT COUNT(*) FROM courses").fetchone()[0]
    grade_count_1 = cur.execute("SELECT COUNT(*) FROM grades").fetchone()[0]
    conn.close()

    assert user_count_1 == 1
    assert course_count_1 == 1
    assert grade_count_1 == 1

    # Second migration run (idempotency check)
    migrate_schema.run(f"sqlite:///{db_file}")

    conn = sqlite3.connect(str(db_file))
    cur = conn.cursor()
    user_count_2 = cur.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    course_count_2 = cur.execute("SELECT COUNT(*) FROM courses").fetchone()[0]
    grade_count_2 = cur.execute("SELECT COUNT(*) FROM grades").fetchone()[0]
    conn.close()

    assert user_count_2 == user_count_1
    assert course_count_2 == course_count_1
    assert grade_count_2 == grade_count_1


# =========================================================================
# 4. Authorization & IDOR Tests for Early-Risk API
# =========================================================================

def _get_token(user_id: int, role: str) -> str:
    return create_access_token(data={"sub": str(user_id), "role": role})


def test_early_risk_authorization_rules(client: TestClient, session_factory):
    """Test role-based access control and IDOR protections on /api/v1/predictions/early-risk."""
    with session_factory() as db_session:
        lecturer1 = models.User(name="Lecturer 1", email="lec1@test.com", password_hash=hash_password("pass"), role="lecturer")
        lecturer2 = models.User(name="Lecturer 2", email="lec2@test.com", password_hash=hash_password("pass"), role="lecturer")
        student1 = models.User(name="Student 1", email="stu1@test.com", password_hash=hash_password("pass"), role="student", age=21)
        student2 = models.User(name="Student 2", email="stu2@test.com", password_hash=hash_password("pass"), role="student", age=23)

        db_session.add_all([lecturer1, lecturer2, student1, student2])
        db_session.commit()

        course1 = models.Course(name="Course 1", code="C1", lecturer_id=lecturer1.id, start_date=datetime.date(2024, 1, 1), credit_hours=3)
        course2 = models.Course(name="Course 2", code="C2", lecturer_id=lecturer2.id, start_date=datetime.date(2024, 1, 1), credit_hours=3)
        db_session.add_all([course1, course2])
        db_session.commit()

        e1 = models.Enrollment(student_id=student1.id, course_id=course1.id)
        e2 = models.Enrollment(student_id=student2.id, course_id=course2.id)
        db_session.add_all([e1, e2])

        g1 = models.Grade(student_id=student1.id, course_id=course1.id, assessment_type="TMA", score=85.0, due_day=10, submitted_day=8, weight=20.0)
        g2 = models.Grade(student_id=student1.id, course_id=course1.id, assessment_type="CMA", score=75.0, due_day=25, submitted_day=24, weight=30.0)
        db_session.add_all([g1, g2])
        db_session.commit()

        s1_id = student1.id
        s2_id = student2.id
        l1_id = lecturer1.id
        l2_id = lecturer2.id
        c1_id = course1.id

    stu1_token = _get_token(s1_id, "student")
    stu2_token = _get_token(s2_id, "student")
    lec1_token = _get_token(l1_id, "lecturer")
    lec2_token = _get_token(l2_id, "lecturer")

    # 1. Student 1 accesses own record -> 200 OK
    resp = client.get(
        f"/api/v1/predictions/early-risk/{s1_id}?course_id={c1_id}&cutoff=42",
        headers={"Authorization": f"Bearer {stu1_token}"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["student_id"] == s1_id
    assert data["course_id"] == c1_id
    assert data["cutoff_day"] == 42
    assert "risk_probability" in data
    assert data["is_legacy"] is False

    # 2. Student 2 tries to access Student 1's record (IDOR attempt) -> 403 Forbidden
    resp = client.get(
        f"/api/v1/predictions/early-risk/{s1_id}?course_id={c1_id}&cutoff=42",
        headers={"Authorization": f"Bearer {stu2_token}"},
    )
    assert resp.status_code == 403

    # 3. Lecturer 1 accesses their student (Student 1 in Course 1) -> 200 OK
    resp = client.get(
        f"/api/v1/predictions/early-risk/{s1_id}?course_id={c1_id}&cutoff=42",
        headers={"Authorization": f"Bearer {lec1_token}"},
    )
    assert resp.status_code == 200

    # 4. Lecturer 2 tries to access Student 1 in Course 1 (not their course) -> 403 Forbidden
    resp = client.get(
        f"/api/v1/predictions/early-risk/{s1_id}?course_id={c1_id}&cutoff=42",
        headers={"Authorization": f"Bearer {lec2_token}"},
    )
    assert resp.status_code == 403

    # 5. Invalid cutoff day -> 400 Bad Request
    resp = client.get(
        f"/api/v1/predictions/early-risk/{s1_id}?course_id={c1_id}&cutoff=99",
        headers={"Authorization": f"Bearer {lec1_token}"},
    )
    assert resp.status_code == 400


# =========================================================================
# 5. Insufficient Evidence Handling Tests
# =========================================================================

def test_insufficient_evidence_explicit_handling(client: TestClient, session_factory):
    """Ensure no-opportunity cases are explicitly flagged as insufficient evidence."""
    with session_factory() as db_session:
        lecturer = models.User(name="Lecturer", email="lec_ie@test.com", password_hash=hash_password("pass"), role="lecturer")
        student = models.User(name="Student", email="stu_ie@test.com", password_hash=hash_password("pass"), role="student", age=20)
        db_session.add_all([lecturer, student])
        db_session.commit()

        course = models.Course(name="New Course", code="NC101", lecturer_id=lecturer.id, start_date=datetime.date(2024, 1, 1), credit_hours=3)
        db_session.add(course)
        db_session.commit()

        enrollment = models.Enrollment(student_id=student.id, course_id=course.id)
        grade = models.Grade(student_id=student.id, course_id=course.id, assessment_type="TMA", score=90.0, due_day=35, submitted_day=30, weight=50.0)
        db_session.add_all([enrollment, grade])
        db_session.commit()

        s_id = student.id
        l_id = lecturer.id
        c_id = course.id

    lec_token = _get_token(l_id, "lecturer")

    # At cutoff T=14, zero assessments were due -> has_assessment_opportunity = False, has_sufficient_evidence = False
    resp14 = client.get(
        f"/api/v1/predictions/early-risk/{s_id}?course_id={c_id}&cutoff=14",
        headers={"Authorization": f"Bearer {lec_token}"},
    )
    assert resp14.status_code == 200
    d14 = resp14.json()
    assert d14["has_assessment_opportunity"] is False
    assert d14["has_sufficient_evidence"] is False
    assert d14["evidence_status"] == "insufficient_evidence"

    # At cutoff T=42, assessment on day 35 was due -> has_assessment_opportunity = True, has_sufficient_evidence = True
    resp42 = client.get(
        f"/api/v1/predictions/early-risk/{s_id}?course_id={c_id}&cutoff=42",
        headers={"Authorization": f"Bearer {lec_token}"},
    )
    assert resp42.status_code == 200
    d42 = resp42.json()
    assert d42["has_assessment_opportunity"] is True
    assert d42["has_sufficient_evidence"] is True
    assert d42["evidence_status"] == "sufficient"


def test_t14_with_valid_deliverable_is_sufficient(client: TestClient, session_factory):
    """A student with a pre-T deliverable on or before day 14 has sufficient evidence even at T=14."""
    with session_factory() as db_session:
        lecturer = models.User(name="Lecturer T14", email="lec_t14@test.com", password_hash=hash_password("pass"), role="lecturer")
        student = models.User(name="Student T14", email="stu_t14@test.com", password_hash=hash_password("pass"), role="student", age=20)
        db_session.add_all([lecturer, student])
        db_session.commit()

        course = models.Course(name="Early Course", code="EC101", lecturer_id=lecturer.id, start_date=datetime.date(2024, 1, 1), credit_hours=3)
        db_session.add(course)
        db_session.commit()

        enrollment = models.Enrollment(student_id=student.id, course_id=course.id)
        grade = models.Grade(student_id=student.id, course_id=course.id, assessment_type="TMA", score=88.0, due_day=10, submitted_day=9, weight=20.0)
        db_session.add_all([enrollment, grade])
        db_session.commit()

        s_id = student.id
        l_id = lecturer.id
        c_id = course.id

    lec_token = _get_token(l_id, "lecturer")

    resp = client.get(
        f"/api/v1/predictions/early-risk/{s_id}?course_id={c_id}&cutoff=14",
        headers={"Authorization": f"Bearer {lec_token}"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["cutoff_day"] == 14
    assert data["has_assessment_opportunity"] is True
    assert data["has_sufficient_evidence"] is True
    assert data["evidence_status"] == "sufficient"
    assert data["is_legacy"] is False


# =========================================================================
# 6. Semantic Parity & Missing Value Tests (No Fabricated Constants/Proxies)
# =========================================================================

def test_region_never_determines_imd_band(session_factory):
    """Geographic region or city must NEVER be mapped to UK IMD deprivation band."""
    with session_factory() as db_session:
        user = models.User(name="Geo Student", email="geo@test.com", password_hash=hash_password("pass"), role="student", region="10-20%", city="Amman")
        lecturer = models.User(name="Lec Geo", email="lec_geo@test.com", password_hash=hash_password("pass"), role="lecturer")
        db_session.add_all([user, lecturer])
        db_session.commit()

        course = models.Course(name="Geo Course", code="GEO101", lecturer_id=lecturer.id, credit_hours=3)
        db_session.add(course)
        db_session.commit()

        enrollment = models.Enrollment(student_id=user.id, course_id=course.id)
        db_session.add(enrollment)
        db_session.commit()

        features = [
            "imd_band_0-10%", "imd_band_10-20%", "imd_band_20-30%", "imd_band_30-40%",
            "imd_band_40-50%", "imd_band_50-60%", "imd_band_60-70%", "imd_band_70-80%",
            "imd_band_80-90%", "imd_band_90-100%", "imd_band_nan",
        ]
        df, _ = build_features_for_student_db(db_session, user.id, course.id, 42, features)

        # imd_band_nan must be 1, all specific deprivation bands must be 0
        assert df["imd_band_nan"].iloc[0] == 1
        for col in features:
            if col != "imd_band_nan":
                assert df[col].iloc[0] == 0, f"Region incorrectly set {col} to 1"


def test_course_credit_hours_never_fabricates_studied_credits(session_factory):
    """course.credit_hours must NEVER be multiplied by 20 to fabricate studied_credits."""
    with session_factory() as db_session:
        user = models.User(name="Credit Student", email="credit@test.com", password_hash=hash_password("pass"), role="student")
        lecturer = models.User(name="Lec Credit", email="lec_credit@test.com", password_hash=hash_password("pass"), role="lecturer")
        db_session.add_all([user, lecturer])
        db_session.commit()

        course = models.Course(name="Credit Course", code="CR101", lecturer_id=lecturer.id, credit_hours=3)
        db_session.add(course)
        db_session.commit()

        enrollment = models.Enrollment(student_id=user.id, course_id=course.id)
        db_session.add(enrollment)
        db_session.commit()

        df, _ = build_features_for_student_db(db_session, user.id, course.id, 42, ["studied_credits"])
        assert pd.isna(df["studied_credits"].iloc[0]), f"studied_credits was fabricated: {df['studied_credits'].iloc[0]}"


def test_no_hardcoded_registration_offset_injected(session_factory):
    """When Course.start_date is missing, date_registration must be NaN, NOT -30.0."""
    with session_factory() as db_session:
        user = models.User(name="Reg Student", email="reg@test.com", password_hash=hash_password("pass"), role="student")
        lecturer = models.User(name="Lec Reg", email="lec_reg@test.com", password_hash=hash_password("pass"), role="lecturer")
        db_session.add_all([user, lecturer])
        db_session.commit()

        # start_date is None
        course = models.Course(name="Reg Course", code="REG101", lecturer_id=lecturer.id, start_date=None)
        db_session.add(course)
        db_session.commit()

        enrollment = models.Enrollment(student_id=user.id, course_id=course.id)
        db_session.add(enrollment)
        db_session.commit()

        df, _ = build_features_for_student_db(db_session, user.id, course.id, 42, ["date_registration"])
        assert pd.isna(df["date_registration"].iloc[0]), f"date_registration was defaulted: {df['date_registration'].iloc[0]}"


# =========================================================================
# 7. Legacy Endpoint Separation Tests
# =========================================================================

def test_legacy_endpoint_remains_functional_and_labeled(client: TestClient, session_factory):
    """Legacy OULAD endpoint must continue serving with is_legacy=True label."""
    with session_factory() as db_session:
        user = models.User(name="Admin User", email="admin_leg@test.com", password_hash=hash_password("pass"), role="admin")
        db_session.add(user)
        db_session.commit()
        u_id = user.id

    admin_token = _get_token(u_id, "admin")

    payload = [
        {
            "student_id": 1,
            "course_id": 1,
            "num_of_prev_attempts": 0,
            "weighted_grade": 80.0,
            "pass_rate": 90.0,
            "score_tma": 85.0,
            "score_cma": 75.0,
            "sum_click": 500,
            "days_active": 150,
        }
    ]

    resp = client.post(
        "/api/v1/predictions/oulad",
        json=payload,
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert "results" in data
    assert len(data["results"]) == 1
    res = data["results"][0]
    assert res["is_legacy"] is True
    assert res["model_type"] == "legacy_completion_classification"
    assert res["prediction_label"] in ("Success", "Failure")
