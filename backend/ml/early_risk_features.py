"""Shared early-risk feature extraction library for training and live serving.

Ensures strict train/serve parity:
1. One shared feature contract for study-day cutoffs T in {14, 28, 42}.
2. Identical calculation of assessment opportunity, censored submission rate,
   weighted score, mean lateness, and registration lead time.
3. Explicit missingness handling (NaN) when no assessment opportunity exists.
"""
from __future__ import annotations

import datetime
from typing import Any, Optional
import numpy as np
import pandas as pd
from sqlalchemy.orm import Session

CUTOFFS = [14, 28, 42]
CATEGORICAL_COLS = ["imd_band", "age_band", "highest_education", "disability"]
NUMERIC_COLS = ["num_of_prev_attempts", "studied_credits", "date_registration"]


def map_age_to_band(age: Optional[int]) -> str:
    """Map integer age to demographic age band."""
    if age is None or pd.isna(age):
        return "nan"
    try:
        age_int = int(age)
        if age_int < 35:
            return "0-35"
        elif 35 <= age_int < 55:
            return "35-55"
        else:
            return "55<="
    except (ValueError, TypeError):
        return "nan"


def map_education_to_band(edu: Optional[str]) -> str:
    """Normalize education string to standard category."""
    if not edu or pd.isna(edu):
        return "nan"
    s = str(edu).strip().lower()
    if "post" in s or "phd" in s or "master" in s:
        return "Post Graduate Qualification"
    elif "he" in s or "bachelor" in s or "degree" in s or "higher" in s or "جامع" in s or "بكالوريوس" in s:
        return "HE Qualification"
    elif "a level" in s or "equivalent" in s or "ثانوي" in s or "high school" in s:
        return "A Level or Equivalent"
    elif "lower" in s or "متوسط" in s or "middle" in s:
        return "Lower Than A Level"
    elif "no formal" in s or "none" in s or "لا يوجد" in s:
        return "No Formal quals"
    return "HE Qualification"


def map_disability(disability: Optional[str]) -> str:
    """Normalize disability indicator."""
    if not disability or pd.isna(disability):
        return "nan"
    s = str(disability).strip().upper()
    if s in ("Y", "YES", "1", "TRUE", "نعم"):
        return "Y"
    elif s in ("N", "NO", "0", "FALSE", "لا"):
        return "N"
    return "nan"


def map_imd_band(imd: Optional[str]) -> str:
    """Normalize IMD band."""
    if not imd or pd.isna(imd):
        return "nan"
    s = str(imd).strip()
    return s


def build_features_from_tables(
    si: pd.DataFrame,
    sr: pd.DataFrame,
    sa: pd.DataFrame,
    asm: pd.DataFrame,
    T: int,
    verbose: bool = False,
) -> tuple[pd.DataFrame, list[str]]:
    """Build censored feature matrix at study-day cutoff T from tabular data (training side)."""
    if verbose:
        print(f"\n--- Data Cardinality Tracking (Cutoff T={T}) ---")
        print(f"Raw studentInfo: {len(si)} rows ({si['id_student'].nunique()} distinct students)")
        print(f"Raw studentRegistration: {len(sr)} rows ({sr['id_student'].nunique()} distinct students)")
        print(f"Raw studentAssessment: {len(sa)} rows")
        print(f"Raw assessments: {len(asm)} rows")

    # 1. Merge registration demographics
    df = si.merge(sr, on=["code_module", "code_presentation", "id_student"], how="left")
    if verbose:
        print(f"After si.merge(sr): {len(df)} rows ({df['id_student'].nunique()} distinct students)")
        assert len(df) == len(si), f"Row inflation in si.merge(sr): {len(df)} vs {len(si)}"

    # Exclude students who unregistered before cutoff T
    valid = df[df["date_unregistration"].isna() | (df["date_unregistration"] >= T)].copy()
    valid["at_risk"] = valid["final_result"].isin(["Withdrawn", "Fail"]).astype(int)

    if verbose:
        print(f"Valid cohort after filtering date_unregistration < {T}: {len(valid)} rows ({valid['id_student'].nunique()} distinct students)")

    # 2. Merge assessments
    asm_sa = sa.merge(asm, on="id_assessment", how="left")
    if verbose:
        print(f"After sa.merge(asm): {len(asm_sa)} rows")
        assert len(asm_sa) == len(sa), f"Row inflation in sa.merge(asm): {len(asm_sa)} vs {len(sa)}"

    key = ["code_module", "code_presentation", "id_student"]

    asm_sa_t = asm_sa.copy()
    asm_sa_t["due_before_T"] = (asm_sa_t["date"] <= T).astype(int)
    asm_sa_t["submitted_before_T"] = (asm_sa_t["date_submitted"] <= T).astype(int)
    asm_sa_t["lateness"] = asm_sa_t["date_submitted"] - asm_sa_t["date"]

    # Assessments due before T
    due = asm_sa_t[asm_sa_t["due_before_T"] == 1]
    agg_due = due.groupby(key).agg(
        num_due=("id_assessment", "count"),
        num_submitted_of_due=("submitted_before_T", "sum"),
        sum_weighted_score=("score", lambda x: (x * (due.loc[x.index, "weight"] / 100)).sum()),
        sum_weight=("weight", "sum"),
    ).reset_index()

    # Submissions on or before T
    submitted = asm_sa_t[asm_sa_t["submitted_before_T"] == 1]
    agg_lat = submitted.groupby(key).agg(
        mean_lateness=("lateness", "mean"),
    ).reset_index()

    early_sub = asm_sa_t[(asm_sa_t["submitted_before_T"] == 1) & (asm_sa_t["due_before_T"] == 0)]
    agg_early = early_sub.groupby(key).agg(
        early_submissions_count=("id_assessment", "count"),
    ).reset_index()

    res = (
        valid
        .merge(agg_due, on=key, how="left")
        .merge(agg_lat, on=key, how="left")
        .merge(agg_early, on=key, how="left")
    )
    if verbose:
        print(f"After merging assessment aggregates: {len(res)} rows ({res['id_student'].nunique()} distinct students)")
        assert len(res) == len(valid), "Row count changed after aggregate merge"

    # Deterministic handling of assessment opportunity
    res["num_due"] = res["num_due"].fillna(0)
    res["has_assessment_opportunity"] = (res["num_due"] > 0).astype(int)
    res["early_submissions_count"] = res["early_submissions_count"].fillna(0)

    # Censored submission rate (explicit NaN when no opportunity)
    res["submission_rate"] = np.where(
        res["has_assessment_opportunity"] == 1,
        res["num_submitted_of_due"] / res["num_due"],
        np.nan,
    )

    # Weighted score (explicit NaN when no opportunity / 0 weight)
    res["weighted_score"] = np.where(
        (res["has_assessment_opportunity"] == 1) & (res["sum_weight"] > 0),
        res["sum_weighted_score"] / res["sum_weight"],
        np.nan,
    )

    numeric_features = [
        "submission_rate",
        "has_assessment_opportunity",
        "weighted_score",
        "mean_lateness",
        "early_submissions_count",
        "date_registration",
        "num_of_prev_attempts",
        "studied_credits",
    ]

    res = pd.get_dummies(res, columns=CATEGORICAL_COLS, dummy_na=True, drop_first=False)
    encoded_cols = sorted([
        c for c in res.columns
        if any(c.startswith(prefix + "_") for prefix in CATEGORICAL_COLS)
    ])

    feature_cols = numeric_features + encoded_cols
    return res, feature_cols


def build_features_from_student_records(
    user_dict: dict[str, Any],
    enrollment_dict: dict[str, Any],
    course_dict: dict[str, Any],
    grades_list: list[dict[str, Any]],
    cutoff_day: int,
    expected_feature_names: list[str],
) -> pd.DataFrame:
    """Build single-student feature vector matching the expected training feature columns."""
    # 1. Base numeric demographics (explicit NaN if not available at runtime)
    num_prev_raw = user_dict.get("num_of_prev_attempts")
    num_of_prev_attempts = float(num_prev_raw) if num_prev_raw is not None and not pd.isna(num_prev_raw) else np.nan

    studied_credits_raw = user_dict.get("studied_credits")
    studied_credits = float(studied_credits_raw) if studied_credits_raw is not None and not pd.isna(studied_credits_raw) else np.nan

    reg_raw = enrollment_dict.get("date_registration")
    date_registration = float(reg_raw) if reg_raw is not None and not pd.isna(reg_raw) else np.nan

    # Categoricals (never derive IMD from geographic region)
    age_band = map_age_to_band(user_dict.get("age") or user_dict.get("age_band"))
    highest_education = map_education_to_band(user_dict.get("highest_education"))
    disability = map_disability(user_dict.get("disability"))
    imd_band = map_imd_band(user_dict.get("imd_band"))

    # 2. Assessment aggregates censored at cutoff_day
    num_due = 0
    num_submitted_of_due = 0
    sum_weighted_score = 0.0
    sum_weight = 0.0
    latenesses: list[float] = []
    early_submissions_count = 0

    for g in grades_list:
        due_day = g.get("due_day")
        submitted_day = g.get("submitted_day")
        score = g.get("score")
        weight = float(g.get("weight") or 1.0)

        # Skip if missing due_day or if assessment type is final/exam
        atype = str(g.get("assessment_type") or "").strip().lower()
        if atype in ("exam", "final", "final exam"):
            continue

        if due_day is not None:
            if due_day <= cutoff_day:
                num_due += 1
                if submitted_day is not None and submitted_day <= cutoff_day:
                    num_submitted_of_due += 1
                    if score is not None:
                        sum_weighted_score += float(score) * (weight / 100.0)
                        sum_weight += weight

        if submitted_day is not None and submitted_day <= cutoff_day:
            if due_day is not None:
                latenesses.append(float(submitted_day - due_day))
                if due_day > cutoff_day:
                    early_submissions_count += 1

    has_assessment_opportunity = 1 if num_due > 0 else 0
    submission_rate = (num_submitted_of_due / num_due) if has_assessment_opportunity == 1 else np.nan
    weighted_score = (sum_weighted_score / sum_weight) if (has_assessment_opportunity == 1 and sum_weight > 0) else np.nan
    mean_lateness = float(np.mean(latenesses)) if latenesses else np.nan

    # Build row dict
    row: dict[str, Any] = {
        "submission_rate": submission_rate,
        "has_assessment_opportunity": has_assessment_opportunity,
        "weighted_score": weighted_score,
        "mean_lateness": mean_lateness,
        "early_submissions_count": early_submissions_count,
        "date_registration": date_registration,
        "num_of_prev_attempts": num_of_prev_attempts,
        "studied_credits": studied_credits,
    }

    # Populate one-hot demographic columns
    for col in expected_feature_names:
        if col in row:
            continue
        if col.startswith("age_band_"):
            val = col[len("age_band_"):]
            row[col] = 1 if age_band == val else 0
        elif col.startswith("highest_education_"):
            val = col[len("highest_education_"):]
            row[col] = 1 if highest_education == val else 0
        elif col.startswith("disability_"):
            val = col[len("disability_"):]
            row[col] = 1 if disability == val else 0
        elif col.startswith("imd_band_"):
            val = col[len("imd_band_"):]
            row[col] = 1 if imd_band == val else 0
        else:
            row[col] = 0

    df_out = pd.DataFrame([row])
    available_cols = [c for c in expected_feature_names if c in df_out.columns]
    return df_out[available_cols]


def build_features_for_student_db(
    db: Session,
    student_id: int,
    course_id: int,
    cutoff_day: int,
    expected_feature_names: list[str],
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Load records from database and build feature vector for a student/course pair."""
    import models

    user = db.query(models.User).filter(models.User.id == student_id).first()
    if not user:
        raise ValueError(f"Student with id {student_id} not found")

    course = db.query(models.Course).filter(models.Course.id == course_id).first()
    if not course:
        raise ValueError(f"Course with id {course_id} not found")

    enrollment = db.query(models.Enrollment).filter(
        models.Enrollment.student_id == student_id,
        models.Enrollment.course_id == course_id,
    ).first()
    if not enrollment:
        raise ValueError(f"Student {student_id} is not enrolled in course {course_id}")

    grades = db.query(models.Grade).filter(
        models.Grade.student_id == student_id,
        models.Grade.course_id == course_id,
    ).all()

    # Calculate exact registration lead time if Course.start_date and Enrollment.created_at exist; else NaN
    date_reg: float = np.nan
    if course.start_date:
        created = getattr(enrollment, "created_at", None)
        if created and hasattr(created, "date"):
            date_reg = float((created.date() - course.start_date).days)
        elif created and isinstance(created, datetime.date):
            date_reg = float((created - course.start_date).days)

    user_dict = {
        "id_student": user.id,
        "age": user.age,
        "highest_education": user.highest_education,
        "disability": getattr(user, "disability", None),
        "imd_band": None,  # Geographic region is never used as IMD deprivation band
        "num_of_prev_attempts": getattr(user, "num_of_prev_attempts", None),
        "studied_credits": getattr(user, "studied_credits", None),
    }

    enrollment_dict = {
        "date_registration": date_reg,
    }

    course_dict: dict[str, Any] = {}

    grades_list = [
        {
            "assessment_type": g.assessment_type,
            "due_day": g.due_day,
            "submitted_day": g.submitted_day,
            "score": g.score,
            "weight": g.weight or 1.0,
        }
        for g in grades
    ]

    df_features = build_features_from_student_records(
        user_dict=user_dict,
        enrollment_dict=enrollment_dict,
        course_dict=course_dict,
        grades_list=grades_list,
        cutoff_day=cutoff_day,
        expected_feature_names=expected_feature_names,
    )

    # Determine assessment opportunity at cutoff
    has_opp = any(
        g.due_day is not None
        and g.due_day <= cutoff_day
        and str(g.assessment_type or "").strip().lower() not in ("exam", "final", "final exam")
        for g in grades
    )

    metadata = {
        "student_id": student_id,
        "course_id": course_id,
        "cutoff_day": cutoff_day,
        "has_assessment_opportunity": has_opp,
        "total_grades_count": len(grades),
    }

    return df_features, metadata
