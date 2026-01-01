#!/usr/bin/env python3
# -*- coding: utf-8 -*-

from __future__ import annotations
import os, sys, glob
from itertools import product
import numpy as np
import pandas as pd

TZ = "Australia/Brisbane"
DAY_START_MIN = 9 * 60  # 09:00 Brisbane

# Session Minutes from 09:00
# Asia ORBs
ASIA_1 = (0, 5)      # 09:00
ASIA_2 = (60, 65)    # 10:00
ASIA_3 = (120, 125)  # 11:00
# London High/Low Window
LONDON_SESS = (540, 930) # 18:00 to 00:30
# NYSE Execution Window
NYSE_ORB = (930, 935)    # 00:30

# ------------------------ ORIGINAL ROBUST LOADERS ------------------------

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

    # Error prevention if a col is missing
    cols_found = [time_col, o, h, l, c]
    if None in cols_found:
        raise ValueError(f"File {path} is missing columns. Found: {list(df.columns)}")

    df = df[[time_col, o, h, l, c]].copy()
    df.columns = ["time", "open", "high", "low", "close"]
    df["time"] = pd.to_datetime(df["time"], errors="coerce")
    
    if df["time"].dt.tz is None:
        df["time"] = df["time"].dt.tz_localize(TZ, ambiguous='infer')
    else:
        df["time"] = df["time"].dt.tz_convert(TZ)
    
    return df.sort_values("time")

def load_folder(folder: str) -> pd.DataFrame:
    files = sorted(glob.glob(os.path.join(folder, "*.csv")))
    files = [f for f in files if is_ohlc_csv(f)]
    if not files:
        raise FileNotFoundError("No valid OHLC CSV files found.")
    parts = [load_one_csv(f) for f in files]
    df = pd.concat(parts, ignore_index=True)
    df = df.sort_values("time").drop_duplicates(subset=["time"], keep="last")
    return df.reset_index(drop=True)

def enforce_5m_and_day(df: pd.DataFrame) -> pd.DataFrame:
    df = df.set_index("time").resample("5min").agg({
        "open":"first", "high":"max", "low":"min", "close":"last"
    }).dropna().reset_index()
    t = df["time"]
    mins = t.dt.hour * 60 + t.dt.minute
    df["trading_date"] = np.where(mins < DAY_START_MIN, (t - pd.Timedelta(days=1)).dt.date, t.dt.date)
    base = pd.to_datetime(df["trading_date"].astype(str)).dt.tz_localize(TZ) + pd.to_timedelta(DAY_START_MIN, unit="m")
    df["mfs"] = ((df["time"] - base) / pd.Timedelta(minutes=1)).astype(int)
    return df

def true_atr(g: pd.DataFrame, n: int) -> pd.Series:
    prev_close = g["close"].shift(1)
    tr = pd.concat([
        (g["high"] - g["low"]).abs(),
        (g["high"] - prev_close).abs(),
        (g["low"] - prev_close).abs(),
    ], axis=1).max(axis=1)
    return tr.rolling(n).mean()

# ------------------------ BLUEPRINT STRATEGY ------------------------

def backtest_blueprint_v5(df: pd.DataFrame, travel_limit: float, atr_mult: float, rr: float):
    trades = []
    
    for day, g in df.groupby("trading_date"):
        # 1. Capture All Necessary Levels
        def get_range(win):
            m = g[(g['mfs'] >= win[0]) & (g['mfs'] < win[1])]
            return (m['high'].max(), m['low'].min()) if not m.empty else (None, None)

        a1_h, a1_l = get_range(ASIA_1)
        a2_h, a2_l = get_range(ASIA_2)
        a3_h, a3_l = get_range(ASIA_3)
        lon_h, lon_l = get_range(LONDON_SESS)
        ny_h, ny_l = get_range(NYSE_ORB)

        if None in [ny_h, lon_h]: continue

        # 2. Asia Bias (Blueprint Step 5)
        # Price at start of London (mfs 540) vs Asia ORBs
        p_1800_row = g[g['mfs'] == 540]
        asia_bias = "RANGE"
        if not p_1800_row.empty:
            p_1800 = p_1800_row['open'].iloc[0]
            ups = sum([1 for h in [a1_h, a2_h, a3_h] if h and p_1800 > h])
            dns = sum([1 for l in [a1_l, a2_l, a3_l] if l and p_1800 < l])
            if ups >= 2: asia_bias = "BULL"
            elif dns >= 2: asia_bias = "BEAR"

        # 3. Travel Ratio (Blueprint Step 10)
        p_2300 = g[g['mfs'] == 840]['open'].iloc[0] if not g[g['mfs'] == 840].empty else None
        p_0030 = g[g['mfs'] == 930]['open'].iloc[0] if not g[g['mfs'] == 930].empty else None
        day_range = g['high'].max() - g['low'].min()
        travel_ratio = abs(p_0030 - p_2300) / day_range if p_2300 and p_0030 and day_range > 0 else 0

        if travel_ratio > travel_limit: continue 

        # 4. Entry Window (NYSE Window + 2 hours)
        window = g[(g['mfs'] >= 935) & (g['mfs'] < 1080)]
        atr_vals = true_atr(g, 14)

        for idx, row in window.iterrows():
            curr_atr = atr_vals.loc[idx]
            if np.isnan(curr_atr): continue
            
            # TYPE B Logic: Sweep London High, Re-enter NYSE High
            # SHORT
            if row['high'] > lon_h and row['close'] < ny_h and asia_bias != "BULL":
                entry = row['close']
                sl = max(row['high'], entry + (curr_atr * atr_mult))
                risk = sl - entry
                trades.append(execute_trade(g, idx, entry, sl, entry - (risk * rr), "SHORT", day))
                break

            # LONG
            if row['low'] < lon_l and row['close'] > ny_l and asia_bias != "BEAR":
                entry = row['close']
                sl = min(row['low'], entry - (curr_atr * atr_mult))
                risk = entry - sl
                trades.append(execute_trade(g, idx, entry, sl, entry + (risk * rr), "LONG", day))
                break
                
    return trades

def execute_trade(g, idx, entry, sl, tp, direction, day):
    fwd = g.loc[idx+1:]
    if fwd.empty: return {"date": day, "r": 0, "outcome": "EXPIRED"}
    
    for _, r in fwd.iterrows():
        if direction == "LONG":
            if r['low'] <= sl: return {"date": day, "dir": direction, "r": -1.0, "outcome": "SL"}
            if r['high'] >= tp: return {"date": day, "dir": direction, "r": abs(tp-entry)/abs(entry-sl), "outcome": "TP"}
        else:
            if r['high'] >= sl: return {"date": day, "dir": direction, "r": -1.0, "outcome": "SL"}
            if r['low'] <= tp: return {"date": day, "dir": direction, "r": abs(entry-tp)/abs(sl-entry), "outcome": "TP"}
        # Time stop (end of trading session 4:00 AM)
        if r['mfs'] >= 1140: break
            
    # Exit at market if neither hit
    final_p = fwd.iloc[-1]['close']
    risk = abs(entry - sl)
    r_mult = ((final_p - entry)/risk) if direction == "LONG" else ((entry - final_p)/risk)
    return {"date": day, "dir": direction, "r": r_mult, "outcome": "EOD"}

# ------------------------ RUNNER ------------------------

def run():
    if len(sys.argv) < 2:
        print("Usage: python multiorb.py <folder_path>")
        return

    print("--- Loading Data ---")
    df = load_folder(sys.argv[1])
    df = enforce_5m_and_day(df)
    
    print(f"Total bars: {len(df)} | Days: {df['trading_date'].nunique()}")
    
    results = []
    # Testing combinations of Travel Gate, ATR multiplier (for SL), and RR
    travel_gates = [0.7]
    atr_mults    = [1.5, 2.0]
    rr_targets   = [2.0, 3.0]

    print("--- Running Blueprint Backtest ---")
    for gate, amult, rr in product(travel_gates, atr_mults, rr_targets):
        trades = backtest_blueprint_v5(df, gate, amult, rr)
        if trades:
            tdf = pd.DataFrame(trades)
            results.append({
                "gate": gate, "atr_sl": amult, "rr": rr, "count": len(tdf), 
                "avg_r": tdf['r'].mean(), "win_rate": f"{(tdf['r']>0).sum()/len(tdf):.1%}", "sum_r": tdf['r'].sum()
            })

    if results:
        report = pd.DataFrame(results).sort_values("sum_r", ascending=False)
        print("\n=== BLUEPRINT RESULTS ===")
        print(report.to_string(index=False))
        report.to_csv("blueprint_results.csv", index=False)
    else:
        print("No trades found.")

if __name__ == "__main__":
    run()