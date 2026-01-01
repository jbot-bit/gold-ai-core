# trading_day.py
# Consistent trading day calculation: trading day starts at 09:00 Brisbane
# trade_date = date(ts_local - 9 hours)

from __future__ import annotations

import pandas as pd


def add_trade_date(df: pd.DataFrame, ts_col: str = "ts_local") -> pd.DataFrame:
    """
    Add trade_date column: trading day starts at 09:00 Brisbane.
    trade_date = date(ts_local - 9 hours)
    
    This ensures sessions that span midnight (NY_23, NYSE_0030) are grouped correctly.
    """
    out = df.copy()
    
    if ts_col not in out.columns:
        raise KeyError(f"Column {ts_col} not found in dataframe")
    
    # Convert to datetime if needed
    ts = pd.to_datetime(out[ts_col], errors="coerce")
    
    # Subtract 9 hours to shift trading day start to 00:00
    # Then extract date
    ts_shifted = ts - pd.Timedelta(hours=9)
    out["trade_date"] = ts_shifted.dt.date.astype("string")
    
    return out


def get_trade_date(ts: pd.Timestamp) -> str:
    """Get trade_date string for a single timestamp."""
    ts_shifted = ts - pd.Timedelta(hours=9)
    return ts_shifted.date().isoformat()

