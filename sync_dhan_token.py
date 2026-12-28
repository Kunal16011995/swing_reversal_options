#!/usr/bin/env python3
"""Sync Dhan access token from LongTerm bot's .env to Swing Reversal bot.

Reads DHAN_ACCESS_TOKEN, DHAN_CLIENT_ID and TELEGRAM_CHAT_ID from the shared
LongTerm .env and writes them into the local Swing Reversal .env and
DHAN_CREDS.json. Optionally restarts the swing-bot systemd services if the
token changed.
"""
import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

SHARED_ENV = Path("/home/botuser/LongTerm/.env")
LOCAL_DIR = Path(__file__).resolve().parent
LOCAL_ENV = LOCAL_DIR / ".env"
LOCAL_CREDS = LOCAL_DIR / "DHAN_CREDS.json"


def read_env(path: Path) -> dict:
    out = {}
    if not path.exists():
        return out
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if "=" in line:
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def write_env(path: Path, updates: dict) -> bool:
    """Update key/value pairs in a KEY=VALUE .env file, preserving comments."""
    lines = []
    updated = {k: False for k in updates}
    if path.exists():
        with open(path, "r", encoding="utf-8") as fh:
            for line in fh:
                stripped = line.strip()
                if stripped and not stripped.startswith("#") and "=" in stripped:
                    k = stripped.split("=", 1)[0].strip()
                    if k in updates:
                        lines.append(f"{k}={updates[k]}\n")
                        updated[k] = True
                        continue
                lines.append(line)
    for k, v in updates.items():
        if not updated[k]:
            lines.append(f"{k}={v}\n")
    with open(path, "w", encoding="utf-8") as fh:
        fh.writelines(lines)
    return True


def restart_services() -> None:
    services = [
        "swing-bot-setup1.service",
        "swing-bot-setup2.service",
        "swing-bot-setup3.service",
        "swing-dashboard.service",
    ]
    prefix = ["sudo"] if os.getuid() != 0 else []
    for svc in services:
        try:
            subprocess.run(prefix + ["systemctl", "restart", svc], check=False, timeout=30)
        except Exception as exc:
            print(f"Could not restart {svc}: {exc}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--restart", action="store_true", help="Restart swing services if token changed")
    args = parser.parse_args()

    shared = read_env(SHARED_ENV)
    token = shared.get("DHAN_ACCESS_TOKEN", "").strip()
    client_id = shared.get("DHAN_CLIENT_ID", "").strip()
    chat_id = shared.get("TELEGRAM_CHAT_ID", "").strip()
    bot_token = shared.get("TELEGRAM_BOT_TOKEN", "").strip()

    if not token or not client_id:
        print(f"Shared token/client_id missing in {SHARED_ENV}")
        return 1

    old_local = read_env(LOCAL_ENV)
    changed = (
        old_local.get("DHAN_ACCESS_TOKEN") != token
        or old_local.get("DHAN_CLIENT_ID") != client_id
        or (chat_id and old_local.get("TELEGRAM_CHAT_ID") != chat_id)
        or (bot_token and old_local.get("TELEGRAM_BOT_TOKEN") != bot_token)
    )

    updates = {"DHAN_ACCESS_TOKEN": token, "DHAN_CLIENT_ID": client_id}
    if chat_id:
        updates["TELEGRAM_CHAT_ID"] = chat_id
    if bot_token:
        updates["TELEGRAM_BOT_TOKEN"] = bot_token

    write_env(LOCAL_ENV, updates)

    creds = {"client_id": client_id, "access_token": token}
    try:
        with open(LOCAL_CREDS, "w", encoding="utf-8") as fh:
            json.dump(creds, fh, indent=4)
    except Exception as exc:
        print(f"Could not write {LOCAL_CREDS}: {exc}")

    if changed:
        print(f"Updated Dhan token from {SHARED_ENV}")
        if args.restart:
            restart_services()
            print("Restarted swing services")
    else:
        print("Dhan token already in sync")
    return 0


if __name__ == "__main__":
    sys.exit(main())
