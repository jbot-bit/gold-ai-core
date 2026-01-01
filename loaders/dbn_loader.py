# loaders/dbn_loader.py
# Databento DBN file loader for 1m OHLCV data

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Optional

import pandas as pd
import databento as db
from trading_day import add_trade_date


def load_dbn_ohlcv_1m(path: str, tz: str = "Australia/Brisbane") -> pd.DataFrame:
    """
    Load 1-minute OHLCV data from Databento DBN file.
    
    Args:
        path: Path to .dbn or .dbn.zst file
        tz: Target timezone (default: Australia/Brisbane)
    
    Returns:
        DataFrame with columns:
        - ts_utc: datetime64[ns, UTC]
        - ts_local: datetime64[ns] localized to tz
        - open, high, low, close: float
        - volume: float or int
        - instrument: str (inferred from filename if not in data)
        - trade_date: date (using 09:00 Brisbane start)
    """
    path_obj = Path(path)
    
    if not path_obj.exists():
        raise FileNotFoundError(f"DBN file not found: {path}")
    
    # Load DBN file (handles .zst automatically)
    try:
        store = db.DBNStore.from_file(str(path_obj))
        df = store.to_df()
    except Exception as e:
        raise ValueError(f"Failed to load DBN file {path}: {e}")
    
    # Normalize timestamp
    # Databento DBN files typically have ts_event column or index
    if isinstance(df.index, pd.DatetimeIndex):
        df = df.reset_index()
        # Check if index was a timestamp
        if df.index.name and "ts" in str(df.index.name).lower():
            df = df.rename(columns={df.index.name: "ts_utc"})
    
    # Look for timestamp column
    ts_col = None
    for col in ["ts_event", "ts", "timestamp", "time", "ts_utc"]:
        if col in df.columns:
            ts_col = col
            break
    
    if ts_col and ts_col != "ts_utc":
        df = df.rename(columns={ts_col: "ts_utc"})
    elif ts_col is None:
        raise ValueError(f"No timestamp column found in DBN file. Columns: {list(df.columns)}")
    
    # Ensure ts_utc is datetime and UTC-aware
    # Databento ts_event is typically nanoseconds since epoch
    if df["ts_utc"].dtype in ["int64", "int32"]:
        # Convert nanoseconds to datetime
        df["ts_utc"] = pd.to_datetime(df["ts_utc"], unit="ns", utc=True)
    else:
        df["ts_utc"] = pd.to_datetime(df["ts_utc"], utc=True)
    
    # Convert to local timezone
    df["ts_local"] = df["ts_utc"].dt.tz_convert(tz)
    
    # Normalize OHLC column names (case-insensitive)
    ohlc_map = {}
    for col in df.columns:
        col_lower = col.lower()
        if col_lower in ["open", "o"]:
            ohlc_map[col] = "open"
        elif col_lower in ["high", "h"]:
            ohlc_map[col] = "high"
        elif col_lower in ["low", "l"]:
            ohlc_map[col] = "low"
        elif col_lower in ["close", "c"]:
            ohlc_map[col] = "close"
        elif col_lower in ["volume", "vol", "v"]:
            ohlc_map[col] = "volume"
    
    df = df.rename(columns=ohlc_map)
    
    # Ensure required columns exist
    required = ["open", "high", "low", "close"]
    missing = [c for c in required if c not in df.columns]
    if missing:
        raise ValueError(f"Missing required OHLC columns: {missing}. Found: {list(df.columns)}")
    
    # Ensure volume exists (set to 0 if missing)
    if "volume" not in df.columns:
        df["volume"] = 0.0
    
    # Convert OHLC to float
    for col in ["open", "high", "low", "close", "volume"]:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")
    
    # Drop rows with missing OHLC
    df = df.dropna(subset=["open", "high", "low", "close"])
    
    # Infer instrument from filename if not in data
    if "instrument" not in df.columns:
        # Try to extract from filename (e.g., "glbx-mdp3-20210301-20210331.ohlcv-1m.dbn.zst")
        filename = path_obj.stem  # Without extension
        # Look for instrument pattern
        match = re.search(r'([a-z]+-[a-z0-9]+)', filename, re.IGNORECASE)
        if match:
            df["instrument"] = match.group(1).upper()
        else:
            df["instrument"] = "UNKNOWN"
    
    # Ensure ts_local is timezone-aware (or naive if that's the system standard)
    # For consistency with existing pipeline, we'll keep it timezone-aware
    if df["ts_local"].dt.tz is None:
        # If somehow naive, localize it
        df["ts_local"] = df["ts_local"].dt.tz_localize(tz)
    
    # Add trade_date using existing helper
    df = add_trade_date(df, ts_col="ts_local")
    
    # Sort by ts_local and drop duplicates on ts_utc
    df = df.sort_values("ts_local")
    df = df.drop_duplicates(subset=["ts_utc"], keep="last")
    
    # Select and order columns
    output_cols = ["ts_utc", "ts_local", "open", "high", "low", "close", "volume", "trade_date"]
    if "instrument" in df.columns:
        output_cols.append("instrument")
    
    df = df[[c for c in output_cols if c in df.columns]].copy()
    
    return df

