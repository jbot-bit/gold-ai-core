# 5m Setups + 1m Execution Architecture

## Overview

The pipeline now uses a **two-timeframe architecture**:
- **5m bars**: For setup detection (ORB breaks)
- **1m bars**: For entry execution (touch/rejection_wick)

This separation allows for more precise entry execution while keeping setup detection on the higher timeframe.

---

## Configuration

Added to `config.yaml`:

```yaml
SETUP_TF: "5m"
ENTRY_TF: "1m"
ENTRY_WINDOW_MINUTES: 60
ENTRY_METHODS: ["touch", "rejection_wick"]

entry_methods:
  touch:
    enabled: true
  rejection_wick:
    enabled: true
    min_wick_pct: 0.3      # Minimum wick as % of candle range
    min_wick_atr_mult: 0.1 # Or minimum wick as multiple of 1m ATR
```

---

## Data Flow

```
CSV Files
    ↓
[run.py] → db_1min.parquet, db_5min.parquet
    ↓
[indicators.py] → db_5m_indicators.parquet (5m only)
    ↓
[setups.py] → setups.parquet (5m setup detection)
    - trigger_ts_local
    - entry_window_start_ts
    - entry_window_end_ts
    - level_price
    - entry_mode (BREAK | RETEST)
    ↓
[label.py] → setups_labeled.parquet
    - Loads: db_1min.parquet (for entry execution)
    - Loads: setups.parquet (for setup events)
    - Simulates entry on 1m bars within entry window
    - Simulates forward on 1m bars after entry
```

---

## Setup Detection (5m)

**File**: `setups.py`

- Detects ORB breaks on **5m bars only**
- Outputs for each setup:
  - `trigger_ts_local`: When break occurred (5m bar timestamp)
  - `entry_window_start_ts`: Start of entry window (= trigger_ts_local)
  - `entry_window_end_ts`: End of entry window (= trigger_ts_local + 60 minutes)
  - `level_price`: Entry level (orb_high for UP, orb_low for DOWN, or retest_price for RETEST)
  - `entry_mode`: "BREAK" or "RETEST"

**No 1m logic in setups.py** - all setup detection stays on 5m.

---

## Entry Execution (1m)

**File**: `label.py`

### Entry Window

- Slices 1m bars between `entry_window_start_ts` and `entry_window_end_ts`
- If no bars in window → `filled=False`, `fill_reason="NO_BARS_IN_WINDOW"`

### Entry Methods

#### 1. Touch

**Long (UP break)**:
- Condition: `low <= level_price <= high`
- Entry price: `level_price`

**Short (DOWN break)**:
- Condition: `high >= level_price >= low`
- Entry price: `level_price`

#### 2. Rejection Wick

**Long (UP break)**:
- Must touch: `low <= level_price`
- Must close back: `close > level_price`
- Wick requirement: `upper_wick >= min_wick_pct * candle_range` OR `upper_wick >= min_wick_atr_mult * ATR_1m`
- Entry price: `level_price`

**Short (DOWN break)**:
- Must touch: `high >= level_price`
- Must close back: `close < level_price`
- Wick requirement: `lower_wick >= min_wick_pct * candle_range` OR `lower_wick >= min_wick_atr_mult * ATR_1m`
- Entry price: `level_price`

### Entry Result

- `filled`: bool
- `fill_reason`: "TOUCH", "REJECTION_WICK", "NO_FILL", "NO_BARS_IN_WINDOW"
- `entry_ts_local`: timestamp of fill (1m bar)
- `entry_price`: price of entry

### Forward Simulation

After entry fill:
- Simulates forward on **1m bars only**
- SL/TP logic unchanged (uses ATR from 5m setup TF if needed)
- SL-first fill model (conservative)
- Time exit after `max_hold_bars` (48 bars = 48 minutes on 1m)

---

## Edge Discovery

### Rule-Based (`edge_miner.py`)

**Uses rule_specs (not hard-coded variants)**:

```python
rule_spec = {
    "filters": [
        {"name": "VWAP_above", "col": "close_above_vwap", "op": "eq", "value": 1}
    ],
    "entry_method": "touch",  # or "rejection_wick"
    "tp_mult": 1.0,  # or 2.0
    "entry_mode": "BREAK",  # or "RETEST"
}
```

- Generates rule_specs from config.yaml
- Deduplicates via `hash(rule_spec)`
- Penalizes highly correlated signals
- Evaluates each rule_spec against filled trades

### AI-Based (`ai_edge_discovery.py`)

**"AI proposes, validator disposes"**:

1. **AI proposes**: Generates candidate rule_specs based on feature importances
2. **Validator disposes**: Rejects rule_specs that:
   - Use future info (exit_ts_local, exit_price, outcome, r, etc.)
   - Use unavailable-at-trigger features
   - Have invalid entry_methods

**Validation**:
- Time-based split (70/30)
- Walk-forward evaluation (3 folds)
- Strict feature validation

---

## Key Constraints

### DO NOT:

- ❌ Move setup logic to 1m
- ❌ Detect breaks on 1m
- ❌ Allow AI to bypass evaluation constraints
- ❌ Use future info in rule_specs

### DO:

- ✅ Keep setup detection on 5m only
- ✅ Execute entries on 1m only
- ✅ Validate all rule_specs strictly
- ✅ Use time-based splits for ML
- ✅ Deduplicate rule_specs via hash

---

## Output Columns

### setups.parquet

- `trigger_ts_local`: 5m bar timestamp of break
- `entry_window_start_ts`: Start of entry window
- `entry_window_end_ts`: End of entry window
- `level_price`: Entry level price
- `entry_mode`: "BREAK" or "RETEST"

### setups_labeled.parquet

- `filled`: bool (whether entry filled)
- `fill_reason`: "TOUCH", "REJECTION_WICK", "NO_FILL", etc.
- `entry_ts_local`: 1m bar timestamp of entry
- `entry_price`: Entry price
- `exit_ts_local`: 1m bar timestamp of exit
- `exit_price`: Exit price
- `outcome`: "TP", "SL", "TIME"
- `r`: R-multiple

---

## Benefits

1. **Precise Entry**: 1m execution allows for exact entry at level_price
2. **Multiple Methods**: touch and rejection_wick provide flexibility
3. **No Lookahead**: Entry window ensures no future data leakage
4. **Rule-Based Discovery**: rule_specs replace hard-coded variants
5. **AI Validation**: Strict validation prevents invalid rule_specs

---

## Testing

1. Verify setups.parquet has `entry_window_start_ts` and `entry_window_end_ts`
2. Verify setups_labeled.parquet has `filled` and `fill_reason` columns
3. Check fill rates: `filled=True` vs `filled=False`
4. Compare touch vs rejection_wick performance
5. Verify rule_specs in edges_ranked.csv are valid (no future info)

