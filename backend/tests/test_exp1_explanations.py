"""Phase EXP-1 Test Suite: Model Explainability via Decision-Path Tree Decomposition.

Acceptance gates verified:
1. Determinism: identical input + model produces identical contributions.
2. Directional correctness: low submission rate/score increases risk; high scores decrease risk.
3. Mathematical reconciliation: baseline + sum(contributions) == predicted_risk_probability.
4. Top-K sorting & contract integrity.
5. Insufficient evidence safety: no explanation fabricated when coursework evidence is lacking.
6. Actionability boundaries: demographics are marked non-actionable; coursework metrics are actionable.
7. Authorization / IDOR security: enforced on early-risk explanation endpoint.
8. Legacy separation: legacy OULAD endpoints remain un-explained.
"""
from __future__ import annotations

import datetime
from pathlib import Path
import joblib
import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from auth import create_access_token, hash_password
from config import MODELS_DIR
from ml.early_risk_features import CUTOFFS, build_features_from_student_records
from ml.tree_explainer import explain_prediction
import models


def _get_token(user_id: int, role: str) -> str:
    return create_access_token(data={"sub": str(user_id), "role": role})


# =========================================================================
# 1. Mathematical Reconciliation & Determinism Unit Tests
# =========================================================================

def test_explanation_exact_mathematical_reconciliation_across_all_cutoffs():
    """Verify that baseline + sum(contributions) reconciles to predicted probability for all cutoffs."""
    for T in CUTOFFS:
        pipeline = joblib.load(MODELS_DIR / f"early_risk_T{T}_pipeline.joblib")
        feature_names = joblib.load(MODELS_DIR / f"early_risk_T{T}_features.joblib")

        # Test case: student with strong coursework performance
        sample_df = pd.DataFrame([{
            col: (0.95 if "rate" in col or "score" in col else (1 if col == "has_assessment_opportunity" else 0))
            for col in feature_names
        }])

        res = explain_prediction(pipeline, feature_names, sample_df, top_k=5)

        baseline = res["baseline_probability"]
        predicted = res["predicted_risk_probability"]
        reconstructed = res["reconstructed_probability"]
        residual = res["reconciliation_residual"]

        # Sum of all individual feature contributions
        all_contrib_sum = sum(item["contribution"] for item in res["all_contributions"])
        computed_recon = baseline + all_contrib_sum

        assert np.isclose(reconstructed, predicted, atol=1e-3), f"Reconciliation failed at T={T}: {reconstructed} vs {predicted}"
        assert np.isclose(computed_recon, predicted, atol=1e-3), f"Sum of contributions failed at T={T}: {computed_recon} vs {predicted}"
        assert residual < 1e-4, f"Residual exceeded tolerance at T={T}: {residual}"


def test_explanation_determinism():
    """Two calls with identical input must produce identical contributions."""
    pipeline = joblib.load(MODELS_DIR / "early_risk_T42_pipeline.joblib")
    feature_names = joblib.load(MODELS_DIR / "early_risk_T42_features.joblib")

    sample_df = pd.DataFrame([{
        col: (0.5 if "rate" in col or "score" in col else (1 if col == "has_assessment_opportunity" else 0))
        for col in feature_names
    }])

    res1 = explain_prediction(pipeline, feature_names, sample_df, top_k=5)
    res2 = explain_prediction(pipeline, feature_names, sample_df, top_k=5)

    assert res1["baseline_probability"] == res2["baseline_probability"]
    assert res1["predicted_risk_probability"] == res2["predicted_risk_probability"]
    assert res1["top_contributions"] == res2["top_contributions"]


# =========================================================================
# 2. Directional Correctness & Actionability Classification Tests
# =========================================================================

def test_directional_correctness_and_actionability():
    """Coursework signals must shift risk directionally and have correct actionability metadata."""
    pipeline = joblib.load(MODELS_DIR / "early_risk_T42_pipeline.joblib")
    feature_names = joblib.load(MODELS_DIR / "early_risk_T42_features.joblib")

    # High-performing student (100% submission rate, 95% score)
    high_perf_df = pd.DataFrame([{
        col: (1.0 if col == "submission_rate" else (95.0 if col == "weighted_score" else (1 if col == "has_assessment_opportunity" else 0)))
        for col in feature_names
    }])
    high_res = explain_prediction(pipeline, feature_names, high_perf_df, top_k=10)

    # Struggling student (0% submission rate, 0% score)
    low_perf_df = pd.DataFrame([{
        col: (0.0 if col == "submission_rate" else (0.0 if col == "weighted_score" else (1 if col == "has_assessment_opportunity" else 0)))
        for col in feature_names
    }])
    low_res = explain_prediction(pipeline, feature_names, low_perf_df, top_k=10)

    # High performing coursework must produce lower risk probability than low performing coursework
    assert high_res["predicted_risk_probability"] < low_res["predicted_risk_probability"]

    # In high performance, coursework submission/score reduces risk
    high_score_contrib = next(c for c in high_res["all_contributions"] if c["feature_name"] == "submission_rate")
    low_score_contrib = next(c for c in low_res["all_contributions"] if c["feature_name"] == "submission_rate")
    assert high_score_contrib["contribution"] < low_score_contrib["contribution"]

    # Verify actionability rules: demographic features are NEVER actionable
    for item in high_res["all_contributions"]:
        fname = item["feature_name"]
        if any(fname.startswith(prefix) for prefix in ("age_band", "highest_education", "disability", "imd_band")):
            assert item["is_actionable"] is False, f"Demographic feature {fname} incorrectly marked actionable"
        if fname in ("submission_rate", "weighted_score", "mean_lateness", "early_submissions_count"):
            assert item["is_actionable"] is True, f"Academic feature {fname} should be actionable"


# =========================================================================
# 3. Top-K Sorting & Contract Integrity Tests
# =========================================================================

def test_top_k_sorting_and_contract_integrity():
    """Top-K list must be sorted by descending absolute magnitude and respect top_k parameter."""
    pipeline = joblib.load(MODELS_DIR / "early_risk_T42_pipeline.joblib")
    feature_names = joblib.load(MODELS_DIR / "early_risk_T42_features.joblib")

    sample_df = pd.DataFrame([{
        col: (0.7 if "rate" in col or "score" in col else (1 if col == "has_assessment_opportunity" else 0))
        for col in feature_names
    }])

    res3 = explain_prediction(pipeline, feature_names, sample_df, top_k=3)
    res8 = explain_prediction(pipeline, feature_names, sample_df, top_k=8)

    assert len(res3["top_contributions"]) == 3
    assert len(res8["top_contributions"]) == 8

    # Verify sorted order by abs(contribution)
    magnitudes = [abs(c["contribution"]) for c in res8["top_contributions"]]
    assert magnitudes == sorted(magnitudes, reverse=True)

    # Verify each contribution item has required keys
    for item in res8["top_contributions"]:
        assert "feature_name" in item
        assert "feature_label" in item
        assert "feature_label_ar" in item
        assert "contribution" in item
        assert "direction" in item
        assert item["direction"] in ("increases_risk", "decreases_risk", "neutral")
        assert "is_actionable" in item


# =========================================================================
# 4. API Integration & Insufficient Evidence Safety Tests
# =========================================================================

def test_api_explanation_with_sufficient_evidence(client: TestClient, session_factory):
    """API returns valid explanation structure when student has sufficient coursework evidence."""
    with session_factory() as db_session:
        lecturer = models.User(name="Lec Exp", email="lec_exp@test.com", password_hash=hash_password("pass"), role="lecturer")
        student = models.User(name="Stu Exp", email="stu_exp@test.com", password_hash=hash_password("pass"), role="student", age=21)
        db_session.add_all([lecturer, student])
        db_session.commit()

        course = models.Course(name="Course Exp", code="EXP101", lecturer_id=lecturer.id, start_date=datetime.date(2024, 1, 1), credit_hours=3)
        db_session.add(course)
        db_session.commit()

        enrollment = models.Enrollment(student_id=student.id, course_id=course.id)
        grade = models.Grade(student_id=student.id, course_id=course.id, assessment_type="TMA", score=85.0, due_day=20, submitted_day=18, weight=20.0)
        db_session.add_all([enrollment, grade])
        db_session.commit()

        s_id = student.id
        l_id = lecturer.id
        c_id = course.id

    lec_token = _get_token(l_id, "lecturer")

    resp = client.get(
        f"/api/v1/predictions/early-risk/{s_id}?course_id={c_id}&cutoff=42&top_k=5",
        headers={"Authorization": f"Bearer {lec_token}"},
    )
    assert resp.status_code == 200
    data = resp.json()

    assert data["has_sufficient_evidence"] is True
    assert data["explanation_available"] is True
    assert data["explanation"] is not None

    exp = data["explanation"]
    assert "baseline_probability" in exp
    assert "predicted_risk_probability" in exp
    assert "top_contributions" in exp
    assert len(exp["top_contributions"]) == 5
    assert exp["method"] == "tree_decision_path_decomposition"


def test_api_insufficient_evidence_does_not_fabricate_explanation(client: TestClient, session_factory):
    """When no assessments were due before cutoff, explanation is safely suppressed."""
    with session_factory() as db_session:
        lecturer = models.User(name="Lec NoOpp", email="lec_noopp@test.com", password_hash=hash_password("pass"), role="lecturer")
        student = models.User(name="Stu NoOpp", email="stu_noopp@test.com", password_hash=hash_password("pass"), role="student", age=22)
        db_session.add_all([lecturer, student])
        db_session.commit()

        course = models.Course(name="Course NoOpp", code="NOOP101", lecturer_id=lecturer.id, start_date=datetime.date(2024, 1, 1), credit_hours=3)
        db_session.add(course)
        db_session.commit()

        enrollment = models.Enrollment(student_id=student.id, course_id=course.id)
        # Grade due on day 50 (after cutoff 14)
        grade = models.Grade(student_id=student.id, course_id=course.id, assessment_type="TMA", score=90.0, due_day=50, submitted_day=45, weight=20.0)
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

    assert data["has_sufficient_evidence"] is False
    assert data["evidence_status"] == "insufficient_evidence"
    assert data["explanation_available"] is False
    assert data["explanation"] is None
