# Databento DBN Ingestion Guide

## Overview

The pipeline now supports Databento DBN files (`.dbn` and `.dbn.zst`) for 1-minute OHLCV data ingestion.

## Architecture

- **DBN files**: Contain 1-minute OHLCV data (canonical)
- **1m bars**: Loaded directly from DBN (no aggregation needed)
- **5m bars**: Resampled from 1m using wall-clock aligned boundaries

## Files Created

1. **`loaders/dbn_loader.py`**: Loads DBN files and converts to pipeline format
2. **`loaders/resample.py`**: Resamples 1m to 5m bars (wall-clock aligned)
3. **`scripts/inspect_dbn.py`**: Validation script for DBN files
4. **`requirements.txt`**: Added `databento` and `zstandard` dependencies

## Usage

### Install Dependencies

```bash
pip install -r requirements.txt
```

### Inspect DBN File

```bash
python scripts/inspect_dbn.py /path/to/file.dbn.zst
```

This will show:
- Row count
- Time range
- Sample rows
- Bars per day
- 00:30 timestamp check (for ORB window)
- Data quality metrics

### Run Pipeline

The pipeline automatically detects DBN files in the `data/` directory:

```bash
python pipeline.py
```

Or run individual stages:

```bash
python run.py  # Automatically loads .dbn and .dbn.zst files
python indicators.py
python setups.py
python label.py
```

## Data Flow

```
DBN File (.dbn or .dbn.zst)
    ↓
[load_dbn_ohlcv_1m] → df_1m (1-minute bars)
    ↓
[resample_1m_to_5m] → df_5m (5-minute bars)
    ↓
[run.py] → db_1min.parquet, db_5min.parquet
    ↓
[indicators.py] → db_5m_indicators.parquet
    ↓
[setups.py] → setups.parquet (5m setup detection)
    ↓
[label.py] → setups_labeled.parquet (1m entry execution)
```

## Output Schema

### From `load_dbn_ohlcv_1m()`:

- `ts_utc`: datetime64[ns, UTC] - Original UTC timestamp
- `ts_local`: datetime64[ns, Australia/Brisbane] - Localized timestamp
- `open`, `high`, `low`, `close`: float - OHLC prices
- `volume`: float/int - Volume
- `instrument`: str - Instrument identifier (from filename or data)
- `trade_date`: date - Trading day (09:00 Brisbane start)

### From `resample_1m_to_5m()`:

- Same columns as input
- `ts_local`: 5-minute aligned timestamps (:00, :05, :10, etc.)
- `trade_date`: Recomputed using 09:00 boundary

## Data Quality Checks

1. **ORB Window Validation**: Checks for 00:30-00:35 timestamps (NYSE_0030 ORB)
2. **Incomplete Bars**: Drops 5m bars with missing OHLC
3. **Duplicate Timestamps**: Drops duplicates on `ts_utc`
4. **Missing Days**: Logs warnings for days missing ORB windows

## Important Notes

- **Wall-clock alignment**: 5m bars are aligned to :00, :05, :10, :15, etc. (critical for ORB windows)
- **Timezone**: All timestamps converted to Australia/Brisbane
- **Trading day**: Uses 09:00 Brisbane start (via `trading_day.py` helper)
- **Volume**: Summed during resampling (1m → 5m)

## Troubleshooting

### "DBN loaders not available"

Install dependencies:
```bash
pip install databento zstandard
```

### "No timestamp column found"

Check that DBN file has `ts_event` column or datetime index.

### "Missing ORB window"

Check that 00:30 local timestamps exist in the data. Use `inspect_dbn.py` to verify.

### "Empty DataFrame after resampling"

Check that 1m bars are properly aligned. Ensure timezone conversion is correct.

