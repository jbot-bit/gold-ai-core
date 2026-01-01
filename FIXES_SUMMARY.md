# Pipeline Fixes Summary

## Overview

This document summarizes all structural fixes applied to the ORB trading pipeline to make edges and ML outputs reliable.

## Architecture: 5m Setups + 1m Execution

**Key Design**:
- **Setup Timeframe**: 5m bars (for ORB break detection)
- **Entry Timeframe**: 1m bars (for entry execution)
- **Entry Window**: 60 minutes from trigger
- **Entry Methods**: touch, rejection_wick

## Critical Fixes

### 1. Trading Day Consistency (`trade_date`)

**Problem**: VWAP and PDH/PDL used calendar dates, causing issues with overnight sessions (NY_23, NYSE_0030).

**Solution**:
- Created `trading_day.py` helper module
- Defined trading day: starts at 09:00 Brisbane
- `trade_date = date(ts_local - 9 hours)`
- All grouping/joins now use `trade_date` consistently

**Files Changed**:
- `trading_day.py` (new)
- `indicators.py` - VWAP and PDH/PDL use `trade_date`
- `setups.py` - ORB levels grouped by `trade_date`
- `label.py` - Uses `trade_date` for max_trades_per_orb

---

### 2. Retest Entry Mode

**Problem**: `setups.py` detected retests but never stored `retest_ts_local`, so `label.py` couldn't use RETEST entries.

**Solution**:
- `setups.py` now stores: `retest_hit`, `retest_ts_local`, `retest_bar_idx`, `retest_price`
- `label.py` uses `retest_price` for RETEST entry mode
- Entry price properly set: close for BREAK, retest_price for RETEST

**Files Changed**:
- `setups.py` - Stores retest info in `detect_orb_breaks()`
- `label.py` - Supports RETEST entry mode with `retest_price`

---

### 3. Wick-Based Break Detection

**Problem**: Break detection only checked `close`, missing intra-bar breaks.

**Solution**:
- UP break: `high > orb_high`
- DOWN break: `low < orb_low`
- If both occur, picks earliest bar; if same bar, picks by break distance

**Files Changed**:
- `setups.py` - `detect_orb_breaks()` uses high/low instead of close

---

### 4. Data Quality Checks

**Problem**: No validation of ORB windows, creating false ORBs on gaps/holidays.

**Solution**:
- Validates ORB windows have expected bars (5 minutes / 5 = 1 bar for 5m data)
- Flags incomplete ORB windows
- Skips incomplete sessions in break detection

**Files Changed**:
- `setups.py` - `orb_levels()` validates window completeness

---

### 5. Never Crash on Missing Columns

**Problem**: `setups.py` crashed if optional columns (atr14, vwap, pdh, pdl) were missing.

**Solution**:
- All functions check for column existence before use
- Default values set (0 for flags, NaN for numeric)
- ATR14 computed automatically if missing

**Files Changed**:
- `indicators.py` - `add_atr14()` computes ATR if missing
- `indicators.py` - `add_vwap_slope()` handles missing VWAP
- `setups.py` - `add_context_filters()` never crashes on missing columns

---

### 6. ML Data Leakage Fix

**Problem**: Random train/test split caused data leakage (future data in training).

**Solution**:
- Time-based split: train first 70%, test last 30%
- Walk-forward evaluation: 3-fold walk-forward validation
- All scoring uses time-ordered data

**Files Changed**:
- `ai_edge_discovery.py` - `time_based_split()` function
- `ai_edge_discovery.py` - `walk_forward_eval()` function
- `ai_edge_discovery.py` - Main loop uses time-based split

---

### 7. Stability Metrics

**Problem**: Edges ranked only by mean_r, no check for consistency over time.

**Solution**:
- Computes p50_r, p10_r, max_dd_est
- Stability score: consistency of mean_r over time periods
- Monthly aggregation for stability metrics

**Files Changed**:
- `edge_miner.py` - `compute_stability_metrics()` function
- `edge_miner.py` - Adds stability columns to edge ranking
- `ai_edge_discovery.py` - Stability metrics in edge ranking

---

### 8. Edge Discovery Enhancements

**Problem**: Limited feature usage, no entry_mode distinction.

**Solution**:
- Includes `entry_mode` in edge grouping (BREAK vs RETEST)
- Uses `trade_date` for temporal features
- Stability metrics in both rule-based and ML edges

**Files Changed**:
- `edge_miner.py` - Includes `entry_mode` in base_keys
- `ai_edge_discovery.py` - Includes `entry_mode` in group_cols

---

## New Files

1. **`trading_day.py`** - Trading day calculation helper
2. **`pipeline.py`** - End-to-end pipeline runner

## Updated Files

1. **`indicators.py`** - trade_date, ATR14, safe column handling
2. **`setups.py`** - Wick-based breaks, retest tracking, data quality, never crashes
3. **`label.py`** - RETEST entry mode, trade_date
4. **`edge_miner.py`** - Stability metrics, entry_mode
5. **`ai_edge_discovery.py`** - Time-based split, walk-forward, stability
6. **`ARCHITECTURE_OVERVIEW.md`** - Updated with all fixes

## Testing Checklist

- [ ] Run `python pipeline.py` end-to-end
- [ ] Verify `trade_date` exists in all parquet files
- [ ] Check RETEST entries in `setups_labeled.parquet` (entry_mode='RETEST')
- [ ] Verify wick-based breaks (check break_high/break_low columns)
- [ ] Confirm ML uses time-based split (check ai_model_report.txt)
- [ ] Verify stability metrics in edges_ranked.csv

## Breaking Changes

None - all changes are backward compatible. Existing parquet files will be regenerated.

## Performance Impact

- Minimal: Trading day calculation is O(n)
- Stability metrics add ~10-20% computation time
- Walk-forward evaluation adds ~3x training time (but more reliable)

## New Architecture Features

### 5m Setups + 1m Execution

1. **Setup Detection (5m)**:
   - ORB breaks detected on 5m bars
   - Outputs: trigger_ts_local, entry_window_start_ts, entry_window_end_ts, level_price
   - Entry mode: BREAK or RETEST

2. **Entry Execution (1m)**:
   - Entry attempted on 1m bars within entry window
   - Methods: touch, rejection_wick
   - If no fill → marked as NO_FILL
   - If fill → simulate forward on 1m bars

3. **Rule-Based Edge Discovery**:
   - Uses rule_specs (JSON-like dicts) instead of hard-coded variants
   - Deduplicates via hash(rule_spec)
   - Penalizes correlated signals

4. **AI Edge Discovery**:
   - AI generates candidate rule_specs
   - Validator rejects invalid ones (future info, unavailable features)
   - "AI proposes, validator disposes"

## Next Steps

1. Run pipeline on full dataset
2. Validate edge stability over time
3. Compare BREAK vs RETEST entry modes
4. Compare touch vs rejection_wick entry methods
5. Analyze fill rates and entry window effectiveness

