# loaders/resample.py
# Resample 1m OHLCV to 5m bars (canonical, wall-clock aligned)

from __future__ import annotations

import pandas as pd
from trading_day import add_trade_date


def resample_1m_to_5m(df_1m: pd.DataFrame, tz: str = "Australia/Brisbane") -> pd.DataFrame:
    """
    Resample 1-minute OHLCV to 5-minute bars.
    
    Requirements:
    - 5m bars aligned to wall-clock 5-minute boundaries (important for ORB 00:30–00:35)
    - open = first open
    - high = max high
    - low = min low
    - close = last close
    - volume = sum volume
    - Drop incomplete 5m bars (where any of OHLC missing)
    - Recompute trade_date on df_5m using same 09:00 boundary helper
    
    Args:
        df_1m: DataFrame with ts_local, open, high, low, close, volume
        tz: Timezone (for consistency)
    
    Returns:
        DataFrame with same columns as input, resampled to 5m
    """
    if df_1m.empty:
        return pd.DataFrame()
    
    # Ensure ts_local is datetime
    if "ts_local" not in df_1m.columns:
        raise ValueError("df_1m must have 'ts_local' column")
    
    df = df_1m.copy()
    df["ts_local"] = pd.to_datetime(df["ts_local"], errors="coerce")
    df = df.dropna(subset=["ts_local"])
    
    if df.empty:
        return pd.DataFrame()
    
    # Set ts_local as index for resampling
    df = df.set_index("ts_local").sort_index()
    
    # Ensure timezone-aware index
    if df.index.tz is None:
        # If naive, assume it's already in the target timezone
        df.index = df.index.tz_localize(tz, ambiguous="infer", nonexistent="shift_forward")
    else:
        # Convert to target timezone if needed
        df.index = df.index.tz_convert(tz)
    
    # Resample to 5-minute bars (aligned to wall-clock boundaries)
    # '5min' aligns to :00, :05, :10, :15, etc.
    agg_dict = {
        "open": "first",
        "high": "max",
        "low": "min",
        "close": "last",
        "volume": "sum",
    }
    
    # Keep other columns if present (like instrument, ts_utc)
    other_cols = [c for c in df.columns if c not in agg_dict]
    if other_cols:
        # For other columns, take first value (or most common)
        for col in other_cols:
            if pd.api.types.is_numeric_dtype(df[col]):
                agg_dict[col] = "first"
            else:
                agg_dict[col] = "first"  # Take first value
    
    df_5m = df.resample("5min", label="left", closed="left").agg(agg_dict)
    
    # Drop incomplete bars (where any OHLC is missing)
    df_5m = df_5m.dropna(subset=["open", "high", "low", "close"])
    
    # Reset index to make ts_local a column
    df_5m = df_5m.reset_index()
    
    # Recompute trade_date using helper (09:00 boundary)
    df_5m = add_trade_date(df_5m, ts_col="ts_local")
    
    # Ensure volume is numeric
    if "volume" in df_5m.columns:
        df_5m["volume"] = pd.to_numeric(df_5m["volume"], errors="coerce").fillna(0.0)
    
    return df_5m

