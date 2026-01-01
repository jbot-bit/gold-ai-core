# Trading Pipeline Architecture Overview

## Executive Summary

This is an **ORB (Opening Range Breakout) trading pipeline** for gold futures (COMEX MGC1!) that:
1. Ingests CSV OHLCV data from TradingView
2. Builds multi-timeframe databases (1m, 5m, 60m)
3. Detects ORB breakouts across 6 session windows
4. Labels trades with R-multiples via forward simulation
5. Discovers edges using both rule-based filtering and ML models

**Target Market**: Gold futures (MGC1!)  
**Timezone**: Australia/Brisbane (UTC+10)  
**Setup Timeframe**: 5-minute bars (for ORB break detection)  
**Entry Timeframe**: 1-minute bars (for entry execution)  
**Strategy Type**: ORB Breakout with optional retest entries  
**Entry Methods**: touch, rejection_wick

---

## Pipeline Architecture

### Data Flow

```
CSV Files (data/*.csv)
    ↓
[run.py] → data_unified.parquet, db_1min.parquet, db_5min.parquet, db_60min.parquet
    ↓
[indicators.py] → db_5m_indicators.parquet (adds VWAP, PDH/PDL, sessions, ORB flags)
    ↓
[htf_regime.py] → db_60min_regime.parquet (optional HTF trend/range/volatility)
    ↓
[setups.py] → setups.parquet (ORB levels + break detection + context features)
    ↓
[label.py] → setups_labeled.parquet (forward simulation, R-multiples)
    ↓
[edge_miner.py] → edges_ranked.csv (rule-based edge discovery)
[ai_edge_discovery.py] → ai_edges_ranked.csv (ML-based edge discovery)
[ai_edge_discovery_reg.py] → ai_edges_ranked_reg.csv (regression variant)
```

### Execution Order (Dependencies)

1. **run.py** - No dependencies (reads CSV files)
2. **indicators.py** - Requires: `db_5min.parquet` (from run.py)
3. **htf_regime.py** - Requires: `db_60min.parquet` (from run.py) [OPTIONAL]
4. **setups.py** - Requires: `db_5m_indicators.parquet`, optionally `db_60min_regime.parquet`
5. **label.py** - Requires: `db_5m_indicators.parquet`, `setups.parquet`
6. **edge_miner.py** - Requires: `setups_labeled.parquet`
7. **ai_edge_discovery.py** - Requires: `setups_labeled.parquet`
8. **ai_edge_discovery_reg.py** - Requires: `setups_labeled.parquet`

---

## Core Components

### 1. Data Ingestion (`run.py`)

**Purpose**: Convert TradingView CSV exports into normalized parquet databases

**Key Features**:
- Auto-detects time column and OHLC columns
- Handles mixed timeframes (1m, 5m, 60m) in same directory
- Timezone handling: assumes naive timestamps are Brisbane, stores as timezone-aware
- Smart resampling: prefers true grid-aligned bars, falls back to resampling
- Creates 3 canonical databases: 1min, 5min, 60min

**Outputs**:
- `data_unified.parquet` - All raw bars deduped
- `db_1min.parquet` - 1-minute bars (true or resampled)
- `db_5min.parquet` - 5-minute bars (true or resampled)
- `db_60min.parquet` - 60-minute bars (true or resampled)

**Assumptions**:
- ✅ CSV files have standard OHLC columns (case-insensitive)
- ✅ Timestamps are either naive (assumed Brisbane) or timezone-aware
- ⚠️ **BROKEN**: No validation that timestamps are actually sequential
- ⚠️ **BROKEN**: No handling of gaps/holidays (may create false ORBs)

---

### 2. Indicators (`indicators.py`)

**Purpose**: Add technical indicators and session/ORB tagging

**Features**:
- **trade_date**: Trading day field (starts at 09:00 Brisbane) - used consistently throughout pipeline
- **VWAP**: Session-based (resets by trade_date), uses HLC3 by default
- **VWAP Slope**: Binary signal (up/down/flat) over 6-bar lookback (safe if VWAP missing)
- **PDH/PDL**: Previous Day High/Low (based on trade_date, not calendar date)
- **ATR14**: Computed if missing (True Range over 14 bars)
- **Sessions**: ASIA (09:00-17:00), LONDON (18:00-23:00), NY_FUTURES (23:00-00:30), NYSE (00:30-01:00)
- **ORB Windows**: 6 five-minute windows (ASIA_09, ASIA_10, ASIA_11, LONDON_18, NY_23, NYSE_0030)

**Outputs**:
- `db_5m_indicators.parquet` - 5m bars with all indicators

**Fixes Applied**:
- ✅ **FIXED**: VWAP and PDH/PDL now use `trade_date` (trading day starting 09:00)
- ✅ **FIXED**: ATR14 computed automatically if missing
- ✅ **FIXED**: All functions handle missing columns gracefully (no crashes)

---

### 3. HTF Regime (`htf_regime.py`) [OPTIONAL]

**Purpose**: Higher timeframe context (60m bars)

**Features**:
- **HTF Trend**: +1 (uptrend), -1 (downtrend), 0 (neutral) based on HH/HL vs LL/LH
- **HTF Range Position**: 0-1 normalized position within 20-bar range
- **HTF ATR Z-Score**: Volatility regime (z-score of ATR14)

**Outputs**:
- `db_60min_regime.parquet` - HTF features per 60m bar

**Assumptions**:
- ✅ ATR computed if missing
- ⚠️ **WEAK**: Trend detection uses only 3-bar lookback (very short for 60m)
- ⚠️ **WEAK**: No validation that HTF data exists for all 5m bars

---

### 4. Setup Detection (`setups.py`)

**Purpose**: Identify ORB breakouts and add context features

**Key Logic**:
1. **ORB Levels**: For each (trade_date, orb_session), compute high/low of 5-minute ORB window
   - Data quality check: validates ORB window has expected bars
2. **Break Detection (WICK-BASED)**: 
   - UP break if `high > orb_high`
   - DOWN break if `low < orb_low`
   - If both occur, picks earliest bar; if same bar, picks by break distance
3. **Retest Tracking**: 
   - Stores: `retest_hit` (0/1), `retest_ts_local`, `retest_bar_idx`, `retest_price`
   - Checks if price revisits ORB level within `retest_max_bars` (default 6)
4. **Context Features** (all safe - never crashes on missing columns):
   - VWAP position (above/below) - defaults to 0 if VWAP missing
   - PDH/PDL touches and sweep-rejects - defaults to 0 if missing
   - AMD-style day_state (ACCUMULATION/MANIPULATION/DISTRIBUTION)
   - HTF regime alignment (if available)

**Outputs**:
- `setups.parquet` - One row per ORB break with retest info

**Fixes Applied**:
- ✅ **FIXED**: Wick-based break detection (high/low, not just close)
- ✅ **FIXED**: Retest timestamp and price stored (`retest_ts_local`, `retest_price`)
- ✅ **FIXED**: Uses `trade_date` consistently
- ✅ **FIXED**: Data quality checks for ORB windows
- ✅ **FIXED**: Never crashes on missing columns (atr14, vwap, pdh, pdl, etc.)

---

### 5. Trade Labeling (`label.py`)

**Purpose**: Forward-simulate trades using 1m entry execution

**Key Logic**:
1. **Setup Detection**: On 5m bars (from setups.py)
2. **Entry Execution**: On 1m bars within entry window (60 minutes default)
3. **Entry Methods**:
   - **touch**: Price touches level_price (low <= level <= high for long, high >= level >= low for short)
   - **rejection_wick**: Must touch level, then close back in direction, with wick >= threshold (% of range or ATR multiple)
4. **Entry Window**: From `trigger_ts_local` to `trigger_ts_local + ENTRY_WINDOW_MINUTES`
5. **SL Placement**: Opposite side of ORB (orb_low for UP, orb_high for DOWN)
6. **TP Calculation**: Entry ± (risk × tp_mult) where tp_mult ∈ [1.0, 2.0]
7. **Simulation**: Forward walk on 1m bars after entry, SL-first fill model
8. **Time Exit**: After max_hold_bars (48 bars = 48 minutes), mark-to-market at close

**Outputs**:
- `setups_labeled.parquet` - Labeled trades with:
  - `filled`: bool (whether entry filled)
  - `fill_reason`: str (TOUCH, REJECTION_WICK, NO_FILL, etc.)
  - `entry_ts_local`: timestamp of entry fill
  - `entry_price`: price of entry
  - `exit_ts_local`, `exit_price`, `outcome`, `r`
- `edge_report.csv` - Summary by (orb_session, break_dir, entry_mode, fill_reason, tp_mult)

**Architecture**:
- ✅ **5m setups + 1m execution**: Setups detected on 5m, entries executed on 1m
- ✅ **Entry window**: 60-minute window for entry execution
- ✅ **Multiple entry methods**: touch and rejection_wick supported

---

### 6. Edge Discovery

#### 6a. Rule-Based (`edge_miner.py`)

**Purpose**: Find profitable rule_specs with stability metrics

**Logic**:
- Uses **rule_specs** (JSON-like dicts) instead of hard-coded variants
- Rule_spec contains: filters, entry_method, tp_mult, entry_mode
- Generates rule_specs from config.yaml filters
- Deduplicates via `hash(rule_spec)`
- Penalizes highly correlated signals
- Groups by (orb_session, break_dir)
- Computes: count, mean_r, sum_r, win_rate, p50_r, p10_r, max_dd_est
- Stability metrics: computes std of mean_r over time periods (monthly)
- Ranks by final_score (stability_score × correlation_penalty), mean_r, win_rate

**Outputs**:
- `edges_ranked.csv` - Top edges with rule_specs and stability metrics

**Architecture**:
- ✅ **Rule-based specs**: No hard-coded variant grids
- ✅ **Deduplication**: Hash-based deduplication
- ✅ **Correlation penalty**: Reduces score for highly correlated signals

#### 6b. ML-Based (`ai_edge_discovery.py`)

**Purpose**: AI generates candidate rule_specs, validator disposes

**Features**:
- Trains XGBClassifier on filled trades (800 trees, depth 4, LR 0.04)
- **Time-based split**: Train on first 70%, test on last 30% (no data leakage)
- **Walk-forward evaluation**: 3-fold walk-forward validation
- **AI proposes**: Generates candidate rule_specs based on feature importances
- **Validator disposes**: Rejects rule_specs that:
  - Use future info (exit_ts_local, exit_price, outcome, r, etc.)
  - Use unavailable-at-trigger features
  - Have invalid entry_methods
- Scores edges using validated rule_specs

**Outputs**:
- `ai_model_report.txt` - Classification metrics + walk-forward results
- `ai_feature_importance.csv` - Feature importance
- `ai_edges_ranked.csv` - Edges from validated rule_specs

**Architecture**:
- ✅ **AI proposes, validator disposes**: AI generates candidates, validator rejects invalid ones
- ✅ **Strict validation**: No future info, no unavailable features
- ✅ **Time-based validation**: Walk-forward ensures no data leakage

#### 6c. ML Regression (`ai_edge_discovery_reg.py`)

**Purpose**: XGBoost regressor to predict R-multiple directly

**Features**:
- Similar to classifier but predicts continuous R
- Uses XGBRegressor (1200 trees, depth 4, LR 0.03)
- Ranks by predicted R (p_r)

**Outputs**:
- `ai_model_report_reg.txt` - MAE, R²
- `ai_setups_top300_reg.csv` - Top 300 by p_r
- `ai_edges_ranked_reg.csv` - Edges ranked by avg_p_r

**Assumptions**:
- ✅ Captures R-magnitude (better than binary)
- ⚠️ **WEAK**: Same data leakage risks as classifier
- ⚠️ **WEAK**: No outlier handling (large R values may skew model)

---

## Fixed Issues

### Critical Fixes Applied

1. ✅ **FIXED: Retest Entry Mode**
   - `setups.py` now stores: `retest_hit`, `retest_ts_local`, `retest_bar_idx`, `retest_price`
   - `label.py` uses `retest_price` for RETEST entry mode
   - **Impact**: RETEST entry mode now works correctly

2. ✅ **FIXED: Trading Day Consistency**
   - New `trade_date` field: trading day starts at 09:00 Brisbane
   - VWAP and PDH/PDL now use `trade_date` (not calendar date)
   - All grouping/joins use `trade_date` consistently
   - **Impact**: Correct handling of overnight sessions (NY_23, NYSE_0030)

3. ✅ **FIXED: Wick-Based Break Detection**
   - UP break: `high > orb_high`
   - DOWN break: `low < orb_low`
   - If both occur, picks earliest; if same bar, picks by break distance
   - **Impact**: Captures all valid breakouts, no lookahead bias

4. ✅ **FIXED: Data Quality Checks**
   - Validates ORB windows have expected bars (5 minutes / 5 = 1 bar for 5m data)
   - Skips incomplete ORB windows
   - **Impact**: Prevents false ORBs from gaps/holidays

5. ✅ **FIXED: ML Data Leakage**
   - Time-based split: train first 70%, test last 30%
   - Walk-forward evaluation (3 folds)
   - **Impact**: Reliable performance estimates, no future data leakage

### Remaining Known Limitations

6. **No Slippage/Commission**
   - All fills assumed perfect
   - **Impact**: Overstates returns, especially for tight ORBs
   - **Status**: Not fixed (research pipeline, not production)

7. **SL-First Fill Model May Be Too Conservative**
   - If both SL and TP hit same bar, assumes SL hit first
   - May be correct for limit orders, but not market orders
   - **Impact**: Understates win rate for tight setups
   - **Status**: Intentional conservative approach

8. **HTF Regime Trend Detection Too Short**
   - Uses 3-bar lookback on 60m (3 hours)
   - **Impact**: May misclassify trend on noisy 60m bars
   - **Status**: Acceptable for optional feature

---

## Missing Features

### Critical Missing Features

1. **Retest Timestamp Tracking**
   - Need to store exact bar when retest occurs
   - Currently only stores boolean `retest_hit`

2. **Intra-Bar Break Detection**
   - Should detect breaks on high/low, not just close
   - Need to handle partial fills

3. **Trading Day Definition**
   - Should define trading day (e.g., 09:00 to 09:00 next day)
   - Use for VWAP reset and PDH/PDL calculation

4. **Data Quality Checks**
   - Gap detection
   - Duplicate timestamp validation
   - Missing bar detection
   - ORB window completeness check

5. **Realistic Execution Modeling**
   - Slippage (bid/ask spread)
   - Commission
   - Fill models (limit vs market orders)
   - Time exit at settlement/next open

### Important Missing Features

6. **Walk-Forward Analysis**
   - Current ML models use random train/test split
   - Should use time-based splits and walk-forward validation

7. **Feature Engineering Pipeline**
   - No systematic feature creation (e.g., ATR-normalized distances)
   - No interaction terms
   - No lagged features

8. **Risk Metrics**
   - No drawdown calculation
   - No Sharpe ratio
   - No max consecutive losses
   - No position sizing logic

9. **Multi-Strategy Support**
   - Only ORB breakout, no mean reversion or other patterns
   - No strategy combination logic

10. **Production Signal Generation**
    - No code to generate live signals from discovered edges
    - No integration with broker APIs

### Nice-to-Have Features

11. **Backtesting Framework**
    - No portfolio-level backtesting
    - No multi-instrument support
    - No correlation analysis

12. **Visualization**
    - No charts of setups
    - No equity curve plots
    - No feature importance plots

13. **Configuration Management**
    - Hardcoded values in some places (e.g., MIN_EDGE_COUNT=25 in AI scripts)
    - Should all be in config.yaml

---

## Edge Discovery Weaknesses

### 1. Limited Feature Space

**Current Features**:
- VWAP position (above/below)
- VWAP slope (up/down/flat)
- Retest hit (boolean)
- HTF trend (if available
- PDH/PDL touches (boolean)

**Missing Features**:
- ORB range size (normalized by ATR)
- Break distance from ORB level
- Time since ORB
- Session transition context (from `session_transition.py` - **NOT USED**)
- Volume profile features
- Momentum indicators (RSI, MACD, etc.)
- Market structure (swing highs/lows)
- Order flow proxies

**Impact**: Edge discovery is constrained to very simple patterns

---

### 2. No Temporal Features in Rule-Based Mining

**Issue**: `edge_miner.py` only uses static filters, no time-of-day or day-of-week features

**Impact**: Misses edges that depend on timing (e.g., "LONDON_18 breaks work better on Tuesdays")

---

### 3. Data Leakage in ML Models

**Issue**: Random train/test split instead of time-based split

**Impact**: Models may overfit to future patterns, performance estimates are inflated

**Fix Needed**: Use `TimeSeriesSplit` or manual date-based splitting

---

### 4. No Feature Selection

**Issue**: ML models use all columns without selection

**Impact**: Noise features may degrade performance, harder to interpret

**Fix Needed**: Feature importance thresholding or recursive feature elimination

---

### 5. Binary Classification Ignores R-Magnitude

**Issue**: `ai_edge_discovery.py` predicts win/loss, not R-value

**Impact**: A setup with 50% win rate and avg R=2.0 looks same as 50% win rate and avg R=0.1

**Fix Needed**: Use regression (like `ai_edge_discovery_reg.py`) or weighted classification

---

### 6. No Interaction Discovery

**Issue**: `edge_miner.py` only tests combinations of 1-3 filters, no learned interactions

**Impact**: May miss complex edges (e.g., "VWAP_above AND retest_hit AND LONDON_18 AND Tuesday")

**Fix Needed**: Tree-based models can find interactions, but not explicitly surfaced

---

### 7. Session Transition Features Not Used

**Issue**: `session_transition.py` exists and computes prior session features, but **NEVER CALLED**

**Impact**: Missing valuable context about what happened in previous session

**Fix Needed**: Integrate `add_session_transition_features()` into `setups.py`

---

### 8. No Stability/Consistency Metrics

**Issue**: Edges ranked only by mean_r, no check if edge is consistent over time

**Impact**: May select edges that worked in one period but fail in another

**Fix Needed**: Add rolling window analysis, consistency scores

---

### 9. Limited Filter Types

**Issue**: Only 5 filters defined, all binary

**Impact**: Can't express ranges (e.g., "ORB range between 0.5 and 1.5 ATR")

**Fix Needed**: Add range filters, percentile filters, etc.

---

### 10. No Out-of-Sample Validation

**Issue**: Edges discovered on same data used for training

**Impact**: Overfitting risk, no true performance estimate

**Fix Needed**: Hold out recent data for final validation

---

## Summary of Critical Issues

### Must Fix (Breaks Functionality)

1. ✅ Retest entry mode broken (missing `retest_ts_local`)
2. ✅ Calendar day vs trading day confusion
3. ✅ Break detection misses intra-bar breaks
4. ✅ No data quality validation

### Should Fix (Affects Accuracy)

5. ⚠️ Time exit uses close price (should use settlement)
6. ⚠️ No slippage/commission
7. ⚠️ Data leakage in ML models (time-based splits needed)
8. ⚠️ Session transition features not integrated

### Nice to Fix (Improves Discovery)

9. 💡 Limited feature space
10. 💡 No temporal features in rule-based mining
11. 💡 Binary classification ignores R-magnitude
12. 💡 No stability metrics

---

## Pipeline Execution

### Running the Pipeline

**Single Command**:
```bash
python pipeline.py
```

This runs all stages in order:
1. `run.py` - Data ingestion
2. `indicators.py` - Indicators & sessions
3. `htf_regime.py` - HTF regime (optional, skipped if missing)
4. `setups.py` - ORB break detection
5. `label.py` - Trade labeling
6. `edge_miner.py` - Rule-based edge discovery
7. `ai_edge_discovery.py` - ML-based edge discovery

**Individual Stages**:
Each script can be run independently (respects dependencies):
```bash
python run.py
python indicators.py
python setups.py
python label.py
python edge_miner.py
python ai_edge_discovery.py
```

### Key Improvements Summary

✅ **Trading Day Consistency**: `trade_date` used everywhere (09:00 Brisbane start)  
✅ **Retest Entry Mode**: Fully functional with `retest_ts_local` and `retest_price`  
✅ **Wick-Based Breaks**: Detects all valid breakouts (high/low, not just close)  
✅ **Data Quality**: Validates ORB windows, skips incomplete sessions  
✅ **No Crashes**: All functions handle missing columns gracefully  
✅ **ML Validation**: Time-based splits + walk-forward evaluation  
✅ **Stability Metrics**: Edges ranked by consistency over time  

### Future Enhancements

- **Session Transitions**: Integrate `session_transition.py` features
- **More Features**: ORB size normalized by ATR, break distance, volume features
- **Execution Model**: Add slippage, commission, realistic fills
- **Production Signals**: Generate live signals from discovered edges
- **Visualization**: Charts, equity curves, feature importance plots

---

## Architecture Strengths

✅ **Clean Pipeline**: Well-structured, modular components  
✅ **Multi-Timeframe**: Supports 1m, 5m, 60m analysis  
✅ **Flexible Configuration**: YAML-based config  
✅ **Multiple Discovery Methods**: Rule-based + ML classification + ML regression  
✅ **Forward Simulation**: Realistic trade simulation (except execution model)  
✅ **Timezone Handling**: Proper timezone awareness  
✅ **Parquet Storage**: Efficient data storage format

---

## Conclusion

The pipeline is **well-architected** but has **critical bugs** that prevent retest entries from working and may cause incorrect VWAP/PDH/PDL calculations. Edge discovery is **limited by feature space** and **data leakage risks**, but the foundation is solid for improvement.

**Priority**: Fix broken assumptions first, then expand feature space, then improve ML validation.

