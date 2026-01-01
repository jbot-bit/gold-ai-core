#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import os, sys, glob
import numpy as np
import pandas as pd
import warnings

# Silence the annoying pandas warnings
warnings.filterwarnings('ignore', category=UserWarning)
warnings.filterwarnings('ignore', category=pd.errors.DtypeWarning)

TZ = "Australia/Brisbane"
DAY_START_MIN = 9 * 60 

# ==========================================
# UNIVERSAL TURBO LOADER (FIXED WARNINGS)
# ==========================================

def load_data_turbo(folder: str) -> pd.DataFrame:
    files = sorted(glob.glob(os.path.join(folder, "*.*")))
    files = [f for f in files if f.lower().endswith((".csv", ".txt", ".asc", ".dat"))]
    all_parts = []
    
    print(f"--- Loading {len(files)} Fragments ---")

    for f in files:
        try:
            if any(x in f.lower() for x in ["results", "matrix", "analysis"]): continue
            
            with open(f, 'r') as fh:
                first_line = fh.readline()
                sep = ';' if ';' in first_line else ','
            
            # Use 'low_memory=False' and 'str' types to kill DtypeWarning
            df = pd.read_csv(f, sep=sep, header=None if sep==';' else 'infer', engine='c', low_memory=False)
            
            if sep == ';': # HistData Format
                df = df.rename(columns={0:'time', 1:'open', 2:'high', 3:'low', 4:'close', 5:'volume'})
                # Force specific format to kill UserWarning
                df["time"] = pd.to_datetime(df["time"], format="%Y%m%d %H%M%S", errors="coerce")
            else: # Standard / TV Format
                df.columns = [str(c).lower().strip() for c in df.columns]
                t_col = next((c for c in df.columns if 'time' in c or 'date' in c), df.columns[0])
                df = df.rename(columns={t_col: 'time'})
                df["time"] = pd.to_datetime(df["time"], errors="coerce")

            df = df.dropna(subset=['time', 'close'])
            for col in ['open','high','low','close']: 
                df[col] = pd.to_numeric(df[col], errors='coerce')
            
            if df["time"].dt.tz is None: df["time"] = df["time"].dt.tz_localize(TZ, ambiguous='infer')
            else: df["time"] = df["time"].dt.tz_convert(TZ)
            
            all_parts.append(df[['time','open','high','low','close']])
        except: continue

    master = pd.concat(all_parts, ignore_index=True).drop_duplicates(subset=["time"]).sort_values("time")
    return master.reset_index(drop=True)

# ==========================================
# THE BREAD & BUTTER ENGINE (STRICT)
# ==========================================

def simulate(g, idx, entry, sl, tp, direction):
    pos = g.index.get_loc(idx)
    fwd = g.iloc[pos+1:pos+25] # 2-hour window
    if fwd.empty: return 0
    for _, r in fwd.iterrows():
        if direction == "LONG":
            if r['low'] <= sl: return -1.0
            if r['high'] >= tp: return 1.5 # Targeted 1.5R for B&B
        else:
            if r['high'] >= sl: return -1.0
            if r['low'] <= tp: return 1.5
    return 0

def run_production_engine(df):
    trades = []
    t = df["time"]; mins = t.dt.hour * 60 + t.dt.minute
    df["trading_date"] = np.where(mins < DAY_START_MIN, (t - pd.Timedelta(days=1)).dt.date, t.dt.date)
    
    # Pre-calculate Indicators
    pc = df["close"].shift(1)
    tr = pd.concat([(df["high"]-df["low"]), (df["high"]-pc).abs(), (df["low"]-pc).abs()], axis=1).max(axis=1)
    df['atr'] = tr.ewm(alpha=1/14, adjust=False).mean()

    print(f"--- Running Production Logic ---")
    for day, g in df.groupby("trading_date"):
        if len(g) < 100: continue
        base_t = pd.to_datetime(str(day)).tz_localize(TZ) + pd.to_timedelta(DAY_START_MIN, unit="m")
        g_mfs = ((g["time"] - base_t) / pd.Timedelta(minutes=1)).astype(int)

        # --- 1. ASIA MOMO (The Daily Bread) ---
        a_orb = g[(g_mfs >= 0) & (g_mfs < 5)]
        if not a_orb.empty:
            ah, al = a_orb['high'].max(), a_orb['low'].min()
            for idx, row in g[(g_mfs >= 5) & (g_mfs < 60)].iterrows():
                d = "LONG" if row['close'] > ah else ("SHORT" if row['close'] < al else None)
                if d:
                    sl = ah - row['atr'] if d=="LONG" else al + row['atr']
                    tp = row['close'] + (abs(row['close']-sl)*1.5) if d=="LONG" else row['close'] - (abs(row['close']-sl)*1.5)
                    r = simulate(g, idx, row['close'], sl, tp, d)
                    trades.append({"logic": "ASIA_MOMO", "r": r})
                    break

        # --- 2. NYSE TRAP (The US Sniper) ---
        n_orb = g[(g_mfs >= 930) & (g_mfs < 935)]
        if not n_orb.empty:
            nh, nl = n_orb['high'].max(), n_orb['low'].min()
            for idx, row in g[(g_mfs >= 5) & (g_mfs < 1140)].iterrows():
                # Entry: High went above range but closed back inside (Fakeout)
                d = "SHORT" if (row['high'] > nh and row['close'] < nh) else ("LONG" if (row['low'] < nl and row['close'] > nl) else None)
                if d:
                    sl = row['high'] + row['atr'] if d=="SHORT" else row['low'] - row['atr']
                    tp = row['close'] + (abs(row['close']-sl)*2.0) if d=="LONG" else row['close'] - (abs(row['close']-sl)*2.0)
                    r = simulate(g, idx, row['close'], sl, tp, d)
                    trades.append({"logic": "NYSE_TRAP", "r": r})
                    break
    return trades

def run():
    folder = sys.argv[1] if len(sys.argv) > 1 else "."
    df_raw = load_data_turbo(folder)
    df = df_raw.set_index("time").resample("5min").agg({"open":"first","high":"max","low":"min","close":"last"}).dropna().reset_index()
    
    results = run_production_engine(df)
    if results:
        tdf = pd.DataFrame(results)
        print("\n=== THE GOLD PRODUCTION REPORT ===")
        print(tdf.groupby("logic")['r'].agg(['count', 'sum', 'mean']))
        print(f"\nFinal Win Rate: {(tdf['r']>0).mean():.1%}")
    else: print("No trades.")

if __name__ == "__main__": run()