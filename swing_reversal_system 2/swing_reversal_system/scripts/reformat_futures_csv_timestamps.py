#!/usr/bin/env python3

from __future__ import annotations

import argparse
import os
import shutil
import sys

import pandas as pd


def _format_iso_with_offset(ts: pd.Series, tz: str) -> pd.Series:
    """
    Return strings like 2026-03-18T10:15:00+0530 (no colon in offset),
    in the requested timezone.
    """
    # Ensure tz-aware UTC first, then convert.
    t = pd.to_datetime(ts, errors="coerce", utc=True).dt.tz_convert(tz)
    # %z renders +0530 (desired). Keep seconds always.
    return t.dt.strftime("%Y-%m-%dT%H:%M:%S%z")


def main() -> int:
    p = argparse.ArgumentParser(
        description="Rewrite futures CSV timestamps to a consistent timezone/format"
    )
    p.add_argument("--input", required=True, help="Input futures CSV path")
    p.add_argument("--output", default=None, help="Output CSV path (default: <input>_REFORMAT.csv)")
    p.add_argument("--tz", default="Asia/Kolkata", help="Timezone to convert to (default: Asia/Kolkata)")
    p.add_argument(
        "--timestamp-col",
        default=None,
        help="Timestamp column name (default: timestamp, else time, else first column)",
    )
    p.add_argument(
        "--in-place",
        action="store_true",
        help="Overwrite input file (creates a .bak backup next to it)",
    )
    args = p.parse_args()

    in_path = os.path.abspath(args.input)
    if not os.path.exists(in_path):
        raise FileNotFoundError(in_path)

    out_path = args.output
    if out_path is None:
        base, ext = os.path.splitext(in_path)
        out_path = f"{base}_REFORMAT{ext or '.csv'}"
    out_path = os.path.abspath(out_path)

    df = pd.read_csv(in_path)
    if args.timestamp_col:
        col = args.timestamp_col
    else:
        if "timestamp" in df.columns:
            col = "timestamp"
        elif "time" in df.columns:
            col = "time"
        else:
            col = df.columns[0]

    reformatted = _format_iso_with_offset(df[col], args.tz)
    bad = int(reformatted.isna().sum())
    if bad:
        raise ValueError(f"Failed to parse {bad} timestamps in column '{col}'")

    df[col] = reformatted

    if args.in_place:
        bak = in_path + ".bak"
        shutil.copy2(in_path, bak)
        df.to_csv(in_path, index=False)
        print(f"Backup written: {bak}")
        print(f"Reformatted in place: {in_path}")
        return 0

    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    df.to_csv(out_path, index=False)
    print(f"Wrote reformatted CSV: {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

