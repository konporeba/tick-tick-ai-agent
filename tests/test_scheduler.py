"""Slot finding for Inbox tasks (planner rules: work 8–17 with lunch, personal mornings/evenings)."""
import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).parent.parent))

from src import scheduler as s

TZ = ZoneInfo("Europe/Warsaw")
CFG = s.config(None)
MON = datetime(2026, 12, 14, 7, 50, tzinfo=TZ)   # Monday
SAT = datetime(2026, 12, 19, 9, 0, tzinfo=TZ)


def at(day, hh, mm=0):
    return day.replace(hour=hh, minute=mm, second=0, microsecond=0)


def timed(start, minutes, **extra):
    return {"startDate": s.format_tt(start), "dueDate": s.format_tt(start + timedelta(minutes=minutes)),
            "isAllDay": False, **extra}


class TestFindSlot:
    def test_work_starts_at_eight_rounded_to_quarter(self):
        start, end = s.find_slot("work", 30, [], MON + timedelta(minutes=15), CFG)
        assert (start, end) == (at(MON, 8, 15), at(MON, 8, 45))

    def test_skips_busy_blocks(self):
        busy = [(at(MON, 8), at(MON, 9)), (at(MON, 9), at(MON, 10, 30))]
        start, _ = s.find_slot("work", 60, busy, at(MON, 8), CFG)
        assert start == at(MON, 10, 30)

    def test_lunch_stays_free(self):
        busy = [(at(MON, 8), at(MON, 12))]
        start, end = s.find_slot("work", 60, busy, at(MON, 8), CFG)
        assert start == at(MON, 13) and end == at(MON, 14)

    def test_work_never_runs_past_five(self):
        start, _ = s.find_slot("work", 60, [], at(MON, 16, 30), CFG)
        assert start == at(MON, 8) + timedelta(days=1)

    def test_work_skips_weekend(self):
        start, _ = s.find_slot("work", 30, [], SAT, CFG)
        assert start.weekday() == 0 and start.hour == 8

    def test_personal_on_workday_goes_after_work(self):
        start, _ = s.find_slot("personal", 30, [], at(MON, 9), CFG)
        assert start == at(MON, 17)

    def test_personal_weekend_daytime(self):
        start, _ = s.find_slot("personal", 30, [], SAT, CFG)
        assert start == at(SAT, 9)

    def test_nothing_after_ten_pm(self):
        start, _ = s.find_slot("personal", 60, [], at(MON, 21, 30), CFG)
        assert start == at(MON, 17) + timedelta(days=1)

    def test_morning_is_left_free_on_workdays(self):
        assert s.find_slot("personal", 30, [], at(MON, 5), CFG)[0] == at(MON, 17)

    def test_morning_is_left_free_at_weekends(self):
        assert s.find_slot("personal", 30, [], at(SAT, 5), CFG)[0] == at(SAT, 8)

    def test_only_day_returns_none_when_full(self):
        busy = [(at(MON, 8), at(MON, 17))]
        assert s.find_slot("work", 30, busy, at(MON, 7), CFG, only_day=MON.date()) is None


class TestBusy:
    def test_timed_tasks_block_all_day_and_long_ranges_do_not(self):
        tasks = [
            timed(at(MON, 9), 60),
            {"startDate": s.format_tt(at(MON, 0)), "isAllDay": True},
            timed(at(MON, 0), 60 * 24 * 3),                    # a 3-day range
            timed(at(MON, 11), 30, status=2),                  # completed
        ]
        busy = s.busy_intervals(tasks, MON, MON + timedelta(days=7), TZ)
        assert busy == [(at(MON, 9), at(MON, 10))]

    def test_recurring_task_blocks_every_occurrence(self):
        gym = timed(at(MON, 17), 60, repeatFlag="RRULE:FREQ=DAILY;INTERVAL=1")
        busy = s.busy_intervals([gym], MON, MON + timedelta(days=3), TZ)
        assert [b[0] for b in busy] == [at(MON, 17) + timedelta(days=i) for i in range(3)]

    def test_ticktick_only_rule_parts_are_ignored(self):
        standup = timed(at(MON, 8), 15, repeatFlag="RRULE:FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR;TT_SKIP=HOLIDAY")
        busy = s.busy_intervals([standup], MON, MON + timedelta(days=7), TZ)
        assert len(busy) == 5

    def test_bad_rule_falls_back_to_one_occurrence(self):
        odd = timed(at(MON, 8), 15, repeatFlag="RRULE:FREQ=NONSENSE")
        assert s.busy_intervals([odd], MON, MON + timedelta(days=7), TZ) == [(at(MON, 8), at(MON, 8, 15))]


class TestPlan:
    def test_no_date_gets_earliest_slot(self):
        slot = s.plan({}, "work", 45, [], MON, CFG)
        assert slot.start == at(MON, 8, 15) and slot.end == at(MON, 9) and slot.estimated

    def test_default_today_all_day_is_rescheduled(self):
        task = {"startDate": s.format_tt(at(MON, 0)), "isAllDay": True}
        slot = s.plan(task, "personal", 30, [], at(MON, 10), CFG)
        assert slot.start == at(MON, 17)

    def test_chosen_day_is_kept(self):
        thu = at(MON, 0) + timedelta(days=3)
        task = {"startDate": s.format_tt(thu), "isAllDay": True}
        slot = s.plan(task, "work", 60, [], MON, CFG)
        assert slot.start == at(thu, 8)

    def test_existing_time_is_never_changed(self):
        task = timed(at(MON, 14), 30)
        assert s.plan(task, "work", 30, [], MON, CFG) is None

    def test_meetings_list_is_never_scheduled(self):
        assert s.plan({}, "meetings", 30, [], MON, CFG) is None

    def test_workouts_are_never_scheduled(self):
        assert s.plan({}, "personal", 60, [], MON, CFG, sport=True) is None
        today = {"startDate": s.format_tt(at(MON, 0)), "isAllDay": True}
        assert s.plan(today, "personal", 60, [], MON, CFG, sport=True) is None

    def test_a_timed_bike_ride_blocks_the_afternoon(self):
        ride = timed(at(SAT, 14), 120)
        busy = s.busy_intervals([ride], SAT, SAT + timedelta(days=1), TZ)
        assert s.find_slot("personal", 60, busy, at(SAT, 13, 30), CFG)[0] == at(SAT, 16)

    def test_projects_use_personal_window(self):
        assert s.plan({}, "projects", 60, [], at(MON, 9), CFG).start == at(MON, 17)

    def test_missing_duration_uses_default_and_says_so(self):
        slot = s.plan({}, "work", 0, [], MON, CFG)
        assert slot.end - slot.start == timedelta(minutes=30) and not slot.estimated
        assert "default length" in s.describe(slot)

    def test_config_override(self):
        cfg = s.config({"scheduling": {"work": [["09:00", "15:00"]]}})
        assert s.plan({}, "work", 30, [], MON, cfg).start == at(MON, 9)


class TestFields:
    def test_all_day_reminder_moves_to_start_time(self):
        slot = s.Slot(at(MON, 9), at(MON, 10), True)
        fields = s.schedule_fields(slot, "Europe/Warsaw", {"isAllDay": True, "reminders": ["TRIGGER:P0DT9H0M0S"]})
        assert fields["reminders"] == ["TRIGGER:PT0S"]
        assert fields["isAllDay"] is False and fields["startDate"] == "2026-12-14T09:00:00+0100"

    def test_no_reminder_stays_none(self):
        slot = s.Slot(at(MON, 9), at(MON, 10), True)
        assert "reminders" not in s.schedule_fields(slot, "Europe/Warsaw", {"isAllDay": True})
