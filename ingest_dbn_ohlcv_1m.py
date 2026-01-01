import argparse
from pathlib import Path
import pandas as pd
import databento as db


def read_dbn_file(path: Path) -> pd.DataFrame:
    store = db.DBNStore.from_file(str(path))
    df = store.to_df()

    # normalize timestamp
    if isinstance(df.index, pd.DatetimeIndex):
        df = df.reset_index().rename(columns={df.index.name or "index": "ts_event"})

    if "ts_event" not in df.columns:
        raise ValueError(f"No timestamp column in {path.name}. Columns={list(df.columns)}")

    df["ts_event"] = pd.to_datetime(df["ts_event"], utc=True)

    return df


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--in_dir", required=True)
    ap.add_argument("--out_path", default="dbn_ohlcv_1m.parquet")
    args = ap.parse_args()

    in_dir = Path(args.in_dir)
    files = sorted(in_dir.glob("*.dbn*"))

    if not files:
        raise FileNotFoundError("No .dbn/.dbn.zst files found")

    parts = []
    for i, f in enumerate(files, 1):
        print(f"[{i}/{len(files)}] {f.name}")
        df = read_dbn_file(f)
        df["source_file"] = f.name
        parts.append(df)

    out = pd.concat(parts, ignore_index=True)
    out = out.sort_values("ts_event")
    out.to_parquet(args.out_path, index=False)

    print(f"Saved: {args.out_path} rows={len(out):,}")


if __name__ == "__main__":
    main()
