"""Answers to Inbox questions, failed Claude calls, health tracking and alerts."""
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

import src.main as main_mod
from src import health, triage
from src.ticktick_client import TickTickAuthError, TickTickClient
from tests.test_main_flow import RULES, NOW, FakeAnthropic, FakeTickTick

TZ = ZoneInfo("Europe/Warsaw")


# ---------------------------------------------------------------------------
# Reading answers
# ---------------------------------------------------------------------------

def test_answer_from_tags():
    assert triage.answer_from_tags(["praca"], RULES) == ("work", "praca")
    assert triage.answer_from_tags(["#Work"], RULES) == ("work", "#Work")
    assert triage.answer_from_tags(["prywatne", "zdrowie"], RULES) == ("personal", "prywatne")
    assert triage.answer_from_tags(["work", "personal"], RULES) is None   # two lists: no answer
    assert triage.answer_from_tags(["❤️-health"], RULES) is None
    assert triage.answer_from_tags([], RULES) is None


def test_answer_from_tags_uses_extra_words_from_rules():
    rules = {**RULES, "answer_words": {"projects": ["agent"]}}
    assert triage.answer_from_tags(["agent"], rules) == ("projects", "agent")


def _c(text, ts=None):
    c = {"title": text}
    if ts:
        c["createdTime"] = ts
    return c


def test_answer_from_comments_reads_your_reply_after_the_question():
    comments = [_c("❓ Left in Inbox: Prywatnie czy w pracy?\nReply with a comment…", "2026-12-14T08:00:00.000+0000"),
                _c("w pracy", "2026-12-14T09:00:00.000+0000")]
    assert triage.answer_from_comments(comments, RULES) == ("work", "w pracy")


def test_answer_from_comments_ignores_agent_comments_and_earlier_notes():
    comments = [_c("note to self: personal", "2026-12-14T07:00:00.000+0000"),
                _c("❓ Left in Inbox: Prywatnie czy w pracy?", "2026-12-14T08:00:00.000+0000"),
                _c("🤖 Moved from Inbox to work", "2026-12-14T08:01:00.000+0000")]
    assert triage.answer_from_comments(comments, RULES) is None


def test_answer_from_comments_needs_whole_words_and_one_list():
    q = _c("❓ Left in Inbox: ?", "2026-12-14T08:00:00.000+0000")
    assert triage.answer_from_comments([q, _c("workout plan", "2026-12-14T09:00:00.000+0000")], RULES) is None
    assert triage.answer_from_comments([q, _c("work or personal?", "2026-12-14T09:00:00.000+0000")], RULES) is None
    # the newest clear reply wins
    replies = [q, _c("hmm", "2026-12-14T09:00:00.000+0000"), _c("Prywatne", "2026-12-14T10:00:00.000+0000")]
    assert triage.answer_from_comments(replies, RULES) == ("personal", "Prywatne")


def test_has_question():
    assert triage.has_question([_c("❓ Left in Inbox: Which list?")])
    assert not triage.has_question([_c("🤖 Moved from Inbox to work: x")])
    assert not triage.has_question([])


def test_report_shows_health_waiting_and_stuck():
    asked = (NOW - timedelta(days=3)).isoformat(timespec="minutes")
    text = triage.render_report([], NOW, {"c": {"title": "📌 Zadzwonić do Marka", "asked": asked}},
                                ["zrobić coś"], ["work", "projects", "personal"])
    assert text.startswith("✅ Agent last ran OK: 2026-12-14 07:50")
    assert "⚠️ Not processed for over 1 h (see logs/agent.log): zrobić coś" in text
    assert "❓ Waiting for your answer — reply with a comment or a tag: work, projects, personal" in text
    assert "- 📌 Zadzwonić do Marka · since Fri 11.12 ⚠️ over 2 days" in text
    problem = triage.render_report([], NOW, problem="1 Claude call(s) failed")
    assert problem.startswith("⚠️ Agent last ran with errors: 2026-12-14 07:50 (1 Claude call(s) failed)")


# ---------------------------------------------------------------------------
# Full runs
# ---------------------------------------------------------------------------

@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(main_mod, "LOG_DIR", tmp_path)
    monkeypatch.setattr(main_mod, "STATE_PATH", tmp_path / "triage_state.json")
    monkeypatch.setattr(main_mod, "load_triage_rules", lambda: RULES)
    monkeypatch.setattr(main_mod, "_now", lambda: NOW)
    monkeypatch.setenv("TICKTICK_ACCESS_TOKEN", "x")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    monkeypatch.setenv("READ_IMAGES", "false")   # attachments: see test_images.py
    monkeypatch.setattr(main_mod.anthropic, "Anthropic", FakeAnthropic)
    monkeypatch.setattr(main_mod, "TickTickClient", FakeTickTick)
    return tmp_path


def test_question_is_remembered_with_its_estimate(env):
    main_mod.run()
    state = json.loads((env / "triage_state.json").read_text())
    assert state["waiting"]["c"]["duration"] == 30
    assert state["waiting"]["c"]["sport"] is False
    note = next(c[1] for c in FakeTickTick.instance.calls if c[0] == "create")
    assert "❓ Waiting for your answer" in note["content"]


ANSWERED = {"id": "c", "projectId": "inbox123", "title": "📌 Zadzwonić do Marka", "content": "", "priority": 1,
            "tags": [], "etag": "e9", "createdTime": "2026-12-13T08:00:00+0100"}


class AnsweringTickTick(FakeTickTick):
    """Second run: task c was left in Inbox with a question, and you replied."""
    task = ANSWERED
    comments = [{"title": "❓ Left in Inbox: Prywatnie czy w pracy?", "createdTime": "2026-12-13T08:10:00.000+0000"},
                {"title": "w pracy", "createdTime": "2026-12-13T19:00:00.000+0000"}]

    def fetch_allowed_tasks(self, ids):
        t = dict(self.task)
        t["realProjectId"], t["projectId"] = t["projectId"], "inbox"
        return [t, {"id": "m1", "projectId": "M", "title": "📅 OPS Weekly", "status": 0, "isAllDay": False,
                    "startDate": "2026-12-14T08:00:00+0100", "dueDate": "2026-12-14T09:00:00+0100"}]

    def get_task(self, pid, tid):
        self.calls.append(("get", pid, tid))
        return dict(self.task)

    def get_comments(self, pid, tid):
        self.calls.append(("comments", pid, tid))
        return self.comments


def _waiting_state(env, **extra):
    (env / "triage_state.json").write_text(json.dumps({
        "note_id": "note1", "note_project_id": "H",
        "waiting": {"c": {"title": "📌 Zadzwonić do Marka", "asked": "2026-12-13T08:10+01:00",
                          "duration": 15, "sport": False}}, **extra}))


def test_reply_comment_files_and_schedules_the_task(env, monkeypatch):
    monkeypatch.setattr(main_mod, "TickTickClient", AnsweringTickTick)
    _waiting_state(env)
    main_mod.run()
    calls = AnsweringTickTick.instance.calls

    assert ("move", [{"taskId": "c", "fromProjectId": "inbox123", "toProjectId": "W"}]) in calls
    update = next(c[3] for c in calls if c[0] == "update" and c[1] == "c")
    assert update["startDate"] == "2026-12-14T09:00:00+0100"   # after the meeting, the stored 15-min estimate
    assert update["dueDate"] == "2026-12-14T09:15:00+0100"
    assert update["title"] == "📌 Zadzwonić do Marka"           # wording untouched
    comment = next(c[3] for c in calls if c[0] == "comment")
    assert comment.startswith("🤖 Moved from Inbox to work: your answer: 'w pracy'")
    assert not any(c[0] == "create" for c in calls)            # no Claude call, no new note
    state = json.loads((env / "triage_state.json").read_text())
    assert state["waiting"] == {}
    log = [json.loads(l) for l in (env / "changes.jsonl").read_text().splitlines()]
    assert log[-1]["triage"]["source"] == "answer"


def test_answer_tag_files_the_task_and_is_removed(env, monkeypatch):
    class Tagged(AnsweringTickTick):
        task = {**ANSWERED, "tags": ["prywatne", "❤️-health"]}
        comments = [{"title": "❓ Left in Inbox: ?"}]
    monkeypatch.setattr(main_mod, "TickTickClient", Tagged)
    _waiting_state(env)
    main_mod.run()
    calls = Tagged.instance.calls
    assert ("move", [{"taskId": "c", "fromProjectId": "inbox123", "toProjectId": "H"}]) in calls
    update = next(c[3] for c in calls if c[0] == "update" and c[1] == "c")
    assert update["tags"] == ["❤️-health"]
    assert not any(c[0] == "comments" for c in calls)          # the tag was enough


def test_no_answer_yet_keeps_waiting(env, monkeypatch):
    class Silent(AnsweringTickTick):
        comments = [{"title": "❓ Left in Inbox: ?"}]
    monkeypatch.setattr(main_mod, "TickTickClient", Silent)
    _waiting_state(env)
    main_mod.run()
    calls = Silent.instance.calls
    assert not any(c[0] == "move" for c in calls)
    assert not any(c[0] == "update" and c[1] == "c" for c in calls)
    assert "c" in json.loads((env / "triage_state.json").read_text())["waiting"]


def test_questions_asked_before_this_version_are_found(env, monkeypatch):
    monkeypatch.setattr(main_mod, "TickTickClient", AnsweringTickTick)
    (env / "triage_state.json").write_text("{}")   # no "waiting" record yet
    main_mod.run()
    assert ("move", [{"taskId": "c", "fromProjectId": "inbox123", "toProjectId": "W"}]) in \
        AnsweringTickTick.instance.calls


def test_emoji_inbox_task_without_question_is_checked_once(env, monkeypatch):
    class Plain(AnsweringTickTick):
        comments = []
    monkeypatch.setattr(main_mod, "TickTickClient", Plain)
    main_mod.run()
    main_mod.run()
    assert sum(1 for c in Plain.instance.calls if c[0] == "comments") == 0   # second run: no fetch
    assert json.loads((env / "triage_state.json").read_text())["not_waiting"] == ["c"]


def test_task_you_filed_yourself_stops_waiting(env, monkeypatch):
    class Empty(AnsweringTickTick):
        def fetch_allowed_tasks(self, ids):
            return []
    monkeypatch.setattr(main_mod, "TickTickClient", Empty)
    _waiting_state(env)
    main_mod.run()
    assert json.loads((env / "triage_state.json").read_text())["waiting"] == {}


class BrokenAnthropic:
    def __init__(self, api_key, **kwargs):
        def fail(**kw):
            raise RuntimeError("overloaded")
        self.messages = type("M", (), {"create": staticmethod(fail)})()


def test_failed_claude_call_does_not_stop_the_run(env, monkeypatch):
    monkeypatch.setattr(main_mod.anthropic, "Anthropic", BrokenAnthropic)
    stats = main_mod.run()
    assert stats == {"claude_errors": 1}
    calls = FakeTickTick.instance.calls
    assert not any(c[0] == "update" for c in calls)
    note = next(c[1] for c in calls if c[0] == "create")       # the note still shows the problem
    assert note["content"].startswith("⚠️ Agent last ran with errors")
    summary = (env / "job_summary.md").read_text()
    assert "skipped (concurrent edit or error): 5" in summary


def test_note_is_refreshed_hourly_even_when_nothing_happens(env, monkeypatch):
    class Quiet(AnsweringTickTick):
        def fetch_allowed_tasks(self, ids):
            return []
    monkeypatch.setattr(main_mod, "TickTickClient", Quiet)
    _waiting_state(env, note_updated=(NOW - timedelta(minutes=10)).isoformat(timespec="minutes"))
    main_mod.run()
    assert not any(c[0] == "update" for c in Quiet.instance.calls)
    _waiting_state(env, note_updated=(NOW - timedelta(hours=1)).isoformat(timespec="minutes"))
    main_mod.run()
    note = next(c[3] for c in Quiet.instance.calls if c[0] == "update" and c[1] == "note1")
    assert note["content"].startswith("✅ Agent last ran OK")


# ---------------------------------------------------------------------------
# Health and alerts
# ---------------------------------------------------------------------------

def test_record_failure_alerts_once_per_streak():
    data = {}
    times = [NOW, NOW + timedelta(minutes=15), NOW + timedelta(minutes=30)]
    assert [health.record_failure(data, t, "boom") for t in times] == [False, False, True]
    data["alert"] = {"id": "a1", "project_id": "H"}
    assert health.record_failure(data, NOW + timedelta(minutes=45), "boom") is False
    assert health.record_success(data, NOW) == {"id": "a1", "project_id": "H"}
    assert data["failures"] == 0 and "alert" not in data


def test_quick_failures_alone_do_not_alert():
    data = {}   # a 2-minute cron fails 5 times in 8 minutes: not yet 30 minutes
    assert not any(health.record_failure(data, NOW + timedelta(minutes=2 * i), "boom") for i in range(5))


class AuthFailTickTick(FakeTickTick):
    def fetch_allowed_tasks(self, ids):
        raise TickTickAuthError("token expired")

    def complete_task(self, pid, tid):
        self.calls.append(("complete", pid, tid))
        return {}


def test_main_raises_one_alert_after_three_failures_and_closes_it(env, monkeypatch, capsys):
    monkeypatch.setattr(main_mod, "TickTickClient", AuthFailTickTick)
    monkeypatch.setattr(sys, "argv", ["main"])
    clock = iter(NOW + timedelta(minutes=10 * i) for i in range(100))
    monkeypatch.setattr(main_mod, "_now", lambda: next(clock))
    created = []
    for _ in range(4):
        with pytest.raises(SystemExit):
            main_mod.main()
        created += [c[1] for c in AuthFailTickTick.instance.calls if c[0] == "create"]
    assert len(created) == 1
    alert = created[0]
    assert alert["title"] == health.ALERT_TITLE and alert["projectId"] == "H"
    assert alert["reminders"] == ["TRIGGER:PT0S"] and "token expired" in alert["content"]
    assert "3 runs in a row failed" in capsys.readouterr().err

    # Works again: the alert task is completed
    class Recovered(AuthFailTickTick):
        def fetch_allowed_tasks(self, ids):
            return []
        def create_task(self, payload):
            self.calls.append(("create", payload))
            return {"id": "note1"}
    monkeypatch.setattr(main_mod, "TickTickClient", Recovered)
    main_mod.main()
    assert ("complete", "H", "note1") in Recovered.instance.calls
    data = json.loads((env / "health.json").read_text())
    assert data["failures"] == 0 and "alert" not in data


def test_dry_run_does_not_touch_health(env, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["main", "--dry-run"])
    main_mod.main()
    assert not (env / "health.json").exists()


def test_fetch_raises_on_refused_token_and_when_no_list_is_readable(monkeypatch):
    tt = TickTickClient("x")

    def auth(pid):
        raise TickTickAuthError("expired")
    monkeypatch.setattr(tt, "get_project_data", auth)
    with pytest.raises(TickTickAuthError):
        tt.fetch_allowed_tasks(["a", "b"])

    def down(pid):
        raise ConnectionError("down")
    monkeypatch.setattr(tt, "get_project_data", down)
    with pytest.raises(RuntimeError, match="Could not read any"):
        tt.fetch_allowed_tasks(["a", "b"])

    def partly(pid):
        if pid == "a":
            raise ConnectionError("down")
        return {"tasks": [{"id": "t", "status": 0}]}
    monkeypatch.setattr(tt, "get_project_data", partly)
    assert [t["id"] for t in tt.fetch_allowed_tasks(["a", "b"])] == ["t"]
