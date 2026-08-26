"""Leakage-free temporal early-risk model training script.

Trains models at cutoffs T in {14, 28, 42} study-days.
Prevents target and entity leakage via StratifiedGroupKFold (grouped by id_student)
and temporal holdout.
"""
from __future__ import annotations

import os
import argparse
import joblib
import numpy as np
import pandas as pd
from sklearn.pipeline import Pipeline
from sklearn.impute import SimpleImputer
from sklearn.preprocessing import StandardScaler
from sklearn.ensemble import RandomForestClassifier
from sklearn.metrics import accuracy_score, roc_auc_score, average_precision_score
from sklearn.model_selection import StratifiedGroupKFold
import warnings

warnings.filterwarnings("ignore")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODELS = os.path.join(ROOT, "Saved_Models")
OULAD_DIR = os.path.join(ROOT, "Training_Data")

os.makedirs(MODELS, exist_ok=True)

CUTOFFS = [14, 28, 42]
CATEGORICAL_COLS = ["imd_band", "age_band", "highest_education", "disability"]
NUMERIC_COLS = ["num_of_prev_attempts", "studied_credits", "date_registration"]


def load_raw_data() -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    si = pd.read_csv(os.path.join(OULAD_DIR, "studentInfo.csv"))
    sr = pd.read_csv(os.path.join(OULAD_DIR, "studentRegistration.csv"))
    sa = pd.read_csv(os.path.join(OULAD_DIR, "studentAssessment.csv"))
    asm = pd.read_csv(os.path.join(OULAD_DIR, "assessments.csv"))
    return si, sr, sa, asm


def build_features(
    si: pd.DataFrame,
    sr: pd.DataFrame,
    sa: pd.DataFrame,
    asm: pd.DataFrame,
    T: int,
    verbose: bool = False,
) -> tuple[pd.DataFrame, list[str]]:
    """Build censored feature matrix at study-day cutoff T.

    Strict temporal censoring: only events on or before T are observable.
    """
    if verbose:
        print(f"\n--- Data Cardinality Tracking (Cutoff T={T}) ---")
        print(f"Raw studentInfo: {len(si)} rows ({si['id_student'].nunique()} distinct students)")
        print(f"Raw studentRegistration: {len(sr)} rows ({sr['id_student'].nunique()} distinct students)")
        print(f"Raw studentAssessment: {len(sa)} rows")
        print(f"Raw assessments: {len(asm)} rows")

    # 1. Merge registration demographics: (code_module, code_presentation, id_student)
    df = si.merge(sr, on=["code_module", "code_presentation", "id_student"], how="left")
    if verbose:
        print(f"After si.merge(sr): {len(df)} rows ({df['id_student'].nunique()} distinct students)")
        assert len(df) == len(si), f"Unintended row multiplication in si.merge(sr): {len(df)} vs {len(si)}"

    # Filter out students whose outcome was already realized before T (unregistered before T)
    valid = df[df["date_unregistration"].isna() | (df["date_unregistration"] >= T)].copy()
    valid["at_risk"] = valid["final_result"].isin(["Withdrawn", "Fail"]).astype(int)

    if verbose:
        print(f"Valid cohort after filtering date_unregistration < {T}: {len(valid)} rows ({valid['id_student'].nunique()} distinct students)")

    # 2. Merge assessments: sa with asm by id_assessment
    asm_sa = sa.merge(asm, on="id_assessment", how="left")
    if verbose:
        print(f"After sa.merge(asm): {len(asm_sa)} rows")
        assert len(asm_sa) == len(sa), f"Unintended row multiplication in sa.merge(asm): {len(asm_sa)} vs {len(sa)}"

    key = ["code_module", "code_presentation", "id_student"]

    # Strict censoring flags:
    # Only assessments with date <= T are considered DUE before T
    # Only submissions with date_submitted <= T are considered SUBMITTED before T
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

    # Submissions occurring on or before T (for mean lateness & early submissions)
    submitted = asm_sa_t[asm_sa_t["submitted_before_T"] == 1]
    agg_lat = submitted.groupby(key).agg(
        mean_lateness=("lateness", "mean"),
    ).reset_index()

    early_sub = asm_sa_t[(asm_sa_t["submitted_before_T"] == 1) & (asm_sa_t["due_before_T"] == 0)]
    agg_early = early_sub.groupby(key).agg(
        early_submissions_count=("id_assessment", "count"),
    ).reset_index()

    # Merge aggregates to valid cohort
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

    # Censored submission rate: explicit NaN when no opportunity (NEVER silent 0.0)
    res["submission_rate"] = np.where(
        res["has_assessment_opportunity"] == 1,
        res["num_submitted_of_due"] / res["num_due"],
        np.nan,
    )

    # Weighted score: explicit NaN when no opportunity / 0 weight (NEVER silent 0.0)
    res["weighted_score"] = np.where(
        (res["has_assessment_opportunity"] == 1) & (res["sum_weight"] > 0),
        res["sum_weighted_score"] / res["sum_weight"],
        np.nan,
    )

    # Base feature list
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

    # One-hot encode demographics
    res = pd.get_dummies(res, columns=CATEGORICAL_COLS, dummy_na=True, drop_first=False)
    encoded_cols = sorted([
        c for c in res.columns
        if any(c.startswith(prefix + "_") for prefix in CATEGORICAL_COLS)
    ])

    feature_cols = numeric_features + encoded_cols
    return res, feature_cols


def bootstrap_ci(
    y_true: np.ndarray,
    y_pred: np.ndarray,
    y_proba: np.ndarray,
    groups: np.ndarray,
    n_resamples: int = 2000,
    random_state: int = 42,
) -> dict[str, list[float]]:
    """Vectorized group bootstrap percentile intervals.

    Draws whole id_student groups via group multiplicities / sample_weight in O(G)
    per iteration without repeated array lookups.
    """
    rng = np.random.RandomState(random_state)
    group_ids, group_codes = np.unique(groups, return_inverse=True)
    num_groups = len(group_ids)

    accs: list[float] = []
    rocs: list[float] = []
    prs: list[float] = []

    for _ in range(n_resamples):
        sampled_group_indices = rng.choice(num_groups, size=num_groups, replace=True)
        group_counts = np.bincount(sampled_group_indices, minlength=num_groups)
        sample_weight = group_counts[group_codes].astype(float)

        # Ensure both classes are present in the sampled non-zero weights
        pos_weight = np.sum(sample_weight[y_true == 1])
        neg_weight = np.sum(sample_weight[y_true == 0])
        if pos_weight > 0 and neg_weight > 0:
            accs.append(accuracy_score(y_true, y_pred, sample_weight=sample_weight))
            rocs.append(roc_auc_score(y_true, y_proba, sample_weight=sample_weight))
            prs.append(average_precision_score(y_true, y_proba, sample_weight=sample_weight))

    return {
        "accuracy": [float(v) for v in np.percentile(accs, [2.5, 97.5])] if accs else [float("nan"), float("nan")],
        "roc_auc": [float(v) for v in np.percentile(rocs, [2.5, 97.5])] if rocs else [float("nan"), float("nan")],
        "pr_auc": [float(v) for v in np.percentile(prs, [2.5, 97.5])] if prs else [float("nan"), float("nan")],
    }


def train_and_evaluate(
    T: int,
    si: pd.DataFrame,
    sr: pd.DataFrame,
    sa: pd.DataFrame,
    asm: pd.DataFrame,
    n_resamples: int = 2000,
) -> dict:
    print(f"\n{'='*70}\n[ML-1] CUTOFF T = {T} STUDY-DAYS\n{'='*70}")
    data, feature_cols = build_features(si, sr, sa, asm, T, verbose=True)

    no_opp = data[data["has_assessment_opportunity"] == 0]
    print(f"\n[Subgroup] No assessment opportunity: {len(no_opp)} / {len(data)} ({len(no_opp)/len(data)*100:.2f}%)")
    print(f"[Subgroup] No opportunity at-risk rate: {no_opp['at_risk'].mean()*100:.2f}%")

    X = data[feature_cols].copy()
    y = data["at_risk"].values
    groups = data["id_student"].values

    # 1. Primary: StratifiedGroupKFold (grouped on id_student)
    sgkf = StratifiedGroupKFold(n_splits=5, shuffle=True, random_state=42)
    oof_pred = np.zeros(len(y))
    oof_proba = np.zeros(len(y))
    fold_accs, fold_rocs, fold_prs = [], [], []

    for fold_idx, (train_idx, test_idx) in enumerate(sgkf.split(X, y, groups)):
        train_groups = set(groups[train_idx])
        test_groups = set(groups[test_idx])
        # Assert strict entity disjointness
        overlap = train_groups.intersection(test_groups)
        assert len(overlap) == 0, f"Entity leakage detected in fold {fold_idx}: {len(overlap)} overlapping students"

        X_train, y_train = X.iloc[train_idx], y[train_idx]
        X_test, y_test = X.iloc[test_idx], y[test_idx]

        pipe = Pipeline([
            ("imputer", SimpleImputer(strategy="median")),
            ("scaler", StandardScaler()),
            ("rf", RandomForestClassifier(n_estimators=100, random_state=42, n_jobs=-1)),
        ])
        pipe.fit(X_train, y_train)

        pred = pipe.predict(X_test)
        proba = pipe.predict_proba(X_test)[:, 1]

        oof_pred[test_idx] = pred
        oof_proba[test_idx] = proba

        fold_accs.append(accuracy_score(y_test, pred))
        fold_rocs.append(roc_auc_score(y_test, proba))
        fold_prs.append(average_precision_score(y_test, proba))

    oof_acc = accuracy_score(y, oof_pred)
    oof_roc = roc_auc_score(y, oof_proba)
    oof_pr = average_precision_score(y, oof_proba)

    print("\n[Primary 5-Fold StratifiedGroupKFold CV Results]")
    print(f"Fold Accuracy spread: {np.min(fold_accs):.4f} (min) / {np.median(fold_accs):.4f} (med) / {np.max(fold_accs):.4f} (max)")
    print(f"Fold ROC-AUC spread : {np.min(fold_rocs):.4f} (min) / {np.median(fold_rocs):.4f} (med) / {np.max(fold_rocs):.4f} (max)")
    print(f"Fold PR-AUC spread  : {np.min(fold_prs):.4f} (min) / {np.median(fold_prs):.4f} (med) / {np.max(fold_prs):.4f} (max)")

    print(f"\nComputing group-level bootstrap 95% CIs (n_resamples={n_resamples})...")
    cis = bootstrap_ci(y, oof_pred, oof_proba, groups, n_resamples=n_resamples, random_state=42)

    print(f"OOF Accuracy : {oof_acc:.4f}  (95% CI: [{cis['accuracy'][0]:.4f}, {cis['accuracy'][1]:.4f}])")
    print(f"OOF ROC-AUC  : {oof_roc:.4f}  (95% CI: [{cis['roc_auc'][0]:.4f}, {cis['roc_auc'][1]:.4f}])")
    print(f"OOF PR-AUC   : {oof_pr:.4f}  (95% CI: [{cis['pr_auc'][0]:.4f}, {cis['pr_auc'][1]:.4f}])")

    # 2. Secondary: Temporal Holdout (earlier presentations -> later presentations)
    presentations = sorted(data["code_presentation"].unique())
    train_pres = [p for p in presentations if p.startswith("2013")]
    test_pres = [p for p in presentations if p.startswith("2014")]

    temp_metrics = {}
    if train_pres and test_pres:
        train_mask = data["code_presentation"].isin(train_pres)
        test_mask = data["code_presentation"].isin(test_pres)

        X_tr, y_tr = X[train_mask], y[train_mask]
        X_te, y_te = X[test_mask], y[test_mask]

        pipe_temp = Pipeline([
            ("imputer", SimpleImputer(strategy="median")),
            ("scaler", StandardScaler()),
            ("rf", RandomForestClassifier(n_estimators=100, random_state=42, n_jobs=-1)),
        ])
        pipe_temp.fit(X_tr, y_tr)
        pred_temp = pipe_temp.predict(X_te)
        proba_temp = pipe_temp.predict_proba(X_te)[:, 1]

        temp_metrics = {
            "train_presentations": train_pres,
            "test_presentations": test_pres,
            "train_size": len(X_tr),
            "test_size": len(X_te),
            "accuracy": accuracy_score(y_te, pred_temp),
            "roc_auc": roc_auc_score(y_te, proba_temp),
            "pr_auc": average_precision_score(y_te, proba_temp),
        }
        print(f"\n[Secondary Temporal Holdout: Train {train_pres} ({len(X_tr)} rows) -> Test {test_pres} ({len(X_te)} rows)]")
        print(f"Temporal Accuracy : {temp_metrics['accuracy']:.4f}")
        print(f"Temporal ROC-AUC  : {temp_metrics['roc_auc']:.4f}")
        print(f"Temporal PR-AUC   : {temp_metrics['pr_auc']:.4f}")

    # 3. Fit final production model on all valid data at cutoff T
    pipe_final = Pipeline([
        ("imputer", SimpleImputer(strategy="median")),
        ("scaler", StandardScaler()),
        ("rf", RandomForestClassifier(n_estimators=100, random_state=42, n_jobs=-1)),
    ])
    pipe_final.fit(X, y)

    # Save to distinct new artifacts (never overwriting legacy models)
    model_path = os.path.join(MODELS, f"early_risk_T{T}_pipeline.joblib")
    features_path = os.path.join(MODELS, f"early_risk_T{T}_features.joblib")
    joblib.dump(pipe_final, model_path, compress=3)
    joblib.dump(feature_cols, features_path)
    print(f"\nSaved new artifact: {model_path}")
    print(f"Saved feature list: {features_path}")

    return {
        "T": T,
        "observations": len(data),
        "distinct_students": data["id_student"].nunique(),
        "accuracy": oof_acc,
        "roc_auc": oof_roc,
        "pr_auc": oof_pr,
        "ci": cis,
        "temporal": temp_metrics,
        "no_opp_count": len(no_opp),
        "no_opp_rate": len(no_opp) / len(data),
    }


def main():
    parser = argparse.ArgumentParser(description="Train ML-1 early risk models")
    parser.add_argument("--resamples", type=int, default=2000, help="Number of bootstrap resamples for CI")
    parser.add_argument("--cutoff", type=int, default=None, choices=CUTOFFS, help="Specific cutoff day")
    args = parser.parse_args()

    si, sr, sa, asm = load_raw_data()
    cutoffs = [args.cutoff] if args.cutoff else CUTOFFS

    results = []
    for T in cutoffs:
        res = train_and_evaluate(T, si, sr, sa, asm, n_resamples=args.resamples)
        results.append(res)

    print("\n" + "=" * 70)
    print("ML-1 SUMMARY OF RESULTS")
    print("=" * 70)
    for r in results:
        T = r["T"]
        ci = r["ci"]
        temp = r["temporal"]
        print(f"\nCutoff T={T} study-days:")
        print(f"  Observations: {r['observations']} (distinct students: {r['distinct_students']})")
        print(f"  Primary StratifiedGroupKFold (OOF):")
        print(f"    Accuracy: {r['accuracy']:.4f} [95% CI: {ci['accuracy'][0]:.4f}, {ci['accuracy'][1]:.4f}]")
        print(f"    ROC-AUC : {r['roc_auc']:.4f} [95% CI: {ci['roc_auc'][0]:.4f}, {ci['roc_auc'][1]:.4f}]")
        print(f"    PR-AUC  : {r['pr_auc']:.4f} [95% CI: {ci['pr_auc'][0]:.4f}, {ci['pr_auc'][1]:.4f}]")
        if temp:
            print(f"  Secondary Temporal Holdout (2013 -> 2014):")
            print(f"    Accuracy: {temp['accuracy']:.4f}")
            print(f"    ROC-AUC : {temp['roc_auc']:.4f}")
            print(f"    PR-AUC  : {temp['pr_auc']:.4f}")


if __name__ == "__main__":
    main()
