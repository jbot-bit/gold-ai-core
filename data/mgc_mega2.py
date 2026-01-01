#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MGC Mega Runner (UTC+10 / Brisbane)
- Loads ONE csv file OR all csvs in a folder
- Auto-detects datetime column + OHLC
- Assumes timestamps are already in Australia/Brisbane if naive (no tz)
- Builds trading day starting 09:00 Brisbane
- Computes session metrics
- Backtests multiple strategies across multiple ORBs:
    A) ORB Breakout (1 trade per session/day)
    B) ORB Chop Fade (mean reversion inside ORB, 1 trade per session/day)

Outputs:
- console summary
- brain_summary.jsonl (deduped by date)
"""

from __future__ import annotations
import os, sys, json, glob, math
from dataclasses import dataclass
import pandas as pd
import numpy as np

TZ = "Australia/Brisbane"
DAY_START_MIN = 9 * 60  # trading day starts 09:00 Brisbane

# Session blocks in Brisbane time (minutes from 09:00 start)
ASIA = (0, 480)          # 09:00–17:00
LONDON = (540, 840)      # 18:00–23:00
NY = (840, 930)          # 23:00–00:30
NYSE_ORB = (930, 935)    # 00:30–00:35

# ORBs you wanted
ORB_DEFS = [
    ("ASIA_0900", (0, 5)),        # 09:00–09:05
    ("ASIA_1000", (60, 65)),      # 10:00–10:05
    ("ASIA_1100", (120, 125)),    # 11:00–11:05
    ("LONDON_1800", (540, 545)),  # 18:00–18:05
    ("NY_2300", (840, 845)),      # 23:00–23:05
    ("NYSE_0030", (930, 935)),    # 00:30–00:35
]

# Default knobs (you can change later)
RR_BREAKOUT = 1.5
ENTRY_WINDOW_MIN = 60
TIME_STOP_MIN = 90

CHOP_TOUCH_BUF = 0.6          # points from edge to count as "touch"
CHOP_ATR_LEN = 14
CHOP_ATR_MULT = 0.20
CHOP_TP_MODE = "MID"          # MID or RR
CHOP_RR = 0.8
CHOP_TIME_STOP_MIN = 60
CHOP_MAX_ORB_SIZE = 9999.0    # optionally cap chop to only tight ORBs

# ---------------- helpers ----------------

def pick_col(cols, candidates):
    lc = {c.lower(): c for c in cols}
    for cand in candidates:
        if cand.lower() in lc:
            return lc[cand.lower()]
    return None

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
        bad = int(df["time"].isna().sum())
        raise ValueError(f"{path}: {bad} timestamps could not be parsed")

    # Assume UTC+10 if naive; otherwise convert to Brisbane
    if df["time"].dt.tz is None:
        df["time"] = df["time"].dt.tz_localize(TZ)
    else:
        df["time"] = df["time"].dt.tz_convert(TZ)

    df = df.sort_values("time").reset_index(drop=True)
    df["source_file"] = os.path.basename(path)
    return df

def load_many(path_or_folder: str) -> pd.DataFrame:
    if os.path.isdir(path_or_folder):
        files = sorted(glob.glob(os.path.join(path_or_folder, "*.csv")))
    else:
        files = [path_or_folder]

    if not files:
        raise FileNotFoundError("No CSV files found.")

    parts = []
    for f in files:
        parts.append(load_one_csv(f))

    df = pd.concat(parts, ignore_index=True)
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

# --------------- Brain Summary ---------------

def session_metrics(day_df: pd.DataFrame) -> dict:
    d = str(day_df["trading_date"].iloc[0])

    def hl(win):
        x = day_df[in_window(day_df, win)]
        if x.empty: return (None, None)
        return (float(x["high"].max()), float(x["low"].min()))

    asia_h, asia_l = hl(ASIA)
    london_h, london_l = hl(LONDON)
    ny_h, ny_l = hl(NY)
    orb_h, orb_l = hl(NYSE_ORB)

    out = {
        "date": d,
        "asia_high": asia_h, "asia_low": asia_l,
        "london_high": london_h, "london_low": london_l,
        "ny_high": ny_h, "ny_low": ny_l,
        "orb_high": orb_h, "orb_low": orb_l,
        "orb_first5m": (orb_h - orb_l) if (orb_h is not None and orb_l is not None) else None,
        "rsi_at_orb": None,
        "pre_ny_travel": None,
        "pre_orb_travel": None,
    }

    # RSI at 00:30 (first bar in ORB window)
    orb_rows = day_df[in_window(day_df, NYSE_ORB)]
    if not orb_rows.empty and "rsi14" in day_df.columns:
        out["rsi_at_orb"] = float(orb_rows["rsi14"].iloc[0])

    # Pre-NY travel: 18:00–23:00
    pre = day_df[in_window(day_df, LONDON)]
    if not pre.empty:
        out["pre_ny_travel"] = float(pre["high"].max() - pre["low"].min())

    # Pre-ORB travel: 23:00–00:30
    pre2 = day_df[in_window(day_df, NY)]
    if not pre2.empty:
        out["pre_orb_travel"] = float(pre2["high"].max() - pre2["low"].min())

    return out

def save_brain_jsonl(rows: list[dict], out_path="brain_summary.jsonl"):
    # Dedup by date, keep latest
    by_date = {}
    if os.path.exists(out_path):
        with open(out_path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line: 
                    continue
                obj = json.loads(line)
                by_date[obj["date"]] = obj
    for r in rows:
        by_date[r["date"]] = r

    with open(out_path, "w", encoding="utf-8") as f:
        for d in sorted(by_date.keys()):
            f.write(json.dumps(by_date[d], ensure_ascii=False) + "\n")

# --------------- Backtests ---------------

def backtest_orb_breakout(df: pd.DataFrame, orb_win: tuple[int,int], name: str) -> list[dict]:
    """
    1 trade per day per ORB:
    - Build ORB (win)
    - In next ENTRY_WINDOW_MIN:
        Long: close > ORB_H and 15m bias == +1
        Short: close < ORB_L and 15m bias == -1
    - Stop: opposite ORB edge
    - TP: RR_BREAKOUT
    - Time stop: TIME_STOP_MIN
    """
    trades = []
    entry_start = orb_win[1]
    entry_end = entry_start + ENTRY_WINDOW_MIN

    for day, g in df.groupby("trading_date"):
        g = g.copy()
        orb = g[in_window(g, orb_win)]
        if orb.empty:
            continue
        orb_h = float(orb["high"].max())
        orb_l = float(orb["low"].min())
        if not (orb_h > orb_l):
            continue

        window = g[(g["min_from_start"] >= entry_start) & (g["min_from_start"] < entry_end)]
        if window.empty:
            continue

        entry_row = None
        direction = 0
        for _, r in window.iterrows():
            cl = float(r["close"])
            bias = int(r["bias"]) if pd.notna(r["bias"]) else 0
            if cl > orb_h and bias == 1:
                entry_row = r; direction = 1; break
            if cl < orb_l and bias == -1:
                entry_row = r; direction = -1; break

        if entry_row is None:
            continue

        entry_price = float(entry_row["close"])
        entry_time = entry_row["time"]
        stop = orb_l if direction == 1 else orb_h
        risk = abs(entry_price - stop)
        if risk <= 0:
            continue
        tp = entry_price + RR_BREAKOUT*risk if direction == 1 else entry_price - RR_BREAKOUT*risk

        end_min = int(entry_row["min_from_start"]) + TIME_STOP_MIN
        fwd = g[(g["time"] > entry_time) & (g["min_from_start"] <= end_min)]
        if fwd.empty:
            continue

        exit_price = float(fwd.iloc[-1]["close"])
        exit_time = fwd.iloc[-1]["time"]
        outcome = "TIME"

        for _, rr in fwd.iterrows():
            hi, lo = float(rr["high"]), float(rr["low"])
            if direction == 1:
                if lo <= stop:
                    exit_price, exit_time, outcome = stop, rr["time"], "SL"; break
                if hi >= tp:
                    exit_price, exit_time, outcome = tp, rr["time"], "TP"; break
            else:
                if hi >= stop:
                    exit_price, exit_time, outcome = stop, rr["time"], "SL"; break
                if lo <= tp:
                    exit_price, exit_time, outcome = tp, rr["time"], "TP"; break

        pnl = (exit_price - entry_price) * direction
        r_mult = pnl / risk

        trades.append({
            "strategy": f"BREAKOUT_{name}",
            "date": str(day),
            "dir": "LONG" if direction == 1 else "SHORT",
            "entry_time": str(entry_time),
            "entry": entry_price,
            "stop": float(stop),
            "tp": float(tp),
            "exit_time": str(exit_time),
            "exit": exit_price,
            "outcome": outcome,
            "r": float(r_mult),
        })
    return trades

def backtest_orb_chop(df: pd.DataFrame, orb_win: tuple[int,int], name: str) -> list[dict]:
    """
    Chop fade:
    - Build ORB
    - Trade AFTER ORB for ENTRY_WINDOW_MIN minutes
    - Long if price touches ORB low (+buf) and closes back above ORB low
    - Short if price touches ORB high (-buf) and closes back below ORB high
    - Stop: ORB edge +/- ATR buffer
    - TP: ORB MID (default) OR RR
    - Time stop: CHOP_TIME_STOP_MIN
    - Kill switch: 2 closes outside ORB => stop trading that day/session
    - 1 trade per day per ORB
    """
    trades = []
    atr = df.groupby("trading_date")["close"].transform(lambda s: (s.rolling(CHOP_ATR_LEN).std() * math.sqrt(CHOP_ATR_LEN)).fillna(method="bfill"))
    # ATR approximation if you don’t have true range; works enough for buffer.
    df = df.copy()
    df["atr_approx"] = atr

    entry_start = orb_win[1]
    entry_end = entry_start + ENTRY_WINDOW_MIN

    for day, g in df.groupby("trading_date"):
        g = g.copy()
        orb = g[in_window(g, orb_win)]
        if orb.empty:
            continue
        orb_h = float(orb["high"].max())
        orb_l = float(orb["low"].min())
        orb_size = orb_h - orb_l
        if not (orb_h > orb_l):
            continue
        if orb_size > CHOP_MAX_ORB_SIZE:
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
                break  # chop dead

            touch_low = lo <= (orb_l + CHOP_TOUCH_BUF)
            touch_high = hi >= (orb_h - CHOP_TOUCH_BUF)

            # rejection back inside
            if touch_low and cl > orb_l:
                entry_row = r; direction = 1; break
            if touch_high and cl < orb_h:
                entry_row = r; direction = -1; break

        if entry_row is None:
            continue

        entry_price = float(entry_row["close"])
        entry_time = entry_row["time"]
        atrb = float(entry_row.get("atr_approx", 0.0)) * CHOP_ATR_MULT
        if not np.isfinite(atrb):
            atrb = 0.0

        stop = (orb_l - atrb) if direction == 1 else (orb_h + atrb)
        risk = abs(entry_price - stop)
        if risk <= 0:
            continue

        if CHOP_TP_MODE.upper() == "MID":
            tp = orb_mid
        else:
            tp = entry_price + CHOP_RR*risk if direction == 1 else entry_price - CHOP_RR*risk

        end_min = int(entry_row["min_from_start"]) + CHOP_TIME_STOP_MIN
        fwd = g[(g["time"] > entry_time) & (g["min_from_start"] <= end_min)]
        if fwd.empty:
            continue

        exit_price = float(fwd.iloc[-1]["close"])
        exit_time = fwd.iloc[-1]["time"]
        outcome = "TIME"

        for _, rr in fwd.iterrows():
            hi2, lo2 = float(rr["high"]), float(rr["low"])
            if direction == 1:
                if lo2 <= stop:
                    exit_price, exit_time, outcome = stop, rr["time"], "SL"; break
                if hi2 >= tp:
                    exit_price, exit_time, outcome = tp, rr["time"], "TP"; break
            else:
                if hi2 >= stop:
                    exit_price, exit_time, outcome = stop, rr["time"], "SL"; break
                if lo2 <= tp:
                    exit_price, exit_time, outcome = tp, rr["time"], "TP"; break

        pnl = (exit_price - entry_price) * direction
        r_mult = pnl / risk

        trades.append({
            "strategy": f"CHOP_{name}",
            "date": str(day),
            "dir": "LONG" if direction == 1 else "SHORT",
            "entry_time": str(entry_time),
            "entry": entry_price,
            "stop": float(stop),
            "tp": float(tp),
            "exit_time": str(exit_time),
            "exit": exit_price,
            "outcome": outcome,
            "r": float(r_mult),
        })

    return trades

def summarize(trades: list[dict]) -> dict:
    if not trades:
        return {"n": 0, "winrate": None, "avg_r": None, "sum_r": 0.0}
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

# ---------------- main ----------------

def main():
    if len(sys.argv) < 2:
        print("Usage: python mgc_mega.py <csv_file_or_folder>")
        sys.exit(1)

    path = sys.argv[1]
    df = load_many(path)
    df = add_trading_day(df)
    df["rsi14"] = rsi(df["close"], 14)
    df = compute_15m_bias(df)

    # Brain Summary per day
    brain_rows = []
    for _, g in df.groupby("trading_date"):
        brain_rows.append(session_metrics(g))
    save_brain_jsonl(brain_rows, "brain_summary.jsonl")

    all_trades = []

    # Backtest across all ORBs
    for name, win in ORB_DEFS:
        all_trades += backtest_orb_breakout(df, win, name)
        all_trades += backtest_orb_chop(df, win, name)

    # Print summary by strategy
    print("\n=== Strategy Summary (R-multiples) ===")
    by_strat = {}
    for t in all_trades:
        by_strat.setdefault(t["strategy"], []).append(t)
    for strat in sorted(by_strat.keys()):
        s = summarize(by_strat[strat])
        print(f"{strat:18s}  n={s['n']:4d}  win%={None if s['winrate'] is None else round(s['winrate']*100,2)}  avgR={s['avg_r']:.3f}  sumR={s['sum_r']:.2f}")

    # Save trades
    if all_trades:
        pd.DataFrame(all_trades).to_csv("trades_out.csv", index=False)
        print("\nSaved: trades_out.csv")
    print("Saved: brain_summary.jsonl")

    # Also show top 10 by avgR (ignoring tiny n)
    print("\n=== Top strategies (n>=20) ===")
    scored = []
    for strat, trs in by_strat.items():
        s = summarize(trs)
        if s["n"] >= 20:
            scored.append((s["avg_r"], s["sum_r"], s["n"], strat))
    scored.sort(reverse=True)
    for avg_r, sum_r, n, strat in scored[:10]:
        print(f"{strat:18s}  n={n:4d}  avgR={avg_r:.3f}  sumR={sum_r:.2f}")

if __name__ == "__main__":
    main()
