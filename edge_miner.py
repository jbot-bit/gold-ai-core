# edge_miner.py
from __future__ import annotations

import os
import itertools
import pandas as pd
import yaml


def load_cfg():
    base_dir = os.path.dirname(__file__)
    with open(os.path.join(base_dir, "config.yaml"), "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def apply_filter(df: pd.DataFrame, f: dict) -> pd.Series:
    """
    Supported ops: eq, ne, gt, gte, lt, lte, in
    """
    col = f["col"]
    op = f.get("op", "eq")
    val = f.get("value")

    if col not in df.columns:
        # filter can't be applied -> always false (so it won't create fake edges)
        return pd.Series(False, index=df.index)

    s = df[col]

    if op == "eq":
        return s == val
    if op == "ne":
        return s != val
    if op == "gt":
        return s > val
    if op == "gte":
        return s >= val
    if op == "lt":
        return s < val
    if op == "lte":
        return s <= val
    if op == "in":
        return s.isin(val if isinstance(val, (list, tuple, set)) else [val])

    raise ValueError(f"Unknown filter op: {op}")


def main():
    base_dir = os.path.dirname(__file__)
    cfg = load_cfg()

    min_count = int(cfg.get("edge_miner", {}).get("min_count", 40))
    max_filters_per_combo = int(cfg.get("edge_miner", {}).get("max_filters_per_combo", 3))
    top_n = int(cfg.get("edge_miner", {}).get("top_n", 30))

    filters = cfg.get("filters", [])
    if not filters:
        raise SystemExit("No filters defined in config.yaml under 'filters:'")

    labeled_path = os.path.join(base_dir, "setups_labeled.parquet")
    if not os.path.exists(labeled_path):
        raise FileNotFoundError("Missing setups_labeled.parquet. Run label.py first.")

    df = pd.read_parquet(labeled_path)

    # Basic sanity: avoid NO_CLOSE_BREAK and NO_DATA rows
    if "outcome" in df.columns:
        df = df[~df["outcome"].isin(["NO_DATA"])].copy()

    # Ensure columns exist
    required = ["orb_session", "break_dir", "tp_mult", "r"]
    for c in required:
        if c not in df.columns:
            raise KeyError(f"Missing required column in labeled data: {c}")

    # Build filter masks once
    filt_masks = {}
    for f in filters:
        name = f["name"]
        filt_masks[name] = apply_filter(df, f)

    results = []

    # Base grouping keys (what you currently see in edge_report.csv)
    base_keys = ["orb_session", "break_dir", "tp_mult"]

    # Iterate combos of 1..max_filters_per_combo
    filt_names = [f["name"] for f in filters]
    for k in range(1, max_filters_per_combo + 1):
        for combo in itertools.combinations(filt_names, k):
            mask = pd.Series(True, index=df.index)
            for n in combo:
                mask &= filt_masks[n]

            sub = df[mask]
            if sub.empty:
                continue

            rep = (
                sub.groupby(base_keys)
                .agg(
                    count=("r", "size"),
                    mean_r=("r", "mean"),
                    sum_r=("r", "sum"),
                    win_rate=("r", lambda x: (x > 0).mean()),
                )
                .reset_index()
            )

            rep = rep[rep["count"] >= min_count].copy()
            if rep.empty:
                continue

            rep["filters"] = " & ".join(combo)
            results.append(rep)

    if not results:
        print("No qualifying edges found (try lowering edge_miner.min_count).")
        return

    out = pd.concat(results, ignore_index=True)

    # Rank: mean_r primary, then win_rate, then count, then sum_r
    out = out.sort_values(["mean_r", "win_rate", "count", "sum_r"], ascending=[False, False, False, False])

    out_path = os.path.join(base_dir, "edges_ranked.csv")
    out.to_csv(out_path, index=False)

    print(f"Saved: {out_path} rows={len(out):,}")
    print("\nTOP EDGES:")
    print(out.head(top_n).to_string(index=False))


if __name__ == "__main__":
    main()
