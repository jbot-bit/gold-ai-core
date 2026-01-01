# indicators.py
from __future__ import annotations

import os
import pandas as pd
import yaml


def load_cfg():
    base_dir = os.path.dirname(__file__)
    with open(os.path.join(base_dir, "config.yaml"), "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def ensure_local_ts(df: pd.DataFrame, local_tz: str) -> pd.DataFrame:
    """
    Make df['ts_local'] timezone-aware in local_tz.

    Rules:
    - If df['ts'] is tz-aware -> convert to local_tz.
    - If df['ts'] is tz-naive -> assume it already represents local time and localize to local_tz.
    """
    out = df.copy()
    ts = pd.to_datetime(out["ts"], errors="coerce")

    if ts.isna().any():
        out = out.dropna(subset=["ts"]).copy()
        ts = pd.to_datetime(out["ts"], errors="coerce")

    # Detect tz-aware vs naive
    if getattr(ts.dt, "tz", None) is not None:
        # tz-aware -> convert
        out["ts_local"] = ts.dt.tz_convert(local_tz)
    else:
        # tz-naive -> assume local and localize
        # DST edge handling: 'infer' tries to guess; if ambiguous still, fall back safely.
        out["ts_local"] = ts.dt.tz_localize(local_tz, ambiguous="infer", nonexistent="shift_forward")

    return out


def price_series(df: pd.DataFrame, source: str) -> pd.Series:
    source = source.lower()
    if source == "close":
        return df["close"]
    if source == "hlc3":
        return (df["high"] + df["low"] + df["close"]) / 3.0
    if source == "ohlc4":
        return (df["open"] + df["high"] + df["low"] + df["close"]) / 4.0
    raise ValueError(f"Unknown vwap.source: {source}")


def add_vwap(df: pd.DataFrame, vwap_source: str) -> pd.DataFrame:
    """
    Session VWAP (resets daily by local date):
    VWAP = cumulative(sum(price*volume)) / cumulative(sum(volume))
    If volume is missing/zero, VWAP becomes NaN; we handle by setting volume=1 if all zeros.
    """
    out = df.copy()

    # Ensure volume usable
    if out["volume"].sum() == 0:
        # If your data has no volume (common on some feeds), treat each bar equally
        out["volume"] = 1.0

    out["vwap_price"] = price_series(out, vwap_source)

    out["local_date"] = out["ts_local"].dt.date

    pv = out["vwap_price"] * out["volume"]
    out["cum_pv"] = pv.groupby(out["local_date"]).cumsum()
    out["cum_v"] = out["volume"].groupby(out["local_date"]).cumsum()

    out["vwap"] = out["cum_pv"] / out["cum_v"]

    out.drop(columns=["vwap_price", "cum_pv", "cum_v"], inplace=True)
    return out


def add_vwap_slope(df: pd.DataFrame, lookback_bars: int) -> pd.DataFrame:
    """
    Simple slope sign using delta over lookback bars:
    slope = sign(vwap - vwap.shift(lookback))
    """
    out = df.copy()
    v = out["vwap"]
    delta = v - v.shift(lookback_bars)
    out["vwap_slope"] = 0
    out.loc[delta > 0, "vwap_slope"] = 1
    out.loc[delta < 0, "vwap_slope"] = -1
    return out


def add_pdh_pdl(df: pd.DataFrame) -> pd.DataFrame:
    """
    Previous Day High/Low based on local calendar day.
    """
    out = df.copy()
    out["local_date"] = out["ts_local"].dt.date

    day_high = out.groupby("local_date")["high"].max()
    day_low = out.groupby("local_date")["low"].min()

    # map previous day values
    day_index = pd.Index(sorted(day_high.index))
    prev_map_high = {day_index[i]: day_high.loc[day_index[i - 1]] for i in range(1, len(day_index))}
    prev_map_low = {day_index[i]: day_low.loc[day_index[i - 1]] for i in range(1, len(day_index))}

    out["pdh"] = out["local_date"].map(prev_map_high)
    out["pdl"] = out["local_date"].map(prev_map_low)
    return out


def add_sessions(df: pd.DataFrame) -> pd.DataFrame:
    """
    Session tagging using your rules (UTC+10 block times, in local tz).
    """
    out = df.copy()
    t = out["ts_local"].dt.time
    h = out["ts_local"].dt.hour
    m = out["ts_local"].dt.minute

    def in_range(start_hm: tuple[int, int], end_hm: tuple[int, int]):
        sh, sm = start_hm
        eh, em = end_hm
        start = sh * 60 + sm
        end = eh * 60 + em
        cur = h * 60 + m
        if start <= end:
            return (cur >= start) & (cur < end)
        # overnight ranges (not used here but safe)
        return (cur >= start) | (cur < end)

    out["session"] = "OTHER"
    out.loc[in_range((9, 0), (17, 0)), "session"] = "ASIA"
    out.loc[in_range((18, 0), (23, 0)), "session"] = "LONDON"
    out.loc[in_range((23, 0), (24, 0)), "session"] = "NY_FUTURES"
    out.loc[in_range((0, 0), (0, 30)), "session"] = "NY_FUTURES"   # 00:00–00:30 continuation of NY futures block
    out.loc[in_range((0, 30), (1, 0)), "session"] = "NYSE"         # NYSE open block context

    # ORB flags (each bar can be in at most one ORB window here)
    out["orb_session"] = ""
    out["is_orb_bar"] = 0

    # 5-minute ORBs
    orb_map = [
        ("ASIA_09", (9, 0), (9, 5)),
        ("ASIA_10", (10, 0), (10, 5)),
        ("ASIA_11", (11, 0), (11, 5)),
        ("LONDON_18", (18, 0), (18, 5)),
        ("NY_23", (23, 0), (23, 5)),
        ("NYSE_0030", (0, 30), (0, 35)),
    ]

    for name, start, end in orb_map:
        mask = in_range(start, end)
        out.loc[mask, "orb_session"] = name
        out.loc[mask, "is_orb_bar"] = 1

    return out


def main():
    base_dir = os.path.dirname(__file__)
    cfg = load_cfg()

    local_tz = cfg.get("data", {}).get("input_timezone", "Australia/Brisbane")
    vwap_source = cfg.get("vwap", {}).get("source", "hlc3")
    slope_lb = int(cfg.get("vwap", {}).get("slope_lookback_bars", 6))

    in_path = os.path.join(base_dir, "db_5m.parquet")
    if not os.path.exists(in_path):
        raise FileNotFoundError(f"Missing {in_path}. Run run.py first.")

    df = pd.read_parquet(in_path)

    # timezone correctness
    df = ensure_local_ts(df, local_tz=local_tz)

    # indicators + levels
    df = add_vwap(df, vwap_source=vwap_source)
    df = add_vwap_slope(df, lookback_bars=slope_lb)
    df = add_pdh_pdl(df)

    # sessions + ORBs
    df = add_sessions(df)

    # final sort
    df = df.sort_values("ts_local").reset_index(drop=True)

    out_path = os.path.join(base_dir, "db_5m_indicators.parquet")
    df.to_parquet(out_path, index=False)
    print(f"Saved: {out_path} rows={len(df):,}")

    # quick sanity prints
    print("Timezone used:", local_tz)
    print("ORB bars by orb_session:")
    print(df[df["is_orb_bar"] == 1]["orb_session"].value_counts())


if __name__ == "__main__":
    main()
