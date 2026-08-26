"""Unit and regression tests for ML-1 Leakage-Free Temporal Early-Risk Model.

Validates:
1. Censoring at cutoff T (future events do not alter past feature representations).
2. Entity disjointness across folds in StratifiedGroupKFold.
3. Deterministic encoding of no-opportunity states (explicit NaN + flag, never silent 0).
4. Determinism of feature extraction and fold splitting under fixed seed.
5. Vectorized group-level bootstrap confidence interval calculation.
"""
from __future__ import annotations

import os
import sys
import numpy as np
import pandas as pd
import pytest
from sklearn.model_selection import StratifiedGroupKFold

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from scripts.train_early_risk import build_features, bootstrap_ci


@pytest.fixture
def synthetic_ml1_data() -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Create rich synthetic dataset with multiple students per class and repeat enrollments."""
    # 10 distinct students: 5 fail/withdrawn (1), 5 pass/distinction (0)
    # Students 1 and 2 have repeat enrollments across presentations
    si_rows = [
        # At-risk (1): Withdrawn / Fail
        {"id_student": 101, "code_module": "AAA", "code_presentation": "2013J", "gender": "M", "region": "East", "highest_education": "HE", "imd_band": "10-20%", "age_band": "0-35", "num_of_prev_attempts": 0, "studied_credits": 60, "disability": "N", "final_result": "Withdrawn"},
        {"id_student": 101, "code_module": "BBB", "code_presentation": "2014J", "gender": "M", "region": "East", "highest_education": "HE", "imd_band": "10-20%", "age_band": "0-35", "num_of_prev_attempts": 1, "studied_credits": 60, "disability": "N", "final_result": "Fail"},
        {"id_student": 102, "code_module": "AAA", "code_presentation": "2013J", "gender": "F", "region": "South", "highest_education": "A Level", "imd_band": "20-30%", "age_band": "0-35", "num_of_prev_attempts": 0, "studied_credits": 60, "disability": "N", "final_result": "Fail"},
        {"id_student": 103, "code_module": "AAA", "code_presentation": "2014B", "gender": "M", "region": "North", "highest_education": "HE", "imd_band": "30-40%", "age_band": "35-55", "num_of_prev_attempts": 0, "studied_credits": 120, "disability": "Y", "final_result": "Withdrawn"},
        {"id_student": 104, "code_module": "BBB", "code_presentation": "2013J", "gender": "F", "region": "West", "highest_education": "Postgrad", "imd_band": "40-50%", "age_band": "55<=", "num_of_prev_attempts": 2, "studied_credits": 60, "disability": "N", "final_result": "Fail"},
        {"id_student": 105, "code_module": "BBB", "code_presentation": "2014B", "gender": "M", "region": "East", "highest_education": "A Level", "imd_band": "50-60%", "age_band": "0-35", "num_of_prev_attempts": 0, "studied_credits": 60, "disability": "N", "final_result": "Withdrawn"},

        # Non-risk (0): Pass / Distinction
        {"id_student": 201, "code_module": "AAA", "code_presentation": "2013J", "gender": "F", "region": "East", "highest_education": "HE", "imd_band": "60-70%", "age_band": "0-35", "num_of_prev_attempts": 0, "studied_credits": 60, "disability": "N", "final_result": "Pass"},
        {"id_student": 201, "code_module": "BBB", "code_presentation": "2014J", "gender": "F", "region": "East", "highest_education": "HE", "imd_band": "60-70%", "age_band": "0-35", "num_of_prev_attempts": 0, "studied_credits": 60, "disability": "N", "final_result": "Distinction"},
        {"id_student": 202, "code_module": "AAA", "code_presentation": "2013J", "gender": "M", "region": "South", "highest_education": "HE", "imd_band": "70-80%", "age_band": "35-55", "num_of_prev_attempts": 0, "studied_credits": 60, "disability": "N", "final_result": "Pass"},
        {"id_student": 203, "code_module": "AAA", "code_presentation": "2014B", "gender": "F", "region": "North", "highest_education": "A Level", "imd_band": "80-90%", "age_band": "0-35", "num_of_prev_attempts": 0, "studied_credits": 120, "disability": "N", "final_result": "Pass"},
        {"id_student": 204, "code_module": "BBB", "code_presentation": "2013J", "gender": "M", "region": "West", "highest_education": "Postgrad", "imd_band": "90-100%", "age_band": "0-35", "num_of_prev_attempts": 0, "studied_credits": 60, "disability": "N", "final_result": "Distinction"},
        {"id_student": 205, "code_module": "BBB", "code_presentation": "2014B", "gender": "F", "region": "East", "highest_education": "HE", "imd_band": "10-20%", "age_band": "0-35", "num_of_prev_attempts": 0, "studied_credits": 60, "disability": "N", "final_result": "Pass"},
    ]
    si = pd.DataFrame(si_rows)

    sr_rows = [
        {"code_module": r["code_module"], "code_presentation": r["code_presentation"], "id_student": r["id_student"], "date_registration": -30, "date_unregistration": np.nan if r["final_result"] != "Withdrawn" else 50}
        for r in si_rows
    ]
    sr = pd.DataFrame(sr_rows)

    # Assessments catalogue
    asm_rows = [
        {"id_assessment": 1001, "code_module": "AAA", "code_presentation": "2013J", "assessment_type": "TMA", "date": 10, "weight": 20},
        {"id_assessment": 1002, "code_module": "AAA", "code_presentation": "2013J", "assessment_type": "TMA", "date": 25, "weight": 30},
        {"id_assessment": 1003, "code_module": "AAA", "code_presentation": "2013J", "assessment_type": "TMA", "date": 40, "weight": 50},
        {"id_assessment": 2001, "code_module": "BBB", "code_presentation": "2013J", "assessment_type": "CMA", "date": 20, "weight": 50},
        {"id_assessment": 2002, "code_module": "BBB", "code_presentation": "2013J", "assessment_type": "TMA", "date": 35, "weight": 50},
        {"id_assessment": 3001, "code_module": "AAA", "code_presentation": "2014B", "assessment_type": "TMA", "date": 15, "weight": 100},
        {"id_assessment": 4001, "code_module": "BBB", "code_presentation": "2014B", "assessment_type": "TMA", "date": 30, "weight": 100},
        {"id_assessment": 5001, "code_module": "BBB", "code_presentation": "2014J", "assessment_type": "TMA", "date": 12, "weight": 50},
    ]
    asm = pd.DataFrame(asm_rows)

    # Student submissions
    sa_rows = [
        # Student 101 on AAA 2013J (due 10, submitted on time day 8 with score 40)
        {"id_assessment": 1001, "id_student": 101, "date_submitted": 8, "is_banked": 0, "score": 40},
        # Student 201 on AAA 2013J (due 10, submitted on time day 10 with score 90; due 25, submitted late day 27 with score 85)
        {"id_assessment": 1001, "id_student": 201, "date_submitted": 10, "is_banked": 0, "score": 90},
        {"id_assessment": 1002, "id_student": 201, "date_submitted": 27, "is_banked": 0, "score": 85},
        # Student 202 on AAA 2013J (due 10, submitted day 9 with score 75)
        {"id_assessment": 1001, "id_student": 202, "date_submitted": 9, "is_banked": 0, "score": 75},
        # Student 104 on BBB 2013J (due 20, submitted day 22 with score 30)
        {"id_assessment": 2001, "id_student": 104, "date_submitted": 22, "is_banked": 0, "score": 30},
        # Student 204 on BBB 2013J (due 20, submitted day 18 with score 95)
        {"id_assessment": 2001, "id_student": 204, "date_submitted": 18, "is_banked": 0, "score": 95},
    ]
    sa = pd.DataFrame(sa_rows)

    return si, sr, sa, asm


def test_no_opportunity_encoding(synthetic_ml1_data):
    """A student with no assessments due before T must yield NaN submission rate and has_assessment_opportunity==0."""
    si, sr, sa, asm = synthetic_ml1_data
    # At T=14, BBB 2013J has assessment 2001 due on day 20 -> 0 assessments due before T=14
    df_feat, _ = build_features(si, sr, sa, asm, T=14)

    # Student 104 is enrolled in BBB 2013J
    s104 = df_feat[(df_feat["id_student"] == 104) & (df_feat["code_presentation"] == "2013J")].iloc[0]
    assert s104["has_assessment_opportunity"] == 0
    assert pd.isna(s104["submission_rate"]), f"Expected NaN submission_rate for no-opportunity, got {s104['submission_rate']}"
    assert pd.isna(s104["weighted_score"]), f"Expected NaN weighted_score for no-opportunity, got {s104['weighted_score']}"

    # Conversely, student 201 in AAA 2013J had assessment 1001 due day 10 <= 14 -> has opportunity
    s201 = df_feat[(df_feat["id_student"] == 201) & (df_feat["code_presentation"] == "2013J")].iloc[0]
    assert s201["has_assessment_opportunity"] == 1
    assert not pd.isna(s201["submission_rate"])
    assert s201["submission_rate"] == 1.0


def test_censoring(synthetic_ml1_data):
    """Injecting assessments and submissions dated after T produces a byte-identical pre-T feature matrix."""
    si, sr, sa, asm = synthetic_ml1_data
    base_feat, cols = build_features(si, sr, sa, asm, T=14)

    # Inject post-T assessments (e.g. date = 60) and post-T submissions (e.g. date_submitted = 55)
    future_asm = pd.DataFrame([
        {"id_assessment": 9999, "code_module": "AAA", "code_presentation": "2013J", "assessment_type": "TMA", "date": 60, "weight": 50},
    ])
    future_sa = pd.DataFrame([
        {"id_assessment": 9999, "id_student": 201, "date_submitted": 55, "is_banked": 0, "score": 100},
        {"id_assessment": 1003, "id_student": 201, "date_submitted": 39, "is_banked": 0, "score": 98},
    ])

    asm_mutated = pd.concat([asm, future_asm], ignore_index=True)
    sa_mutated = pd.concat([sa, future_sa], ignore_index=True)

    mutated_feat, mut_cols = build_features(si, sr, sa_mutated, asm_mutated, T=14)

    assert cols == mut_cols
    pd.testing.assert_frame_equal(base_feat[cols], mutated_feat[mut_cols])


def test_determinism(synthetic_ml1_data):
    """Two independent runs over identical data produce exact bit-level identical feature tables and fold splits."""
    si, sr, sa, asm = synthetic_ml1_data

    f1, c1 = build_features(si, sr, sa, asm, T=28)
    f2, c2 = build_features(si, sr, sa, asm, T=28)

    assert c1 == c2
    pd.testing.assert_frame_equal(f1[c1], f2[c2])

    sgkf1 = StratifiedGroupKFold(n_splits=3, shuffle=True, random_state=42)
    sgkf2 = StratifiedGroupKFold(n_splits=3, shuffle=True, random_state=42)

    X = f1[c1]
    y = f1["at_risk"].values
    groups = f1["id_student"].values

    splits1 = list(sgkf1.split(X, y, groups))
    splits2 = list(sgkf2.split(X, y, groups))

    assert len(splits1) == len(splits2) == 3
    for (tr1, te1), (tr2, te2) in zip(splits1, splits2):
        np.testing.assert_array_equal(tr1, tr2)
        np.testing.assert_array_equal(te1, te2)


def test_entity_disjointness(synthetic_ml1_data):
    """Assert strictly zero id_student overlap between train and test in every cross-validation fold."""
    si, sr, sa, asm = synthetic_ml1_data
    df_feat, cols = build_features(si, sr, sa, asm, T=28)

    X = df_feat[cols]
    y = df_feat["at_risk"].values
    groups = df_feat["id_student"].values

    sgkf = StratifiedGroupKFold(n_splits=3, shuffle=True, random_state=42)

    splits_run = 0
    for fold, (train_idx, test_idx) in enumerate(sgkf.split(X, y, groups)):
        train_students = set(groups[train_idx])
        test_students = set(groups[test_idx])

        overlap = train_students.intersection(test_students)
        assert len(overlap) == 0, f"Entity leakage detected in fold {fold}: {overlap}"
        assert len(train_students) > 0 and len(test_students) > 0
        splits_run += 1

    assert splits_run == 3


def test_ci_method():
    """Verify group-level bootstrap CI with sample weights produces valid bounded intervals in O(G)."""
    # 4 distinct student groups (2 positive, 2 negative)
    groups = np.array([101, 101, 102, 201, 201, 202])
    y_true = np.array([1, 1, 1, 0, 0, 0])
    y_pred = np.array([1, 1, 0, 0, 0, 1])
    y_proba = np.array([0.9, 0.85, 0.4, 0.1, 0.2, 0.6])

    cis = bootstrap_ci(y_true, y_pred, y_proba, groups, n_resamples=100, random_state=42)

    for metric in ("accuracy", "roc_auc", "pr_auc"):
        assert metric in cis
        low, high = cis[metric]
        assert not np.isnan(low) and not np.isnan(high)
        assert 0.0 <= low <= high <= 1.0
