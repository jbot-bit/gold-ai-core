from __future__ import annotations

import pandas as pd

from session_asof import (
    session_high_asof,
    session_low_asof,
    day_high_asof,
    day_low_asof,
)

SNAPSHOT_VERSION = "asof_v1"


def assert_no_lookahead(feature_sources: dict, asof_ts_local) -> None:
    """
    Ensure no feature was built using data beyond asof_ts_local.
    Raises ValueError on violation.
    """
    asof_ts_local = pd.to_datetime(asof_ts_local)
    for name, ts in feature_sources.items():
        if ts is None or pd.isna(ts):
            continue
        ts_coerced = pd.to_datetime(ts)
        if ts_coerced > asof_ts_local:
            raise ValueError(
                f"Lookahead detected for feature '{name}': source_ts={ts_coerced} asof_ts={asof_ts_local}"
            )


def _add_feature(features: dict, sources: dict, name: str, value, source_ts) -> None:
    features[name] = value
    sources[name] = pd.to_datetime(source_ts) if source_ts is not None else pd.NaT


def build_setup_snapshot(df_5m: pd.DataFrame, asof_ts_local) -> dict:
    """
    Build a 5m snapshot using ONLY rows with ts_local <= asof_ts_local.
    Returns dict with features and feature_sources for availability validation.
    """
    asof_ts_local = pd.to_datetime(asof_ts_local)
    subset = df_5m[df_5m["ts_local"] <= asof_ts_local].copy()
    subset = subset.sort_values("ts_local")

    features: dict = {}
    sources: dict = {}

    if subset.empty:
        return {
            "version": SNAPSHOT_VERSION,
            "asof_ts_local": asof_ts_local,
            "features": features,
            "feature_sources": sources,
        }

    current = subset.iloc[-1]
    current_ts = current["ts_local"]

    # VWAP context
    if "vwap" in subset.columns and pd.notna(current.get("vwap", None)):
        _add_feature(features, sources, "close_above_vwap", int(current["close"] > current["vwap"]), current_ts)
        _add_feature(features, sources, "close_below_vwap", int(current["close"] < current["vwap"]), current_ts)
    else:
        _add_feature(features, sources, "close_above_vwap", 0, current_ts)
        _add_feature(features, sources, "close_below_vwap", 0, current_ts)

    _add_feature(
        features,
        sources,
        "vwap_slope",
        current["vwap_slope"] if "vwap_slope" in current else 0,
        current_ts,
    )

    # PDH/PDL context using prior close for sweep checks
    prev_close = subset["close"].iloc[-2] if len(subset) > 1 else None

    if "pdh" in subset.columns and pd.notna(current.get("pdh", None)):
        _add_feature(features, sources, "pdh_touch", int(current["high"] >= current["pdh"]), current_ts)
        sweep_reject = 0
        if prev_close is not None and not pd.isna(prev_close):
            sweep_reject = int((current["high"] > current["pdh"]) and (prev_close < current["pdh"]))
        _add_feature(features, sources, "pdh_sweep_reject", sweep_reject, current_ts)
    else:
        _add_feature(features, sources, "pdh_touch", 0, current_ts)
        _add_feature(features, sources, "pdh_sweep_reject", 0, current_ts)

    if "pdl" in subset.columns and pd.notna(current.get("pdl", None)):
        _add_feature(features, sources, "pdl_touch", int(current["low"] <= current["pdl"]), current_ts)
        sweep_reject = 0
        if prev_close is not None and not pd.isna(prev_close):
            sweep_reject = int((current["low"] < current["pdl"]) and (prev_close > current["pdl"]))
        _add_feature(features, sources, "pdl_sweep_reject", sweep_reject, current_ts)
    else:
        _add_feature(features, sources, "pdl_touch", 0, current_ts)
        _add_feature(features, sources, "pdl_sweep_reject", 0, current_ts)

    # Day rolling highs/lows
    day_hi, day_hi_ts = day_high_asof(subset, asof_ts_local)
    _add_feature(features, sources, "day_high_so_far", day_hi, day_hi_ts)

    day_lo, day_lo_ts = day_low_asof(subset, asof_ts_local)
    _add_feature(features, sources, "day_low_so_far", day_lo, day_lo_ts)

    # Session rolling highs/lows (so-far only)
    for sess in ["ASIA", "LONDON", "NY_FUTURES", "NYSE"]:
        hi, hi_ts = session_high_asof(subset, sess, asof_ts_local)
        lo, lo_ts = session_low_asof(subset, sess, asof_ts_local)
        _add_feature(features, sources, f"{sess.lower()}_high_so_far", hi, hi_ts)
        _add_feature(features, sources, f"{sess.lower()}_low_so_far", lo, lo_ts)

    # ATR sizing from 5m data (uses current bar's ATR14 if present)
    atr14_val = current["atr14"] if "atr14" in current else None
    _add_feature(features, sources, "atr14_5m", atr14_val, current_ts)

    # Ensure no feature source exceeds as-of
    assert_no_lookahead(sources, asof_ts_local)

    return {
        "version": SNAPSHOT_VERSION,
        "asof_ts_local": asof_ts_local,
        "features": features,
        "feature_sources": sources,
    }


def build_entry_snapshot(df_1m: pd.DataFrame, asof_ts_local) -> dict:
    """
    Build a 1m snapshot at entry time (optional, only if rules use 1m indicators).
    """
    asof_ts_local = pd.to_datetime(asof_ts_local)

    if isinstance(df_1m.index, pd.DatetimeIndex):
        subset = df_1m.loc[df_1m.index <= asof_ts_local].copy()
    else:
        subset = df_1m[df_1m["ts_local"] <= asof_ts_local].copy()

    subset = subset.sort_index() if isinstance(subset.index, pd.DatetimeIndex) else subset.sort_values("ts_local")

    features: dict = {}
    sources: dict = {}

    if subset.empty:
        return {
            "version": SNAPSHOT_VERSION,
            "asof_ts_local": asof_ts_local,
            "features": features,
            "feature_sources": sources,
        }

    current = subset.iloc[-1]
    current_ts = current.name if isinstance(subset.index, pd.DatetimeIndex) else current["ts_local"]

    _add_feature(features, sources, "last_close_1m", current["close"], current_ts)
    _add_feature(features, sources, "last_high_1m", current["high"], current_ts)
    _add_feature(features, sources, "last_low_1m", current["low"], current_ts)

    # 1m ATR14 (computed on the fly if not present)
    if "atr14" in subset.columns:
        atr14_val = current["atr14"]
    else:
        high_low = subset["high"] - subset["low"]
        high_close = (subset["high"] - subset["close"].shift()).abs()
        low_close = (subset["low"] - subset["close"].shift()).abs()
        tr = pd.concat([high_low, high_close, low_close], axis=1).max(axis=1)
        atr14_val = tr.rolling(14, min_periods=1).mean().iloc[-1]

    _add_feature(features, sources, "atr14_1m", atr14_val, current_ts)

    assert_no_lookahead(sources, asof_ts_local)

    return {
        "version": SNAPSHOT_VERSION,
        "asof_ts_local": asof_ts_local,
        "features": features,
        "feature_sources": sources,
    }
