# label.py
from __future__ import annotations

import os
import pandas as pd
import yaml


def load_cfg():
    base_dir = os.path.dirname(__file__)
    with open(os.path.join(base_dir, "config.yaml"), "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def _resolve_entry_ts(df_index: pd.Index, entry_ts_local):
    """
    Ensure entry ts exists in df index.
    If missing, pick the next available bar (searchsorted forward).
    Returns (resolved_ts, outcome_if_failed_or_None)
    """
    if entry_ts_local in df_index:
        return entry_ts_local, None

    pos = df_index.searchsorted(entry_ts_local)
    if pos >= len(df_index):
        return None, {"outcome": "NO_DATA", "r": 0.0, "exit_ts_local": None}
    return df_index[pos], None


def _close_outside_orb(close: float, direction: str, orb_high: float, orb_low: float) -> bool:
    if direction == "UP":
        return close > orb_high
    if direction == "DOWN":
        return close < orb_low
    return False


def simulate_trade(
    df: pd.DataFrame,
    entry_ts_local,
    direction: str,
    sl_price: float,
    tp_mult: float,
    max_hold_bars: int,
) -> dict:
    """
    Forward-walk simulation on 5m bars.

    - Entry = CLOSE of entry bar
    - SL fixed price
    - TP = entry +/- risk * tp_mult
    - SL-FIRST fill model if both hit within same bar (conservative)
    - TIME exit = mark-to-market at last close
    """

    # resolve entry ts
    entry_ts_local, fail = _resolve_entry_ts(df.index, entry_ts_local)
    if fail is not None:
        return fail

    entry_row = df.loc[entry_ts_local]
    entry = float(entry_row["close"])
    risk = abs(entry - sl_price)
    if risk <= 0:
        return {"outcome": "NO_RISK", "r": 0.0, "exit_ts_local": entry_ts_local}

    tp = entry + risk * tp_mult if direction == "UP" else entry - risk * tp_mult

    # forward walk
    start_i = df.index.get_loc(entry_ts_local)
    end_i = min(start_i + max_hold_bars, len(df.index) - 1)
    forward = df.iloc[start_i + 1 : end_i + 1]

    if len(forward) == 0:
        return {"outcome": "NO_FWD", "r": 0.0, "exit_ts_local": entry_ts_local}

    for ts, row in forward.iterrows():
        hi = float(row["high"])
        lo = float(row["low"])

        if direction == "UP":
            # SL-first
            if lo <= sl_price:
                return {"outcome": "SL", "r": -1.0, "exit_ts_local": ts}
            if hi >= tp:
                return {"outcome": "TP", "r": float(tp_mult), "exit_ts_local": ts}
        else:  # DOWN
            if hi >= sl_price:
                return {"outcome": "SL", "r": -1.0, "exit_ts_local": ts}
            if lo <= tp:
                return {"outcome": "TP", "r": float(tp_mult), "exit_ts_local": ts}

    # TIME: mark-to-market
    last = forward.iloc[-1]
    exit_price = float(last["close"])
    if direction == "UP":
        r = (exit_price - entry) / risk
    else:
        r = (entry - exit_price) / risk

    return {"outcome": "TIME", "r": float(r), "exit_ts_local": forward.index[-1]}


def main():
    base_dir = os.path.dirname(__file__)
    cfg = load_cfg()

    r_tp_multiples = cfg.get("labeling", {}).get("r_tp_multiples", [1.0, 2.0])
    max_hold_bars = int(cfg.get("labeling", {}).get("max_hold_bars", 48))

    max_trades_per_orb = int(cfg.get("trade_rules", {}).get("max_trades_per_orb", 2))
    require_close_outside = bool(cfg.get("trade_rules", {}).get("require_close_outside_orb", True))
    retest_max_bars = int(cfg.get("trade_rules", {}).get("retest_max_bars", 6))

    df_path = os.path.join(base_dir, "db_5m_indicators.parquet")
    setups_path = os.path.join(base_dir, "setups.parquet")

    if not os.path.exists(df_path):
        raise FileNotFoundError("Missing db_5m_indicators.parquet. Run indicators.py first.")
    if not os.path.exists(setups_path):
        raise FileNotFoundError("Missing setups.parquet. Run setups.py first.")

    df = pd.read_parquet(df_path).copy()
    setups = pd.read_parquet(setups_path).copy()

    # ensure datetime
    df["ts_local"] = pd.to_datetime(df["ts_local"], errors="coerce")
    df = df.dropna(subset=["ts_local"]).sort_values("ts_local").set_index("ts_local")

    # Normalize break_dir naming
    # accept: UP/DOWN or UP/DN
    if "break_dir" in setups.columns:
        setups["break_dir"] = setups["break_dir"].astype("string").str.upper().replace({"DN": "DOWN"})
    else:
        raise KeyError("setups.parquet missing column: break_dir")

    # Optional: support retest timestamp column if present
    has_retest_ts = "retest_ts_local" in setups.columns

    # Enforce max_trades_per_orb: earliest breaks first
    # expected columns: date_local + orb_session (you have orb_session in your pipeline)
    if "date_local" in setups.columns and "orb_session" in setups.columns:
        setups = setups.sort_values(["date_local", "orb_session", "break_ts_local"])
        setups["_orb_rank"] = setups.groupby(["date_local", "orb_session"]).cumcount() + 1
        setups = setups[setups["_orb_rank"] <= max_trades_per_orb].copy()
        setups.drop(columns=["_orb_rank"], inplace=True)

    out_rows = []

    for _, s in setups.iterrows():
        direction = str(s["break_dir"])
        if direction not in ("UP", "DOWN"):
            # ignore ambiguous for labeling
            continue

        orb_high = float(s["orb_high"])
        orb_low = float(s["orb_low"])

        # SL is opposite side
        sl = orb_low if direction == "UP" else orb_high

        # Build entry modes
        # BREAK entry is always available
        entry_modes = [("BREAK", s["break_ts_local"])]

        # RETEST entry optional (if setups.py stored it)
        if has_retest_ts and pd.notna(s["retest_ts_local"]):
            entry_modes.append(("RETEST", s["retest_ts_local"]))

        for entry_mode, entry_ts in entry_modes:
            # resolve entry ts to real bar
            resolved_entry_ts, fail = _resolve_entry_ts(df.index, entry_ts)
            if fail is not None:
                for tp_mult in r_tp_multiples:
                    out_rows.append(
                        {
                            **s.to_dict(),
                            "entry_mode": entry_mode,
                            "entry_ts_local": entry_ts,
                            "tp_mult": float(tp_mult),
                            "sl_price": float(sl),
                            "outcome": fail["outcome"],
                            "r": float(fail["r"]),
                            "exit_ts_local": fail["exit_ts_local"],
                        }
                    )
                continue

            # If require close outside orb: verify at resolved entry bar close
            if require_close_outside:
                entry_close = float(df.loc[resolved_entry_ts]["close"])
                if not _close_outside_orb(entry_close, direction, orb_high, orb_low):
                    # Mark invalid entry (useful for filtering)
                    for tp_mult in r_tp_multiples:
                        out_rows.append(
                            {
                                **s.to_dict(),
                                "entry_mode": entry_mode,
                                "entry_ts_local": entry_ts,
                                "tp_mult": float(tp_mult),
                                "sl_price": float(sl),
                                "outcome": "NO_CLOSE_BREAK",
                                "r": 0.0,
                                "exit_ts_local": resolved_entry_ts,
                            }
                        )
                    continue

            # Optional sanity: if RETEST mode but too far from break -> invalidate
            # (only if both timestamps exist)
            if entry_mode == "RETEST":
                try:
                    break_ts, _ = _resolve_entry_ts(df.index, s["break_ts_local"])
                    if break_ts is not None:
                        break_i = df.index.get_loc(break_ts)
                        entry_i = df.index.get_loc(resolved_entry_ts)
                        if entry_i - break_i > retest_max_bars:
                            for tp_mult in r_tp_multiples:
                                out_rows.append(
                                    {
                                        **s.to_dict(),
                                        "entry_mode": entry_mode,
                                        "entry_ts_local": entry_ts,
                                        "tp_mult": float(tp_mult),
                                        "sl_price": float(sl),
                                        "outcome": "RETEST_TOO_LATE",
                                        "r": 0.0,
                                        "exit_ts_local": resolved_entry_ts,
                                    }
                                )
                            continue
                except Exception:
                    pass

            # simulate per TP multiple
            for tp_mult in r_tp_multiples:
                res = simulate_trade(
                    df=df,
                    entry_ts_local=resolved_entry_ts,
                    direction=direction,
                    sl_price=sl,
                    tp_mult=float(tp_mult),
                    max_hold_bars=max_hold_bars,
                )
                out_rows.append(
                    {
                        **s.to_dict(),
                        "entry_mode": entry_mode,
                        "entry_ts_local": entry_ts,
                        "tp_mult": float(tp_mult),
                        "sl_price": float(sl),
                        "outcome": res["outcome"],
                        "r": float(res["r"]),
                        "exit_ts_local": res["exit_ts_local"],
                    }
                )

    labeled = pd.DataFrame(out_rows)
    out_path = os.path.join(base_dir, "setups_labeled.parquet")
    labeled.to_parquet(out_path, index=False)
    print(f"Saved: {out_path} rows={len(labeled):,}")

    # report
    if len(labeled):
        group_cols = []
        if "orb_session" in labeled.columns:
            group_cols.append("orb_session")
        group_cols += ["break_dir", "entry_mode", "tp_mult"]

        report = (
            labeled.groupby(group_cols)
            .agg(
                count=("r", "size"),
                mean_r=("r", "mean"),
                sum_r=("r", "sum"),
                win_rate=("r", lambda x: (x > 0).mean()),
            )
            .reset_index()
            .sort_values(["mean_r", "win_rate"], ascending=[False, False])
        )

        print("\nTop 20 (mean_r then win_rate):")
        print(report.head(20).to_string(index=False))

        rep_path = os.path.join(base_dir, "edge_report.csv")
        report.to_csv(rep_path, index=False)
        print(f"Saved: {rep_path}")


if __name__ == "__main__":
    main()
