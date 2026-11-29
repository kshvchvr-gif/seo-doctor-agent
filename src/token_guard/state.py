"""Token health state — metadata only, never token values.

Committed at reports/token_health.json so the dashboard and the weekly digest
can show history without exposing credentials. The file also records the last
12 checks so a silent failure is visible.
"""
from __future__ import annotations

import datetime as dt
import json
import os

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
STATE_PATH = os.environ.get(
    "TOKEN_STATE_PATH", os.path.join(ROOT, "reports", "token_health.json")
)

SCHEMA = 1
MAX_HISTORY = 12


def now_utc() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0)


def iso(value: dt.datetime | None = None) -> str:
    return (value or now_utc()).isoformat(timespec="seconds").replace("+00:00", "Z")


def parse(value: str | None) -> dt.datetime | None:
    if not value:
        return None
    try:
        return dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def empty_state() -> dict:
    return {"schema": SCHEMA, "last_check": None, "providers": {}, "history": []}


def load(path: str = STATE_PATH) -> dict:
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return empty_state()
    except (OSError, ValueError):
        return empty_state()
    data.setdefault("schema", SCHEMA)
    data.setdefault("last_check", None)
    data.setdefault("providers", {})
    data.setdefault("history", [])
    return data


def save(state: dict, path: str = STATE_PATH) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, ensure_ascii=False, sort_keys=True)
        f.write("\n")


def blank_record() -> dict:
    return {
        "status": "unknown",
        "never_expires": False,
        "expires_at": None,
        "days_left": None,
        "lifetime_days": None,
        "last_check": None,
        "last_refresh": None,
        "last_error": None,
        "refresh_count": 0,
        "message": "",
        "reauth_url": "",
    }


def needs_refresh(record: dict, window_days: int, now: dt.datetime | None = None) -> tuple[bool, str]:
    """Decide whether a configured provider needs a fresh token this week."""
    now = now or now_utc()
    if record.get("never_expires"):
        return False, "token does not expire"
    expiry = parse(record.get("expires_at"))
    if expiry is None:
        return True, "no expiry recorded yet"
    days = (expiry - now).total_seconds() / 86400
    if days <= 0:
        return True, "token already expired"
    if days <= window_days:
        return True, f"expires in {days:.1f} days"
    return False, f"valid for {days:.0f} more days"


def append_history(state: dict, results: list[dict]) -> None:
    summary = {}
    for row in results:
        summary[row["key"]] = row["status"]
    state["history"] = (state.get("history") or [])[-MAX_HISTORY + 1:]
    state["history"].append({"checked_at": iso(), "statuses": summary})
