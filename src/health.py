"""Run health: count failed runs in a row and raise one alert you will notice.

A run fails when it crashes (e.g. TickTick refuses the token) or when a Claude call
fails (e.g. the API key has no credit). After ALERT_AFTER failed runs in a row, failing for
at least ALERT_AFTER_TIME, the agent creates one TickTick task with a reminder, and prints one line to stderr
(which cron writes to logs/cron.log, or emails you if MAILTO is set in the crontab).
When a run succeeds again, the alert task is completed automatically.
"""
from __future__ import annotations

import json
import logging
import sys
from datetime import datetime, timedelta
from pathlib import Path

logger = logging.getLogger(__name__)

ALERT_AFTER = 3                        # failed runs in a row …
ALERT_AFTER_TIME = timedelta(minutes=30)  # … for at least this long (independent of the cron interval)
ALERT_TITLE = "⚠️ TickTick agent is failing"
TT_FORMAT = "%Y-%m-%dT%H:%M:%S%z"


def load(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def record_failure(data: dict, now: datetime, error: str) -> bool:
    """Update the counters; True when an alert should be raised now (once per failure streak)."""
    if not data.get("failures"):
        data["failing_since"] = now.isoformat(timespec="minutes")
    data["failures"] = data.get("failures", 0) + 1
    data["last_error"] = error[:500]
    since = datetime.fromisoformat(data["failing_since"])
    return data["failures"] >= ALERT_AFTER and now - since >= ALERT_AFTER_TIME and not data.get("alert")


def record_success(data: dict, now: datetime) -> dict | None:
    """Reset the counters; returns the open alert ({"id", "project_id"}) to close, if any."""
    data["last_success"] = now.isoformat(timespec="minutes")
    data["failures"] = 0
    data.pop("failing_since", None)
    data.pop("last_error", None)
    return data.pop("alert", None)


def alert_task(data: dict, project_id: str, now: datetime, tz_name: str) -> dict:
    """A high-priority TickTick task with a reminder a few minutes from now."""
    at = (now + timedelta(minutes=5)).replace(second=0, microsecond=0)
    return {
        "title": ALERT_TITLE,
        "content": (
            f"{data['failures']} runs in a row failed, since {data.get('failing_since', '?')}.\n"
            f"Last error: {data.get('last_error', '?')}\n\n"
            "Check logs/agent.log on the Raspberry Pi. If the TickTick token expired, create a new one "
            "(Settings > Account > API Token) and update .env. This task is completed automatically "
            "once the agent works again."
        ),
        "projectId": project_id,
        "priority": 5,
        "startDate": at.strftime(TT_FORMAT),
        "isAllDay": False,
        "timeZone": tz_name,
        "reminders": ["TRIGGER:PT0S"],
    }


def say(message: str) -> None:
    """One line on stderr: under cron it lands in logs/cron.log (or your mailbox with MAILTO)."""
    print(f"[tick-tick-ai-agent] {message}", file=sys.stderr)
