# session_transition.py
from __future__ import annotations
import pandas as pd

SESSION_ORDER = ["ASIA_09", "ASIA_10", "ASIA_11", "LONDON_18", "NY_23", "NYSE_0030"]


def get_prev_session(session: str) -> str | None:
    if session not in SESSION_ORDER:
        return None
    i = SESSION_ORDER.index(session)
    return SESSION_ORDER[i - 1] if i > 0 else None


def compute_session_stats(df_5m: pd.DataFrame) -> pd.DataFrame:
    g = df_5m.groupby(["local_date", "orb_session"])

    return g.agg(
        sess_high=("high", "max"),
        sess_low=("low", "min"),
        sess_open=("open", "first"),
        sess_close=("close", "last"),
    ).reset_index()


def add_session_transition_features(
    setups: pd.DataFrame,
    df_5m: pd.DataFrame,
) -> pd.DataFrame:

    stats = compute_session_stats(df_5m)
    stats = stats.set_index(["local_date", "orb_session"])

    rows = []

    for _, s in setups.iterrows():
        prev = get_prev_session(s["orb_session"])
        if prev is None:
            continue

        key = (s["local_date"], prev)
        if key not in stats.index:
            continue

        ps = stats.loc[key]

        rng = ps.sess_high - ps.sess_low
        direction = (
            "UP" if ps.sess_close > ps.sess_open
            else "DOWN" if ps.sess_close < ps.sess_open
            else "RANGE"
        )

        swept_high = int(ps.sess_high > s["orb_high"])
        swept_low = int(ps.sess_low < s["orb_low"])

        # AMD logic
        if swept_high ^ swept_low:
            amd = "MANIPULATION"
        elif direction == s["break_dir"]:
            amd = "DISTRIBUTION"
        else:
            amd = "ACCUMULATION"

        rows.append(
            {
                **s.to_dict(),
                "prior_session_range": rng,
                "prior_session_dir": direction,
                "prior_swept_high": swept_high,
                "prior_swept_low": swept_low,
                "is_continuation": int(direction == s["break_dir"]),
                "is_reversal": int(direction != s["break_dir"]),
                "amd_phase": amd,
            }
        )

    return pd.DataFrame(rows)
