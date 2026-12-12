"""Find a time slot for an Inbox task, following the 3-day planner's rules.

- Work tasks: Mon–Fri 08:00–17:00, lunch 12:30–13:00 kept free.
- Personal and project tasks: 17:00–22:00 on workdays, 08:00–22:00 at weekends.
- 06:00–08:00 is left free for workouts, and workouts themselves are never scheduled:
  Konrad picks their time (a morning swim, an afternoon bike ride). Once they have a time,
  they block it like any other timed task.
- The earliest free slot is used; every timed task blocks its time, including future
  occurrences of recurring tasks. All-day items and long date ranges do not block.
- Only Inbox tasks are scheduled, and only when they have no time yet. TickTick's
  default "today, all day" counts as "no time chosen"; another day you picked is kept.
Windows can be changed in the `scheduling:` section of config/triage_rules.local.yaml.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from dateutil.rrule import rrulestr

logger = logging.getLogger(__name__)

TT_FORMAT = "%Y-%m-%dT%H:%M:%S%z"
DURATIONS = (15, 30, 45, 60, 90, 120, 180)
DEFAULT_DURATION = 30
STEP = timedelta(minutes=15)
MAX_BLOCK = timedelta(hours=10)   # longer timed ranges are date ranges, not busy blocks

DEFAULTS = {
    "timezone": "Europe/Warsaw",
    "horizon_days": 14,
    "buffer_minutes": 15,
    "workdays": [0, 1, 2, 3, 4],                       # Monday = 0
    "work": [["08:00", "12:30"], ["13:00", "17:00"]],  # lunch 12:30–13:00 stays free
    "personal_workday": [["17:00", "22:00"]],
    "personal_weekend": [["08:00", "22:00"]],
}
WINDOW_KIND = {"work": "work", "personal": "personal", "projects": "personal"}


@dataclass
class Slot:
    start: datetime
    end: datetime
    estimated: bool   # True when the duration is Claude's estimate


def config(rules: dict | None) -> dict:
    return {**DEFAULTS, **((rules or {}).get("scheduling") or {})}


def parse_tt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.strptime(value, TT_FORMAT)
    except ValueError:
        return None


def format_tt(dt: datetime) -> str:
    return dt.strftime(TT_FORMAT)


def _hm(value: str) -> time:
    h, m = value.split(":")
    return time(int(h), int(m))


def windows_for(day: date, kind: str, cfg: dict, tz: ZoneInfo) -> list[tuple[datetime, datetime]]:
    workday = day.weekday() in cfg["workdays"]
    if kind == "work":
        spans = cfg["work"] if workday else []
    else:
        spans = cfg["personal_workday"] if workday else cfg["personal_weekend"]
    return [(datetime.combine(day, _hm(a), tz), datetime.combine(day, _hm(b), tz)) for a, b in spans]


# ---------------------------------------------------------------------------
# Busy time
# ---------------------------------------------------------------------------

def _rrule_text(repeat_flag: str) -> str | None:
    """TickTick RRULE without the prefix and TickTick-only parts (e.g. TT_WORKDAY)."""
    if not repeat_flag or not repeat_flag.startswith("RRULE:"):
        return None
    parts = [p for p in repeat_flag[len("RRULE:"):].split(";") if p and not p.startswith("TT_")]
    return ";".join(parts) or None


def busy_intervals(tasks: list[dict], start: datetime, end: datetime, tz: ZoneInfo) -> list[tuple[datetime, datetime]]:
    """Time blocked by timed tasks between start and end, recurring occurrences included."""
    busy = []
    for t in tasks:
        if t.get("isAllDay") or t.get("status") == 2:
            continue
        s, e = parse_tt(t.get("startDate")), parse_tt(t.get("dueDate"))
        if not s:
            continue
        e = e or s + timedelta(minutes=DEFAULT_DURATION)
        length = e - s
        if length <= timedelta(0) or length > MAX_BLOCK:
            continue
        starts = [s]
        rule = _rrule_text(t.get("repeatFlag") or "")
        if rule:
            try:
                local = s.astimezone(tz)
                starts = rrulestr(rule, dtstart=local).between(start - length, end, inc=True) or [s]
            except (ValueError, TypeError) as exc:
                logger.warning("Could not expand repeat rule %r of task %s: %s", t.get("repeatFlag"), t.get("id"), exc)
        for occ in starts:
            if occ < end and occ + length > start:
                busy.append((occ, occ + length))
    return sorted(busy)


def _round_up(dt: datetime) -> datetime:
    dt = dt.replace(second=0, microsecond=0)
    extra = dt.minute % 15
    return dt + timedelta(minutes=(15 - extra) % 15)


def find_slot(kind: str, minutes: int, busy: list[tuple[datetime, datetime]], earliest: datetime,
              cfg: dict, only_day: date | None = None) -> tuple[datetime, datetime] | None:
    """Earliest free slot of `minutes` in the right window, from `earliest` on."""
    tz = ZoneInfo(cfg["timezone"])
    need = timedelta(minutes=minutes)
    earliest = _round_up(earliest.astimezone(tz))
    first_day = only_day or earliest.date()
    days = [first_day] if only_day else [first_day + timedelta(days=i) for i in range(cfg["horizon_days"])]
    for day in days:
        for w_start, w_end in windows_for(day, kind, cfg, tz):
            cursor = max(w_start, earliest)
            while cursor + need <= w_end:
                clash = next(((s, e) for s, e in busy if s < cursor + need and e > cursor), None)
                if clash is None:
                    return cursor, cursor + need
                cursor = _round_up(max(clash[1], cursor + STEP))
    return None


# ---------------------------------------------------------------------------
# Deciding for one task
# ---------------------------------------------------------------------------

def needs_time(task: dict, now: datetime, tz: ZoneInfo) -> tuple[bool, date | None]:
    """(should we schedule it, the day it must stay on if you chose one)."""
    start = parse_tt(task.get("startDate"))
    if start is None:
        return True, None
    if not task.get("isAllDay"):
        return False, None                       # a time is already set: keep it
    day = start.astimezone(tz).date()
    if day == now.astimezone(tz).date():
        return True, None                        # TickTick's default "today"
    if day < now.astimezone(tz).date():
        return True, None                        # a past day: plan from now
    return True, day                             # a day you chose: keep the day, pick the hour


def plan(task: dict, list_key: str, duration: int | None, busy: list, now: datetime, cfg: dict,
         sport: bool = False) -> Slot | None:
    kind = WINDOW_KIND.get(list_key)
    if kind is None:
        return None
    if sport:
        return None                               # workouts: you choose the time
    tz = ZoneInfo(cfg["timezone"])
    schedule, day = needs_time(task, now, tz)
    if not schedule:
        return None
    estimated = duration in DURATIONS
    minutes = duration if estimated else DEFAULT_DURATION
    earliest = now + timedelta(minutes=cfg["buffer_minutes"])
    found = find_slot(kind, minutes, busy, earliest, cfg, only_day=day)
    if found is None:
        return None
    return Slot(found[0], found[1], estimated)


def schedule_fields(slot: Slot, tz_name: str, current: dict) -> dict:
    """Fields to send. An all-day reminder ("on the day at 9:00") would fire at the wrong
    moment on a timed task, so it becomes a reminder at the start time; no reminder stays none."""
    fields = {
        "startDate": format_tt(slot.start),
        "dueDate": format_tt(slot.end),
        "isAllDay": False,
        "timeZone": tz_name,
    }
    reminders = current.get("reminders") or []
    if reminders and current.get("isAllDay"):
        fields["reminders"] = ["TRIGGER:PT0S"]
    return fields


def describe(slot: Slot) -> str:
    minutes = int((slot.end - slot.start).total_seconds() // 60)
    length = f"{minutes} min" + (" (estimate)" if slot.estimated else " (default length)")
    return f"{slot.start.strftime('%a %d.%m %H:%M')}–{slot.end.strftime('%H:%M')}, {length}"
