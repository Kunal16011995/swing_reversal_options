"""Load ``<repo_root>/.env`` into ``os.environ`` (does not override existing vars)."""

from __future__ import annotations

import os


def load_repo_dotenv() -> None:
    """
    Repo root = parent of ``swing_reversal_system`` (same convention as ``banknifty_swing_reversal_backtest``).
    Lines: ``KEY=value``, optional quotes; ``#`` comments and blank lines ignored.
    """
    here = os.path.abspath(__file__)
    repo_root = os.path.dirname(os.path.dirname(os.path.dirname(here)))
    path = os.path.join(repo_root, ".env")
    if not os.path.isfile(path):
        return
    with open(path, encoding="utf-8") as f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if line.lower().startswith("export "):
                line = line[7:].strip()
            if "=" not in line:
                continue
            key, _, val = line.partition("=")
            key = key.strip()
            if not key:
                continue
            val = val.strip()
            if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
                val = val[1:-1]
            if key not in os.environ:
                os.environ[key] = val
