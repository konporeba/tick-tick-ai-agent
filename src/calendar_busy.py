"""Busy time from your Outlook calendar, read from its published ICS link.

The scheduler then avoids every Outlook meeting, not only those copied into the
meetings list. Only start and end times are used; titles are never read or stored.

- Set OUTLOOK_ICS_URL in .env (Outlook on the web > Settings > Calendar >
  Shared calendars > Publish a calendar > "Can view all details" or "Can view when
  I'm busy" > ICS link). The link is a secret: anyone with it can read the calendar.
- Free and cancelled events don't block time; tentative ones do.
- All-day events don't block time, except "Out of office" days, which block the whole day.
- The calendar is downloaded at most every CACHE_MINUTES; if a download fails, the
  last copy (up to STALE_HOURS old) is used, so a short outage doesn't break scheduling.
"""
from __future__ import annotations

import logging
import time as _time
from datetime import datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import icalendar
import recurring_ical_events
import requests

logger = logging.getLogger(__name__)

CACHE_MINUTES = 15
STALE_HOURS = 24
MAX_BLOCK = timedelta(hours=12)   # longer timed events are date ranges, not busy blocks


class CalendarUnavailable(RuntimeError):
    pass


def _download(url: str, cache: Path) -> str:
    """The ICS text: from the cache when fresh, else downloaded (falling back to a stale cache)."""
    age = _time.time() - cache.stat().st_mtime if cache.exists() else None
    if age is not None and age < CACHE_MINUTES * 60:
        return cache.read_text(encoding="utf-8")
    try:
        # Outlook serves webcal:// links too; they are plain HTTPS
        resp = requests.get(url.replace("webcal://", "https://", 1), timeout=20)
        resp.raise_for_status()
        text = resp.text
        if "BEGIN:VCALENDAR" not in text:
            raise ValueError("the link did not return a calendar (is it the ICS link?)")
        cache.write_text(text, encoding="utf-8")
        return text
    except Exception as exc:
        if age is not None and age < STALE_HOURS * 3600:
            logger.warning("Outlook calendar download failed (%s); using the copy from %.0f min ago.", exc, age / 60)
            return cache.read_text(encoding="utf-8")
        raise CalendarUnavailable(f"Outlook calendar could not be downloaded: {exc}") from exc


def _as_datetime(value, tz: ZoneInfo) -> datetime:
    if isinstance(value, datetime):
        return value.replace(tzinfo=tz) if value.tzinfo is None else value
    return datetime.combine(value, time(0), tz)


def busy_from_ics(text: str, start: datetime, end: datetime, tz: ZoneInfo) -> list[tuple[datetime, datetime]]:
    cal = icalendar.Calendar.from_ical(text)
    busy = []
    for ev in recurring_ical_events.of(cal).between(start, end):
        if str(ev.get("STATUS", "")).upper() == "CANCELLED":
            continue
        if str(ev.get("TRANSP", "")).upper() == "TRANSPARENT":
            continue
        status = str(ev.get("X-MICROSOFT-CDO-BUSYSTATUS", "")).upper()
        if status == "FREE":
            continue
        s = ev.get("DTSTART").dt
        e = ev.get("DTEND").dt if ev.get("DTEND") else None
        all_day = not isinstance(s, datetime)
        if all_day:
            if status != "OOF":   # an ordinary all-day item (birthday, reminder) doesn't block time
                continue
            e = e or s + timedelta(days=1)
            busy.append((_as_datetime(s, tz), _as_datetime(e, tz)))
            continue
        s = _as_datetime(s, tz)
        e = _as_datetime(e, tz) if e is not None else s + (ev.get("DURATION").dt if ev.get("DURATION") else timedelta(0))
        if timedelta(0) < e - s <= MAX_BLOCK:
            busy.append((s, e))
    return sorted(busy)


def busy_intervals(url: str, start: datetime, end: datetime, tz: ZoneInfo,
                   cache: Path) -> list[tuple[datetime, datetime]]:
    """Busy blocks between start and end. Raises CalendarUnavailable when there's no usable copy."""
    text = _download(url, cache)
    try:
        return busy_from_ics(text, start, end, tz)
    except Exception as exc:
        raise CalendarUnavailable(f"Outlook calendar could not be read: {exc}") from exc
