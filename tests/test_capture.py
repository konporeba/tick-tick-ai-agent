"""Forwarded emails, the Outlook calendar as busy time, and faster Inbox pickup."""
import json
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

import src.main as main_mod
from src import calendar_busy, emails
from tests.test_main_flow import NOW, RULES, FakeTickTick, _proposal, _response

TZ = ZoneInfo("Europe/Warsaw")
ICS = (Path(__file__).parent / "fixtures" / "outlook.ics").read_text()

OUTLOOK_FORWARD = """Proszę o przygotowanie do piątku.

Pozdrawiam
Konrad Poręba
tel. +48 600 100 200

________________________________
From: Jan Kowalski <jan.kowalski@acme.com>
Sent: Monday, December 14, 2026 9:12 AM
To: Konrad Poręba <konrad@acme.com>
Subject: Raport MTBF za listopad

CAUTION: This email originated from outside of the organization.

Cześć Konrad,

potrzebuję raportu MTBF dla linii 3 i 4. Dane: https://acme.sharepoint.com/mtbf.xlsx
Termin: 18.12.

[cid:image001.png@01DA1234.5678]

Best regards,
Jan Kowalski
+48 601 222 333

This e-mail and any attachments are confidential and intended only for the addressee.

From: Konrad Poręba <konrad@acme.com>
Sent: Friday, December 11, 2026 3:00 PM
To: Jan Kowalski
Subject: RE: Raport

Old thread 123
"""

CLEANED = """Proszę o przygotowanie do piątku.

📧 Jan Kowalski <jan.kowalski@acme.com> · Monday, December 14, 2026 9:12 AM
Cześć Konrad,

potrzebuję raportu MTBF dla linii 3 i 4. Dane: https://acme.sharepoint.com/mtbf.xlsx
Termin: 18.12."""


# ---------------------------------------------------------------------------
# Email cleaning
# ---------------------------------------------------------------------------

def test_outlook_forward_is_cleaned():
    assert emails.clean({"title": "FW: Raport MTBF za listopad", "content": OUTLOOK_FORWARD}) == \
        ("Raport MTBF za listopad", CLEANED)


def test_gmail_forward_keeps_numbers_drops_signature():
    body = ("---------- Forwarded message ---------\nFrom: Shop <orders@shop.pl>\nDate: Sat, 12 Dec 2026\n"
            "Subject: Zamówienie 4471\nTo: <me@example.com>\n\nPaczka 4471 czeka do 15.12.\nKod: 889912\n\n"
            "--\nShop.pl, ul. Długa 1\nSent from my iPhone\n")
    title, text = emails.clean({"title": "Fwd: Zamówienie 4471", "content": body})
    assert title == "Zamówienie 4471"
    assert text == "📧 Shop <orders@shop.pl> · Sat, 12 Dec 2026\nPaczka 4471 czeka do 15.12.\nKod: 889912"


def test_email_sent_directly_loses_only_signature_and_mobile_footer():
    body = "Zadzwonić do serwisu w sprawie pieca.\n\nPozdrawiam\nKonrad\n\nWysłane z iPhone'a"
    assert emails.clean({"title": "Piec", "content": body}) is None   # no email signs: left alone
    assert emails.clean({"title": "FW: Piec", "content": body}) == ("Piec", "Zadzwonić do serwisu w sprawie pieca.")


@pytest.mark.parametrize("title", ["FW: RE: Budżet", "Fwd: Budżet", "PD: Budżet", "ODP: Budżet", "WG: Budżet"])
def test_subject_prefixes(title):
    assert emails.clean_subject(title) == "Budżet"


def test_signoff_in_the_middle_of_a_long_message_is_kept():
    body = "Pozdrawiam\n" + "\n".join(f"linia {i}" for i in range(20))
    assert emails.clean_body(body) == body


def test_forwarded_meeting_invite_is_never_cleaned():
    body = ("From: a@b.com\nSent: Mon\nSubject: Weekly\n\nAgenda\n\nBest regards\nAnna\n\n"
            "Microsoft Teams meeting\nJoin: https://teams.microsoft.com/l/meetup-join/1\nMeeting ID: 123")
    assert emails.clean({"title": "FW: Weekly", "content": body}) is None


def test_plain_task_is_not_an_email():
    assert emails.clean({"title": "kupić mleko", "content": "2 litry, od: Ani"}) is None


# ---------------------------------------------------------------------------
# Outlook calendar
# ---------------------------------------------------------------------------

def _hm(blocks):
    return [(s.astimezone(TZ).strftime("%a %H:%M"), e.astimezone(TZ).strftime("%a %H:%M")) for s, e in blocks]


def test_outlook_busy_blocks():
    start, end = datetime(2026, 12, 14, tzinfo=TZ), datetime(2026, 12, 18, tzinfo=TZ)
    assert _hm(calendar_busy.busy_from_ics(ICS, start, end, TZ)) == [
        ("Mon 09:15", "Mon 09:30"),   # recurring standup (Windows time zone name)
        ("Mon 14:00", "Mon 15:30"),   # tentative blocks; free, cancelled and the birthday don't
        ("Wed 00:00", "Thu 00:00"),   # an out-of-office day blocks the whole day
        ("Wed 09:15", "Wed 09:30"),   # Tue 15.12 was removed from the series (EXDATE)
        ("Thu 09:15", "Thu 09:30"),
    ]


class _Resp:
    def __init__(self, text, status=200):
        self.text, self.status_code = text, status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


def test_calendar_cache_and_fallback(tmp_path, monkeypatch):
    cache = tmp_path / "outlook.ics"
    calls = []
    monkeypatch.setattr(calendar_busy.requests, "get", lambda url, timeout: calls.append(url) or _Resp(ICS))
    start, end = datetime(2026, 12, 14, tzinfo=TZ), datetime(2026, 12, 15, tzinfo=TZ)
    assert calendar_busy.busy_intervals("webcal://outlook.office365.com/x.ics", start, end, TZ, cache)
    assert calls == ["https://outlook.office365.com/x.ics"]
    calendar_busy.busy_intervals("webcal://outlook.office365.com/x.ics", start, end, TZ, cache)
    assert len(calls) == 1   # fresh cache: no second download

    # Stale cache + failing download: the old copy is used
    old = time.time() - 3600
    import os
    os.utime(cache, (old, old))
    monkeypatch.setattr(calendar_busy.requests, "get", lambda url, timeout: _Resp("", 500))
    assert calendar_busy.busy_intervals("https://x", start, end, TZ, cache)

    # No cache at all: unavailable
    cache.unlink()
    with pytest.raises(calendar_busy.CalendarUnavailable):
        calendar_busy.busy_intervals("https://x", start, end, TZ, cache)

    # A login page instead of a calendar
    monkeypatch.setattr(calendar_busy.requests, "get", lambda url, timeout: _Resp("<html>Sign in</html>"))
    with pytest.raises(calendar_busy.CalendarUnavailable, match="ICS link"):
        calendar_busy.busy_intervals("https://x", start, end, TZ, cache)


# ---------------------------------------------------------------------------
# Full runs
# ---------------------------------------------------------------------------

class OneTaskTickTick(FakeTickTick):
    tasks = []

    def fetch_allowed_tasks(self, ids):
        out = []
        for t in self.tasks:
            t = dict(t)
            t["realProjectId"], t["projectId"] = t["projectId"], "inbox"
            out.append(t)
        out.append({"id": "m1", "projectId": "M", "title": "📅 OPS Weekly", "status": 0, "isAllDay": False,
                    "startDate": "2026-12-14T08:00:00+0100", "dueDate": "2026-12-14T09:00:00+0100"})
        return out

    def get_task(self, pid, tid):
        self.calls.append(("get", pid, tid))
        return dict(next(t for t in self.tasks if t["id"] == tid))


def _claude(proposals):
    sent = []

    class Fake:
        def __init__(self, api_key, **kwargs):
            responses = [_response({"tasks": proposals}),
                         _response({"tasks": [{"task_id": p["task_id"], "title_ok": True, "description_ok": True,
                                               "issues": []} for p in proposals]})]

            def create(**kw):
                sent.append(kw)
                return responses.pop(0)
            self.messages = SimpleNamespace(create=create)
    return Fake, sent


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(main_mod, "LOG_DIR", tmp_path)
    monkeypatch.setattr(main_mod, "STATE_PATH", tmp_path / "triage_state.json")
    monkeypatch.setattr(main_mod, "load_triage_rules", lambda: RULES)
    monkeypatch.setattr(main_mod, "_now", lambda: NOW)
    monkeypatch.setattr(main_mod, "TickTickClient", OneTaskTickTick)
    monkeypatch.setenv("TICKTICK_ACCESS_TOKEN", "x")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    monkeypatch.setenv("READ_IMAGES", "false")   # attachments: see test_images.py
    monkeypatch.delenv("OUTLOOK_ICS_URL", raising=False)
    return tmp_path


def test_forwarded_email_reaches_claude_cleaned(env, monkeypatch):
    OneTaskTickTick.tasks = [{"id": "f", "projectId": "inbox123", "title": "FW: Raport MTBF za listopad",
                              "content": OUTLOOK_FORWARD, "priority": 0, "tags": [], "etag": "e",
                              "createdTime": "2026-12-14T07:00:00+0100"}]
    fake, sent = _claude([_proposal("f", "Przygotować raport MTBF za listopad", "work", "high", minutes=60)])
    monkeypatch.setattr(main_mod.anthropic, "Anthropic", fake)
    main_mod.run()

    asked = json.dumps(sent[0]["messages"], ensure_ascii=False)
    assert "Raport MTBF za listopad" in asked and "601 222 333" not in asked and "Old thread" not in asked
    update = next(c[3] for c in OneTaskTickTick.instance.calls if c[0] == "update")
    assert update["content"].startswith(CLEANED)            # "unchanged" mode keeps the cleaned text
    log = json.loads((env / "changes.jsonl").read_text().splitlines()[-1])
    assert "601 222 333" in log["before"]["content"]         # the original is kept for undo
    assert any(n.startswith("email:") for n in log["guard_notes"])


def test_outlook_meetings_block_scheduling(env, monkeypatch):
    OneTaskTickTick.tasks = [{"id": "b", "projectId": "inbox123", "title": "eksport z fabriq", "content": "",
                              "priority": 0, "tags": [], "etag": "e", "createdTime": "2026-12-14T07:00:00+0100"}]
    fake, _ = _claude([_proposal("b", "Eksport z Fabriq", "work", "high", minutes=60)])
    monkeypatch.setattr(main_mod.anthropic, "Anthropic", fake)
    monkeypatch.setenv("OUTLOOK_ICS_URL", "https://outlook.office365.com/owa/calendar/x/calendar.ics")
    monkeypatch.setattr(calendar_busy.requests, "get", lambda url, timeout: _Resp(ICS))
    main_mod.run()
    update = next(c[3] for c in OneTaskTickTick.instance.calls if c[0] == "update")
    # 08:00–09:00 TickTick meeting, then the Outlook standup 09:15–09:30: first free hour is 09:30
    assert (update["startDate"], update["dueDate"]) == ("2026-12-14T09:30:00+0100", "2026-12-14T10:30:00+0100")


def test_unreadable_calendar_is_shown_in_the_note(env, monkeypatch):
    OneTaskTickTick.tasks = [{"id": "b", "projectId": "inbox123", "title": "eksport z fabriq", "content": "",
                              "priority": 0, "tags": [], "etag": "e", "createdTime": "2026-12-14T07:00:00+0100"}]
    fake, _ = _claude([_proposal("b", "Eksport z Fabriq", "work", "high", minutes=60)])
    monkeypatch.setattr(main_mod.anthropic, "Anthropic", fake)
    monkeypatch.setenv("OUTLOOK_ICS_URL", "https://x")
    monkeypatch.setattr(calendar_busy.requests, "get", lambda url, timeout: _Resp("", 403))
    stats = main_mod.run()
    assert stats == {"claude_errors": 0}                      # not a failed run
    update = next(c[3] for c in OneTaskTickTick.instance.calls if c[0] == "update")
    assert update["startDate"] == "2026-12-14T09:00:00+0100"   # TickTick tasks only
    note = next(c[1] for c in OneTaskTickTick.instance.calls if c[0] == "create")
    assert "Outlook calendar not read" in note["content"].splitlines()[0]


def test_task_still_being_typed_waits_two_minutes(env, monkeypatch):
    OneTaskTickTick.tasks = [{"id": "n", "projectId": "inbox123", "title": "mleko", "content": "", "priority": 0,
                              "tags": [], "etag": "e", "modifiedTime": "2026-12-14T07:49:00.000+0100"}]
    fake, sent = _claude([_proposal("n", "Kupić mleko", "personal", "high")])
    monkeypatch.setattr(main_mod.anthropic, "Anthropic", fake)
    main_mod.run()
    assert sent == []                                         # edited 1 min ago
    monkeypatch.setattr(main_mod, "_now", lambda: NOW + timedelta(minutes=1))
    main_mod.run()
    assert len(sent) == 2                                     # 2 min quiet: picked up (proposal + verifier)


def test_without_timestamps_the_agent_waits_from_first_sight(env, monkeypatch):
    OneTaskTickTick.tasks = [{"id": "n", "projectId": "inbox123", "title": "mleko", "content": "", "priority": 0,
                              "tags": [], "etag": "v1"}]
    fake, sent = _claude([_proposal("n", "Kupić mleko", "personal", "high")])
    monkeypatch.setattr(main_mod.anthropic, "Anthropic", fake)
    main_mod.run()
    assert sent == []
    # Edited in between: the wait starts again
    OneTaskTickTick.tasks = [{**OneTaskTickTick.tasks[0], "etag": "v2", "title": "mleko 2l"}]
    monkeypatch.setattr(main_mod, "_now", lambda: NOW + timedelta(minutes=2))
    main_mod.run()
    assert sent == []
    monkeypatch.setattr(main_mod, "_now", lambda: NOW + timedelta(minutes=4))
    main_mod.run()
    assert len(sent) == 2


def test_overlapping_run_is_skipped(env, monkeypatch):
    import fcntl
    monkeypatch.setattr(sys, "argv", ["main"])
    ran = []
    monkeypatch.setattr(main_mod, "run", lambda dry_run=False: ran.append(1) or {"claude_errors": 0})
    with open(env / "agent.lock", "w") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        main_mod.main()
    assert ran == []
    main_mod.main()
    assert ran == [1]


def test_replies_are_read_every_10_minutes_tags_every_run(env, monkeypatch):
    from tests.test_reliability import AnsweringTickTick, _waiting_state

    class Silent(AnsweringTickTick):
        comments = [{"title": "❓ Left in Inbox: ?"}]
    monkeypatch.setattr(main_mod, "TickTickClient", Silent)
    _waiting_state(env)
    fetches = []
    for minutes in (0, 2, 4, 10):
        monkeypatch.setattr(main_mod, "_now", lambda m=minutes: NOW + timedelta(minutes=m))
        main_mod.run()
        fetches.append(sum(1 for c in Silent.instance.calls if c[0] == "comments"))
    assert fetches == [1, 0, 0, 1]
