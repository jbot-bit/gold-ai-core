# run.py
# Strict TradingView OHLCV ingester -> unified parquet + db_1min/db_5min/db_60min
# Mixed inputs safe (1m/5m/60m etc):
# - unified: all rows deduped by ts_local (no resample)
# - db_1min: TRUE 1-minute grid rows (when available; else resampled)
# - db_5min: from true 1m base if available; else true 5m grid; else resampled
# - db_60min: from true 1m base if available; else true 60m grid; else resampled

from __future__ import annotations

import os
import glob
from dataclasses import dataclass
from typing import Optional, Tuple

import pandas as pd

TZ_TARGET_DEFAULT = "Australia/Brisbane"
REQUIRED_OHLC = {"open", "high", "low", "close"}

TIME_COL_CANDIDATES = ["time", "timestamp", "date", "datetime", "ts"]


@dataclass
class ReadStats:
    parsed_rows: int = 0
    skipped_files: int = 0
    bad_files: int = 0


def _norm_cols(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df.columns = [str(c).strip().lower() for c in df.columns]
    return df


def _find_time_col(df: pd.DataFrame) -> Optional[str]:
    cols = list(df.columns)
    for c in TIME_COL_CANDIDATES:
        if c in cols:
            return c
    for c in cols:
        lc = c.lower()
        if any(k in lc for k in TIME_COL_CANDIDATES):
            return c
    return None


def _has_required_ohlc(df: pd.DataFrame) -> bool:
    return REQUIRED_OHLC.issubset(set(df.columns))


def parse_ts(s: pd.Series, tz_in: str, tz_target: str) -> pd.Series:
    s = s.astype("string")
    has_tz = s.str.contains(r"(?:Z|[+-]\d{2}:\d{2})$", regex=True, na=False)

    out = pd.Series(pd.NaT, index=s.index, dtype=f"datetime64[ns, {tz_target}]")

    if has_tz.any():
        aware = pd.to_datetime(s[has_tz], errors="coerce", utc=True, format="mixed")
        out.loc[has_tz] = aware.dt.tz_convert(tz_target)

    if (~has_tz).any():
        naive = pd.to_datetime(s[~has_tz], errors="coerce", format="mixed")
        out.loc[~has_tz] = (
            naive.dt.tz_localize(tz_in, ambiguous="infer", nonexistent="shift_forward")
            .dt.tz_convert(tz_target)
        )

    return out


def _coerce_numeric_ohlc(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    num_cols = ["open", "high", "low", "close"] + (["volume"] if "volume" in out.columns else [])
    for c in num_cols:
        out[c] = pd.to_numeric(out[c], errors="coerce")
    out = out.dropna(subset=["open", "high", "low", "close"])
    return out


def _infer_timeframe(ts_local: pd.Series) -> Optional[pd.Timedelta]:
    ts = ts_local.dropna().sort_values()
    if len(ts) < 30:
        return None
    d = ts.diff().dropna()
    if d.empty:
        return None
    return d.value_counts().idxmax()


def _is_on_grid(ts: pd.Series, minutes: int) -> pd.Series:
    dt = pd.DatetimeIndex(ts)
    return (dt.second == 0) & (dt.microsecond == 0) & (dt.minute % minutes == 0)


def read_one_csv(path: str, tz_in: str, tz_target: str) -> Optional[Tuple[pd.DataFrame, Optional[pd.Timedelta]]]:
    try:
        df = pd.read_csv(path)
    except Exception as e:
        print(f"[BAD ] {path} -> read_csv failed: {e}")
        return None

    df = _norm_cols(df)

    if not _has_required_ohlc(df):
        print(f"[SKIP] {path} -> Missing {sorted(REQUIRED_OHLC)}. Columns={list(df.columns)}")
        return None

    time_col = _find_time_col(df)
    if not time_col:
        print(f"[SKIP] {path} -> No time column. Columns={list(df.columns)}")
        return None

    ts_local = parse_ts(df[time_col], tz_in=tz_in, tz_target=tz_target)
    df = df.assign(ts_local=ts_local).dropna(subset=["ts_local"])

    keep = ["ts_local", "open", "high", "low", "close"]
    if "volume" in df.columns:
        keep.append("volume")
    df = df[keep].copy()

    df = _coerce_numeric_ohlc(df)
    df = df.sort_values("ts_local").drop_duplicates(subset=["ts_local"], keep="last")

    tf = _infer_timeframe(df["ts_local"])
    return df, tf


def _resample_ohlc(df: pd.DataFrame, rule: str) -> pd.DataFrame:
    agg = {"open": "first", "high": "max", "low": "min", "close": "last"}
    if "volume" in df.columns:
        agg["volume"] = "sum"
    r = df.resample(rule).agg(agg)
    r = r.dropna(subset=["open", "high", "low", "close"])
    return r.reset_index()


def save_db(df: pd.DataFrame, out_path: str) -> None:
    df.to_parquet(out_path, index=False)


def _build_db_from_best(
    db_1m: pd.DataFrame,
    unified: pd.DataFrame,
    parts_grid: list[pd.DataFrame],
    rule: str,
    grid_minutes: int,
    min_rows_for_1m_base: int = 500,
) -> tuple[pd.DataFrame, str]:
    """
    Priority:
      1) If db_1m is truly 1m-dense, resample db_1m to rule
      2) Else use filtered grid rows at grid_minutes
      3) Else resample unified to rule
    Returns (db, source_str)
    """
    have_true_1m = False
    if "ts_local" in db_1m.columns and len(db_1m) > min_rows_for_1m_base:
        mt = _infer_timeframe(db_1m["ts_local"])
        if mt is not None and pd.Timedelta(minutes=1) * 0.9 <= mt <= pd.Timedelta(minutes=1) * 1.1:
            have_true_1m = True

    if have_true_1m:
        tmp = db_1m.set_index("ts_local").sort_index()
        return _resample_ohlc(tmp, rule), f"RESAMPLED from db_1m (true 1m base)"

    if parts_grid:
        db = pd.concat(parts_grid, ignore_index=True)
        db = db.sort_values("ts_local").drop_duplicates(subset=["ts_local"], keep="last")
        mask = _is_on_grid(db["ts_local"], grid_minutes)
        db = db.loc[mask].copy()
        return db, f"TRUE {grid_minutes}m grid rows (filtered)"

    tmpu = unified.set_index("ts_local").sort_index()
    return _resample_ohlc(tmpu, rule), "RESAMPLED from unified"


def main():
    print("RUN.PY STARTED")

    base_dir = os.path.dirname(os.path.abspath(__file__))
    data_dir = os.path.join(base_dir, "data")
    tz_target = TZ_TARGET_DEFAULT

    # Your TradingView workflow -> naive timestamps are Brisbane.
    tz_in = "Australia/Brisbane"

    print(f"Data dir: {data_dir}")

    paths = sorted(glob.glob(os.path.join(data_dir, "*.csv")))
    print(f"Found {len(paths)} CSVs")
    if not paths:
        raise SystemExit("No CSV files found in ./data")

    print(f"tz_in (naive timestamps assumed): {tz_in}")
    print(f"tz_target (stored): {tz_target}")

    stats = ReadStats()

    parts_all: list[pd.DataFrame] = []
    parts_1m_grid: list[pd.DataFrame] = []
    parts_5m_grid: list[pd.DataFrame] = []
    parts_60m_grid: list[pd.DataFrame] = []

    for p in paths:
        res = read_one_csv(p, tz_in=tz_in, tz_target=tz_target)
        if res is None:
            stats.skipped_files += 1
            continue

        df, _tf = res
        stats.parsed_rows += len(df)
        parts_all.append(df)

        on_1m = _is_on_grid(df["ts_local"], 1)
        on_5m = _is_on_grid(df["ts_local"], 5)
        on_60m = _is_on_grid(df["ts_local"], 60)

        if on_1m.any():
            parts_1m_grid.append(df.loc[on_1m].copy())
        if on_5m.any():
            parts_5m_grid.append(df.loc[on_5m].copy())
        if on_60m.any():
            parts_60m_grid.append(df.loc[on_60m].copy())

    if not parts_all:
        raise SystemExit("No valid TradingView OHLC CSVs found (strict mode).")

    unified = pd.concat(parts_all, ignore_index=True)
    unified = unified.sort_values("ts_local").drop_duplicates(subset=["ts_local"], keep="last")

    print(f"Loaded rows (raw deduped): {len(unified):,}")
    print(f"Skipped files: {stats.skipped_files:,}")
    print(f"Bad files: {stats.bad_files:,}")

    d = unified["ts_local"].sort_values().diff().value_counts().head(10)
    print("Most common bar delta:")
    print(d)

    unified_path = os.path.join(base_dir, "data_unified.parquet")
    save_db(unified, unified_path)
    print(f"Saved: {unified_path}")

    # db_1min
    if parts_1m_grid:
        db_1m = pd.concat(parts_1m_grid, ignore_index=True)
        db_1m = db_1m.sort_values("ts_local").drop_duplicates(subset=["ts_local"], keep="last")
        mode_tf = _infer_timeframe(db_1m["ts_local"])
        if mode_tf is not None and pd.Timedelta(minutes=1) * 0.9 <= mode_tf <= pd.Timedelta(minutes=1) * 1.1:
            db_1m_src = "TRUE 1m grid rows"
        else:
            tmp = unified.set_index("ts_local").sort_index()
            db_1m = _resample_ohlc(tmp, "1min")
            db_1m_src = "RESAMPLED from unified (1m grid not dense)"
    else:
        tmp = unified.set_index("ts_local").sort_index()
        db_1m = _resample_ohlc(tmp, "1min")
        db_1m_src = "RESAMPLED from unified (no 1m grid rows found)"

    print(f"db_1min source: {db_1m_src}")

    # db_5min
    db_5m, db_5m_src = _build_db_from_best(
        db_1m=db_1m,
        unified=unified,
        parts_grid=parts_5m_grid,
        rule="5min",
        grid_minutes=5,
    )
    print(f"db_5min source: {db_5m_src}")

    # db_60min
    db_60m, db_60m_src = _build_db_from_best(
        db_1m=db_1m,
        unified=unified,
        parts_grid=parts_60m_grid,
        rule="60min",
        grid_minutes=60,
    )
    print(f"db_60min source: {db_60m_src}")

    # Save DBs
    db1_path = os.path.join(base_dir, "db_1min.parquet")
    db5_path = os.path.join(base_dir, "db_5min.parquet")
    db60_path = os.path.join(base_dir, "db_60min.parquet")

    save_db(db_1m, db1_path)
    save_db(db_5m, db5_path)
    save_db(db_60m, db60_path)

    print(f"Saved: {db1_path} rows={len(db_1m):,} unique_ts={db_1m['ts_local'].nunique():,}")
    print(f"Saved: {db5_path} rows={len(db_5m):,} unique_ts={db_5m['ts_local'].nunique():,}")
    print(f"Saved: {db60_path} rows={len(db_60m):,} unique_ts={db_60m['ts_local'].nunique():,}")


if __name__ == "__main__":
    main()
