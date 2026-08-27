"""
Phase INT-1 Comprehensive Acceptance Tests:
1. Server-owned snapshot: client-supplied snapshot cannot override stored/computed evidence
2. Closed-lifecycle integrity: PATCH on closed returns 400, PATCH status='closed' rejected, empty outcome rejected, immutability of creation/snapshot fields
3. Hard deletion prohibited (405 Method Not Allowed)
4. Role authorization and IDOR protections (Admin, Lecturer, Student, Unenrolled)
5. Student privacy contract: raw student API JSON for list/detail responses contains NONE of:
   - internal_note
   - created_by
   - frozen_risk_score
   - frozen_risk_level
   - frozen_cutoff_day
   - frozen_features_snapshot
   - frozen_explanation_snapshot
6. Snapshot immutability: Frozen prediction/explanation snapshots remain unchanged after source data changes
7. Safety boundaries: Disallowed demographic/protected attributes rejected as intervention categories (422)
8. Migration idempotency: migrate_schema runs twice without row loss
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from auth import hash_password, create_access_token
import models
import migrate_schema


def _get_token(user_id: int, role: str) -> str:
    return create_access_token(data={"sub": str(user_id), "role": role})


def test_intervention_full_lifecycle(client: TestClient, session_factory):
    """Verify create -> update while open -> close lifecycle with server-owned snapshot."""
    with session_factory() as db_session:
        lecturer = models.User(name="Dr. Smith", email="smith@test.com", password_hash=hash_password("p"), role="lecturer")
        student = models.User(name="Alice Student", email="alice@test.com", password_hash=hash_password("p"), role="student")
        course = models.Course(name="Intro to CS", code="CS101", credit_hours=3)
        db_session.add_all([lecturer, student, course])
        db_session.commit()

        course.lecturer_id = lecturer.id
        enrollment = models.Enrollment(student_id=student.id, course_id=course.id, status="active")
        db_session.add(enrollment)
        db_session.commit()

        lec_id = lecturer.id
        stu_id = student.id
        crs_id = course.id

    lec_token = _get_token(lec_id, "lecturer")

    # 1. Create intervention (server computes/owns snapshot)
    create_payload = {
        "student_id": stu_id,
        "course_id": crs_id,
        "intervention_type": "academic_support",
        "internal_note": "Student struggling with early coding assignment 1.",
        "student_message": "Please review the recursion slides and join Tuesday office hours.",
        "cutoff_day": 42,
    }

    res_create = client.post(
        "/api/v1/interventions",
        json=create_payload,
        headers={"Authorization": f"Bearer {lec_token}"},
    )
    assert res_create.status_code == 201, res_create.text
    int_data = res_create.json()
    assert int_data["status"] == "open"
    assert int_data["intervention_type"] == "academic_support"
    assert int_data["internal_note"] == "Student struggling with early coding assignment 1."
    assert int_data["frozen_cutoff_day"] == 42
    int_id = int_data["id"]

    # 2. Update intervention while open
    update_payload = {
        "status": "in_progress",
        "internal_note": "Student attended office hours on Tuesday. Making progress.",
        "student_message": "Great discussion during office hours. Remember to submit assignment 2 revision.",
    }
    res_update = client.patch(
        f"/api/v1/interventions/{int_id}",
        json=update_payload,
        headers={"Authorization": f"Bearer {lec_token}"},
    )
    assert res_update.status_code == 200, res_update.text
    updated = res_update.json()
    assert updated["status"] == "in_progress"
    assert updated["internal_note"] == "Student attended office hours on Tuesday. Making progress."

    # 3. Close intervention with auditable outcome
    close_payload = {
        "outcome": "Student completed all makeup labs with 85% average score. Risk resolved.",
        "internal_note": "Final sign-off by lecturer.",
    }
    res_close = client.post(
        f"/api/v1/interventions/{int_id}/close",
        json=close_payload,
        headers={"Authorization": f"Bearer {lec_token}"},
    )
    assert res_close.status_code == 200, res_close.text
    closed = res_close.json()
    assert closed["status"] == "closed"
    assert closed["closed_at"] is not None
    assert closed["outcome"] == "Student completed all makeup labs with 85% average score. Risk resolved."
    assert closed["internal_note"] == "Final sign-off by lecturer."


def test_client_supplied_snapshot_cannot_override_server_evidence(client: TestClient, session_factory):
    """Verify that client-supplied snapshot fields are not accepted/honored by the backend."""
    with session_factory() as db_session:
        lecturer = models.User(name="Dr. Proof", email="proof@test.com", password_hash=hash_password("p"), role="lecturer")
        student = models.User(name="Student Proof", email="sproof@test.com", password_hash=hash_password("p"), role="student")
        course = models.Course(name="Logic 101", code="LOG101", credit_hours=3)
        db_session.add_all([lecturer, student, course])
        db_session.commit()

        course.lecturer_id = lecturer.id
        db_session.add(models.Enrollment(student_id=student.id, course_id=course.id, status="active"))
        db_session.commit()

        lec_id = lecturer.id
        stu_id = student.id
        crs_id = course.id

    lec_token = _get_token(lec_id, "lecturer")

    # Client tries to inject fake/tampered snapshot
    tampered_payload = {
        "student_id": stu_id,
        "course_id": crs_id,
        "intervention_type": "mentoring",
        "internal_note": "Legit note",
        "cutoff_day": 42,
        "frozen_risk_score": 0.001,  # FAKE
        "frozen_risk_level": "UltraLowFake",  # FAKE
        "frozen_features_snapshot": {"fake_feature": 9999},  # FAKE
        "frozen_explanation_snapshot": {"fake_expl": "injected"},  # FAKE
    }

    res = client.post(
        "/api/v1/interventions",
        json=tampered_payload,
        headers={"Authorization": f"Bearer {lec_token}"},
    )
    assert res.status_code == 201, res.text
    created = res.json()

    # The server schema stripped/ignored client-supplied fake values
    assert created["frozen_risk_level"] != "UltraLowFake"
    assert created["frozen_features_snapshot"] != {"fake_feature": 9999}
    assert created["frozen_explanation_snapshot"] != {"fake_expl": "injected"}


def test_closed_lifecycle_integrity(client: TestClient, session_factory):
    """Verify closed interventions reject PATCH mutation, PATCH status='closed' is rejected, and empty outcome is rejected."""
    with session_factory() as db_session:
        lecturer = models.User(name="Dr. Guard", email="guard@test.com", password_hash=hash_password("p"), role="lecturer")
        student = models.User(name="Student Guard", email="sguard@test.com", password_hash=hash_password("p"), role="student")
        course = models.Course(name="Security 101", code="SEC101", credit_hours=3)
        db_session.add_all([lecturer, student, course])
        db_session.commit()

        course.lecturer_id = lecturer.id
        db_session.add(models.Enrollment(student_id=student.id, course_id=course.id, status="active"))
        db_session.commit()

        interv = models.Intervention(
            student_id=student.id,
            course_id=course.id,
            created_by=lecturer.id,
            intervention_type="mentoring",
            internal_note="Original note",
            status="open",
            frozen_risk_score=0.75,
            frozen_cutoff_day=42,
        )
        db_session.add(interv)
        db_session.commit()

        int_id = interv.id
        lec_id = lecturer.id

    token = _get_token(lec_id, "lecturer")

    # 1. PATCH status='closed' is rejected (must use /close)
    res_patch_close = client.patch(
        f"/api/v1/interventions/{int_id}",
        json={"status": "closed"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert res_patch_close.status_code == 400
    assert "close endpoint" in res_patch_close.json()["detail"].lower()

    # 2. Closing with empty outcome is rejected
    res_close_empty = client.post(
        f"/api/v1/interventions/{int_id}/close",
        json={"outcome": "   "},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert res_close_empty.status_code == 400 or res_close_empty.status_code == 422

    # 3. Valid close
    res_close_valid = client.post(
        f"/api/v1/interventions/{int_id}/close",
        json={"outcome": "Successfully resolved academic gaps."},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert res_close_valid.status_code == 200
    assert res_close_valid.json()["status"] == "closed"

    # 4. Subsequent PATCH on closed record is REJECTED
    res_patch_after_close = client.patch(
        f"/api/v1/interventions/{int_id}",
        json={"internal_note": "Tampered note on closed record"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert res_patch_after_close.status_code == 400
    assert "closed interventions cannot be modified" in res_patch_after_close.json()["detail"].lower()

    # 5. Subsequent /close on already closed record is REJECTED
    res_reclose = client.post(
        f"/api/v1/interventions/{int_id}/close",
        json={"outcome": "Second close attempt"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert res_reclose.status_code == 400
    assert "already closed" in res_reclose.json()["detail"].lower()


def test_student_privacy_raw_json_contract(client: TestClient, session_factory):
    """Verify raw student API JSON for both list and detail responses contains NONE of the 7 sensitive fields."""
    with session_factory() as db_session:
        lec = models.User(name="Prof. X", email="profx_priv@test.com", password_hash=hash_password("p"), role="lecturer")
        stu = models.User(name="Charlie", email="charlie_priv@test.com", password_hash=hash_password("p"), role="student")
        course = models.Course(name="Math 101", code="MATH101", credit_hours=3)
        db_session.add_all([lec, stu, course])
        db_session.commit()

        course.lecturer_id = lec.id
        db_session.add(models.Enrollment(student_id=stu.id, course_id=course.id, status="active"))
        db_session.commit()

        interv = models.Intervention(
            student_id=stu.id,
            course_id=course.id,
            created_by=lec.id,
            intervention_type="attendance_check",
            internal_note="SECRET_INTERNAL_NOTE: Staff discussion regarding student unexcused absences.",
            student_message="Please discuss your attendance record with the teaching assistant.",
            status="open",
            frozen_risk_score=0.82,
            frozen_risk_level="High",
            frozen_cutoff_day=28,
            frozen_features_snapshot='{"raw_imd_band": 4, "secret_metric": 99}',
            frozen_explanation_snapshot='{"raw_tree_nodes": [1, 2, 3]}',
        )
        db_session.add(interv)
        db_session.commit()

        s_id = stu.id
        int_id = interv.id

    token = _get_token(s_id, "student")

    prohibited_keys = [
        "internal_note",
        "created_by",
        "frozen_risk_score",
        "frozen_risk_level",
        "frozen_cutoff_day",
        "frozen_features_snapshot",
        "frozen_explanation_snapshot",
    ]

    # 1. Detail GET
    res_detail = client.get(f"/api/v1/interventions/{int_id}", headers={"Authorization": f"Bearer {token}"})
    assert res_detail.status_code == 200, res_detail.text
    json_detail = res_detail.json()

    for key in prohibited_keys:
        assert key not in json_detail, f"Prohibited key '{key}' found in student detail response!"
    assert "SECRET_INTERNAL_NOTE" not in json.dumps(json_detail)

    # 2. List GET
    res_list = client.get("/api/v1/interventions", headers={"Authorization": f"Bearer {token}"})
    assert res_list.status_code == 200, res_list.text
    json_list = res_list.json()
    assert len(json_list) == 1
    for key in prohibited_keys:
        assert key not in json_list[0], f"Prohibited key '{key}' found in student list response!"
    assert "SECRET_INTERNAL_NOTE" not in json.dumps(json_list)


def test_hard_deletion_prohibited(client: TestClient, session_factory):
    """Ensure hard deletion returns 405 Method Not Allowed to guarantee audit compliance."""
    with session_factory() as db_session:
        lecturer = models.User(name="Dr. Lect", email="lec_del@test.com", password_hash=hash_password("p"), role="lecturer")
        student = models.User(name="Bob", email="bob_del@test.com", password_hash=hash_password("p"), role="student")
        course = models.Course(name="Data Structures", code="CS201", credit_hours=3)
        db_session.add_all([lecturer, student, course])
        db_session.commit()

        course.lecturer_id = lecturer.id
        db_session.add(models.Enrollment(student_id=student.id, course_id=course.id, status="active"))
        db_session.commit()

        interv = models.Intervention(
            student_id=student.id,
            course_id=course.id,
            created_by=lecturer.id,
            intervention_type="study_plan",
            status="closed",
        )
        db_session.add(interv)
        db_session.commit()
        int_id = interv.id
        lec_id = lecturer.id

    token = _get_token(lec_id, "lecturer")
    res = client.delete(
        f"/api/v1/interventions/{int_id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert res.status_code == 405
    assert "prohibited" in res.json()["detail"].lower()


def test_authorization_and_idor_protections(client: TestClient, session_factory):
    """Test Lecturer course-ownership isolation and Student cross-user IDOR protections."""
    with session_factory() as db_session:
        lec1 = models.User(name="Lecturer 1", email="lec1_idor@test.com", password_hash=hash_password("p"), role="lecturer")
        lec2 = models.User(name="Lecturer 2", email="lec2_idor@test.com", password_hash=hash_password("p"), role="lecturer")
        admin = models.User(name="Admin User", email="admin_idor@test.com", password_hash=hash_password("p"), role="admin")
        student1 = models.User(name="Student 1", email="stu1_idor@test.com", password_hash=hash_password("p"), role="student")
        student2 = models.User(name="Student 2", email="stu2_idor@test.com", password_hash=hash_password("p"), role="student")
        db_session.add_all([lec1, lec2, admin, student1, student2])
        db_session.commit()

        c1 = models.Course(name="Course 1", code="C1", lecturer_id=lec1.id)
        c2 = models.Course(name="Course 2", code="C2", lecturer_id=lec2.id)
        db_session.add_all([c1, c2])
        db_session.commit()

        db_session.add_all([
            models.Enrollment(student_id=student1.id, course_id=c1.id, status="active"),
            models.Enrollment(student_id=student2.id, course_id=c2.id, status="active"),
        ])
        db_session.commit()

        int1 = models.Intervention(
            student_id=student1.id,
            course_id=c1.id,
            created_by=lec1.id,
            intervention_type="assignment_extension",
            internal_note="Confidential staff note.",
            student_message="Extension granted until Friday.",
            status="open",
        )
        db_session.add(int1)
        db_session.commit()

        l1_id, l2_id, adm_id = lec1.id, lec2.id, admin.id
        s1_id, s2_id = student1.id, student2.id
        c1_id, c2_id = c1.id, c2.id
        int1_id = int1.id

    t_lec1 = _get_token(l1_id, "lecturer")
    t_lec2 = _get_token(l2_id, "lecturer")
    t_admin = _get_token(adm_id, "admin")
    t_stu1 = _get_token(s1_id, "student")
    t_stu2 = _get_token(s2_id, "student")

    # 1. Lecturer 2 cannot view intervention in Course 1
    res_l2_get = client.get(f"/api/v1/interventions/{int1_id}", headers={"Authorization": f"Bearer {t_lec2}"})
    assert res_l2_get.status_code == 403

    # 2. Lecturer 2 cannot update intervention in Course 1
    res_l2_update = client.patch(
        f"/api/v1/interventions/{int1_id}",
        json={"internal_note": "Hacked note"},
        headers={"Authorization": f"Bearer {t_lec2}"},
    )
    assert res_l2_update.status_code == 403

    # 3. Lecturer 2 cannot create intervention for Course 1
    res_l2_create = client.post(
        "/api/v1/interventions",
        json={"student_id": s1_id, "course_id": c1_id, "intervention_type": "mentoring"},
        headers={"Authorization": f"Bearer {t_lec2}"},
    )
    assert res_l2_create.status_code == 403

    # 4. Student 1 cannot create or update interventions
    res_stu_create = client.post(
        "/api/v1/interventions",
        json={"student_id": s1_id, "course_id": c1_id, "intervention_type": "mentoring"},
        headers={"Authorization": f"Bearer {t_stu1}"},
    )
    assert res_stu_create.status_code == 403

    # 5. Student 2 cannot view Student 1's intervention
    res_stu2_get = client.get(f"/api/v1/interventions/{int1_id}", headers={"Authorization": f"Bearer {t_stu2}"})
    assert res_stu2_get.status_code == 403

    # 6. Admin can view and update
    res_adm_get = client.get(f"/api/v1/interventions/{int1_id}", headers={"Authorization": f"Bearer {t_admin}"})
    assert res_adm_get.status_code == 200
    assert res_adm_get.json()["internal_note"] == "Confidential staff note."


def test_frozen_snapshot_immutability(client: TestClient, session_factory):
    """Verify frozen snapshots are preserved when subsequent grades/data mutate."""
    with session_factory() as db_session:
        lec = models.User(name="Prof. Freeze", email="freeze_lec@test.com", password_hash=hash_password("p"), role="lecturer")
        stu = models.User(name="Diana", email="diana@test.com", password_hash=hash_password("p"), role="student")
        course = models.Course(name="Physics 101", code="PHYS101", credit_hours=3)
        db_session.add_all([lec, stu, course])
        db_session.commit()

        course.lecturer_id = lec.id
        db_session.add(models.Enrollment(student_id=stu.id, course_id=course.id, status="active"))
        db_session.commit()

        # Seed an intervention with initial frozen state
        interv = models.Intervention(
            student_id=stu.id,
            course_id=course.id,
            created_by=lec.id,
            intervention_type="study_plan",
            internal_note="Initial Day 14 review.",
            status="open",
            frozen_risk_score=0.72,
            frozen_risk_level="High",
            frozen_cutoff_day=14,
            frozen_features_snapshot='{"studied_credits": 60, "prev_attempts": 1, "avg_score": 40.0}',
            frozen_explanation_snapshot='{"baseline_probability": 0.44, "top_contributions": []}',
        )
        db_session.add(interv)
        db_session.commit()

        lec_id = lec.id
        stu_id = stu.id
        crs_id = course.id
        int_id = interv.id

    t_lec = _get_token(lec_id, "lecturer")

    # Mutate database state: student scores 100 on subsequent grades and enrolls in another course
    with session_factory() as db_session:
        db_session.add(models.Grade(student_id=stu_id, course_id=crs_id, assessment_type="assignment", score=100.0, due_day=20, submitted_day=19))
        db_session.commit()

    # Re-fetch intervention and verify snapshot did not mutate
    res_get = client.get(f"/api/v1/interventions/{int_id}", headers={"Authorization": f"Bearer {t_lec}"})
    assert res_get.status_code == 200
    int_fetched = res_get.json()
    assert int_fetched["frozen_risk_score"] == 0.72
    assert int_fetched["frozen_cutoff_day"] == 14
    assert int_fetched["frozen_features_snapshot"]["avg_score"] == 40.0


def test_disallowed_demographic_attributes_rejected(client: TestClient, session_factory):
    """Verify that protected/demographic attributes are rejected as intervention types (safety gate)."""
    with session_factory() as db_session:
        lec = models.User(name="Prof. Ethics", email="ethics@test.com", password_hash=hash_password("p"), role="lecturer")
        stu = models.User(name="Evan", email="evan@test.com", password_hash=hash_password("p"), role="student")
        course = models.Course(name="Ethics 101", code="ETH101", credit_hours=3)
        db_session.add_all([lec, stu, course])
        db_session.commit()

        course.lecturer_id = lec.id
        db_session.add(models.Enrollment(student_id=stu.id, course_id=course.id, status="active"))
        db_session.commit()

        l_id, s_id, c_id = lec.id, stu.id, course.id

    token = _get_token(l_id, "lecturer")

    disallowed_examples = [
        "gender_targeting",
        "age_based_action",
        "disability_filter",
        "imd_band_tracking",
        "deprivation_category",
    ]

    for itype in disallowed_examples:
        res = client.post(
            "/api/v1/interventions",
            json={
                "student_id": s_id,
                "course_id": c_id,
                "intervention_type": itype,
                "internal_note": "Invalid demographic basis.",
            },
            headers={"Authorization": f"Bearer {token}"},
        )
        assert res.status_code == 422, f"Expected 422 for '{itype}', got {res.status_code}"
        assert "demographic attribute" in res.json()["detail"].lower()


def test_migration_idempotency_preserves_interventions(tmp_path: Path):
    """Verify migrate_schema runs twice without row loss and creates interventions table."""
    db_path = tmp_path / "test_migration.db"
    conn = sqlite3.connect(db_path)
    cur = conn.cursor()

    # Setup base legacy tables
    cur.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT, email TEXT, password_hash TEXT, role TEXT)")
    cur.execute("CREATE TABLE courses (id INTEGER PRIMARY KEY, name TEXT, code TEXT, credit_hours INTEGER)")
    cur.execute("CREATE TABLE enrollments (id INTEGER PRIMARY KEY, student_id INTEGER, course_id INTEGER)")
    cur.execute("CREATE TABLE grades (id INTEGER PRIMARY KEY, student_id INTEGER, course_id INTEGER, assessment_type TEXT, score REAL)")
    cur.execute("CREATE TABLE course_materials (id INTEGER PRIMARY KEY, course_id INTEGER, title TEXT)")
    conn.commit()

    # First migration run
    migrate_schema.migrate(db_path)

    # Insert test intervention row
    cur.execute(
        """INSERT INTO interventions (student_id, course_id, created_by, intervention_type, status, internal_note)
           VALUES (1, 1, 2, 'academic_support', 'open', 'Preserved intervention')"""
    )
    conn.commit()

    count_1 = cur.execute("SELECT COUNT(*) FROM interventions").fetchone()[0]
    assert count_1 == 1

    # Second migration run (idempotency check)
    migrate_schema.migrate(db_path)

    count_2 = cur.execute("SELECT COUNT(*) FROM interventions").fetchone()[0]
    assert count_2 == 1

    row = cur.execute("SELECT internal_note, status FROM interventions WHERE id = 1").fetchone()
    assert row == ("Preserved intervention", "open")
    conn.close()


def test_p1_3_snapshot_failure_is_visible_not_silent(client: TestClient, session_factory, monkeypatch):
    """P1-3: When ML snapshot computation fails, creation returns 201 with explicit snapshot_status='degraded'."""
    with session_factory() as db_session:
        lecturer = models.User(name="Dr. Fail", email="fail@test.com", password_hash=hash_password("p"), role="lecturer")
        student = models.User(name="Student Fail", email="sfail@test.com", password_hash=hash_password("p"), role="student")
        course = models.Course(name="Math 101", code="MATH101", credit_hours=3)
        db_session.add_all([lecturer, student, course])
        db_session.commit()

        course.lecturer_id = lecturer.id
        db_session.add(models.Enrollment(student_id=student.id, course_id=course.id, status="active"))
        db_session.commit()

        lec_id = lecturer.id
        stu_id = student.id
        crs_id = course.id

    token = _get_token(lec_id, "lecturer")

    # Force a failure during feature generation to simulate pipeline runtime error
    def broken_build_features(*args, **kwargs):
        raise RuntimeError("Simulated ML Feature Extraction Pipeline Failure")

    monkeypatch.setattr("ml.early_risk_features.build_features_for_student_db", broken_build_features)

    payload = {
        "student_id": stu_id,
        "course_id": crs_id,
        "intervention_type": "academic_support",
        "internal_note": "Testing ML snapshot failure visibility.",
        "cutoff_day": 42,
    }

    res = client.post(
        "/api/v1/interventions",
        json=payload,
        headers={"Authorization": f"Bearer {token}"},
    )
    assert res.status_code == 201, res.text
    data = res.json()
    # Snapshot failure is explicit and observable, not silent
    assert data["snapshot_status"] in ("degraded", "unavailable")
    assert data["frozen_risk_score"] is None
    assert data["frozen_risk_level"] is None
    assert data["frozen_features_snapshot"] is None


def test_p1_3_client_cannot_inject_frozen_fields(client: TestClient, session_factory):
    """P1-3: Client payload cannot inject or override server-owned frozen risk/explanation fields."""
    with session_factory() as db_session:
        lecturer = models.User(name="Dr. Inject", email="inject@test.com", password_hash=hash_password("p"), role="lecturer")
        student = models.User(name="Student Inject", email="sinject@test.com", password_hash=hash_password("p"), role="student")
        course = models.Course(name="Physics 101", code="PHY101", credit_hours=3)
        db_session.add_all([lecturer, student, course])
        db_session.commit()

        course.lecturer_id = lecturer.id
        db_session.add(models.Enrollment(student_id=student.id, course_id=course.id, status="active"))
        db_session.commit()

        lec_id = lecturer.id
        stu_id = student.id
        crs_id = course.id

    token = _get_token(lec_id, "lecturer")

    payload = {
        "student_id": stu_id,
        "course_id": crs_id,
        "intervention_type": "study_plan",
        "internal_note": "Testing client override prevention.",
        "cutoff_day": 42,
        "frozen_risk_score": 0.0,
        "frozen_risk_level": "LOW_CLIENT_SPOOFED",
        "snapshot_status": "valid_fake",
        "frozen_features_snapshot": {"spoofed": True},
        "frozen_explanation_snapshot": {"spoofed": True},
    }

    res = client.post(
        "/api/v1/interventions",
        json=payload,
        headers={"Authorization": f"Bearer {token}"},
    )
    assert res.status_code == 201, res.text
    data = res.json()
    assert data["frozen_risk_level"] != "LOW_CLIENT_SPOOFED"
    assert data["snapshot_status"] != "valid_fake"
    assert data["frozen_features_snapshot"] != {"spoofed": True}
    assert data["frozen_explanation_snapshot"] != {"spoofed": True}


def test_p1_3_student_projection_exposes_no_private_or_frozen_staff_evidence(client: TestClient, session_factory):
    """P1-3: Student projection strictly excludes internal notes, creator ID, and raw/frozen ML evidence."""
    with session_factory() as db_session:
        lecturer = models.User(name="Dr. Privacy", email="priv@test.com", password_hash=hash_password("p"), role="lecturer")
        student = models.User(name="Student Priv", email="spriv@test.com", password_hash=hash_password("p"), role="student")
        course = models.Course(name="Ethics 101", code="ETH101", credit_hours=3)
        db_session.add_all([lecturer, student, course])
        db_session.commit()

        course.lecturer_id = lecturer.id
        db_session.add(models.Enrollment(student_id=student.id, course_id=course.id, status="active"))
        db_session.commit()

        interv = models.Intervention(
            student_id=student.id,
            course_id=course.id,
            created_by=lecturer.id,
            intervention_type="academic_support",
            internal_note="Private staff note about student performance.",
            student_message="Shared student encouragement message.",
            status="open",
            frozen_risk_score=0.85,
            frozen_risk_level="High",
            frozen_cutoff_day=42,
            frozen_features_snapshot='{"Days_Active": 3}',
            frozen_explanation_snapshot='{"top_features": ["Days_Active"]}',
            snapshot_status="valid",
        )
        db_session.add(interv)
        db_session.commit()

        stu_id = student.id
        int_id = interv.id

    student_token = _get_token(stu_id, "student")

    res = client.get(
        f"/api/v1/interventions/{int_id}",
        headers={"Authorization": f"Bearer {student_token}"},
    )
    assert res.status_code == 200, res.text
    data = res.json()

    # Verify student projection fields
    assert data["student_message"] == "Shared student encouragement message."
    assert "internal_note" not in data
    assert "created_by" not in data
    assert "frozen_risk_score" not in data
    assert "frozen_risk_level" not in data
    assert "frozen_features_snapshot" not in data
    assert "frozen_explanation_snapshot" not in data
    assert "snapshot_status" not in data


def test_p1_3_legacy_row_resolution_with_and_without_frozen_evidence(client: TestClient, session_factory):
    """P1-3: Legacy NULL rows resolve to 'valid' if frozen_risk_score exists, or 'unavailable' if absent (never false 'valid')."""
    with session_factory() as db_session:
        lecturer = models.User(name="Dr. Legacy", email="legacy@test.com", password_hash=hash_password("p"), role="lecturer")
        student = models.User(name="Student Legacy", email="slegacy@test.com", password_hash=hash_password("p"), role="student")
        course = models.Course(name="History 101", code="HIS101", credit_hours=3)
        db_session.add_all([lecturer, student, course])
        db_session.commit()

        course.lecturer_id = lecturer.id
        db_session.add(models.Enrollment(student_id=student.id, course_id=course.id, status="active"))
        db_session.commit()

        # Legacy row 1: HAS frozen evidence, snapshot_status is NULL
        interv_with_evidence = models.Intervention(
            student_id=student.id,
            course_id=course.id,
            created_by=lecturer.id,
            intervention_type="academic_support",
            internal_note="Legacy with evidence",
            status="open",
            frozen_risk_score=0.75,
            frozen_risk_level="High",
            frozen_cutoff_day=42,
            snapshot_status=None,
        )
        # Legacy row 2: NO frozen evidence, snapshot_status is NULL
        interv_without_evidence = models.Intervention(
            student_id=student.id,
            course_id=course.id,
            created_by=lecturer.id,
            intervention_type="academic_support",
            internal_note="Legacy without evidence",
            status="open",
            frozen_risk_score=None,
            frozen_risk_level=None,
            frozen_cutoff_day=42,
            snapshot_status=None,
        )
        db_session.add_all([interv_with_evidence, interv_without_evidence])
        db_session.commit()

        lec_id = lecturer.id
        id_with = interv_with_evidence.id
        id_without = interv_without_evidence.id

    token = _get_token(lec_id, "lecturer")

    # Staff fetches row 1 (with evidence): must resolve to 'valid'
    res1 = client.get(f"/api/v1/interventions/{id_with}", headers={"Authorization": f"Bearer {token}"})
    assert res1.status_code == 200, res1.text
    assert res1.json()["snapshot_status"] == "valid"

    # Staff fetches row 2 (without evidence): must resolve to 'unavailable', NEVER false 'valid'
    res2 = client.get(f"/api/v1/interventions/{id_without}", headers={"Authorization": f"Bearer {token}"})
    assert res2.status_code == 200, res2.text
    assert res2.json()["snapshot_status"] == "unavailable"


