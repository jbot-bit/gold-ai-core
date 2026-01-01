# scripts/inspect_dbn.py
# Quick validation script for DBN files

from __future__ import annotations

import sys
import os
from pathlib import Path

import pandas as pd

# Add parent directory to path for imports
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from loaders.dbn_loader import load_dbn_ohlcv_1m


def main():
    if len(sys.argv) < 2:
        print("Usage: python scripts/inspect_dbn.py <path_to_dbn_file>")
        sys.exit(1)
    
    dbn_path = sys.argv[1]
    
    if not os.path.exists(dbn_path):
        print(f"Error: File not found: {dbn_path}")
        sys.exit(1)
    
    print(f"Loading DBN file: {dbn_path}")
    print("=" * 60)
    
    try:
        df = load_dbn_ohlcv_1m(dbn_path, tz="Australia/Brisbane")
    except Exception as e:
        print(f"Error loading DBN file: {e}")
        sys.exit(1)
    
    if df.empty:
        print("Error: DBN file is empty")
        sys.exit(1)
    
    print(f"\nRow count: {len(df):,}")
    print(f"Columns: {list(df.columns)}")
    
    print(f"\nTime range:")
    print(f"  Min ts_local: {df['ts_local'].min()}")
    print(f"  Max ts_local: {df['ts_local'].max()}")
    
    if "ts_utc" in df.columns:
        print(f"  Min ts_utc: {df['ts_utc'].min()}")
        print(f"  Max ts_utc: {df['ts_utc'].max()}")
    
    print(f"\nSample rows (first 5):")
    print(df.head(5).to_string())
    
    print(f"\nSample rows (last 5):")
    print(df.tail(5).to_string())
    
    # Count 1m bars per day
    if "trade_date" in df.columns:
        bars_per_day = df.groupby("trade_date").size()
        print(f"\n1m bars per day:")
        print(f"  Min: {bars_per_day.min()}")
        print(f"  Max: {bars_per_day.max()}")
        print(f"  Mean: {bars_per_day.mean():.1f}")
        print(f"  Total days: {len(bars_per_day)}")
        
        print(f"\nSample days (first 5):")
        print(bars_per_day.head(5).to_string())
    
    # Check for 00:30 local timestamps (for ORB window)
    print(f"\nChecking for 00:30 local timestamps (ORB window):")
    df["hour"] = df["ts_local"].dt.hour
    df["minute"] = df["ts_local"].dt.minute
    
    orb_bars = df[(df["hour"] == 0) & (df["minute"] == 30)]
    if not orb_bars.empty:
        print(f"  Found {len(orb_bars):,} bars at 00:30 local")
        print(f"  Sample dates: {orb_bars['trade_date'].unique()[:5].tolist()}")
    else:
        print(f"  WARNING: No bars found at 00:30 local")
        print(f"  Available hours: {sorted(df['hour'].unique())}")
        print(f"  Available minutes at hour 0: {sorted(df[df['hour'] == 0]['minute'].unique())}")
    
    # Data quality checks
    print(f"\nData quality checks:")
    print(f"  Missing OHLC: {df[['open', 'high', 'low', 'close']].isna().sum().sum()}")
    print(f"  Duplicate ts_utc: {df['ts_utc'].duplicated().sum()}")
    print(f"  Duplicate ts_local: {df['ts_local'].duplicated().sum()}")
    
    if "volume" in df.columns:
        print(f"  Volume sum: {df['volume'].sum():,.0f}")
        print(f"  Volume mean: {df['volume'].mean():,.2f}")
    
    print("\n" + "=" * 60)
    print("Inspection complete.")


if __name__ == "__main__":
    main()

