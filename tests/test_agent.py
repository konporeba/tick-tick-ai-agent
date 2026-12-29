import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).parent.parent))

from src.agent import (
    VALID_PRIORITIES,
    _coerce_priority,
    assemble_description,
    build_messages,
    build_output_schema,
    call_claude,
    description_problem,
    apply_verdict,
    finalize_task,
    needs_verification,
    public_result,
    render_allowed_tags,
    title_problem,
)
from src.ticktick_client import build_update_payload, schedule_changes

ALLOWED_TAGS = {
    "📊-reporting": "Reports and dashboards.",
    "🤖-ai": "AI and ML.",
    "⚙️-automation": "Scripts and workflows.",
    "❤️-health": "Health.",
}

FEW_SHOT = [
    {
        "raw": {"task_id": "t1", "list": "Inbox", "meeting": False, "title": "Do thing",
                "description": "", "priority": 0, "tags": []},
        "expected": {"task_id": "t1", "emoji": "✅", "title": "Do thing", "description_mode": "unchanged",
                     "description_body": "", "keywords": ["thing"], "priority": 1, "tags": ["🤖-ai"],
                     "reasoning": "Added emoji."},
    }
]

SYSTEM_PROMPT = "You are a task assistant."


def _source(**overrides) -> dict:
    base = {"task_id": "t1", "project_id": "p1", "list": "Inbox", "meeting": False,
            "title": "find a gym", "description": "", "priority": 0, "tags": []}
    return {**base, **overrides}


def _item(**overrides) -> dict:
    base = {"task_id": "t1", "emoji": "🏋️", "title": "Find a gym", "description_mode": "unchanged",
            "description_body": "", "keywords": ["gym", "fitness"], "priority": 1,
            "tags": ["❤️-health"], "reasoning": "r"}
    return {**base, **overrides}


class TestPromptAssembly:
    def test_allowed_tags_rendered(self):
        rendered = render_allowed_tags(ALLOWED_TAGS)
        for tag, desc in ALLOWED_TAGS.items():
            assert tag in rendered and desc in rendered

    def test_system_has_cache_control(self):
        system, _ = build_messages([_source()], SYSTEM_PROMPT, FEW_SHOT, ALLOWED_TAGS)
        assert system[0]["cache_control"] == {"type": "ephemeral"}

    def test_few_shot_alternates_and_last_assistant_cached(self):
        _, messages = build_messages([_source()], SYSTEM_PROMPT, FEW_SHOT, ALLOWED_TAGS)
        roles = [m["role"] for m in messages]
        assert roles == ["user", "assistant", "user"]
        assert messages[1]["content"][0]["cache_control"] == {"type": "ephemeral"}

    def test_last_message_hides_project_id(self):
        _, messages = build_messages([_source()], SYSTEM_PROMPT, FEW_SHOT, ALLOWED_TAGS)
        sent = json.loads(messages[-1]["content"])["tasks"][0]
        assert sent["task_id"] == "t1"
        assert "project_id" not in sent
        assert sent["meeting"] is False

    def test_schema_restricts_tags_and_priority(self):
        item = build_output_schema(ALLOWED_TAGS)["properties"]["tasks"]["items"]
        assert item["properties"]["tags"]["items"]["enum"] == list(ALLOWED_TAGS)
        assert item["properties"]["priority"]["enum"] == list(VALID_PRIORITIES)
        assert item["additionalProperties"] is False


class TestCoercePriority:
    def test_valid_unchanged(self):
        for p in VALID_PRIORITIES:
            assert _coerce_priority(p) == p

    def test_invalid_coerced(self):
        assert _coerce_priority(2) in VALID_PRIORITIES
        assert _coerce_priority(4) in VALID_PRIORITIES

    def test_garbage_defaults_to_1(self):
        assert _coerce_priority(None) == 1
        assert _coerce_priority("abc") == 1


class TestObjectiveChecks:
    def test_title_may_be_improved_freely(self):
        assert title_problem("mleko chleb jajka", "", "Kupić mleko, chleb i jajka") is None
        assert title_problem("CV", "", "Update CV") is None

    def test_title_with_invented_number_rejected(self):
        assert "numbers" in title_problem("find a gym", "", "Find a gym within 20 minutes")

    def test_title_may_use_numbers_from_description(self):
        assert title_problem("Fix bug", "See issue #442", "Fix bug from issue #442") is None

    def test_title_length_limit(self):
        assert title_problem("x", "", "a" * 61) is not None

    def test_description_new_number_rejected(self):
        assert "numbers" in description_problem("Check logs", "Check logs from the last 48h")

    def test_description_dropped_link_rejected(self):
        orig = "See https://docs.internal/onboarding and fix section 2"
        assert "drops links" in description_problem(orig, "Fix section 2")

    def test_description_rewording_with_new_words_allowed(self):
        orig = "so basically I said I would look at the dashboard and say if the metrics are right"
        body = "Review the dashboard and give feedback on whether the metrics shown are correct."
        assert description_problem(orig, body) is None

    def test_numbered_list_to_checklist_accepted(self):
        orig = "Before deploying: 1. Run tests, 2. Update CHANGELOG, 3. Monitor for 30 min"
        body = "Before deploying:\n\n- [ ] Run tests\n- [ ] Update CHANGELOG\n- [ ] Monitor for 30 min"
        assert description_problem(orig, body) is None

    def test_meaningful_number_dropped_rejected(self):
        assert "drops numbers" in description_problem("Monitor for 30 min", "Monitor for a while")

    def test_number_at_the_end_of_a_sentence_is_kept(self):
        orig = "The checklist is missing step 6. She needs it by Friday."
        assert description_problem(orig, "- [ ] Checklist is missing step 6\n\nNeeded by Friday.") is None
        assert "drops numbers" in description_problem(orig, "The checklist is incomplete. She needs it by Friday.")

    def test_list_markers_are_not_numbers(self):
        checklist = "- [ ] Run tests\n- [ ] Update docs\n- [ ] Deploy"
        assert description_problem("Before: 1. Run tests, 2. Update docs, 3. Deploy", checklist) is None
        assert description_problem("1) Run tests\n2) Update docs\n3) Deploy", checklist) is None
        assert description_problem("Run tests, update docs, deploy", "1. Run tests\n2. Update docs\n3. Deploy") is None

    def test_number_in_a_list_item_is_kept(self):
        orig = "To do: 1. Fix step 6. 2. Tell Anna."
        assert description_problem(orig, "- [ ] Fix step 6\n- [ ] Tell Anna") is None
        assert "drops numbers" in description_problem(orig, "- [ ] Fix the step\n- [ ] Tell Anna")


class TestFinalizeTask:
    def test_empty_description_stays_empty_with_keywords(self):
        item = _item(description_mode="cleaned", description_body="Search for gyms within 20 minutes.")
        result = finalize_task(item, _source(), set(ALLOWED_TAGS))
        assert result["description"] == "*gym • fitness*"
        assert any("empty" in n for n in result["guard_notes"])

    def test_title_assembled_with_emoji(self):
        result = finalize_task(_item(), _source(), set(ALLOWED_TAGS))
        assert result["title"] == "🏋️ Find a gym"

    def test_invalid_emoji_replaced(self):
        result = finalize_task(_item(emoji="gym"), _source(), set(ALLOWED_TAGS))
        assert result["title"].startswith("📌 ")

    def test_unchanged_mode_keeps_original_text(self):
        src = _source(description="Bring the green folder")
        result = finalize_task(_item(), src, set(ALLOWED_TAGS))
        assert result["description"] == "Bring the green folder\n---\n*gym • fitness*"

    def test_cleaned_rewrite_kept_pending_verification(self):
        src = _source(description="so I need to look at the gym prices i think")
        item = _item(description_mode="cleaned", description_body="Look at the gym prices.")
        result = finalize_task(item, src, set(ALLOWED_TAGS))
        assert result["description"] == "Look at the gym prices.\n---\n*gym • fitness*"
        assert needs_verification(result)

    def test_checklist_from_user_steps_accepted(self):
        src = _source(description="Before deploy: run tests, update changelog, bump version")
        body = "Before deploy:\n\n- [ ] Run tests\n- [ ] Update changelog\n- [ ] Bump version"
        result = finalize_task(_item(description_mode="checklist", description_body=body), src, set(ALLOWED_TAGS))
        assert result["description"].startswith(body)
        assert result["guard_notes"] == []

    def test_user_priority_kept(self):
        result = finalize_task(_item(priority=5), _source(priority=3), set(ALLOWED_TAGS))
        assert result["priority"] == 3

    def test_priority_inferred_when_none(self):
        result = finalize_task(_item(priority=5), _source(priority=0), set(ALLOWED_TAGS))
        assert result["priority"] == 5

    def test_unknown_tag_dropped_and_original_tags_kept(self):
        item = _item(tags=["FAKE", "🤖-ai"])
        result = finalize_task(item, _source(tags=["⚙️-automation"]), set(ALLOWED_TAGS))
        assert result["tags"] == ["🤖-ai", "⚙️-automation"]


class TestMeetingsAreNeverChanged:
    SRC = _source(
        list="💼WORK MEETINGS", meeting=True, title="OPS Weekly - sala 2.14",
        description="Join: https://teams.microsoft.com/l/meetup-join/abc", priority=0,
    )

    def test_title_description_priority_locked(self):
        item = _item(emoji="👥", title="Attend OPS weekly sync", description_mode="cleaned",
                     description_body="Weekly OPS sync.", priority=5, tags=["📊-reporting"])
        result = finalize_task(item, self.SRC, set(ALLOWED_TAGS))
        assert result["title"] == "👥 OPS Weekly - sala 2.14"
        assert result["description"] == self.SRC["description"]
        assert result["priority"] == 0
        assert result["tags"] == ["📊-reporting"]


class TestUpdatePayload:
    def test_schedule_fields_echoed_unchanged(self):
        current = {"id": "t1", "title": "x", "startDate": "2026-12-14T08:00:00+0000",
                   "dueDate": "2026-12-14T09:30:00+0000", "isAllDay": False,
                   "timeZone": "Europe/Warsaw", "reminders": ["TRIGGER:-PT15M"]}
        payload = build_update_payload(current, "👥 x", "desc", 0, [])
        for field in ("startDate", "dueDate", "isAllDay", "timeZone", "reminders"):
            assert payload[field] == current[field]
        assert payload["title"] == "👥 x"

    def test_no_schedule_fields_added_when_absent(self):
        payload = build_update_payload({"id": "t1"}, "t", "c", 1, [])
        assert set(payload) == {"title", "content", "priority", "tags"}

    def test_schedule_changes_detected(self):
        before = {"startDate": "a", "dueDate": "b"}
        assert schedule_changes(before, {"startDate": "a", "dueDate": "c"}) == ["dueDate"]
        assert schedule_changes(before, {}) == []


def _response(payload: dict, stop_reason: str = "end_turn") -> SimpleNamespace:
    return SimpleNamespace(
        stop_reason=stop_reason,
        content=[SimpleNamespace(type="thinking", thinking=""),
                 SimpleNamespace(type="text", text=json.dumps(payload, ensure_ascii=False))],
    )


def _client(*responses) -> MagicMock:
    client = MagicMock()
    client.messages.create.side_effect = list(responses)
    return client


def _verdict(title_ok=True, description_ok=True, issues=()):
    return {"tasks": [{"task_id": "t1", "title_ok": title_ok, "description_ok": description_ok,
                       "issues": list(issues)}]}


class TestVerdicts:
    def _changed(self):
        src = _source(title="gym", description="maybe check gym prices near office")
        item = _item(title="Find a gym near the office", description_mode="cleaned",
                     description_body="Check gym prices near the office.")
        return finalize_task(item, src, set(ALLOWED_TAGS))

    def test_rejected_title_reverts_only_title(self):
        result = self._changed()
        apply_verdict(result, {"title_ok": False, "description_ok": True, "issues": ["adds 'find'"]})
        assert result["title"] == "🏋️ gym"
        assert result["description"].startswith("Check gym prices near the office.")

    def test_rejected_description_reverts_only_description(self):
        result = self._changed()
        apply_verdict(result, {"title_ok": True, "description_ok": False, "issues": ["adds steps"]})
        assert result["title"] == "🏋️ Find a gym near the office"
        assert result["description"].startswith("maybe check gym prices near office\n---\n")
        assert any("verifier" in n for n in result["guard_notes"])

    def test_public_result_hides_internal_fields(self):
        assert not any(k.startswith("_") for k in public_result(self._changed()))


class TestCallClaude:
    def test_unchanged_task_skips_verifier(self):
        client = _client(_response({"tasks": [_item(title="find a gym")]}))
        results = call_claude([_source()], SYSTEM_PROMPT, FEW_SHOT, ALLOWED_TAGS, client, "verify")
        assert [r["title"] for r in results] == ["🏋️ find a gym"]
        assert client.messages.create.call_count == 1
        kwargs = client.messages.create.call_args.kwargs
        assert "temperature" not in kwargs
        assert kwargs["output_config"]["format"]["type"] == "json_schema"

    def test_verified_change_is_kept(self):
        client = _client(_response({"tasks": [_item()]}), _response(_verdict()))
        results = call_claude([_source()], SYSTEM_PROMPT, FEW_SHOT, ALLOWED_TAGS, client, "verify")
        assert results[0]["title"] == "🏋️ Find a gym"
        assert client.messages.create.call_count == 2

    def test_invented_description_reverted_by_verifier(self):
        src = _source(description="Slack alerts stopped after the update.")
        item = _item(description_mode="cleaned",
                     description_body="Slack alerts stopped after the update. Check the webhook config.")
        client = _client(_response({"tasks": [item]}),
                         _response(_verdict(description_ok=False, issues=["adds webhook check"])))
        results = call_claude([src], SYSTEM_PROMPT, FEW_SHOT, ALLOWED_TAGS, client, "verify")
        assert results[0]["description"].startswith("Slack alerts stopped after the update.\n---\n")

    def test_unverifiable_change_is_retried_later(self):
        client = _client(_response({"tasks": [_item()]}), _response({"tasks": []}, stop_reason="max_tokens"))
        assert call_claude([_source()], SYSTEM_PROMPT, FEW_SHOT, ALLOWED_TAGS, client, "verify") == []

    def test_unknown_task_id_skipped(self):
        client = _client(_response({"tasks": [_item(task_id="other")]}))
        assert call_claude([_source()], SYSTEM_PROMPT, FEW_SHOT, ALLOWED_TAGS, client, "verify") == []

    def test_truncated_response_skipped(self):
        client = _client(_response({"tasks": [_item()]}, stop_reason="max_tokens"))
        assert call_claude([_source()], SYSTEM_PROMPT, FEW_SHOT, ALLOWED_TAGS, client, "verify") == []


def test_assemble_description_formats():
    assert assemble_description("Body", ["a", "b"]) == "Body\n---\n*a • b*"
    assert assemble_description("", ["a"]) == "*a*"
    assert assemble_description("Body", []) == "Body"


def test_task_version_prefers_etag():
    from src.ticktick_client import task_version
    assert task_version({"etag": "a1", "modifiedTime": "t"}) == "a1"
    assert task_version({"modifiedTime": "t"}) == "t"
    assert task_version({}) is None


def test_client_move_and_comment_requests():
    from src.ticktick_client import TickTickClient
    client = TickTickClient(access_token="x")
    client._request = MagicMock(return_value=[])
    client.move_tasks([{"taskId": "t", "fromProjectId": "a", "toProjectId": "b"}])
    client._request.assert_called_with("POST", "/task/move", json=[{"taskId": "t", "fromProjectId": "a", "toProjectId": "b"}])
    client.add_comment("p", "t", "Proposal")
    client._request.assert_called_with("POST", "/project/p/task/t/comment", json={"title": "Proposal"})
