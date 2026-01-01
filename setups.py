# setups.py
from __future__ import annotations

import os
import argparse
import pandas as pd
import yaml


# ----------------------------
# CONFIG
# ----------------------------
def load_cfg(base_dir: str) -> dict:
    cfg_path = os.path.join(base_dir, "config.yaml")
    if not os.path.exists(cfg_path):
        return {}
    with open(cfg_path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


# ----------------------------
# ORB LEVELS
# ----------------------------
def orb_levels(df: pd.DataFrame) -> pd.DataFrame:
    """
    Build ORB levels from is_orb_bar==1 rows.
    Expects columns: local_date, orb_session, open, high, low, close, ts_local
    """
    orb = df[df["is_orb_bar"] == 1].copy()
    if orb.empty:
        return pd.DataFrame()

    orb = orb.sort_values("ts_local")
    g = orb.groupby(["local_date", "orb_session"], dropna=False)

    levels = g.agg(
        orb_open=("open", "first"),
        orb_high=("high", "max"),
        orb_low=("low", "min"),
        orb_close=("close", "last"),
        orb_ts_local=("ts_local", "first"),
        orb_end_ts_local=("ts_local", "last"),
    ).reset_index()

    return levels


# ----------------------------
# BREAK DETECTION
# ----------------------------
def detect_orb_breaks(
    df: pd.DataFrame,
    levels: pd.DataFrame,
    retest_max_bars: int = 6,
) -> pd.DataFrame:
    """
    Detect first close outside ORB high/low AFTER the ORB ends.
    IMPORTANT FIX:
    - ASIA_09 break is allowed to happen later in the day (ASIA_10/ASIA_11/LONDON/etc).
    """
    if df.empty or levels.empty:
        return pd.DataFrame()

    out_rows = []

    df = df.sort_values("ts_local").copy()
    df["bar_idx"] = range(len(df))

    for _, r in levels.iterrows():
        day = r["local_date"]
        orb_name = r["orb_session"]

        orb_high = float(r["orb_high"])
        orb_low = float(r["orb_low"])

        # use end of ORB window (not the first bar)
        orb_end_ts = r.get("orb_end_ts_local", r.get("orb_ts_local"))

        # Search for the first close outside ORB AFTER the ORB ends, same day
        d2 = df[
            (df["local_date"].eq(day))
            & (df["ts_local"] > orb_end_ts)
        ].copy()

        if d2.empty:
            continue

        up = d2[d2["close"] > orb_high].head(1)
        dn = d2[d2["close"] < orb_low].head(1)

        if up.empty and dn.empty:
            continue

        if not up.empty and dn.empty:
            pick = up.iloc[0]
            direction = "UP"
        elif up.empty and not dn.empty:
            pick = dn.iloc[0]
            direction = "DOWN"
        else:
            # whichever happens first in time
            if up.iloc[0]["ts_local"] <= dn.iloc[0]["ts_local"]:
                pick = up.iloc[0]
                direction = "UP"
            else:
                pick = dn.iloc[0]
                direction = "DOWN"

        entry_i = int(pick["bar_idx"])
        later = df.iloc[entry_i : entry_i + retest_max_bars + 1].copy()

        if direction == "UP":
            retest_hit = int((later["low"] <= orb_high).any())
        else:
            retest_hit = int((later["high"] >= orb_low).any())

        out_rows.append(
            {
                "local_date": day,
                "orb_origin": orb_name,          # <- IMPORTANT: origin session (ASIA_09 etc)
                "orb_session": orb_name,         # kept for backward-compat
                "orb_ts_local": r["orb_ts_local"],
                "orb_end_ts_local": orb_end_ts,
                "orb_high": orb_high,
                "orb_low": orb_low,
                "break_ts_local": pick["ts_local"],
                "break_dir": direction,
                "break_close": float(pick["close"]),
                "retest_hit": int(retest_hit),
            }
        )

    return pd.DataFrame(out_rows)


# ----------------------------
# CONTEXT FEATURES (5m bar at break time)
# ----------------------------
def add_context_filters(df_5m: pd.DataFrame, setups: pd.DataFrame) -> pd.DataFrame:
    """
    Join the 5m indicator row at/just before break_ts_local and compute common filters.
    df_5m should include: ts_local, open/high/low/close, vwap, vwap_slope, pdh/pdl, atr14 (optional)
    """
    if setups is None or setups.empty:
        return setups

    df_5m = df_5m.sort_values("ts_local").copy()
    setups = setups.sort_values("break_ts_local").copy()

    # asof join to get the most recent 5m bar <= break_ts_local
    joined = pd.merge_asof(
        setups,
        df_5m,
        left_on="break_ts_local",
        right_on="ts_local",
        direction="backward",
        tolerance=pd.Timedelta("10min"),
        suffixes=("", "_bar"),
    )

    # If we couldn't match bars (should be rare), drop unmatched
    joined = joined.dropna(subset=["ts_local"]).copy()

    # Normalize numeric fields
    for c in ["open", "high", "low", "close", "vwap", "pdh", "pdl", "atr14"]:
        if c in joined.columns:
            joined[c] = pd.to_numeric(joined[c], errors="coerce")

    # vwap slope (can be -1/0/1 or numeric)
    if "vwap_slope" in joined.columns:
        joined["vwap_slope"] = pd.to_numeric(joined["vwap_slope"], errors="coerce").fillna(0).astype(int)
    else:
        joined["vwap_slope"] = 0

    # core boolean filters
    joined["close_above_vwap"] = ((joined["vwap"].notna()) & (joined["close"] > joined["vwap"])).astype(int)
    joined["close_below_vwap"] = ((joined["vwap"].notna()) & (joined["close"] < joined["vwap"])).astype(int)

    # distance helpers (normalized by ATR when available)
    def dist_norm(price_col: str) -> pd.Series:
        ok = joined["atr14"].notna() & (joined["atr14"] != 0) & joined[price_col].notna()
        out = pd.Series([pd.NA] * len(joined), index=joined.index, dtype="Float64")
        out.loc[ok] = (joined.loc[ok, "close"] - joined.loc[ok, price_col]).abs() / joined.loc[ok, "atr14"]
        return out

    if "vwap" in joined.columns:
        joined["dist_vwap_at_entry"] = dist_norm("vwap")
    else:
        joined["dist_vwap_at_entry"] = pd.NA

    if "pdh" in joined.columns:
        joined["dist_pdh_at_entry"] = dist_norm("pdh")
        joined["pdh_touch"] = ((joined["pdh"].notna()) & (joined["high"] >= joined["pdh"])).astype(int)
        joined["pdh_sweep_reject"] = ((joined["pdh"].notna()) & (joined["high"] > joined["pdh"]) & (joined["close"] < joined["pdh"])).astype(int)
    else:
        joined["dist_pdh_at_entry"] = pd.NA
        joined["pdh_touch"] = 0
        joined["pdh_sweep_reject"] = 0

    if "pdl" in joined.columns:
        joined["dist_pdl_at_entry"] = dist_norm("pdl")
        joined["pdl_touch"] = ((joined["pdl"].notna()) & (joined["low"] <= joined["pdl"])).astype(int)
        joined["pdl_sweep_reject"] = ((joined["pdl"].notna()) & (joined["low"] < joined["pdl"]) & (joined["close"] > joined["pdl"])).astype(int)
    else:
        joined["dist_pdl_at_entry"] = pd.NA
        joined["pdl_touch"] = 0
        joined["pdl_sweep_reject"] = 0

    # keep your primary time column clean
    joined = joined.drop(columns=["ts_local"], errors="ignore")

    return joined


# ----------------------------
# HTF REGIME (60m)
# ----------------------------
def add_htf_regime(base_dir: str, setups: pd.DataFrame) -> pd.DataFrame:
    """
    As-of join: attach most recent 60m regime row before break_ts_local.
    Expects db_60min_regime.parquet with ts_local + regime columns.
    """
    if setups is None or setups.empty:
        return setups

    htf_path = os.path.join(base_dir, "db_60min_regime.parquet")
    if not os.path.exists(htf_path):
        # don't hard fail; just return unchanged
        return setups

    htf = pd.read_parquet(htf_path).sort_values("ts_local").copy()
    setups = setups.sort_values("break_ts_local").copy()

    out = pd.merge_asof(
        setups,
        htf,
        left_on="break_ts_local",
        right_on="ts_local",
        direction="backward",
        tolerance=pd.Timedelta("6h"),
        suffixes=("", "_htf"),
    )

    out = out.drop(columns=["ts_local"], errors="ignore")
    return out


# ----------------------------
# MAIN
# ----------------------------
def main():
    base_dir = os.path.dirname(__file__)
    cfg = load_cfg(base_dir)

    parser = argparse.ArgumentParser()
    parser.add_argument("--in_path", default=os.path.join(base_dir, "db_5m_indicators.parquet"))
    parser.add_argument("--out_path", default=os.path.join(base_dir, "setups.parquet"))
    args = parser.parse_args()

    in_path = args.in_path
    if not os.path.exists(in_path):
        raise FileNotFoundError(f"Missing {in_path}. Run indicators.py first.")

    df = pd.read_parquet(in_path)

    # Ensure ts_local is naive datetime (no tz dtype issues)
    df["ts_local"] = pd.to_datetime(df["ts_local"], errors="coerce")
    df = df.dropna(subset=["ts_local"]).sort_values("ts_local").reset_index(drop=True)

    # Ensure local_date exists
    if "local_date" not in df.columns:
        df["local_date"] = df["ts_local"].dt.date.astype("string")

    # Defaults
    retest_max_bars = int(cfg.get("trade_rules", {}).get("retest_max_bars", 6))
    use_htf = bool(cfg.get("features", {}).get("use_htf_regime", True))

    levels = orb_levels(df)
    setups = detect_orb_breaks(df, levels, retest_max_bars=retest_max_bars)

    # Add 5m context filters
    setups = add_context_filters(df, setups)

    # Add 60m regime (optional)
    if use_htf:
        setups = add_htf_regime(base_dir, setups)

    # Save
    setups.to_parquet(args.out_path, index=False)
    print(f"Saved: {args.out_path} rows={len(setups):,}")

    if not setups.empty:
        # ORB origin counts (this is what we care about now)
        if "orb_origin" in setups.columns:
            print("ORB counts:")
            print(setups["orb_origin"].value_counts(dropna=False).head(50))

        print("Break direction:")
        print(setups["break_dir"].value_counts(dropna=False))


if __name__ == "__main__":
    main()
