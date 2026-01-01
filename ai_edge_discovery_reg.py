# ai_edge_discovery_reg.py
from __future__ import annotations

import os, warnings
import numpy as np
import pandas as pd

from xgboost import XGBRegressor
from sklearn.model_selection import train_test_split
from sklearn.metrics import mean_absolute_error, r2_score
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

    MIN_EDGE_COUNT = 25
    MIN_TRAIN_ROWS = 200

    in_path = os.path.join(base_dir, "setups_labeled.parquet")
    df = pd.read_parquet(in_path).copy()
    if "r" not in df.columns:
        raise SystemExit("No r column found.")

    df["r"] = df["r"].astype(float)

    if len(df) < MIN_TRAIN_ROWS:
        raise SystemExit("Not enough rows.")

    for ts_col in ["break_ts_local", "orb_ts_local", "exit_ts_local"]:
        if ts_col in df.columns:
            df = _add_time_features(df, ts_col)

    drop_cols = set([
        "r", "outcome",
        "exit_ts_local", "break_ts_local", "orb_ts_local",
        "local_date", "ts_local",
    ])

    X = df.drop(columns=[c for c in drop_cols if c in df.columns], errors="ignore").copy()
    y = df["r"]

    for c in list(X.columns):
        if _is_datetime_like(X[c]):
            X = X.drop(columns=[c])

    numeric_cols = [c for c in X.columns if pd.api.types.is_numeric_dtype(X[c])]
    categorical_cols = [c for c in X.columns if c not in numeric_cols]

    pre = ColumnTransformer(
        transformers=[
            ("num", Pipeline([("imp", SimpleImputer(strategy="median"))]), numeric_cols),
            ("cat", Pipeline([("imp", SimpleImputer(strategy="most_frequent")),
                              ("ohe", OneHotEncoder(handle_unknown="ignore"))]), categorical_cols),
        ],
        remainder="drop",
    )

    model = XGBRegressor(
        n_estimators=1200,
        max_depth=4,
        learning_rate=0.03,
        subsample=0.9,
        colsample_bytree=0.9,
        reg_lambda=1.0,
        random_state=42,
        n_jobs=0,
    )

    pipe = Pipeline([("pre", pre), ("model", model)])

    X_train, X_test, y_train, y_test = train_test_split(X, y, test_size=0.25, random_state=42)
    pipe.fit(X_train, y_train)

    pred = pipe.predict(X_test)
    mae = mean_absolute_error(y_test, pred)
    r2 = r2_score(y_test, pred)

    report = os.path.join(base_dir, "ai_model_report_reg.txt")
    with open(report, "w", encoding="utf-8") as f:
        f.write(f"MAE: {mae:.4f}\nR2: {r2:.4f}\nRows: {len(df)}\n")
    print(f"Saved: {report}")

    # score all rows
    ranked = df.copy()
    ranked["p_r"] = pipe.predict(X)

    top300 = ranked.sort_values("p_r", ascending=False).head(300)
    top300_path = os.path.join(base_dir, "ai_setups_top300_reg.csv")
    top300.to_csv(top300_path, index=False)
    print(f"Saved: {top300_path}")

    group_cols = [c for c in [
        "orb_session","break_dir","tp_mult",
        "retest_hit","close_above_vwap","close_below_vwap","vwap_slope"
    ] if c in ranked.columns]

    edges = (
        ranked.groupby(group_cols, dropna=False)
        .agg(
            count=("p_r","size"),
            avg_p_r=("p_r","mean"),
            mean_r=("r","mean"),
            sum_r=("r","sum"),
            win_rate=("r", lambda s: float((s > 0).mean())),
        )
        .reset_index()
    )

    edges = edges[edges["count"] >= MIN_EDGE_COUNT].copy()
    edges["score"] = edges["avg_p_r"] * np.sqrt(edges["count"])
    edges = edges.sort_values(["score","avg_p_r","mean_r","win_rate"], ascending=False)

    out = os.path.join(base_dir, "ai_edges_ranked_reg.csv")
    edges.to_csv(out, index=False)
    print(f"Saved: {out} rows={len(edges)} (min_count={MIN_EDGE_COUNT})")

    print("\nTOP AI EDGES (REG) [FILTERED]:")
    print(edges.head(25).to_string(index=False))


if __name__ == "__main__":
    main()
