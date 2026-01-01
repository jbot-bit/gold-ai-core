# ai_edge_discovery.py
# AI edge discovery with MIN COUNT filtering + stability scoring

from __future__ import annotations

import os
import warnings
import numpy as np
import pandas as pd

from xgboost import XGBClassifier
from sklearn.model_selection import train_test_split
from sklearn.metrics import classification_report, roc_auc_score
from sklearn.compose import ColumnTransformer
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder
from sklearn.impute import SimpleImputer

warnings.filterwarnings("ignore")


def _safe_dt(s: pd.Series) -> pd.Series:
    return pd.to_datetime(s, errors="coerce")


def _add_time_features(df: pd.DataFrame, ts_col: str) -> pd.DataFrame:
    out = df.copy()
    ts = _safe_dt(out[ts_col])
    out[f"{ts_col}_hour"] = ts.dt.hour
    out[f"{ts_col}_minute"] = ts.dt.minute
    out[f"{ts_col}_dow"] = ts.dt.dayofweek
    out[f"{ts_col}_dom"] = ts.dt.day
    out[f"{ts_col}_month"] = ts.dt.month
    return out


def _is_datetime_like(series: pd.Series) -> bool:
    if pd.api.types.is_datetime64_any_dtype(series.dtype):
        return True
    if pd.api.types.is_object_dtype(series.dtype):
        sample = series.dropna().head(30).tolist()
        return any(isinstance(v, pd.Timestamp) for v in sample)
    return False


def main():
    base_dir = os.path.dirname(__file__)

    # ---- config knobs (simple) ----
    MIN_EDGE_COUNT = 25          # ignore edges with fewer samples than this
    MIN_TRAIN_ROWS = 200         # sanity
    TARGET = "win"               # win = r>0

    in_path = os.path.join(base_dir, "setups_labeled.parquet")
    if not os.path.exists(in_path):
        raise FileNotFoundError("Missing setups_labeled.parquet. Run: python label.py")

    df = pd.read_parquet(in_path).copy()
    if df.empty:
        raise SystemExit("setups_labeled.parquet is empty.")

    if "r" not in df.columns:
        raise SystemExit("No 'r' column found. Your label.py must output r.")

    df[TARGET] = (df["r"].astype(float) > 0).astype(int)

    if len(df) < MIN_TRAIN_ROWS:
        raise SystemExit(f"Not enough rows for ML. Have {len(df)} need {MIN_TRAIN_ROWS}.")

    # ---- Time features ----
    for ts_col in ["break_ts_local", "orb_ts_local", "exit_ts_local"]:
        if ts_col in df.columns:
            df = _add_time_features(df, ts_col)

    # ---- Drop leakage / raw datetimes ----
    drop_cols = set([
        TARGET, "r", "outcome",
        "exit_ts_local", "break_ts_local", "orb_ts_local",
        "local_date", "ts_local",
    ])

    X = df.drop(columns=[c for c in drop_cols if c in df.columns], errors="ignore").copy()
    y = df[TARGET].astype(int)

    for c in list(X.columns):
        if _is_datetime_like(X[c]):
            X = X.drop(columns=[c])

    numeric_cols = [c for c in X.columns if pd.api.types.is_numeric_dtype(X[c])]
    categorical_cols = [c for c in X.columns if c not in numeric_cols]

    numeric_pipe = Pipeline(steps=[("imputer", SimpleImputer(strategy="median"))])
    categorical_pipe = Pipeline(steps=[
        ("imputer", SimpleImputer(strategy="most_frequent")),
        ("onehot", OneHotEncoder(handle_unknown="ignore")),
    ])

    pre = ColumnTransformer(
        transformers=[
            ("num", numeric_pipe, numeric_cols),
            ("cat", categorical_pipe, categorical_cols),
        ],
        remainder="drop",
    )

    clf = XGBClassifier(
        n_estimators=800,
        max_depth=4,
        learning_rate=0.04,
        subsample=0.9,
        colsample_bytree=0.9,
        reg_lambda=1.0,
        random_state=42,
        eval_metric="logloss",
        n_jobs=0,
    )

    pipe = Pipeline(steps=[("pre", pre), ("clf", clf)])

    test_size = 0.25
    X_train, X_test, y_train, y_test = train_test_split(
        X, y, test_size=test_size, random_state=42,
        stratify=y if y.nunique() == 2 else None
    )

    pipe.fit(X_train, y_train)

    y_pred = pipe.predict(X_test)
    y_proba = pipe.predict_proba(X_test)[:, 1]

    report_txt = []
    report_txt.append("=== AI EDGE DISCOVERY REPORT ===")
    report_txt.append(f"Rows: {len(df):,}")
    report_txt.append(f"X cols: {X.shape[1]} (numeric={len(numeric_cols)}, cat={len(categorical_cols)})")
    report_txt.append("")
    report_txt.append(classification_report(y_test, y_pred, digits=4))
    if y_test.nunique() == 2:
        report_txt.append(f"ROC-AUC: {roc_auc_score(y_test, y_proba):.4f}")

    out_report = os.path.join(base_dir, "ai_model_report.txt")
    with open(out_report, "w", encoding="utf-8") as f:
        f.write("\n".join(report_txt))
    print(f"Saved: {out_report}")

    # ---- feature importance (best effort) ----
    try:
        pre_fitted = pipe.named_steps["pre"]
        feat_names = []
        if numeric_cols:
            feat_names.extend(numeric_cols)
        if categorical_cols:
            ohe = pre_fitted.named_transformers_["cat"].named_steps["onehot"]
            feat_names.extend(ohe.get_feature_names_out(categorical_cols).tolist())
        importances = pipe.named_steps["clf"].feature_importances_
        fi = pd.DataFrame({"feature": feat_names, "importance": importances}).sort_values("importance", ascending=False)
        fi_path = os.path.join(base_dir, "ai_feature_importance.csv")
        fi.to_csv(fi_path, index=False)
        print(f"Saved: {fi_path}")
    except Exception as e:
        print(f"[WARN] feature importance export failed: {e}")

    # ---- score rows ----
    ranked = df.copy()
    ranked["p_win"] = y_proba = pipe.predict_proba(X)[:, 1]

    top_setups = ranked.sort_values("p_win", ascending=False).head(300)
    top_setups_path = os.path.join(base_dir, "ai_setups_top300.csv")
    top_setups.to_csv(top_setups_path, index=False)
    print(f"Saved: {top_setups_path}")

    # ---- edge ranking (with MIN COUNT + stability score) ----
    group_cols = [c for c in [
        "orb_session", "break_dir", "tp_mult",
        "retest_hit", "close_above_vwap", "close_below_vwap", "vwap_slope"
    ] if c in ranked.columns]

    if not group_cols:
        print("[WARN] No grouping columns found; stopping after top setups.")
        return

    edges = (
        ranked.groupby(group_cols, dropna=False)
        .agg(
            count=("p_win", "size"),
            avg_p_win=("p_win", "mean"),
            win_rate=("win", "mean"),
            mean_r=("r", "mean"),
            sum_r=("r", "sum"),
        )
        .reset_index()
    )

    # filter small-sample edges
    edges = edges[edges["count"] >= MIN_EDGE_COUNT].copy()

    # stability score: prefer high p_win AND enough samples
    # sqrt(count) weights sample size without overpowering
    edges["score"] = edges["avg_p_win"] * np.sqrt(edges["count"])

    edges = edges.sort_values(["score", "avg_p_win", "mean_r", "win_rate"], ascending=[False, False, False, False])

    edges_path = os.path.join(base_dir, "ai_edges_ranked.csv")
    edges.to_csv(edges_path, index=False)
    print(f"Saved: {edges_path} rows={len(edges):,} (min_count={MIN_EDGE_COUNT})")

    print("\nTOP AI EDGES (score, avg_p_win, mean_r) [FILTERED]:")
    print(edges.head(25).to_string(index=False))


if __name__ == "__main__":
    main()
