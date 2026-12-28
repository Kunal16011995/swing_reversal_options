#!/usr/bin/env python3
"""Export completed option trades from banknifty_swing_reversal_backtest CSV.

Completed = rows where the option leg was closed by target, stop, time stop, or max-hold cap:
  ``event_exit_reason`` in ``trade_target_hit``, ``trade_sl_hit``, ``trade_time_stop_loss``,
  ``trade_time_cap``.

Adds ``trade_id``, ``outcome`` (win/loss; for ``trade_time_cap``, from entry vs exit price),
and ``hold_minutes`` (entry_time → exit_time).

Writes **all columns** from the source backtest row (including ``index`` and phase fields)
so chart_server and other tools get the same schema as the full backtest CSV.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
from typing import Optional

import pandas as pd


COMPLETED_REASONS = (
    "trade_target_hit",
    "trade_sl_hit",
    "trade_time_stop_loss",
    "trade_time_cap",
)

# Stable keys for comparing two completed-trades exports (ignores renumbered trade_id).
DEFAULT_COMPARE_KEYS = ("swing_time", "activation_time", "strike", "option_type")


def build_completed_trades_dataframe(df: pd.DataFrame) -> pd.DataFrame:
    """Filter full backtest rows to completed option exits and add summary columns."""
    if "event_exit_reason" not in df.columns:
        raise ValueError("CSV missing event_exit_reason column")

    mask = df["event_exit_reason"].isin(COMPLETED_REASONS)
    completed = df[mask].copy()
    completed.insert(0, "trade_id", range(1, len(completed) + 1))
    reason_map = {
        "trade_target_hit": "win",
        "trade_sl_hit": "loss",
        "trade_time_stop_loss": "loss",
    }

    def _outcome(row: pd.Series) -> str:
        r = row["event_exit_reason"]
        if r == "trade_time_cap":
            try:
                ep = float(row["entry_price"])
                xp = float(row["exit_price"])
            except (TypeError, ValueError):
                return ""
            return "win" if xp > ep else "loss"
        return str(reason_map.get(r, ""))

    completed["outcome"] = completed.apply(_outcome, axis=1)

    et = pd.to_datetime(completed["entry_time"], errors="coerce")
    xt = pd.to_datetime(completed["exit_time"], errors="coerce")
    completed["hold_minutes"] = ((xt - et).dt.total_seconds() / 60.0).round(2)

    base_cols = [c for c in df.columns if c in completed.columns]
    ordered = (
        ["trade_id", "outcome", "hold_minutes"]
        + [c for c in base_cols if c not in ("trade_id", "outcome", "hold_minutes")]
    )
    ordered = [c for c in ordered if c in completed.columns]
    return completed[ordered]


def summarize_completed_trades(completed: pd.DataFrame) -> dict:
    """Counts from a completed-trades dataframe (after build_completed_trades_dataframe)."""
    n = len(completed)
    wins = int((completed["outcome"] == "win").sum()) if n and "outcome" in completed.columns else 0
    losses = int((completed["outcome"] == "loss").sum()) if n and "outcome" in completed.columns else 0
    return {"n": n, "wins": wins, "losses": losses}


def write_banknifty_completed_trades(
    input_csv: os.PathLike[str] | str,
    output_csv: Optional[os.PathLike[str] | str] = None,
) -> Path:
    """
    Read a backtest CSV, write ``<stem>_completed_trades.csv`` (or ``output_csv``).

    Returns path to the written completed-trades file.
    """
    src = Path(input_csv)
    df = pd.read_csv(src)
    completed = build_completed_trades_dataframe(df)
    out = (
        Path(output_csv)
        if output_csv is not None
        else src.with_name(f"{src.stem}_completed_trades.csv")
    )
    out.parent.mkdir(parents=True, exist_ok=True)
    completed.to_csv(out, index=False)
    return out


def print_completed_trades_comparison(
    new_path: os.PathLike[str] | str,
    base_path: os.PathLike[str] | str,
    *,
    key_cols: tuple[str, ...] = DEFAULT_COMPARE_KEYS,
    max_examples: int = 15,
) -> None:
    """Print counts and sample differences between two completed-trades CSVs."""
    new_p, base_p = Path(new_path), Path(base_path)
    new = pd.read_csv(new_p)
    base = pd.read_csv(base_p)
    missing = [c for c in key_cols if c not in new.columns or c not in base.columns]
    if missing:
        print(
            f"Compare skipped: missing columns {missing} "
            f"(new has {list(new.columns)[:8]}...)"
        )
        return

    def _keys(df: pd.DataFrame) -> set[tuple]:
        d = df.drop_duplicates(subset=list(key_cols), keep="first")
        return set(tuple(row) for row in d[list(key_cols)].itertuples(index=False, name=None))

    keys_new = _keys(new)
    keys_base = _keys(base)
    only_new_keys = keys_new - keys_base
    only_base_keys = keys_base - keys_new
    both_n = len(keys_new & keys_base)
    sn = summarize_completed_trades(new)
    sb = summarize_completed_trades(base)
    print(
        f"Completed trades comparison:\n"
        f"  NEW  {new_p.name}: {sn['n']} total ({sn['wins']} W / {sn['losses']} L)\n"
        f"  BASE {base_p.name}: {sb['n']} total ({sb['wins']} W / {sb['losses']} L)\n"
        f"  Matched on {key_cols}: {both_n}\n"
        f"  Only in NEW: {len(only_new_keys)}  |  Only in BASE: {len(only_base_keys)}"
    )
    if only_new_keys and max_examples > 0:
        print(f"  Sample only-in-NEW keys (up to {max_examples}):")
        for i, t in enumerate(sorted(only_new_keys)):
            if i >= max_examples:
                break
            print(f"    {t}")
    if only_base_keys and max_examples > 0:
        print(f"  Sample only-in-BASE keys (up to {max_examples}):")
        for i, t in enumerate(sorted(only_base_keys)):
            if i >= max_examples:
                break
            print(f"    {t}")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--input",
        type=Path,
        required=True,
        help="banknifty_swing_reversal_*.csv from banknifty_swing_reversal_backtest.py",
    )
    p.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Default: <input_stem>_completed_trades.csv next to input",
    )
    p.add_argument(
        "--compare-base",
        type=Path,
        default=None,
        help="Optional second completed-trades CSV to diff against the written export",
    )
    args = p.parse_args()
    out = write_banknifty_completed_trades(args.input, args.output)
    cdf = pd.read_csv(out)
    s = summarize_completed_trades(cdf)
    print(f"Wrote {s['n']} completed trades ({s['wins']} wins, {s['losses']} losses) -> {out}")
    if args.compare_base is not None:
        print_completed_trades_comparison(out, args.compare_base)


if __name__ == "__main__":
    main()
