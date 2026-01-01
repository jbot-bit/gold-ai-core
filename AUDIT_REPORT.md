# Full System Logic Audit Report

**Date**: 2024-12-19  
**Scope**: End-to-end trading pipeline audit  
**Objective**: Verify correctness, data integrity, no leakage, determinism, and architecture compliance

---

## Executive Summary

The pipeline is **largely correct** with several **critical issues** that must be fixed before production use. The architecture follows the intended design (5m setups, 1m execution), but there are data leakage risks, deduplication gaps, and potential timestamp inconsistencies.

---

## 1. Data Flow Integrity

### ✅ What is Correct

1. **Timezone handling**: Consistent use of `Australia/Brisbane` throughout
   - `run.py`: Converts all timestamps to `tz_target = "Australia/Brisbane"`
   - `dbn_loader.py`: Converts `ts_utc` → `ts_local` using target timezone
   - `trading_day.py`: Uses 09:00 Brisbane boundary consistently

2. **trade_date calculation**: Single source of truth
   - `trading_day.py` provides `add_trade_date()` helper
   - Used consistently in: `dbn_loader.py`, `resample.py`, `indicators.py`, `setups.py`
   - Formula: `trade_date = date(ts_local - 9 hours)` ✓

3. **DBN → 1m → 5m flow**: Correct derivation
   - DBN files load as 1m bars (`load_dbn_ohlcv_1m`)
   - 5m bars derived via `resample_1m_to_5m()` ✓
   - Wall-clock alignment preserved (critical for ORB windows) ✓

### ⚠️ What is Risky

1. **Deduplication key mismatch**
   - **File**: `run.py:282`
   - **Issue**: `unified` deduplicates on `ts_local` only
   - **Risk**: If CSV and DBN have same `ts_local` but different `instrument`, only one row kept
   - **Fix**: Deduplicate on `(instrument, ts_utc)` or `(instrument, ts_local)` if instrument available

2. **Missing instrument in deduplication**
   - **File**: `run.py:282`, `run.py:299`
   - **Issue**: Deduplication doesn't consider `instrument` column
   - **Risk**: Multi-instrument data will overwrite each other
   - **Fix**: Include `instrument` in deduplication key if present

3. **CSV vs DBN timestamp precision**
   - **File**: `run.py:134` (CSV), `loaders/dbn_loader.py:133` (DBN)
   - **Issue**: CSV deduplicates on `ts_local`, DBN on `ts_utc`
   - **Risk**: Same bar from different sources may not deduplicate correctly
   - **Fix**: Standardize deduplication key (prefer `ts_utc` when available)

### ❌ What is Broken

1. **No instrument-aware deduplication**
   - **File**: `run.py:282`, `run.py:299`
   - **Issue**: `drop_duplicates(subset=["ts_local"])` ignores instrument
   - **Why wrong**: Multi-instrument pipeline will corrupt data
   - **Minimal fix**:
     ```python
     # In run.py, line 282:
     dedup_cols = ["ts_local"]
     if "instrument" in unified.columns:
         dedup_cols = ["instrument", "ts_local"]
     unified = unified.sort_values(dedup_cols).drop_duplicates(subset=dedup_cols, keep="last")
     ```

2. **DBN resampled 5m added to unified without deduplication check**
   - **File**: `run.py:265-266`
   - **Issue**: `df_5m` from DBN added to `parts_all` without checking for CSV overlap
   - **Why wrong**: If CSV already has 5m bars, duplicates will exist until line 282
   - **Minimal fix**: Already handled by line 282 deduplication, but should log overlap

---

## 2. Timeframe Separation

### ✅ What is Correct

1. **setups.py uses ONLY 5m data**
   - **File**: `setups.py:358` - loads `db_5m_indicators.parquet` ✓
   - **File**: `setups.py:244` - `add_context_filters()` uses `df_5m` ✓
   - **File**: `setups.py:87-238` - `detect_orb_breaks()` operates on 5m DataFrame ✓

2. **label.py entry/exit uses ONLY 1m data**
   - **File**: `label.py:253` - loads `db_1min.parquet` ✓
   - **File**: `label.py:33-162` - `simulate_entry_1m()` slices `df_1m` by entry window ✓
   - **File**: `label.py:165-227` - `simulate_trade_1m()` forward-walks on `df_1m` only ✓

3. **ATR/SL/TP sourced from 5m setup context**
   - **File**: `label.py:296` - SL calculated from `orb_high/orb_low` (5m setup) ✓
   - **File**: `label.py:72-82` - 1m ATR computed locally if needed (not from 5m) ✓
   - **Note**: This is acceptable - 1m ATR for rejection_wick is computed on-the-fly

### ⚠️ What is Risky

1. **1m ATR computation in entry window**
   - **File**: `label.py:72-82`
   - **Issue**: ATR computed only on `window_bars` (entry window slice)
   - **Risk**: ATR may be unstable with only 14-60 bars
   - **Recommendation**: Compute 1m ATR on full `df_1m` before slicing, or use 5m ATR scaled

### ❌ What is Broken

**NONE** - Timeframe separation is correctly enforced.

---

## 3. No Leakage / No Lookahead

### ✅ What is Correct

1. **Entry simulation is forward-only**
   - **File**: `label.py:196-198` - `forward = df_1m.iloc[start_i + 1 : end_i + 1]` ✓
   - **File**: `label.py:203-217` - Iterates forward, no lookback ✓

2. **Setup detection uses backward merge**
   - **File**: `setups.py:254-260` - `merge_asof(..., direction="backward")` ✓
   - **File**: `setups.py:326-332` - HTF regime uses `direction="backward"` ✓

3. **ORB break detection is forward-only**
   - **File**: `setups.py:125` - `after = df[(df["trade_date"] == trade_date) & (df["ts_local"] > orb_ts)]` ✓

### ⚠️ What is Risky

1. **VWAP context at trigger time**
   - **File**: `setups.py:254-260`
   - **Issue**: `merge_asof(..., direction="backward")` gets VWAP from break bar or earlier
   - **Risk**: If VWAP is computed on break bar, it includes the break bar itself (lookahead)
   - **Verification needed**: Check if VWAP at break bar includes that bar's volume
   - **Fix if needed**: Use `direction="backward"` with `allow_exact_matches=False` or shift VWAP by 1 bar

2. **PDH/PDL may include current day**
   - **File**: `indicators.py:127-147`
   - **Issue**: `add_pdh_pdl()` maps previous day, but if `trade_date` grouping is wrong, could leak
   - **Verification**: `pdh/pdl` are mapped from previous `trade_date`, so should be safe
   - **Status**: Appears correct, but verify in production

3. **VWAP slope lookback**
   - **File**: `indicators.py:85-101`
   - **Issue**: `vwap_slope = sign(vwap - vwap.shift(lookback_bars))`
   - **Risk**: If `lookback_bars=6`, slope at bar N uses bar N-6, which is safe
   - **Status**: Safe (backward-looking)

### ❌ What is Broken

1. **VWAP includes break bar in calculation**
   - **File**: `indicators.py:54-82`
   - **Issue**: VWAP is cumulative within `trade_date`, so break bar's volume affects VWAP
   - **File**: `setups.py:254-260` - `merge_asof` gets VWAP at trigger time
   - **Why wrong**: VWAP at break bar includes that bar, creating lookahead
   - **Minimal fix**:
     ```python
     # In setups.py, add_context_filters():
     # Shift VWAP by 1 bar to exclude break bar
     df_5m["vwap_lag1"] = df_5m["vwap"].shift(1)
     # Then merge using vwap_lag1 instead of vwap
     ```

2. **PDH/PDL sweep detection uses break bar close**
   - **File**: `setups.py:272-276`, `setups.py:283-286`
   - **Issue**: `pdh_sweep_reject` checks `(high > pdh) & (close < pdh)` on break bar
   - **Why wrong**: Close of break bar is future information at trigger time
   - **Minimal fix**: Use `high > pdh` only, or use previous bar's close

---

## 4. Determinism & Replay Safety

### ✅ What is Correct

1. **No randomness in core logic**
   - All operations are deterministic ✓
   - No `random_state` issues found ✓

2. **Intrabar rules are deterministic**
   - **File**: `label.py:207-217` - SL-first rule (deterministic) ✓
   - **File**: `label.py:95-102` - First-touch fill (deterministic) ✓

3. **Deduplication uses `keep="last"`**
   - **File**: `run.py:282`, `run.py:299` - Consistent deduplication strategy ✓

### ⚠️ What is Risky

1. **Timezone conversion edge cases**
   - **File**: `run.py:75-78` - Uses `ambiguous="infer"` and `nonexistent="shift_forward"`
   - **Risk**: DST transitions may produce non-deterministic results
   - **Recommendation**: Use explicit DST handling or document expected behavior

2. **Resampling edge cases**
   - **File**: `loaders/resample.py:76` - `resample("5min", label="left", closed="left")`
   - **Risk**: Boundary bars may be handled differently on replay
   - **Status**: Should be deterministic, but verify with test data

### ❌ What is Broken

**NONE** - Determinism appears correct.

---

## 5. Overlap & Duplication Safety

### ✅ What is Correct

1. **Deduplication on ts_local in unified**
   - **File**: `run.py:282` - `drop_duplicates(subset=["ts_local"], keep="last")` ✓

2. **Deduplication on ts_utc in DBN loader**
   - **File**: `loaders/dbn_loader.py:133` - `drop_duplicates(subset=["ts_utc"], keep="last")` ✓

### ⚠️ What is Risky

1. **CSV and DBN may overlap**
   - **File**: `run.py:281-282`
   - **Issue**: If same timestamp exists in both CSV and DBN, only last one kept
   - **Risk**: Unpredictable which source wins
   - **Recommendation**: Prefer DBN over CSV, or add source column and deduplicate by priority

2. **No instrument-aware deduplication**
   - **File**: `run.py:282`
   - **Issue**: Same `ts_local` from different instruments will deduplicate incorrectly
   - **Risk**: Multi-instrument data corruption
   - **Fix**: See Section 1, Issue #1

### ❌ What is Broken

1. **Missing instrument in deduplication key**
   - **File**: `run.py:282`, `run.py:299`
   - **Issue**: `drop_duplicates(subset=["ts_local"])` ignores instrument
   - **Why wrong**: Multi-instrument pipeline will corrupt data
   - **Minimal fix**: See Section 1, Issue #1

---

## 6. Efficiency & Scaling

### ✅ What is Correct

1. **Vectorized operations**
   - Most pandas operations are vectorized ✓
   - Groupby aggregations are efficient ✓

2. **Parquet I/O**
   - All intermediate files use Parquet (efficient) ✓

### ⚠️ What is Risky

1. **Row-by-row iteration in setups.py**
   - **File**: `setups.py:113-236` - `for _, r in levels.iterrows():`
   - **Issue**: Iterates over ORB levels row-by-row
   - **Impact**: Slow for many ORB sessions
   - **Recommendation**: Vectorize break detection if possible, or use `apply()` with vectorized logic

2. **Row-by-row iteration in label.py**
   - **File**: `label.py:286` - `for _, s in setups.iterrows():`
   - **Issue**: Iterates over setups row-by-row
   - **Impact**: Slow for many setups
   - **Recommendation**: Batch process or vectorize entry simulation

3. **Repeated ATR computation**
   - **File**: `label.py:72-82` - ATR computed per setup if rejection_wick enabled
   - **Issue**: ATR recomputed for each setup
   - **Recommendation**: Compute 1m ATR once on full `df_1m` before main loop

### ❌ What is Broken

**NONE** - Efficiency issues are optimization opportunities, not correctness bugs.

---

## 7. Architecture Sanity

### ✅ What is Correct

1. **5m = structure & signal**
   - `setups.py` operates on 5m only ✓
   - ORB levels computed from 5m ✓

2. **1m = execution & truth**
   - `label.py` executes on 1m only ✓
   - Entry/exit simulation on 1m ✓

3. **AI = proposal only, validator = enforcement**
   - **File**: `ai_edge_discovery.py:55-94` - `validate_rule_spec()` rejects future info ✓
   - **File**: `ai_edge_discovery.py:431-441` - Validates candidates before use ✓

### ⚠️ What is Risky

1. **AI feature importance may suggest leakage**
   - **File**: `ai_edge_discovery.py:384-396`
   - **Issue**: Feature importances computed on train set, but validation happens after
   - **Risk**: High importance on leakage features may not be caught
   - **Status**: Validator should catch this, but verify

### ❌ What is Broken

**NONE** - Architecture is sound.

---

## 8. Failure Modes

### ✅ What is Correct

1. **Missing ORB window handling**
   - **File**: `setups.py:376-389` - Filters incomplete ORB windows ✓
   - **File**: `setups.py:69-79` - Logs warnings for missing NYSE_0030 ✓

2. **Empty file handling**
   - **File**: `run.py:251-254` - Skips empty DBN files ✓
   - **File**: `label.py:63-69` - Handles empty entry windows ✓

3. **Missing column handling**
   - **File**: `setups.py:244-310` - `add_context_filters()` sets defaults for missing columns ✓
   - **File**: `indicators.py:91-94` - ATR computation handles missing VWAP ✓

### ⚠️ What is Risky

1. **DST edge cases**
   - **File**: `run.py:75-78`, `loaders/resample.py:51`
   - **Issue**: `ambiguous="infer"` may produce unexpected results during DST transitions
   - **Recommendation**: Test with DST transition dates, or use explicit timezone handling

2. **Partial trading days**
   - **File**: `setups.py:125` - `after = df[(df["trade_date"] == trade_date) & (df["ts_local"] > orb_ts)]`
   - **Issue**: If trading day is incomplete, break detection may fail silently
   - **Status**: Handled by empty check, but no explicit logging

3. **Corrupted DBN rows**
   - **File**: `loaders/dbn_loader.py:108-109` - Drops rows with missing OHLC
   - **Issue**: No logging of dropped rows
   - **Recommendation**: Log count of dropped rows

### ❌ What is Broken

**NONE** - Failure modes are handled gracefully.

---

## Summary of Critical Issues

### Must Fix Before Production

1. **❌ Instrument-aware deduplication** (Section 1, Issue #1)
   - **Impact**: Data corruption in multi-instrument pipelines
   - **Priority**: CRITICAL

2. **❌ VWAP lookahead** (Section 3, Issue #1)
   - **Impact**: Data leakage in setup detection
   - **Priority**: CRITICAL

3. **❌ PDH/PDL sweep lookahead** (Section 3, Issue #2)
   - **Impact**: Data leakage in context features
   - **Priority**: HIGH

### Should Fix Soon

4. **⚠️ CSV vs DBN deduplication key mismatch** (Section 1, Issue #3)
   - **Impact**: Unpredictable deduplication
   - **Priority**: MEDIUM

### Nice to Have

5. **⚠️ Efficiency improvements** (Section 6)
   - **Impact**: Performance, not correctness
   - **Priority**: LOW

---

## Recommendations

1. **Immediate fixes** (before any production use):
   - Add instrument to deduplication keys
   - Fix VWAP lookahead (shift by 1 bar)
   - Fix PDH/PDL sweep detection (use previous bar close)

2. **Testing**:
   - Test with multi-instrument data
   - Test with DST transition dates
   - Test with overlapping CSV/DBN files

3. **Monitoring**:
   - Log deduplication counts
   - Log dropped rows in DBN loader
   - Log incomplete ORB windows

4. **Documentation**:
   - Document DST handling assumptions
   - Document deduplication priority (DBN > CSV)
   - Document intrabar fill rules

---

## Conclusion

The pipeline is **architecturally sound** and follows the intended design. However, **3 critical issues** must be fixed before production:

1. Instrument-aware deduplication
2. VWAP lookahead
3. PDH/PDL sweep lookahead

With these fixes, the system will be **logically sound, leak-free, deterministic, and production-safe**.

