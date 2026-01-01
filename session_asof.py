from __future__ import annotations

import pandas as pd

from trading_day import add_trade_date, get_trade_date


def _coerce_ts(ts):
    return pd.to_datetime(ts, errors="coerce")


def _slice_asof(df: pd.DataFrame, asof_ts_local) -> pd.DataFrame:
    asof_ts_local = _coerce_ts(asof_ts_local)
    if "ts_local" in df.columns:
        ts = _coerce_ts(df["ts_local"])
        return df.loc[ts <= asof_ts_local].copy()
    if isinstance(df.index, pd.DatetimeIndex):
        return df.loc[df.index <= asof_ts_local].copy()
    raise KeyError("Expected ts_local column or DatetimeIndex for as-of slicing")


def session_high_asof(df: pd.DataFrame, session_name: str, asof_ts_local) -> tuple[float | None, pd.Timestamp | pd.NaT]:
    """
    High of a session using ONLY data available up to asof_ts_local.
    Returns (value, max_source_ts_local).
    """
    sliced = _slice_asof(df, asof_ts_local)
    if "session" not in sliced.columns:
        return None, pd.NaT

    sess_rows = sliced[sliced["session"] == session_name]
    if sess_rows.empty:
        return None, pd.NaT

    return float(sess_rows["high"].max()), _coerce_ts(sess_rows["ts_local"]).max()


def session_low_asof(df: pd.DataFrame, session_name: str, asof_ts_local) -> tuple[float | None, pd.Timestamp | pd.NaT]:
    """
    Low of a session using ONLY data available up to asof_ts_local.
    Returns (value, max_source_ts_local).
    """
    sliced = _slice_asof(df, asof_ts_local)
    if "session" not in sliced.columns:
        return None, pd.NaT

    sess_rows = sliced[sliced["session"] == session_name]
    if sess_rows.empty:
        return None, pd.NaT

    return float(sess_rows["low"].min()), _coerce_ts(sess_rows["ts_local"]).max()


def day_high_asof(df: pd.DataFrame, asof_ts_local) -> tuple[float | None, pd.Timestamp | pd.NaT]:
    """
    Day high so far (trading day defined by trading_day.get_trade_date) as of timestamp.
    """
    sliced = _slice_asof(df, asof_ts_local)
    if "trade_date" not in sliced.columns:
        sliced = add_trade_date(sliced)

    trade_date = get_trade_date(_coerce_ts(asof_ts_local))
    day_rows = sliced[sliced["trade_date"] == trade_date]
    if day_rows.empty:
        return None, pd.NaT

    return float(day_rows["high"].max()), _coerce_ts(day_rows["ts_local"]).max()


def day_low_asof(df: pd.DataFrame, asof_ts_local) -> tuple[float | None, pd.Timestamp | pd.NaT]:
    """
    Day low so far (trading day defined by trading_day.get_trade_date) as of timestamp.
    """
    sliced = _slice_asof(df, asof_ts_local)
    if "trade_date" not in sliced.columns:
        sliced = add_trade_date(sliced)

    trade_date = get_trade_date(_coerce_ts(asof_ts_local))
    day_rows = sliced[sliced["trade_date"] == trade_date]
    if day_rows.empty:
        return None, pd.NaT

    return float(day_rows["low"].min()), _coerce_ts(day_rows["ts_local"]).max()
