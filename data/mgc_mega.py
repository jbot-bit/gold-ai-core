#!/usr/bin/env python3
# -*- coding: utf-8 -*-

from __future__ import annotations
import os, sys, json, glob, math
from itertools import product
import pandas as pd
import numpy as np

TZ = "Australia/Brisbane"
DAY_START_MIN = 9 * 60

ORB_DEFS = [
    ("ASIA_0900", (0, 5)),
    ("ASIA_1000", (60, 65)),
    ("ASIA_1100", (120, 125)),
    ("LONDON_1800", (540, 545)),
    ("NY_2300", (840, 845)),
    ("NYSE_0030", (930, 935)),
]

def pick_col(cols, candidates):
    lc = {c.lower(): c for c in cols}
    for cand in candidates:
        if cand.lower() in lc:
            return lc[cand.lower()]
    return None

def is_ohlc_csv(path: str) -> bool:
    try:
        cols = list(pd.read_csv(path, nrows=0).columns)
        cols_l = [c.lower() for c in cols]

        has_time = any(x in cols_l for x in ["time", "timestamp", "datetime", "date"])
        has_o = any(x in cols_l for x in ["open", "o"])
        has_h = any(x in cols_l for x in ["high", "h"])
        has_l = any(x in cols_l for x in ["low", "l"])
        has_c = any(x in cols_l for x in ["close", "c"])
        return has_time and has_o and has_h and has_l and has_c
    except Exception:
        return False

def load_one_csv(path: str) -> pd.DataFrame:
    df = pd.read_csv(path)

    time_col = pick_col(df.columns, ["time", "timestamp", "datetime", "date"])
    o = pick_col(df.columns, ["open", "o"])
    h = pick_col(df.columns, ["high", "h"])
    l = pick_col(df.columns, ["low", "l"])
    c = pick_col(df.columns, ["close", "c"])
    v = pick_col(df.columns, ["volume", "vol", "v"])

    if not all([time_col, o, h, l, c]):
        raise ValueError(f"Missing columns in {path}. Have: {list(df.columns)}")

    keep = [time_col, o, h, l, c] + ([v] if v else [])
    df = df[keep].copy()
    df.columns = ["time", "open", "high", "low", "close"] + (["volume"] if v else [])

    df["time"] = pd.to_datetime(df["time"], errors="coerce")
    if df["time"].isna().any():
        raise ValueError(f"{path}: timestamps could not be parsed")

    # Assume UTC+10 if naive; else convert to Brisbane
    if df["time"].dt.tz is None:
        df["time"] = df["time"].dt.tz_localize(TZ)
    else:
        df["time"] = df["time"].dt.tz_convert(TZ)

    df = df.sort_values("time").reset_index(drop=True)
    df["source_file"] = os.path.basename(path)
    return df

def load_folder(folder: str) -> pd.DataFrame:
    files = sorted(glob.glob(os.path.join(folder, "*.csv")))
    # keep only OHLC files (ignore trades_out.csv etc)
    files = [f for f in files if is_ohlc_csv(f)]

    if not files:
        raise FileNotFoundError("No OHLC CSV files found (time + open/high/low/close).")

    parts = [load_one_csv(f) for f in files]
    df = pd.concat(parts, ignore_index=True)

    # BAR-LEVEL DEDUPE: same timestamp can appear in multiple files
    df = df.sort_values(["time", "source_file"]).drop_duplicates(subset=["time"], keep="last")
    df = df.sort_values("time").reset_index(drop=True)
    return df

def add_trading_day(df: pd.DataFrame) -> pd.DataFrame:
    t = df["time"]
    mins = t.dt.hour * 60 + t.dt.minute

    trading_date = np.where(
        mins < DAY_START_MIN,
        (t - pd.Timedelta(days=1)).dt.date,
        t.dt.date,
    )
    df["trading_date"] = trading_date

    base = pd.to_datetime(pd.Series(df["trading_date"].astype(str)))
    base = base.dt.tz_localize(TZ) + pd.to_timedelta(DAY_START_MIN, unit="m")
    base.index = df.index

    df["min_from_start"] = ((t - base) / pd.Timedelta(minutes=1)).astype(int)
    return df

def in_window(g: pd.DataFrame, win: tuple[int,int]) -> pd.Series:
    a, b = win
    return (g["min_from_start"] >= a) & (g["min_from_start"] < b)

def rsi(series: pd.Series, length: int = 14) -> pd.Series:
    delta = series.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.ewm(alpha=1/length, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1/length, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0, np.nan)
    return 100 - (100 / (1 + rs))

def ema(series: pd.Series, span: int) -> pd.Series:
    return series.ewm(span=span, adjust=False).mean()

def compute_15m_bias(df: pd.DataFrame) -> pd.DataFrame:
    d15 = df.set_index("time")[["close"]].resample("15min").last().dropna()
    d15["ema50"] = ema(d15["close"], 50)
    d15["bias"] = np.where(d15["close"] >= d15["ema50"], 1, -1)
    out = df.merge(d15[["ema50","bias"]], left_on="time", right_index=True, how="left")
    out[["ema50","bias"]] = out[["ema50","bias"]].ffill()
    return out

def true_atr(g: pd.DataFrame, n: int) -> pd.Series:
    prev_close = g["close"].shift(1)
    tr = pd.concat([
        (g["high"] - g["low"]).abs(),
        (g["high"] - prev_close).abs(),
        (g["low"] - prev_close).abs()
    ], axis=1).max(axis=1)
    return tr.ewm(alpha=1/n, adjust=False).mean()

def summarize(trades: list[dict]) -> dict:
    if not trades:
        return {"n": 0, "winrate": None, "avg_r": None, "sum_r": 0.0, "median_r": None}
    r = np.array([t["r"] for t in trades], dtype=float)
    n = len(r)
    wins = int((r > 0).sum())
    return {
        "n": n,
        "wins": wins,
        "losses": n - wins,
        "winrate": float(wins / n),
        "avg_r": float(r.mean()),
        "sum_r": float(r.sum()),
        "median_r": float(np.median(r)),
    }

def backtest_chop_variant(df: pd.DataFrame, orb_win: tuple[int,int], orb_name: str,
                          touch_buf: float, atr_mult: float,
                          tp_mode: str, rr: float,
                          entry_window: int, time_stop: int,
                          max_orb_size: float) -> list[dict]:
    trades = []
    entry_start = orb_win[1]
    entry_end = entry_start + entry_window

    for day, g in df.groupby("trading_date"):
        g = g.copy()
        orb = g[in_window(g, orb_win)]
        if orb.empty:
            continue

        orb_h = float(orb["high"].max())
        orb_l = float(orb["low"].min())
        if not (orb_h > orb_l):
            continue
        orb_size = orb_h - orb_l
        if orb_size > max_orb_size:
            continue

        orb_mid = (orb_h + orb_l) / 2.0

        window = g[(g["min_from_start"] >= entry_start) & (g["min_from_start"] < entry_end)]
        if window.empty:
            continue

        outside_closes = 0
        entry_row = None
        direction = 0

        for _, r in window.iterrows():
            cl = float(r["close"])
            hi = float(r["high"])
            lo = float(r["low"])

            is_outside = (cl > orb_h) or (cl < orb_l)
            outside_closes = outside_closes + 1 if is_outside else 0
            if outside_closes >= 2:
                break

            touch_low = lo <= (orb_l + touch_buf)
            touch_high = hi >= (orb_h - touch_buf)

            if touch_low and cl > orb_l:
                entry_row = r; direction = 1; break
            if touch_high and cl < orb_h:
                entry_row = r; direction = -1; break

        if entry_row is None:
            continue

        entry_price = float(entry_row["close"])
        entry_time = entry_row["time"]

        # ATR buffer from that day
        # (precomputed column exists)
        atrb = float(entry_row["atr14"]) * atr_mult
        stop = (orb_l - atrb) if direction == 1 else (orb_h + atrb)
        risk = abs(entry_price - stop)
        if risk <= 0:
            continue

        if tp_mode == "MID":
            tp = orb_mid
        else:
            tp = entry_price + rr*risk if direction == 1 else entry_price - rr*risk

        end_min = int(entry_row["min_from_start"]) + time_stop
        fwd = g[(g["time"] > entry_time) & (g["min_from_start"] <= end_min)]
        if fwd.empty:
            continue

        exit_price = float(fwd.iloc[-1]["close"])
        exit_time = fwd.iloc[-1]["time"]
        outcome = "TIME"

        for _, rrw in fwd.iterrows():
            hi2, lo2 = float(rrw["high"]), float(rrw["low"])
            if direction == 1:
                if lo2 <= stop:
                    exit_price, exit_time, outcome = stop, rrw["time"], "SL"; break
                if hi2 >= tp:
                    exit_price, exit_time, outcome = tp, rrw["time"], "TP"; break
            else:
                if hi2 >= stop:
                    exit_price, exit_time, outcome = stop, rrw["time"], "SL"; break
                if lo2 <= tp:
                    exit_price, exit_time, outcome = tp, rrw["time"], "TP"; break

        pnl = (exit_price - entry_price) * direction
        r_mult = pnl / risk

        trades.append({
            "strategy": f"CHOP_{orb_name}",
            "variant": f"buf={touch_buf}|atr={atr_mult}|tp={tp_mode}|rr={rr}|ew={entry_window}|ts={time_stop}|maxorb={max_orb_size}",
            "date": str(day),
            "dir": "LONG" if direction == 1 else "SHORT",
            "entry_time": str(entry_time),
            "r": float(r_mult),
        })

    return trades

def main():
    if len(sys.argv) < 2:
        print("Usage: python mgc_mega_variants.py <folder_with_csvs>")
        sys.exit(1)

    folder = sys.argv[1]
    df = load_folder(folder)
    df = add_trading_day(df)

    df["rsi14"] = rsi(df["close"], 14)

    # True ATR per trading day
    atr_list = []
    for _, g in df.groupby("trading_date"):
        atr14 = true_atr(g, 14)
        atr_list.append(atr14)
    df["atr14"] = pd.concat(atr_list).sort_index()
    df = compute_15m_bias(df)

    # Variant grid
    touch_bufs = [0.3, 0.6, 1.0]
    atr_mults  = [0.10, 0.20, 0.30]
    tp_modes   = ["MID", "RR"]
    rrs        = [0.6, 0.8, 1.0, 1.2]
    entry_windows = [30, 60]
    time_stops = [30, 60, 90]
    max_orb_sizes = [4.0, 6.0, 8.0, 9999.0]

    all_trades = []
    for (orb_name, orb_win) in ORB_DEFS:
        for touch_buf, atr_mult, tp_mode, entry_window, time_stop, max_orb_size in product(
            touch_bufs, atr_mults, tp_modes, entry_windows, time_stops, max_orb_sizes
        ):
            if tp_mode == "MID":
                rr_list = [0.0]
            else:
                rr_list = rrs

            for rr in rr_list:
                all_trades += backtest_chop_variant(
                    df, orb_win, orb_name,
                    touch_buf=touch_buf,
                    atr_mult=atr_mult,
                    tp_mode=tp_mode,
                    rr=rr,
                    entry_window=entry_window,
                    time_stop=time_stop,
                    max_orb_size=max_orb_size
                )

    # TRADE-LEVEL DEDUPE (in case overlapping data creates duplicates)
    if all_trades:
        tdf = pd.DataFrame(all_trades)
        tdf = tdf.drop_duplicates(subset=["strategy","variant","date","entry_time","dir"], keep="last")
    else:
        tdf = pd.DataFrame(columns=["strategy","variant","date","entry_time","dir","r"])

    # Score variants
    min_n = 30
    grouped = tdf.groupby(["strategy","variant"])["r"].agg(["count","mean","sum","median"]).reset_index()
    grouped = grouped[grouped["count"] >= min_n].sort_values(["mean","sum","count"], ascending=[False, False, False])

    print("\n=== TOP VARIANTS (n>=30) by avgR ===")
    print(grouped.head(30).to_string(index=False))

    tdf.to_csv("trades_variants_out.csv", index=False)
    grouped.to_csv("variants_ranked.csv", index=False)
    print("\nSaved: trades_variants_out.csv")
    print("Saved: variants_ranked.csv")

if __name__ == "__main__":
    main()
