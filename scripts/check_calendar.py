"""
Read-only check of the Outlook calendar link (OUTLOOK_ICS_URL in .env).

    python -m scripts.check_calendar

Prints the busy blocks the scheduler will avoid in the next 7 days (times only).
Compare them with Outlook: recurring meetings, tentative ones and out-of-office days
should be there; free, cancelled and declined-and-removed ones should not.
"""
import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).parent.parent))

from src.calendar_busy import CalendarUnavailable, busy_intervals
from src.config import get_env, load_triage_rules
from src.scheduler import config

LOG_DIR = Path(__file__).parent.parent / "logs"


def main() -> None:
    url = get_env("OUTLOOK_ICS_URL")
    tz = ZoneInfo(config(load_triage_rules())["timezone"])
    now = datetime.now(tz)
    LOG_DIR.mkdir(exist_ok=True)
    cache = LOG_DIR / "outlook.ics"
    cache.unlink(missing_ok=True)   # always download fresh here
    try:
        blocks = busy_intervals(url, now, now + timedelta(days=7), tz, cache)
    except CalendarUnavailable as exc:
        print(f"✗ {exc}")
        sys.exit(1)
    print(f"✓ Calendar read: {len(blocks)} busy block(s) in the next 7 days.")
    for s, e in blocks:
        s, e = s.astimezone(tz), e.astimezone(tz)
        print(f"  {s:%a %d.%m %H:%M}–{e:%H:%M}" if s.date() == e.date() else f"  {s:%a %d.%m %H:%M} – {e:%a %d.%m %H:%M}")


if __name__ == "__main__":
    main()
