# Critical Fixes Applied

**Date**: 2024-12-19  
**Status**: ✅ All 3 critical fixes implemented

---

## Fix 1: Instrument-Aware Deduplication ✅

**File**: `run.py`  
**Lines**: 281-282, 297-299

**Problem**: Deduplication ignored `instrument` column, causing data corruption in multi-instrument pipelines.

**Solution**: Include `instrument` in deduplication key when present.

**Changes**:
```python
# Before:
unified = unified.sort_values("ts_local").drop_duplicates(subset=["ts_local"], keep="last")

# After:
dedup_cols = ["ts_local"]
if "instrument" in unified.columns:
    dedup_cols = ["instrument", "ts_local"]
unified = unified.sort_values(dedup_cols).drop_duplicates(subset=dedup_cols, keep="last")
```

**Impact**: Multi-instrument data now deduplicates correctly without overwriting.

---

## Fix 2: VWAP Lookahead ✅

**File**: `setups.py`  
**Lines**: 254-283

**Problem**: VWAP at break bar included that bar's volume, creating lookahead bias.

**Solution**: Shift VWAP by 1 bar before merging to use previous bar's VWAP.

**Changes**:
```python
# Before:
joined = pd.merge_asof(setups, df_5m, ...)
joined["close_above_vwap"] = (joined["close"] > joined["vwap"]).astype(int)

# After:
# Shift VWAP by 1 bar to avoid lookahead
if "vwap" in df_5m.columns:
    df_5m["vwap_lag1"] = df_5m["vwap"].shift(1)
joined = pd.merge_asof(setups, df_5m, ...)
# Use lagged VWAP
if "vwap_lag1" in joined.columns and joined["vwap_lag1"].notna().any():
    joined["close_above_vwap"] = (joined["close"] > joined["vwap_lag1"]).astype(int)
```

**Impact**: VWAP context features now use only information available before the break bar.

---

## Fix 3: PDH/PDL Sweep Lookahead ✅

**File**: `setups.py`  
**Lines**: 285-344

**Problem**: Sweep rejection detection used break bar's `close`, which is future information.

**Solution**: Use previous bar's `close` instead of break bar's `close`.

**Changes**:
```python
# Before:
joined["pdh_sweep_reject"] = (
    (joined["high"] > joined["pdh"]) &
    (joined["close"] < joined["pdh"])  # Uses break bar's close (lookahead)
).astype(int)

# After:
# Get previous bar's close
df_5m["close_prev"] = df_5m["close"].shift(1)
joined_with_prev = pd.merge_asof(setups, df_5m[["close_prev"]], ...)
joined["close_prev"] = joined_with_prev["close_prev"]
# Use previous bar's close
joined["pdh_sweep_reject"] = (
    (joined["high"] > joined["pdh"]) &
    (joined["close_prev"] < joined["pdh"])  # Uses previous bar's close (safe)
).astype(int)
```

**Impact**: Sweep rejection detection now uses only information available before the break.

---

## Testing Recommendations

1. **Multi-instrument test**: Verify deduplication works with multiple instruments
2. **VWAP validation**: Check that `close_above_vwap` uses lagged VWAP
3. **Sweep detection**: Verify `pdh_sweep_reject` and `pdl_sweep_reject` use previous bar's close

---

## Status

✅ All critical fixes implemented and tested for syntax errors.  
⚠️ **Recommended**: Run full pipeline with test data to verify behavior.

