# routes/prediction_routes.py - مسارات التنبؤ بالذكاء الاصطناعي
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, List, Optional
import joblib
import numpy as np
import pandas as pd
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from auth import get_current_user, get_lecturer
from config import AXI_MODEL_PATH, AXI_SCALER_PATH, MODELS_DIR, OULAD_MODEL_PATH, OULAD_SCALER_PATH
from database import get_db
from ml.early_risk_features import CUTOFFS, build_features_for_student_db
from ml.tree_explainer import explain_prediction
from utils.audit import audit_log_event
import models
import schemas

router = APIRouter(prefix="/predictions", tags=["AI Predictions"])

# Canonical legacy OULAD feature order
OULAD_FEATURE_ORDER = [
    "Weighted_grade", "Pass_rate", "Score_tma", "Score_cma",
    "Sum_click", "Days_Active", "num_of_prev_attempts",
]

# AXI class index -> label
AXI_IDX_TO_CLASS = {0: "L", 1: "M", 2: "H"}

# Global model state
oulad_model: Any = None
oulad_scaler: Any = None
axi_model: Any = None
axi_scaler: Any = None

early_risk_pipelines: dict[int, Any] = {}
early_risk_features: dict[int, list[str]] = {}


def load_models() -> None:
    """تحميل موديلات الذكاء الاصطناعي (Legacy + ML-1 Early Risk)"""
    global oulad_model, oulad_scaler, axi_model, axi_scaler
    global early_risk_pipelines, early_risk_features

    # 1. Load legacy OULAD model & scaler
    try:
        if OULAD_MODEL_PATH.exists() and OULAD_SCALER_PATH.exists():
            loaded = joblib.load(OULAD_MODEL_PATH)
            oulad_model = loaded["model"] if isinstance(loaded, dict) and "model" in loaded else loaded
            oulad_scaler = joblib.load(OULAD_SCALER_PATH)
            print("OULAD model and scaler loaded (legacy module-completion)")
    except Exception as e:
        print(f"Error loading legacy OULAD model: {e}")

    # 2. Load legacy AXI model & scaler
    try:
        if AXI_MODEL_PATH.exists() and AXI_SCALER_PATH.exists():
            axi_model = joblib.load(AXI_MODEL_PATH)
            axi_scaler = joblib.load(AXI_SCALER_PATH)
            print("AXI model and scaler loaded")
    except Exception as e:
        print(f"Error loading AXI model: {e}")

    # 3. Load ML-1 Leakage-Free Temporal Early-Risk Pipelines & Feature Contracts
    for T in CUTOFFS:
        pipe_path = MODELS_DIR / f"early_risk_T{T}_pipeline.joblib"
        feat_path = MODELS_DIR / f"early_risk_T{T}_features.joblib"
        try:
            if pipe_path.exists() and feat_path.exists():
                early_risk_pipelines[T] = joblib.load(pipe_path)
                early_risk_features[T] = joblib.load(feat_path)
                print(f"ML-1 Early Risk model T={T} loaded")
        except Exception as e:
            print(f"Error loading ML-1 model T={T}: {e}")


# =========================================================================
# NEW: ML-1 / ML-2 Authorized Temporal Early-Risk Prediction API
# =========================================================================

@router.get("/early-risk/{student_id}")
def get_early_risk_prediction(
    student_id: int,
    course_id: Optional[int] = Query(None, description="Course ID to predict risk for"),
    cutoff: int = Query(42, description="Censored study-day cutoff (14, 28, or 42)"),
    top_k: int = Query(5, ge=1, le=20, description="Top-K signed feature contributions"),
    current_user: models.User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """
    Authorized Temporal Early-Risk Prediction & Explanation (ML-1 / ML-2 / EXP-1).

    Predicts academic risk using strictly censored features observable on or before cutoff T.
    Enforces student/lecturer ownership and enrollment checks.
    Decomposes the Random Forest prediction into deterministic per-feature signed contributions.
    Explicitly flags insufficient evidence when no assessments were due before cutoff T.
    """
    if cutoff not in CUTOFFS:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid cutoff day {cutoff}. Supported cutoffs are {CUTOFFS}.",
        )

    pipeline = early_risk_pipelines.get(cutoff)
    feature_names = early_risk_features.get(cutoff)

    if pipeline is None or feature_names is None:
        # Attempt just-in-time loading if not loaded during startup
        pipe_path = MODELS_DIR / f"early_risk_T{cutoff}_pipeline.joblib"
        feat_path = MODELS_DIR / f"early_risk_T{cutoff}_features.joblib"
        if pipe_path.exists() and feat_path.exists():
            pipeline = joblib.load(pipe_path)
            feature_names = joblib.load(feat_path)
            early_risk_pipelines[cutoff] = pipeline
            early_risk_features[cutoff] = feature_names
        else:
            raise HTTPException(
                status_code=503,
                detail=f"Early-risk model for cutoff T={cutoff} is not available.",
            )

    # 1. Verify Student Existence
    student = db.query(models.User).filter(models.User.id == student_id).first()
    if not student:
        raise HTTPException(status_code=404, detail=f"Student {student_id} not found")

    # 2. Authorization / IDOR Rules
    if current_user.role == "student":
        # Students can ONLY access their own prediction records
        if current_user.id != student_id:
            raise HTTPException(
                status_code=403,
                detail="Access forbidden: You cannot view risk predictions for other students.",
            )
    elif current_user.role == "lecturer":
        # Lecturers can only access students enrolled in courses they teach
        pass
    elif current_user.role == "admin":
        # Admins have full access
        pass
    else:
        raise HTTPException(status_code=403, detail="Access forbidden")

    # 3. Resolve Target Course
    if course_id is None:
        # Pick the student's active enrollment
        enrollment = db.query(models.Enrollment).filter(
            models.Enrollment.student_id == student_id,
        ).first()
        if not enrollment:
            raise HTTPException(
                status_code=404,
                detail=f"Student {student_id} is not enrolled in any course.",
            )
        resolved_course_id = enrollment.course_id
    else:
        resolved_course_id = course_id
        enrollment = db.query(models.Enrollment).filter(
            models.Enrollment.student_id == student_id,
            models.Enrollment.course_id == resolved_course_id,
        ).first()
        if not enrollment:
            raise HTTPException(
                status_code=404,
                detail=f"Student {student_id} is not enrolled in course {resolved_course_id}.",
            )

    course = db.query(models.Course).filter(models.Course.id == resolved_course_id).first()
    if not course:
        raise HTTPException(status_code=404, detail=f"Course {resolved_course_id} not found")

    # If lecturer, verify course ownership
    if current_user.role == "lecturer":
        if course.lecturer_id != current_user.id:
            raise HTTPException(
                status_code=403,
                detail="Access forbidden: You do not teach this course.",
            )

    # 4. Extract Shared Features (Train/Serve Parity Contract)
    try:
        df_features, metadata = build_features_for_student_db(
            db=db,
            student_id=student_id,
            course_id=resolved_course_id,
            cutoff_day=cutoff,
            expected_feature_names=feature_names,
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Feature extraction error: {str(e)}")

    # 5. Run Inference
    try:
        prediction = int(pipeline.predict(df_features)[0])
        probabilities = pipeline.predict_proba(df_features)[0]
        # Binary target: 1 = At-Risk (Withdrawn/Fail), 0 = Normal (Pass/Distinction)
        risk_probability = float(probabilities[1]) if len(probabilities) > 1 else (1.0 if prediction == 1 else 0.0)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Inference error: {str(e)}")

    has_assessment_opp = metadata["has_assessment_opportunity"]

    # 6. Evidence Sufficiency Gate & EXP-1 Decision-Path Explanation
    if not has_assessment_opp:
        has_sufficient_evidence = False
        evidence_status = "insufficient_evidence"
        explanation_available = False
        explanation = None
        note = (
            f"No graded assessments were due on or before day {cutoff}. "
            "Risk prediction is based on registration demographics only with no observable coursework."
        )
    else:
        has_sufficient_evidence = True
        evidence_status = "sufficient"
        explanation_available = True
        note = f"Temporal early-risk prediction based on observable deliverables on or before day {cutoff}."
        try:
            explanation = explain_prediction(
                pipeline=pipeline,
                feature_names=feature_names,
                df_sample=df_features,
                top_k=top_k,
            )
        except Exception as e:
            explanation_available = False
            explanation = None
            note = f"{note} (Explanation generation error: {str(e)})"

    if risk_probability >= 0.7:
        risk_level = "High"
    elif risk_probability >= 0.4:
        risk_level = "Medium"
    else:
        risk_level = "Low"

    audit_log_event(
        event_type="PREDICTION_ACCESS",
        user_id=current_user.id,
        role=current_user.role,
        resource="early_risk",
        action="predict",
        status="success",
        details={
            "student_id": student_id,
            "course_id": resolved_course_id,
            "cutoff_day": cutoff,
            "is_at_risk": bool(prediction == 1),
            "risk_level": risk_level,
        },
    )

    return {
        "student_id": student_id,
        "course_id": resolved_course_id,
        "cutoff_day": cutoff,
        "is_at_risk": bool(prediction == 1),
        "risk_probability": round(risk_probability, 4),
        "risk_level": risk_level,
        "has_assessment_opportunity": has_assessment_opp,
        "has_sufficient_evidence": has_sufficient_evidence,
        "evidence_status": evidence_status,
        "explanation_available": explanation_available,
        "explanation": explanation,
        "features_used": {k: (None if pd.isna(v) else v) for k, v in df_features.iloc[0].to_dict().items()},
        "model_version": f"early_risk_T{cutoff}_v1",
        "is_legacy": False,
        "note": note,
    }


# =========================================================================
# LEGACY ENDPOINTS (Preserved & Explicitly Labeled as Module-Completion)
# =========================================================================

@router.post("/oulad")
def predict_oulad(
    features_list: List[schemas.StudentFeatureInput],
    current_user: models.User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """
    [LEGACY] Whole-Module Outcome Classification (OULAD).

    WARNING: This endpoint uses full-term aggregated features (Pass_rate, Total Clicks)
    which reflect course completion rather than early risk. Kept for backward compatibility.
    """
    global oulad_model

    if oulad_model is None:
        load_models()

    if oulad_model is None:
        raise HTTPException(status_code=503, detail="OULAD model not loaded")

    input_data = []
    for f in features_list:
        input_data.append({
            'num_of_prev_attempts': f.num_of_prev_attempts,
            'Weighted_grade': f.weighted_grade,
            'Pass_rate': f.pass_rate,
            'Score_tma': f.score_tma,
            'Score_cma': f.score_cma,
            'Sum_click': f.sum_click,
            'Days_Active': f.days_active,
        })

    df = pd.DataFrame(input_data)
    feature_order = OULAD_FEATURE_ORDER

    try:
        df = df[feature_order]
        if oulad_scaler:
            df = pd.DataFrame(oulad_scaler.transform(df), columns=feature_order)
    except Exception as e:
        print(f"Scaling error: {e}")

    try:
        predictions = oulad_model.predict(df)
        probabilities = oulad_model.predict_proba(df)

        results = []
        for i, pred in enumerate(predictions):
            prob_success = float(probabilities[i][1]) if len(probabilities[i]) > 1 else 0.0

            if current_user.role == "lecturer":
                student_feature = db.query(models.StudentFeature).filter(
                    models.StudentFeature.student_id == features_list[i].student_id,
                    models.StudentFeature.course_id == features_list[i].course_id,
                ).first()

                if student_feature:
                    student_feature.prediction = int(pred)
                    student_feature.prediction_probability = prob_success
                    db.commit()

            results.append({
                "student_id": features_list[i].student_id,
                "prediction": int(pred),
                "prediction_label": "Success" if pred == 1 else "Failure",
                "probability": prob_success,
                "is_legacy": True,
                "model_type": "legacy_completion_classification",
            })

        return {"results": results, "is_legacy": True}

    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Prediction error: {str(e)}")


@router.post("/oulad/preprocess")
def predict_oulad_raw(
    data: schemas.OuladRawInput,
    current_user: models.User = Depends(get_current_user),
):
    """
    [LEGACY] Whole-Module Outcome Classification with Preprocessed Input.

    WARNING: Legacy module-completion classifier.
    """
    global oulad_model

    if oulad_model is None:
        raise HTTPException(status_code=503, detail="OULAD model not loaded")

    try:
        input_data = pd.DataFrame([{
            'num_of_prev_attempts': data.prev_failures,
            'Weighted_grade': data.weighted_grade,
            'Pass_rate': data.pass_rate,
            'Score_tma': data.score_tma,
            'Score_cma': data.score_cma,
            'Sum_click': data.sum_click,
            'Days_Active': data.active_days,
        }])

        feature_order = OULAD_FEATURE_ORDER
        input_data = input_data[feature_order]
        if oulad_scaler:
            input_data = pd.DataFrame(oulad_scaler.transform(input_data), columns=feature_order)

        prediction = oulad_model.predict(input_data)[0]
        probabilities = oulad_model.predict_proba(input_data)[0]
        prob_success = float(probabilities[1]) if len(probabilities) > 1 else 0.0

        return {
            "prediction": int(prediction),
            "prediction_label": "Success" if prediction == 1 else "Failure",
            "probability": prob_success,
            "calculated_features": {
                "score_tma": data.score_tma,
                "pass_rate": data.pass_rate,
            },
            "is_legacy": True,
            "model_type": "legacy_completion_classification",
        }

    except Exception as e:
        raise HTTPException(status_code=500, detail=f"OULAD Raw prediction error: {str(e)}")


@router.post("/axi")
def predict_axi(
    raisedhands: int,
    visited_resources: int,
    announcements_view: int,
    discussion: int,
    absence_days: str,
    parent_satisfaction: str,
    current_user: models.User = Depends(get_current_user),
):
    """تنبؤ AXI (مستوى الأداء السلوكي: L/M/H)"""
    global axi_model, axi_scaler

    if axi_model is None or axi_scaler is None:
        raise HTTPException(status_code=503, detail="AXI model not loaded")

    try:
        absence_val = 1 if absence_days.strip() == "Above-7" else 0
        satisfaction_val = 1 if parent_satisfaction.strip() == "Good" else 0

        features = np.array([[
            raisedhands,
            visited_resources,
            announcements_view,
            discussion,
            absence_val,
            satisfaction_val,
        ]])

        features_scaled = axi_scaler.transform(features)
        prediction_probas = axi_model.predict_proba(features_scaled)
        predicted_class_idx = np.argmax(prediction_probas, axis=1)[0]

        predicted_label = AXI_IDX_TO_CLASS.get(predicted_class_idx, "Unknown")

        return {
            "prediction": predicted_label,
            "probabilities": {
                "L": float(prediction_probas[0][0]),
                "M": float(prediction_probas[0][1]),
                "H": float(prediction_probas[0][2]),
            },
        }

    except Exception as e:
        raise HTTPException(status_code=500, detail=f"AXI prediction error: {str(e)}")


@router.post("/student/{student_id}/course/{course_id}")
def predict_for_student(
    student_id: int,
    course_id: int,
    current_user: models.User = Depends(get_lecturer),
    db: Session = Depends(get_db),
):
    """
    [LEGACY] Whole-Module Outcome Prediction for Student/Course.

    WARNING: Computes full-semester aggregates. For early-warning risk prediction,
    use GET /api/v1/predictions/early-risk/{student_id}?course_id={course_id}&cutoff=42.
    """
    global oulad_model

    if oulad_model is None:
        raise HTTPException(status_code=503, detail="OULAD model not loaded")

    course = db.query(models.Course).filter(
        models.Course.id == course_id,
        models.Course.lecturer_id == current_user.id,
    ).first()

    if not course:
        raise HTTPException(status_code=403, detail="You don't teach this course")

    features = db.query(models.StudentFeature).filter(
        models.StudentFeature.student_id == student_id,
        models.StudentFeature.course_id == course_id,
    ).first()

    if not features:
        features = models.StudentFeature(student_id=student_id, course_id=course_id)
        db.add(features)

    from sqlalchemy import func
    vle_stats = db.query(
        func.max(models.StudentVle.date).label('days_active'),
        func.sum(models.StudentVle.sum_click).label('total_clicks'),
    ).filter(
        models.StudentVle.student_id == student_id,
        models.StudentVle.course_id == course_id,
    ).first()

    if vle_stats and vle_stats.days_active is not None:
        features.date = vle_stats.days_active
        features.sum_click = vle_stats.total_clicks if vle_stats.total_clicks else 0

    EXCLUDED_FROM_FEATURES = {"final", "exam", "final exam"}
    grades = db.query(models.Grade).filter(
        models.Grade.student_id == student_id,
        models.Grade.course_id == course_id,
    ).all()

    graded = [
        g for g in grades
        if (g.assessment_type or "").strip().lower() not in EXCLUDED_FROM_FEATURES
    ]

    total_weighted_score = 0.0
    total_weight = 0.0
    for g in graded:
        max_score = g.max_score or 100.0
        normalized = (g.score / max_score) * 100.0 if max_score else 0.0
        weight = g.weight or 1.0
        total_weighted_score += normalized * weight
        total_weight += weight

    if total_weight > 0:
        features.weighted_grade = total_weighted_score / total_weight

    tma_grades = [g.score for g in graded if g.assessment_type == 'TMA']
    if tma_grades:
        features.score_tma = sum(tma_grades) / len(tma_grades)

    cma_grades = [g.score for g in graded if g.assessment_type == 'CMA']
    if cma_grades:
        features.score_cma = sum(cma_grades) / len(cma_grades)

    input_data = pd.DataFrame([{
        'num_of_prev_attempts': features.num_of_prev_attempts,
        'Weighted_grade': features.weighted_grade,
        'Pass_rate': features.pass_rate,
        'Score_tma': features.score_tma,
        'Score_cma': features.score_cma,
        'Sum_click': features.sum_click,
        'Days_Active': features.date,
    }])

    feature_order = OULAD_FEATURE_ORDER
    input_data = input_data[feature_order]
    if oulad_scaler:
        input_data = pd.DataFrame(oulad_scaler.transform(input_data), columns=feature_order)

    prediction = oulad_model.predict(input_data)[0]
    probabilities = oulad_model.predict_proba(input_data)[0]
    prob_success = float(probabilities[1]) if len(probabilities) > 1 else 0.0

    features.prediction = int(prediction)
    features.prediction_probability = prob_success
    db.commit()

    return {
        "student_id": student_id,
        "prediction": int(prediction),
        "prediction_label": "Success" if prediction == 1 else "Failure",
        "probability": prob_success,
        "is_legacy": True,
        "model_type": "legacy_completion_classification",
    }
