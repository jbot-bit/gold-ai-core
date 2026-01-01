# htf_regime.py
import pandas as pd
import numpy as np
import os


def compute_htf_regime(
    df_60m: pd.DataFrame,
    atr_lookback: int = 20,
    trend_lookback: int = 3,
):
    """
    Adds:
      - htf_trend: +1 / 0 / -1
      - htf_range_pos: 0..1
      - htf_atr_z: volatility regime
    """

    df = df_60m.sort_values("ts_local").copy()

    # Ensure ATR exists
    if "atr14" not in df.columns:
        high_low = df["high"] - df["low"]
        high_close = (df["high"] - df["close"].shift()).abs()
        low_close = (df["low"] - df["close"].shift()).abs()
        tr = pd.concat([high_low, high_close, low_close], axis=1).max(axis=1)
        df["atr14"] = tr.rolling(14).mean()

    # ---- HTF TREND (HH/HL vs LL/LH) ----
    hh = df["high"].rolling(trend_lookback).max()
    ll = df["low"].rolling(trend_lookback).min()

    prev_hh = hh.shift(1)
    prev_ll = ll.shift(1)

    df["htf_trend"] = 0
    df.loc[(hh > prev_hh) & (ll > prev_ll), "htf_trend"] = 1
    df.loc[(hh < prev_hh) & (ll < prev_ll), "htf_trend"] = -1

    # ---- HTF RANGE POSITION ----
    rng_high = df["high"].rolling(atr_lookback).max()
    rng_low = df["low"].rolling(atr_lookback).min()
    rng = (rng_high - rng_low).replace(0, np.nan)

    df["htf_range_pos"] = (df["close"] - rng_low) / rng
    df["htf_range_pos"] = df["htf_range_pos"].clip(0, 1)

    # ---- HTF VOLATILITY Z-SCORE ----
    atr_mean = df["atr14"].rolling(atr_lookback).mean()
    atr_std = df["atr14"].rolling(atr_lookback).std()

    df["htf_atr_z"] = (df["atr14"] - atr_mean) / atr_std

    return df[
        [
            "ts_local",
            "htf_trend",
            "htf_range_pos",
            "htf_atr_z",
        ]
    ]


def main():
    base = os.path.dirname(__file__)
    in_path = os.path.join(base, "db_60min.parquet")
    out_path = os.path.join(base, "db_60min_regime.parquet")

    if not os.path.exists(in_path):
        raise FileNotFoundError(in_path)

    df = pd.read_parquet(in_path)
    regime = compute_htf_regime(df)

    regime.to_parquet(out_path, index=False)
    print(f"Saved HTF regime → {out_path} rows={len(regime):,}")


if __name__ == "__main__":
    main()
