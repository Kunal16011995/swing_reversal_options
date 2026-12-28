#!/usr/bin/env python3

from __future__ import annotations

import argparse
import json
import os
import sys


def main() -> int:
    repo_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    if repo_root not in sys.path:
        sys.path.insert(0, repo_root)

    from swing_reversal_system.data.futures_csv_loader import (
        futures_validation_report_to_dict,
        load_futures_ohlc_csv,
    )

    p = argparse.ArgumentParser(description="Clean/validate futures OHLC CSV")
    p.add_argument("--input", required=True, help="Path to futures CSV (e.g. BANKNIFTY_FUTURES_COMBINED.csv)")
    p.add_argument("--output", default=None, help="Optional output CSV path")
    p.add_argument("--report", default=None, help="Optional output report JSON path")
    p.add_argument("--tz", default="Asia/Kolkata", help="Target timezone (default: Asia/Kolkata)")
    p.add_argument("--freq", default="5min", help="Expected bar frequency (default: 5min)")
    args = p.parse_args()

    in_path = os.path.abspath(args.input)
    if not os.path.exists(in_path):
        raise FileNotFoundError(in_path)

    out_csv = args.output
    if out_csv is None:
        base, ext = os.path.splitext(in_path)
        out_csv = f"{base}_CLEAN{ext or '.csv'}"
    out_csv = os.path.abspath(out_csv)

    out_report = args.report
    if out_report is None:
        base, _ext = os.path.splitext(out_csv)
        out_report = f"{base}_report.json"
    out_report = os.path.abspath(out_report)

    df, report = load_futures_ohlc_csv(
        in_path,
        tz=args.tz,
        expected_freq=args.freq,
        keep_timezone_aware=False,
        duplicate_policy="aggregate",
        validate=True,
    )

    os.makedirs(os.path.dirname(out_csv), exist_ok=True)
    df.to_csv(out_csv, index=False)

    os.makedirs(os.path.dirname(out_report), exist_ok=True)
    with open(out_report, "w", encoding="utf-8") as f:
        json.dump(futures_validation_report_to_dict(report), f, indent=2)

    print(f"Wrote cleaned CSV: {out_csv}")
    print(f"Wrote report JSON: {out_report}")
    print(json.dumps(futures_validation_report_to_dict(report), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

