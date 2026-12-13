import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from src.triage import (
    decide_target,
    keyword_matches,
    list_examples,
    old_enough,
    prune_entries,
    render_report,
    render_rules,
    report_entry,
)

RULES = {
    "lists": {
        "work": {"project_id": "W", "definition": "Employer work."},
        "projects": {"project_id": "P", "definition": "Own coding projects."},
        "personal": {"project_id": "H", "definition": "Private life."},
        "meetings": {"project_id": "M", "definition": "Meetings."},
    },
    "boundary_rules": ["Who it is for decides."],
    "keyword_rules": {"work": ["Fabriq", "KPI"], "projects": ["PetTracker", "ŻAK"], "personal": ["urodziny"]},
}


def _src(**kw):
    base = {"task_id": "t1", "in_inbox": True, "meeting": False, "title": "x", "description": ""}
    return {**base, **kw}


def _item(target="personal", confidence="high", reason="private errand", question=""):
    return {"target_list": target, "list_confidence": confidence, "list_reason": reason, "question": question}


class TestKeywords:
    def test_case_and_diacritics_ignored(self):
        assert keyword_matches("poprawki w aplikacji zak", RULES["keyword_rules"]) == {"projects": "ŻAK"}

    def test_matches_word_start_only(self):
        assert keyword_matches("Urodziny Taty", RULES["keyword_rules"]) == {"personal": "urodziny"}
        assert keyword_matches("Dodać KPIs do raportu", RULES["keyword_rules"]) == {"work": "KPI"}
        assert keyword_matches("Fabriqa", {"work": ["abriq"]}) == {}


class TestDecideTarget:
    def test_not_inbox_is_ignored(self):
        assert decide_target(_src(in_inbox=False), _item(), RULES) is None

    def test_meeting_goes_to_meetings(self):
        d = decide_target(_src(meeting=True), _item(target="work"), RULES)
        assert d.target == "meetings" and d.source == "meeting"

    def test_single_keyword_wins_over_model(self):
        d = decide_target(_src(title="Eksport z Fabriq"), _item(target="personal"), RULES)
        assert (d.target, d.source) == ("work", "keyword")

    def test_confident_model_choice_used(self):
        d = decide_target(_src(title="Kupić mleko"), _item(target="personal"), RULES)
        assert (d.target, d.source, d.reason) == ("personal", "model", "private errand")

    def test_low_confidence_stays_with_question(self):
        d = decide_target(_src(title="Zadzwonić do Marka"),
                          _item(target="inbox", confidence="low", question="Prywatnie czy w pracy?"), RULES)
        assert d.target is None and d.reason == "Prywatnie czy w pracy?"

    def test_conflicting_keywords_need_model_to_pick_one_of_them(self):
        src = _src(title="PetTracker KPI dashboard")
        assert decide_target(src, _item(target="projects"), RULES).target == "projects"
        assert decide_target(src, _item(target="personal"), RULES).target is None

    def test_unknown_list_stays(self):
        assert decide_target(_src(), _item(target="inbox", confidence="high"), RULES).target is None


class TestOldEnough:
    NOW = datetime(2026, 12, 12, 20, 0, tzinfo=timezone.utc)

    def test_new_task_waits(self):
        assert not old_enough({"createdTime": "2026-12-12T20:59:00+0100"}, self.NOW)

    def test_older_task_processed(self):
        assert old_enough({"createdTime": "2026-12-12T20:57:00+0100"}, self.NOW)

    def test_milliseconds_are_read(self):
        assert not old_enough({"createdTime": "2026-12-12T19:59:00.000+0000"}, self.NOW)

    def test_a_recent_edit_restarts_the_wait(self):
        task = {"createdTime": "2026-12-12T19:00:00.000+0000", "modifiedTime": "2026-12-12T19:59:30.000+0000"}
        assert not old_enough(task, self.NOW)

    def test_missing_or_bad_time_processed(self):
        assert old_enough({}, self.NOW) and old_enough({"createdTime": "garbage"}, self.NOW)


def test_list_examples_skip_notes_and_other_lists():
    raw = [
        {"projectId": "W", "title": "📊 Raport", "kind": "TEXT", "modifiedTime": "2"},
        {"projectId": "W", "title": "💳 secret note", "kind": "NOTE", "modifiedTime": "3"},
        {"projectId": "X", "title": "other list", "kind": "TEXT"},
        {"projectId": "P", "title": "🚀 PetTracker", "kind": "TEXT", "status": 2},
    ]
    assert list_examples(raw, RULES) == {"work": ["📊 Raport"]}


def test_render_rules_has_definitions_and_boundaries():
    text = render_rules(RULES, {"work": "🎯WORK TASKS"})
    assert "`work` (🎯WORK TASKS): Employer work." in text and "Who it is for decides." in text


class TestReport:
    NOW = datetime(2026, 12, 12, 21, 0, tzinfo=timezone(timedelta(hours=1)))

    def _entries(self):
        from src.triage import Decision
        return [
            report_entry("🛒 Kupić mleko", Decision("personal", "zakupy", "model"), "🏠PERSONAL", self.NOW),
            report_entry("📞 Zadzwonić do Marka", Decision(None, "Prywatnie czy w pracy?", "unsure"), None,
                         self.NOW - timedelta(hours=2)),
        ]

    def test_summary_line_counts(self):
        text = render_report(self._entries(), self.NOW)
        assert "Last 24 h: 1 filed (1 → 🏠PERSONAL); 1 left in Inbox." in text
        assert "❓ left in Inbox" in text

    def test_old_entries_pruned(self):
        old = {"ts": (self.NOW - timedelta(days=8)).isoformat(), "title": "x", "to": None, "reason": "r"}
        assert prune_entries([old] + self._entries(), self.NOW) == self._entries()
