"""
Intervention Tracking API Routes (Phase INT-1)

Implements early-risk-driven academic intervention tracking with:
- Strict role-based authorization (Admin / Lecturer / Student)
- Separate serializers: Student view strictly excludes internal_note & staff metadata
- Immutable frozen prediction/explanation snapshot
- Actionable academic/engagement intervention boundary enforcement
- Audit-compliant non-destructive lifecycle (no hard deletion)
"""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from auth import get_current_user
from database import get_db
from utils.audit import audit_log_event
import models
import schemas

import logging

logger = logging.getLogger("edusmart.interventions")

router = APIRouter(prefix="/interventions", tags=["Interventions"])

VALID_INTERVENTION_TYPES = {
    "academic_support",
    "assignment_extension",
    "mentoring",
    "study_plan",
    "attendance_check",
    "custom",
}

# Protected/demographic terms that must never be used as intervention categories or bases
DISALLOWED_DISCRIMINATORY_TYPES = {
    "gender",
    "age",
    "disability",
    "imd_band",
    "region",
    "deprivation",
    "race",
    "ethnicity",
}


def _serialize_staff_intervention(intervention: models.Intervention, db: Session) -> dict[str, Any]:
    student = db.query(models.User).filter(models.User.id == intervention.student_id).first()
    course = db.query(models.Course).filter(models.Course.id == intervention.course_id).first()
    creator = db.query(models.User).filter(models.User.id == intervention.created_by).first()

    features_json = None
    if intervention.frozen_features_snapshot:
        try:
            features_json = json.loads(intervention.frozen_features_snapshot)
        except Exception:
            features_json = intervention.frozen_features_snapshot

    explanation_json = None
    if intervention.frozen_explanation_snapshot:
        try:
            explanation_json = json.loads(intervention.frozen_explanation_snapshot)
        except Exception:
            explanation_json = intervention.frozen_explanation_snapshot

    return {
        "id": intervention.id,
        "student_id": intervention.student_id,
        "student_name": student.name if student else None,
        "student_email": student.email if student else None,
        "course_id": intervention.course_id,
        "course_name": course.name if course else None,
        "created_by": intervention.created_by,
        "creator_name": creator.name if creator else None,
        "intervention_type": intervention.intervention_type,
        "internal_note": intervention.internal_note,
        "student_message": intervention.student_message,
        "status": intervention.status,
        "opened_at": intervention.opened_at,
        "closed_at": intervention.closed_at,
        "outcome": intervention.outcome,
        "frozen_risk_score": intervention.frozen_risk_score,
        "frozen_risk_level": intervention.frozen_risk_level,
        "frozen_cutoff_day": intervention.frozen_cutoff_day,
        "frozen_features_snapshot": features_json,
        "frozen_explanation_snapshot": explanation_json,
        "snapshot_status": getattr(intervention, "snapshot_status", None) or ("valid" if intervention.frozen_risk_score is not None else "unavailable"),
        "created_at": intervention.created_at,
        "updated_at": intervention.updated_at,
    }


def _serialize_student_intervention(intervention: models.Intervention, db: Session) -> dict[str, Any]:
    course = db.query(models.Course).filter(models.Course.id == intervention.course_id).first()
    # Explicit student projection: internal_note, created_by, and raw snapshots are strictly excluded
    return {
        "id": intervention.id,
        "course_id": intervention.course_id,
        "course_name": course.name if course else None,
        "intervention_type": intervention.intervention_type,
        "student_message": intervention.student_message,
        "status": intervention.status,
        "opened_at": intervention.opened_at,
        "closed_at": intervention.closed_at,
        "outcome": intervention.outcome,
        "created_at": intervention.created_at,
    }


@router.post("", response_model=schemas.InterventionStaffResponse, status_code=status.HTTP_201_CREATED)
def create_intervention(
    payload: schemas.InterventionCreate,
    current_user: models.User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """
    Create a new intervention tied to a student's early-risk context.
    Lecturers can only create interventions for students enrolled in courses they teach.
    Captures an immutable, SERVER-OWNED frozen snapshot of the early-risk evidence.
    """
    if current_user.role not in ("admin", "lecturer"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only lecturers and administrators can create interventions.",
        )

    # Validate course existence and ownership
    course = db.query(models.Course).filter(models.Course.id == payload.course_id).first()
    if not course:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Course not found.")

    if current_user.role == "lecturer" and course.lecturer_id != current_user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You can only create interventions for courses you teach.",
        )

    # Validate student enrollment
    enrollment = (
        db.query(models.Enrollment)
        .filter(
            models.Enrollment.student_id == payload.student_id,
            models.Enrollment.course_id == payload.course_id,
        )
        .first()
    )
    if not enrollment:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Student is not enrolled in this course.",
        )

    # Validate intervention type for safety & ethics
    itype = payload.intervention_type.strip().lower()
    for disallowed in DISALLOWED_DISCRIMINATORY_TYPES:
        if disallowed in itype:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Interventions cannot be categorized by demographic attribute '{disallowed}'. Use actionable academic/engagement categories.",
            )

    cutoff_day = payload.cutoff_day if payload.cutoff_day in (14, 28, 42) else 42

    # SERVER-OWNED SNAPSHOT: Compute prediction and explanation directly on the server
    frozen_risk_score = None
    frozen_risk_level = None
    frozen_features_str = None
    frozen_explanation_str = None
    snapshot_status = "valid"

    try:
        from routes.prediction_routes import early_risk_pipelines, early_risk_features, MODELS_DIR
        from ml.early_risk_features import build_features_for_student_db
        from ml.tree_explainer import explain_prediction
        import joblib

        pipeline = early_risk_pipelines.get(cutoff_day)
        feature_names = early_risk_features.get(cutoff_day)

        if pipeline is None or feature_names is None:
            pipe_path = MODELS_DIR / f"early_risk_T{cutoff_day}_pipeline.joblib"
            feat_path = MODELS_DIR / f"early_risk_T{cutoff_day}_features.joblib"
            if pipe_path.exists() and feat_path.exists():
                pipeline = joblib.load(pipe_path)
                feature_names = joblib.load(feat_path)
                early_risk_pipelines[cutoff_day] = pipeline
                early_risk_features[cutoff_day] = feature_names

        if pipeline is not None and feature_names is not None:
            df_features, metadata = build_features_for_student_db(
                db=db,
                student_id=payload.student_id,
                course_id=payload.course_id,
                cutoff_day=cutoff_day,
                expected_feature_names=feature_names,
            )
            probabilities = pipeline.predict_proba(df_features)[0]
            prediction = int(pipeline.predict(df_features)[0])
            risk_prob = float(probabilities[1]) if len(probabilities) > 1 else (1.0 if prediction == 1 else 0.0)
            frozen_risk_score = round(risk_prob, 4)
            frozen_risk_level = "High" if risk_prob >= 0.5 else "Low"

            # Features snapshot (clean serializable dict with NaN -> None)
            features_dict = {}
            for col in df_features.columns:
                val = df_features.iloc[0][col]
                try:
                    import math
                    import pandas as pd
                    if pd.isna(val) or (isinstance(val, float) and (math.isnan(val) or math.isinf(val))):
                        features_dict[col] = None
                    elif isinstance(val, (int, float)):
                        features_dict[col] = float(val)
                    else:
                        features_dict[col] = str(val)
                except Exception:
                    features_dict[col] = None
            frozen_features_str = json.dumps(features_dict)

            if metadata.get("has_assessment_opportunity"):
                exp_res = explain_prediction(pipeline, df_features, top_k=5)
                frozen_explanation_str = json.dumps(exp_res)
        else:
            snapshot_status = "unavailable"
            logger.info(
                "ML model files for T%s unavailable for intervention snapshot (student_id=%s, course_id=%s)",
                cutoff_day, payload.student_id, payload.course_id
            )
            audit_log_event(
                event_type="INTERVENTION_SNAPSHOT_DEGRADED",
                user_id=current_user.id,
                role=current_user.role,
                resource="intervention",
                action="snapshot",
                status="degraded",
                details={
                    "student_id": payload.student_id,
                    "course_id": payload.course_id,
                    "cutoff_day": cutoff_day,
                    "reason": f"Model pipeline T{cutoff_day} unavailable",
                },
            )
    except Exception as e:
        snapshot_status = "degraded"
        err_type = type(e).__name__
        logger.warning(
            "Intervention ML snapshot computation failed (student_id=%s, course_id=%s): %s",
            payload.student_id, payload.course_id, err_type
        )
        audit_log_event(
            event_type="INTERVENTION_SNAPSHOT_DEGRADED",
            user_id=current_user.id,
            role=current_user.role,
            resource="intervention",
            action="snapshot",
            status="degraded",
            details={
                "student_id": payload.student_id,
                "course_id": payload.course_id,
                "cutoff_day": cutoff_day,
                "error_type": err_type,
            },
        )

    now = datetime.utcnow()
    new_intervention = models.Intervention(
        student_id=payload.student_id,
        course_id=payload.course_id,
        created_by=current_user.id,
        intervention_type=payload.intervention_type,
        internal_note=payload.internal_note,
        student_message=payload.student_message,
        status="open",
        opened_at=now,
        closed_at=None,
        outcome=None,
        frozen_risk_score=frozen_risk_score,
        frozen_risk_level=frozen_risk_level,
        frozen_cutoff_day=cutoff_day,
        frozen_features_snapshot=frozen_features_str,
        frozen_explanation_snapshot=frozen_explanation_str,
        snapshot_status=snapshot_status,
        created_at=now,
        updated_at=now,
    )

    db.add(new_intervention)
    db.commit()
    db.refresh(new_intervention)

    audit_log_event(
        event_type="INTERVENTION_CREATE",
        user_id=current_user.id,
        role=current_user.role,
        resource="intervention",
        action="create",
        status="success" if snapshot_status == "valid" else "degraded",
        details={
            "intervention_id": new_intervention.id,
            "student_id": payload.student_id,
            "course_id": payload.course_id,
            "intervention_type": payload.intervention_type,
            "frozen_risk_level": frozen_risk_level,
            "snapshot_status": snapshot_status,
        },
    )

    return _serialize_staff_intervention(new_intervention, db)


@router.get("")
def list_interventions(
    course_id: Optional[int] = Query(None),
    student_id: Optional[int] = Query(None),
    status_filter: Optional[str] = Query(None, alias="status"),
    current_user: models.User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """
    List interventions with strict role-based authorization:
    - Admin: All interventions.
    - Lecturer: Interventions for courses taught by lecturer.
    - Student: ONLY own interventions (internal_note and staff metadata omitted).
    """
    query = db.query(models.Intervention)

    if current_user.role == "student":
        # Students may only see their own interventions
        query = query.filter(models.Intervention.student_id == current_user.id)
        if course_id:
            query = query.filter(models.Intervention.course_id == course_id)
        if status_filter:
            query = query.filter(models.Intervention.status == status_filter)

        interventions = query.order_by(models.Intervention.created_at.desc()).all()
        return [_serialize_student_intervention(item, db) for item in interventions]

    elif current_user.role == "lecturer":
        # Lecturer may only see interventions for their taught courses
        lecturer_course_ids = [
            c.id for c in db.query(models.Course.id).filter(models.Course.lecturer_id == current_user.id).all()
        ]
        query = query.filter(models.Intervention.course_id.in_(lecturer_course_ids))
        if course_id:
            if course_id not in lecturer_course_ids:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="You do not have permission to view interventions for this course.",
                )
            query = query.filter(models.Intervention.course_id == course_id)
        if student_id:
            query = query.filter(models.Intervention.student_id == student_id)
        if status_filter:
            query = query.filter(models.Intervention.status == status_filter)

        interventions = query.order_by(models.Intervention.created_at.desc()).all()
        return [_serialize_staff_intervention(item, db) for item in interventions]

    elif current_user.role == "admin":
        if course_id:
            query = query.filter(models.Intervention.course_id == course_id)
        if student_id:
            query = query.filter(models.Intervention.student_id == student_id)
        if status_filter:
            query = query.filter(models.Intervention.status == status_filter)

        interventions = query.order_by(models.Intervention.created_at.desc()).all()
        return [_serialize_staff_intervention(item, db) for item in interventions]

    else:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Unauthorized role.")


@router.get("/{intervention_id}")
def get_intervention_by_id(
    intervention_id: int,
    current_user: models.User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """
    Get a single intervention by ID with strict role-based authorization and serializer isolation.
    """
    intervention = db.query(models.Intervention).filter(models.Intervention.id == intervention_id).first()
    if not intervention:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Intervention not found.")

    if current_user.role == "student":
        if intervention.student_id != current_user.id:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied.")
        return _serialize_student_intervention(intervention, db)

    elif current_user.role == "lecturer":
        course = db.query(models.Course).filter(models.Course.id == intervention.course_id).first()
        if not course or course.lecturer_id != current_user.id:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied.")
        return _serialize_staff_intervention(intervention, db)

    elif current_user.role == "admin":
        return _serialize_staff_intervention(intervention, db)

    else:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied.")


@router.patch("/{intervention_id}", response_model=schemas.InterventionStaffResponse)
def update_intervention(
    intervention_id: int,
    payload: schemas.InterventionUpdate,
    current_user: models.User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """
    Update an intervention while open.
    Frozen snapshot fields and creation metadata are strictly immutable.
    Closed interventions cannot be modified.
    Directly closing via PATCH is rejected (must use /close endpoint with required outcome).
    """
    if current_user.role not in ("admin", "lecturer"):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied.")

    intervention = db.query(models.Intervention).filter(models.Intervention.id == intervention_id).first()
    if not intervention:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Intervention not found.")

    if current_user.role == "lecturer":
        course = db.query(models.Course).filter(models.Course.id == intervention.course_id).first()
        if not course or course.lecturer_id != current_user.id:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied.")

    if intervention.status == "closed":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Closed interventions cannot be modified. They are immutable audit records.",
        )

    if payload.status == "closed":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="To close an intervention, use the dedicated POST /api/v1/interventions/{id}/close endpoint with an outcome.",
        )

    if payload.status is not None:
        valid_statuses = {"open", "in_progress"}
        if payload.status not in valid_statuses:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid status '{payload.status}'. Must be one of {valid_statuses}.",
            )
        intervention.status = payload.status

    # Apply updates
    if payload.intervention_type is not None:
        itype = payload.intervention_type.strip().lower()
        for disallowed in DISALLOWED_DISCRIMINATORY_TYPES:
            if disallowed in itype:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail=f"Interventions cannot be categorized by demographic attribute '{disallowed}'.",
                )
        intervention.intervention_type = payload.intervention_type

    if payload.internal_note is not None:
        intervention.internal_note = payload.internal_note

    if payload.student_message is not None:
        intervention.student_message = payload.student_message

    intervention.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(intervention)

    audit_log_event(
        event_type="INTERVENTION_UPDATE",
        user_id=current_user.id,
        role=current_user.role,
        resource="intervention",
        action="update",
        status="success",
        details={
            "intervention_id": intervention.id,
            "student_id": intervention.student_id,
            "course_id": intervention.course_id,
            "status": intervention.status,
            "intervention_type": intervention.intervention_type,
        },
    )

    return _serialize_staff_intervention(intervention, db)


@router.post("/{intervention_id}/close", response_model=schemas.InterventionStaffResponse)
def close_intervention(
    intervention_id: int,
    payload: schemas.InterventionClose,
    current_user: models.User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """
    Close an active intervention with an auditable outcome.
    """
    if current_user.role not in ("admin", "lecturer"):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied.")

    intervention = db.query(models.Intervention).filter(models.Intervention.id == intervention_id).first()
    if not intervention:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Intervention not found.")

    if current_user.role == "lecturer":
        course = db.query(models.Course).filter(models.Course.id == intervention.course_id).first()
        if not course or course.lecturer_id != current_user.id:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied.")

    if intervention.status == "closed":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Intervention is already closed.",
        )

    if not payload.outcome or not payload.outcome.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="A non-empty outcome is required to close an intervention.",
        )

    intervention.status = "closed"
    intervention.closed_at = datetime.utcnow()
    intervention.outcome = payload.outcome.strip()

    if payload.internal_note is not None:
        intervention.internal_note = payload.internal_note

    if payload.student_message is not None:
        intervention.student_message = payload.student_message

    intervention.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(intervention)

    audit_log_event(
        event_type="INTERVENTION_CLOSE",
        user_id=current_user.id,
        role=current_user.role,
        resource="intervention",
        action="close",
        status="success",
        details={
            "intervention_id": intervention.id,
            "student_id": intervention.student_id,
            "course_id": intervention.course_id,
            "outcome": payload.outcome.strip(),
        },
    )

    return _serialize_staff_intervention(intervention, db)


@router.delete("/{intervention_id}")
def delete_intervention(
    intervention_id: int,
    current_user: models.User = Depends(get_current_user),
):
    """
    Hard delete protection: Historical intervention records are auditable and cannot be hard deleted.
    """
    raise HTTPException(
        status_code=status.HTTP_405_METHOD_NOT_ALLOWED,
        detail="Hard delete is prohibited for intervention audit records. Use close or status updates instead.",
    )
