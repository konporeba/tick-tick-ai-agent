"""End-to-end run of src.main with a fake TickTick and a fake Claude (no network)."""
import json
import sys
from pathlib import Path
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).parent.parent))

import src.main as main_mod

RULES = {
    "lists": {
        "work": {"project_id": "W", "definition": "Employer work."},
        "projects": {"project_id": "P", "definition": "Own coding projects."},
        "personal": {"project_id": "H", "definition": "Private life."},
        "meetings": {"project_id": "M", "definition": "Meetings."},
    },
    "keyword_rules": {"work": ["Fabriq"]},
}

INBOX_TASKS = [
    {"id": "a", "projectId": "inbox123", "title": "mleko chleb", "content": "", "priority": 0, "tags": [],
     "etag": "e1", "createdTime": "2026-01-01T08:00:00+0100", "startDate": "2026-12-14T08:00:00+0100"},
    {"id": "b", "projectId": "inbox123", "title": "eksport z fabriq", "content": "", "priority": 0, "tags": [],
     "etag": "e2", "createdTime": "2026-01-01T08:00:00+0100"},
    {"id": "c", "projectId": "inbox123", "title": "zadzwonić do Marka", "content": "", "priority": 0, "tags": [],
     "etag": "e3", "createdTime": "2026-01-01T08:00:00+0100"},
    # TickTick's default: today, all day, with an all-day reminder
    {"id": "d", "projectId": "inbox123", "title": "umyć auto", "content": "", "priority": 0, "tags": [],
     "etag": "e4", "createdTime": "2026-01-01T08:00:00+0100", "startDate": "2026-12-13T23:00:00+0000",
     "isAllDay": True, "reminders": ["TRIGGER:P0DT9H0M0S"]},
    {"id": "e", "projectId": "inbox123", "title": "basen", "content": "", "priority": 0, "tags": [],
     "etag": "e5", "createdTime": "2026-01-01T08:00:00+0100"},
]
NOW = datetime(2026, 12, 14, 7, 50, tzinfo=ZoneInfo("Europe/Warsaw"))   # Monday morning


class FakeTickTick:
    def __init__(self, access_token):
        self.calls = []
        FakeTickTick.instance = self

    def fetch_allowed_tasks(self, ids):
        tasks = []
        for t in INBOX_TASKS:
            t = dict(t)
            t["realProjectId"], t["projectId"] = t["projectId"], "inbox"
            tasks.append(t)
        tasks.append({"id": "w1", "projectId": "W", "title": "📊 Raport KPI", "kind": "TEXT", "status": 0})
        tasks.append({"id": "m1", "projectId": "M", "title": "📅 OPS Weekly", "status": 0, "isAllDay": False,
                      "startDate": "2026-12-14T08:00:00+0100", "dueDate": "2026-12-14T09:00:00+0100"})
        tasks.append({"id": "g1", "projectId": "H", "title": "🏋️ Siłownia", "status": 0, "isAllDay": False,
                      "startDate": "2026-12-14T17:00:00+0100", "dueDate": "2026-12-14T18:00:00+0100",
                      "repeatFlag": "RRULE:FREQ=DAILY;INTERVAL=1"})
        return tasks

    def get_task(self, pid, tid):
        self.calls.append(("get", pid, tid))
        return next(dict(t) for t in INBOX_TASKS if t["id"] == tid)

    def update_task(self, tid, pid, payload):
        self.calls.append(("update", tid, pid, payload))
        return {}

    def move_tasks(self, moves):
        self.calls.append(("move", moves))
        return []

    def add_comment(self, pid, tid, text):
        self.calls.append(("comment", pid, tid, text))
        return {}

    def create_task(self, payload):
        self.calls.append(("create", payload))
        return {"id": "note1"}


def _proposal(tid, title, target, confidence, reason="", question="", minutes=30, sport=False):
    return {"task_id": tid, "emoji": "📌", "title": title, "description_mode": "unchanged",
            "description_body": "", "keywords": ["k"], "priority": 1, "tags": [], "reasoning": "r",
            "target_list": target, "list_confidence": confidence, "list_reason": reason, "question": question,
            "duration_minutes": minutes, "sport": sport}


def _response(payload):
    return SimpleNamespace(stop_reason="end_turn",
                           content=[SimpleNamespace(type="text", text=json.dumps(payload, ensure_ascii=False))])


class FakeAnthropic:
    def __init__(self, api_key, **kwargs):
        proposals = {"tasks": [
            _proposal("a", "Kupić mleko i chleb", "personal", "high", reason="zakupy"),
            _proposal("b", "Eksport z Fabriq", "personal", "high", minutes=60),
            _proposal("c", "Zadzwonić do Marka", "inbox", "low", question="Prywatnie czy w pracy?"),
            _proposal("d", "Umyć auto", "personal", "high", reason="sprawy domowe", minutes=45),
            _proposal("e", "Basen", "personal", "high", reason="sport", minutes=60, sport=True),
        ]}
        verdicts = {"tasks": [{"task_id": t, "title_ok": True, "description_ok": True, "issues": []}
                              for t in ("a", "b", "c", "d", "e")]}
        responses = [_response(proposals), _response(verdicts)]
        self.messages = SimpleNamespace(create=lambda **kw: responses.pop(0))


def test_full_run_moves_comments_and_reports(tmp_path, monkeypatch):
    monkeypatch.setattr(main_mod, "LOG_DIR", tmp_path)
    monkeypatch.setattr(main_mod, "STATE_PATH", tmp_path / "triage_state.json")
    monkeypatch.setattr(main_mod, "TickTickClient", FakeTickTick)
    monkeypatch.setattr(main_mod.anthropic, "Anthropic", FakeAnthropic)
    monkeypatch.setattr(main_mod, "load_triage_rules", lambda: RULES)
    monkeypatch.setattr(main_mod, "_now", lambda: NOW)
    monkeypatch.setenv("TICKTICK_ACCESS_TOKEN", "x")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    monkeypatch.setenv("READ_IMAGES", "false")   # attachments: see test_images.py

    main_mod.run()
    calls = FakeTickTick.instance.calls

    updates = {c[1]: c[3] for c in calls if c[0] == "update"}

    # Updates use the real inbox id; a task that already has a time keeps it
    update_a = next(c for c in calls if c[0] == "update" and c[1] == "a")
    assert update_a[2] == "inbox123"
    assert updates["a"]["startDate"] == "2026-12-14T08:00:00+0100"

    # No date + work: first free hour after the 08:00–09:00 meeting
    assert updates["b"]["startDate"] == "2026-12-14T09:00:00+0100"
    assert updates["b"]["dueDate"] == "2026-12-14T10:00:00+0100"
    assert updates["b"]["isAllDay"] is False

    # Default "today, all day" + personal: after work, after the daily 17:00 gym; reminder moved to start
    assert updates["d"]["startDate"] == "2026-12-14T18:00:00+0100"
    assert updates["d"]["dueDate"] == "2026-12-14T18:45:00+0100"
    assert updates["d"]["reminders"] == ["TRIGGER:PT0S"]

    # A workout is filed but not scheduled: you pick its time
    assert updates["e"].get("startDate") is None

    # A task left in Inbox is not scheduled
    assert updates["c"].get("startDate") is None and "dueDate" not in updates["c"]

    moves = [c[1][0] for c in calls if c[0] == "move"]
    assert {"taskId": "a", "fromProjectId": "inbox123", "toProjectId": "H"} in moves
    assert {"taskId": "b", "fromProjectId": "inbox123", "toProjectId": "W"} in moves   # keyword beats model
    assert not any(m["taskId"] == "c" for m in moves)

    comments = {c[2]: c[3] for c in calls if c[0] == "comment"}
    assert comments["a"].startswith("🤖 Moved from Inbox to personal")
    assert comments["c"].startswith("❓ Left in Inbox: Prywatnie czy w pracy?\nReply with a comment or add a tag")
    assert "🗓 Scheduled Mon 14.12 09:00–10:00, 60 min (estimate)" in comments["b"]
    assert "Scheduled" not in comments["a"]
    assert "Scheduled" not in comments["e"] and "set the time yourself" in comments["e"]

    note = next(c[1] for c in calls if c[0] == "create")
    assert note["kind"] == "NOTE" and note["projectId"] == "H"
    assert "Last 24 h: 4 filed" in note["content"] and "1 left in Inbox" in note["content"]
    assert "🗓 Mon 14.12 18:00–18:45" in note["content"]
    assert json.loads((tmp_path / "triage_state.json").read_text())["note_id"] == "note1"
