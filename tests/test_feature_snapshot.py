import pandas as pd
import pytest

from feature_snapshot import assert_no_lookahead, build_setup_snapshot
from session_asof import session_high_asof


def test_session_high_asof_uses_so_far_not_final():
    ts = pd.date_range("2024-01-01 09:00", periods=3, freq="5min", tz="Australia/Brisbane")
    df = pd.DataFrame(
        {
            "ts_local": ts,
            "open": [100, 101, 102],
            "high": [105, 110, 130],  # final bar higher but should be unseen
            "low": [95, 99, 100],
            "close": [100, 105, 120],
            "session": ["ASIA", "ASIA", "ASIA"],
        }
    )

    hi_value, hi_ts = session_high_asof(df, "ASIA", ts[1])
    assert hi_value == 110
    assert hi_ts == ts[1]
    # Ensure we did not peek at the later 130 high
    assert hi_value != 130


def test_assert_no_lookahead_rejects_future_sources():
    asof = pd.Timestamp("2024-01-01 10:00", tz="Australia/Brisbane")
    future_ts = asof + pd.Timedelta(minutes=5)
    with pytest.raises(ValueError):
        assert_no_lookahead({"future_feature": future_ts}, asof)


def test_build_setup_snapshot_caps_day_high_so_far():
    ts = pd.date_range("2024-01-01 09:00", periods=3, freq="5min", tz="Australia/Brisbane")
    df = pd.DataFrame(
        {
            "ts_local": ts,
            "open": [1.0, 1.0, 1.0],
            "high": [10.0, 11.0, 20.0],
            "low": [0.5, 0.5, 0.5],
            "close": [5.0, 6.0, 7.0],
        }
    )

    snap = build_setup_snapshot(df, ts[1])
    assert snap["features"]["day_high_so_far"] == 11.0
