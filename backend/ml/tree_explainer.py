"""Lightweight, deterministic decision-path tree contribution explainer for early-risk Random Forests.

Mathematical Foundation:
For an ensemble of decision trees, each split in a tree shifts the class probability from
parent to child node. Summing these probability delta shifts along the sample's decision path
yields the exact signed contribution of each feature to the final prediction probability:

    P(risk | x) = P_baseline + sum_f (Contribution_f)

Zero external dependencies: implemented using pure scikit-learn tree decision_path & NumPy.
"""
from __future__ import annotations

from typing import Any, Optional
import numpy as np
import pandas as pd

# Metadata & Actionability definitions
FEATURE_METADATA: dict[str, dict[str, Any]] = {
    "submission_rate": {
        "label": "Censored Submission Rate",
        "label_ar": "نسبة تسليم الواجبات المستحقة",
        "is_actionable": True,
        "description": "Proportion of assignments submitted on or before due date.",
    },
    "weighted_score": {
        "label": "Assessment Average Score",
        "label_ar": "متوسط درجات الواجبات",
        "is_actionable": True,
        "description": "Weighted performance score on graded deliverables.",
    },
    "mean_lateness": {
        "label": "Submission Lateness",
        "label_ar": "متوسط التأخر في تسليم الواجبات",
        "is_actionable": True,
        "description": "Average days submitted after assignment deadline.",
    },
    "early_submissions_count": {
        "label": "Early Submissions Count",
        "label_ar": "عدد الواجبات المسلمة مبكراً",
        "is_actionable": True,
        "description": "Submissions made well ahead of future deadlines.",
    },
    "has_assessment_opportunity": {
        "label": "Assessment Opportunity",
        "label_ar": "وجود تقييمات مستحقة",
        "is_actionable": False,
        "description": "Indicator of whether deliverables were due prior to cutoff.",
    },
    "date_registration": {
        "label": "Registration Lead Time",
        "label_ar": "توقيت التسجيل في المادة",
        "is_actionable": False,
        "description": "Days registered relative to module start date.",
    },
    "num_of_prev_attempts": {
        "label": "Previous Course Attempts",
        "label_ar": "عدد المحاولات السابقة للمادة",
        "is_actionable": False,
        "description": "Historical attempts on this course.",
    },
    "studied_credits": {
        "label": "Total Studied Credits",
        "label_ar": "إجمالي الساعات الدراسية المسجلة",
        "is_actionable": False,
        "description": "Study load / module credit volume.",
    },
}


def _py(val: Any) -> Any:
    """Convert NumPy types to standard Python primitives for JSON encoding."""
    if val is None or pd.isna(val):
        return None
    if isinstance(val, (np.integer, int)):
        return int(val)
    if isinstance(val, (np.floating, float)):
        return float(val)
    if isinstance(val, (np.bool_, bool)):
        return bool(val)
    return str(val)


def _get_feature_meta(col: str) -> dict[str, Any]:
    """Resolve human-readable label, Arabic label, and actionability for a feature column."""
    if col in FEATURE_METADATA:
        return FEATURE_METADATA[col]

    if col.startswith("age_band_"):
        band = col[len("age_band_"):]
        return {
            "label": f"Age Group ({band})",
            "label_ar": f"الفئة العمرية ({band})",
            "is_actionable": False,
            "description": "Demographic age cohort.",
        }
    if col.startswith("highest_education_"):
        edu = col[len("highest_education_"):]
        return {
            "label": f"Prior Education ({edu})",
            "label_ar": f"المستوى التعليمي السابق ({edu})",
            "is_actionable": False,
            "description": "Prior educational qualification level.",
        }
    if col.startswith("disability_"):
        dis = col[len("disability_"):]
        return {
            "label": f"Disability Declared ({dis})",
            "label_ar": f"الإعاقة المعلنة ({dis})",
            "is_actionable": False,
            "description": "Self-declared disability status.",
        }
    if col.startswith("imd_band_"):
        imd = col[len("imd_band_"):]
        return {
            "label": f"Socio-economic Deprivation Band ({imd})",
            "label_ar": f"المؤشر الاجتماعي والاقتصادي ({imd})",
            "is_actionable": False,
            "description": "Index of multiple deprivation decile band.",
        }

    return {
        "label": col.replace("_", " ").title(),
        "label_ar": col,
        "is_actionable": False,
        "description": col,
    }


def explain_prediction(
    pipeline: Any,
    feature_names: list[str],
    df_sample: pd.DataFrame,
    top_k: int = 5,
) -> dict[str, Any]:
    """
    Compute exact decision-path feature contributions for a single observation.

    Parameters:
    - pipeline: scikit-learn Pipeline containing 'imputer', 'scaler', and 'rf' steps.
    - feature_names: List of feature names in column order.
    - df_sample: Single-row DataFrame matching feature_names.
    - top_k: Maximum number of top signed contributions to return.

    Returns:
    Dict containing baseline probability, predicted probability, reconciliation residual,
    and top-K signed feature contributions.
    """
    imputer = pipeline.named_steps.get("imputer")
    scaler = pipeline.named_steps.get("scaler")
    rf = pipeline.named_steps.get("rf") or pipeline.named_steps.get("clf")

    if rf is None:
        raise ValueError("Pipeline does not contain a supported tree ensemble step ('rf' or 'clf').")

    # Step 1: Preprocess sample through imputer and scaler
    sample_df = df_sample[feature_names].copy()
    raw_values = {col: _py(sample_df[col].iloc[0]) for col in feature_names}

    X_mat = sample_df.values
    if imputer is not None:
        X_mat = imputer.transform(X_mat)
    if scaler is not None:
        X_mat = scaler.transform(X_mat)

    # Step 2: Extract prediction probabilities
    rf_probs = rf.predict_proba(X_mat)[0]
    # Risk probability (class 1: at-risk / fail or withdrawn)
    predicted_risk_prob = float(rf_probs[1]) if len(rf_probs) > 1 else float(rf_probs[0])

    n_estimators = len(rf.estimators_)
    n_features = len(feature_names)
    total_contributions = np.zeros(n_features, dtype=np.float64)
    total_base_prob = 0.0

    # Step 3: Traverse exact decision paths for each tree estimator via scikit-learn decision_path
    for est in rf.estimators_:
        tree = est.tree_
        node_values = tree.value[:, 0, :]  # Shape: (n_nodes, n_classes)
        probs = node_values / node_values.sum(axis=1, keepdims=True)
        risk_probs = probs[:, 1] if probs.shape[1] > 1 else probs[:, 0]

        # Root node baseline prior for this tree
        total_base_prob += float(risk_probs[0])

        dp = est.decision_path(X_mat).toarray()[0]
        node_indices = np.where(dp == 1)[0]

        for i in range(len(node_indices) - 1):
            curr_node = int(node_indices[i])
            next_node = int(node_indices[i + 1])
            feat_idx = int(tree.feature[curr_node])
            delta_p = float(risk_probs[next_node] - risk_probs[curr_node])
            total_contributions[feat_idx] += delta_p

    baseline_prob = float(total_base_prob / n_estimators)
    feature_contributions = total_contributions / n_estimators

    # Exact mathematical identity: baseline + sum(contributions) == predicted_risk_prob
    reconstructed_prob = float(baseline_prob + feature_contributions.sum())
    reconciliation_residual = float(abs(reconstructed_prob - predicted_risk_prob))

    # Step 4: Format all contributions
    contributions_list = []
    for idx, col in enumerate(feature_names):
        contrib = float(feature_contributions[idx])
        meta = _get_feature_meta(col)
        direction = "increases_risk" if contrib > 1e-6 else ("decreases_risk" if contrib < -1e-6 else "neutral")

        contributions_list.append({
            "feature_name": col,
            "feature_label": meta["label"],
            "feature_label_ar": meta["label_ar"],
            "feature_value": raw_values.get(col),
            "contribution": float(round(contrib, 5)),
            "direction": direction,
            "is_actionable": bool(meta["is_actionable"]),
            "description": meta.get("description", ""),
        })

    # Sort by absolute magnitude of contribution descending
    sorted_contributions = sorted(contributions_list, key=lambda x: abs(x["contribution"]), reverse=True)
    top_contributions = sorted_contributions[:top_k]

    return {
        "baseline_probability": float(round(baseline_prob, 4)),
        "predicted_risk_probability": float(round(predicted_risk_prob, 4)),
        "reconstructed_probability": float(round(reconstructed_prob, 4)),
        "reconciliation_residual": float(round(reconciliation_residual, 8)),
        "top_contributions": top_contributions,
        "all_contributions": sorted_contributions,
        "method": "tree_decision_path_decomposition",
    }
