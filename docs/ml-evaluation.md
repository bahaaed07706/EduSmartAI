# ML Evaluation Report — EduSmartAI

**Scope:** Evaluation of the baseline models and the newly introduced **ML-1 Leakage-Free Temporal Early-Risk Models** (`Saved_Models/early_risk_T*.joblib`). Legacy baseline models in `Saved_Models/` are preserved untouched.

**Reproducibility:**

```bash
# Legacy baseline evaluation (AXI and historical OULAD)
backend/venv/Scripts/python.exe scripts/evaluate_models.py

# ML-1 Leakage-free temporal training and evaluation
backend/venv/Scripts/python.exe scripts/train_early_risk.py
```

Environment: Python 3.12, scikit-learn 1.7.2.

---

## 1. AXI — Behavioural Engagement (3-class: L / M / H)

**Dataset:** `AXI_Training/xAPI-Edu-Data.csv` (present in repo, 480 rows).  
**Split:** `train_test_split(test_size=0.20, random_state=42, stratify=y)` — as in the notebook.  
**Features (6, in scaler order):** `raisedhands`, `VisITedResources`, `AnnouncementsView`, `Discussion`, `absence_gt7`, `satisfaction_good`.  
**Label encoding:** `{'L': 0, 'M': 1, 'H': 2}` (matches runtime `AXI_IDX_TO_CLASS`).  

**Test set:** n = 96 — class distribution L=26, M=42, H=28.

| Metric | Value |
|---|---|
| Accuracy | **0.7917** |
| Balanced accuracy | 0.7949 |
| Macro F1 | 0.7976 |
| Weighted F1 | 0.7914 |
| ROC-AUC (OVR, macro) | **0.9219** |

| Class | Precision | Recall | F1 | Support |
|---|---|---|---|---|
| L (low) | 0.885 | 0.885 | 0.885 | 26 |
| M (medium) | 0.750 | 0.786 | 0.767 | 42 |
| H (high) | 0.769 | 0.714 | 0.741 | 28 |

Confusion matrix (rows = true L/M/H, cols = predicted):

```
[[23  3  0]
 [ 3 33  6]
 [ 0  8 20]]
```

**Assessment.** These are credible, honest numbers for a small 3-class problem. Errors are ordinally consistent — there is **no L↔H confusion** (0 in both corners); mistakes only occur between neighbouring levels. The model is usable as a coarse engagement signal.

**Caveat:** n=96 test samples is small, so each per-class figure carries a wide confidence interval (±~8–10 points). Treat differences between M and H as noisy.

---

## 2. Legacy OULAD — Whole-Module Outcome (Binary: 1 = Pass/Distinction)

**Dataset:** `Training_Data/*.csv` including `studentVle.csv` (~454 MB, gitignored).  
**Split:** `train_test_split(test_size=0.2, random_state=42)` — no stratify, as in legacy notebook.  
**Features (7, in scaler order):** `Weighted_grade`, `Pass_rate`, `Score_tma`, `Score_cma`, `Sum_click`, `Days_Active`, `num_of_prev_attempts`.  

**Rows after the notebook's cleaning:** 14,054 (from 32,593 student-module records — rows lacking both TMA and CMA scores dropped).  
**Test set:** n = 2,811 — class distribution: 905 not-pass, 1,906 pass.

| Metric | Value |
|---|---|
| Accuracy | **0.9790** |
| Balanced accuracy | 0.9703 |
| Macro F1 | 0.9757 |
| Weighted F1 | 0.9789 |
| ROC-AUC | **0.9937** |
| PR-AUC (average precision) | 0.9954 |

| Class | Precision | Recall | F1 | Support |
|---|---|---|---|---|
| 0 — not pass | 0.988 | 0.946 | 0.967 | 905 |
| 1 — pass | 0.975 | 0.995 | 0.985 | 1,906 |

Confusion matrix (rows = true, cols = predicted):

```
[[ 856   49]
 [  10 1896]]
```

### ⚠️ Replication Note & Inflation Diagnostics for Historical 0.979 Baseline

> **Notice on Reproduction:** The 0.9790 accuracy was **NOT reproduced in this environment** because `Training_Data/studentVle.csv` is absent from git. The legacy script `scripts/evaluate_models.py` skips OULAD when this file is absent. This metric is documented for historical context only and is **not** a same-run comparison.

The historical 97.9% accuracy is heavily inflated and **does not represent early risk prediction**:

| `final_result` | mean `Pass_rate` |
|---|---|
| Withdrawn | 33.59 |
| Fail | 54.59 |
| Pass | 95.67 |
| Distinction | 96.75 |

1. **Target Leakage:** `Pass_rate` (*assessments submitted ÷ total assessments in module*) encodes full course completion, which is post-hoc and tautological with module passing.
2. **Entity Leakage:** 32,593 records come from 28,785 distinct students (3,808 repeat enrollments). The legacy random split allowed rows from the same student to appear in both train and test partitions.
3. **Preprocessing Leakage:** `StandardScaler` was fitted on the entire dataset prior to splitting.
4. **Selection Bias:** 57% of student-module records were dropped due to missing TMA/CMA scores, selectively filtering out disengaged/failing students.

**Conclusion:** The legacy OULAD model separates students who completed a course from those who did not; it cannot predict early risk.

---

## 3. Training ↔ Runtime Parity Check (Legacy Models)

Verified that serving matches training for feature names, order, scaling, and class mapping:

| Check | Result |
|---|---|
| OULAD feature order == `scaler.feature_names_in_` | ✅ matches (locked by test) |
| OULAD `P(success)` uses `classes_[1]` | ✅ `classes_ == [0, 1]` |
| AXI class map `{0:L,1:M,2:H}` == notebook | ✅ matches (locked by test) |
| AXI scaler feature order | ✅ matches |
| Final-exam excluded from features | ✅ `assessment_type != 'Exam'` both sides |

### 🐛 Defect Found and Fixed: `Days_Active` Semantic Mismatch

The training notebook defined `Days_Active = ('date', 'max')` — the **last active study-day index**. The legacy runtime computed `COUNT(DISTINCT date)` — the **number of active days**:

| | mean | median | min | max |
|---|---|---|---|---|
| Training — `max(date)` | 177.3 | 228.0 | −25 | 269 |
| Old runtime — `count(distinct date)` | 61.9 | 47.0 | 1 | 286 |

Correlation between the two is **0.647** (mean gap **115.4**). Runtime was fixed in `backend/routes/prediction_routes.py` to use `func.max(StudentVle.date)`, matching training.

---

## 4. What is *Not* Claimed

- The legacy seed data in `edusmart.db` (`student_features.prediction`) are illustrative synthetic records from `seed_data.py`, not real inferences.
- Probability outputs are ranking scores, not fully calibrated Bayesian likelihoods (Brier score / reliability curves remain future work).
- Legacy models remain in `Saved_Models/` to avoid breaking existing demo routes until ML-2 completes serving migration.

---

## 5. ML-1: Leakage-Free Temporal Early-Risk Models

ML-1 implements strictly censored early-risk prediction at study-day cutoffs $T \in \{14, 28, 42\}$, resolving all target, entity, and evaluation leakages.

### 5.1 Methodology & Integrity Controls
- **Temporal Censoring:** At cutoff day $T$, only events observable on or before $T$ are used (`date <= T` for due assessments, `date_submitted <= T` for submissions). Future events are strictly excluded.
- **Entity-Disjoint Splitting:** Evaluated using **5-Fold `StratifiedGroupKFold`** grouped by `id_student` and stratified by the at-risk label (`final_result in {Withdrawn, Fail}`). Strictly zero `id_student` overlap across folds.
- **Temporal Holdout:** Chronological holdout across presentations: trained on earlier presentations (`2013B`, `2013J`) and evaluated on unseen future presentations (`2014B`, `2014J`).
- **Deterministic No-Opportunity Handling:** When zero assessments are due before $T$, submission rate and weighted score are encoded as explicit `NaN` values with a companion indicator `has_assessment_opportunity = 0`. They are **never imputed as 0.0 or treated as failure**.
- **Pipeline Isolation:** Imputation (`SimpleImputer(strategy="median")`) and scaling (`StandardScaler`) are fit exclusively inside each training fold via `sklearn.Pipeline`.
- **Confidence Intervals:** 95% group-bootstrap percentile intervals computed over 2,000 resamples by drawing whole `id_student` clusters via sample weights.

---

### 5.2 Verified ML-1 Performance Results

| Cutoff | Valid Cohort Obs (Distinct Students) | No-Opportunity Subgroup (% of Cohort) | No-Opp At-Risk Rate | Primary OOF Accuracy (95% CI) | Primary OOF ROC-AUC (95% CI) | Primary OOF PR-AUC (95% CI) | Secondary Temporal Holdout (2013 $\to$ 2014) Acc / ROC / PR |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **$T = 14$** | 28,128 (25,274) | 26,942 (**95.78%**) | 45.58% | **0.5536** [0.5477, 0.5595] | **0.5657** [0.5588, 0.5724] | **0.5051** [0.4958, 0.5139] | `0.5505` / `0.5629` / `0.4987` |
| **$T = 28$** | 27,553 (24,849) | 6,879 (**24.97%**) | 52.83% | **0.6444** [0.6390, 0.6501] | **0.6769** [0.6708, 0.6832] | **0.6112** [0.6016, 0.6210] | `0.6404` / `0.6733` / `0.6070` |
| **$T = 42$** | 27,034 (24,511) | 4,241 (**15.69%**) | 63.07% | **0.6844** [0.6789, 0.6897] | **0.7288** [0.7230, 0.7350] | **0.6883** [0.6792, 0.6968] | `0.6832` / `0.7222` / `0.6710` |

#### Cross-Validation Fold Spread (Min / Median / Max)
- **$T = 14$**: Accuracy `0.5420` / `0.5531` / `0.5642` | ROC-AUC `0.5541` / `0.5608` / `0.5778` | PR-AUC `0.4924` / `0.5119` / `0.5148`
- **$T = 28$**: Accuracy `0.6377` / `0.6451` / `0.6499` | ROC-AUC `0.6665` / `0.6784` / `0.6851` | PR-AUC `0.5863` / `0.6091` / `0.6351`
- **$T = 42$**: Accuracy `0.6791` / `0.6839` / `0.6877` | ROC-AUC `0.7274` / `0.7276` / `0.7314` | PR-AUC `0.6751` / `0.6908` / `0.6968`

---

### 5.3 Operational Interpretation of Checkpoints

1. **Cutoff $T=14$ (Day 14) — Exploratory Only:**
   - **Assessment:** **Insufficient for operational risk prediction.**
   - **Reason:** 95.78% of the cohort has had no assessment due yet. Features consist almost entirely of static registration demographics. An ROC-AUC of **0.5657** is only slightly above random chance (0.50) and should not trigger automated interventions.
2. **Cutoff $T=28$ (Day 28) — Usable Early Indicator:**
   - **Assessment:** **Moderate early-warning signal.**
   - **Reason:** As the first assignments are submitted, the no-opportunity cohort drops to 24.97%. ROC-AUC increases to **0.6769** (PR-AUC **0.6112**), providing meaningful ranking signal for advisor outreach.
3. **Cutoff $T=42$ (Day 42) — Primary Validated Checkpoint:**
   - **Assessment:** **Strongest validated early-risk checkpoint.**
   - **Reason:** With multiple graded deliverables observable (only 15.69% lacking opportunity), ROC-AUC reaches **0.7288** (PR-AUC **0.6883**). The temporal holdout confirms cross-year generalization (ROC-AUC **0.7222**).

---

### 5.4 Artifact Registry

The newly produced artifacts are serialized in `Saved_Models/`:
- `Saved_Models/early_risk_T14_pipeline.joblib` & `early_risk_T14_features.joblib`
- `Saved_Models/early_risk_T28_pipeline.joblib` & `early_risk_T28_features.joblib`
- `Saved_Models/early_risk_T42_pipeline.joblib` & `early_risk_T42_features.joblib`
