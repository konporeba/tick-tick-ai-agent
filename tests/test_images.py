"""Images attached to tasks: the MCP client, image preparation and the full run."""
import base64
import io
import json
import sys
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).parent.parent))

import src.main as main_mod
from src import images
from src.ticktick_mcp import TickTickMCP, TickTickMCPError, _reply_from_sse
from tests.test_capture import OneTaskTickTick
from tests.test_main_flow import NOW, RULES, _proposal, _response


def _png(w=3000, h=2000, mode="RGBA") -> bytes:
    out = io.BytesIO()
    Image.new(mode, (w, h), (255, 0, 0, 255) if mode == "RGBA" else 128).save(out, "PNG")
    return out.getvalue()


# ---------------------------------------------------------------------------
# Image helpers
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("att,expected", [
    ({"fileType": "IMAGE", "fileName": "x"}, True),
    ({"fileType": "image/jpeg"}, True),
    ({"fileName": "IMG_0001.HEIC"}, True),
    ({"fileName": "scan.png", "fileType": None}, True),
    ({"fileName": "faktura.pdf", "fileType": "PDF"}, False),
    ({"fileName": "notes.txt"}, False),
])
def test_is_image(att, expected):
    assert images.is_image(att) is expected


def test_prepare_shrinks_and_converts_to_jpeg():
    data = base64.b64decode(images.prepare(_png()))
    img = Image.open(io.BytesIO(data))
    assert img.format == "JPEG" and max(img.size) == images.MAX_EDGE and img.mode == "RGB"


def test_prepare_rejects_non_images():
    with pytest.raises(images.ImageUnreadable):
        images.prepare(b"%PDF-1.4 not an image")


def test_with_image_text():
    assert images.with_image_text("", "Faktura 450 zł") == "📷 Z obrazu:\nFaktura 450 zł"
    assert images.with_image_text("zapłacić\n", "Faktura 450 zł") == "zapłacić\n\n📷 Z obrazu:\nFaktura 450 zł"


# ---------------------------------------------------------------------------
# MCP client
# ---------------------------------------------------------------------------

class _HTTP:
    def __init__(self, status=200, body=None, headers=None, text=None):
        self.status_code = status
        self.headers = headers or {"Content-Type": "application/json"}
        self.text = text if text is not None else json.dumps(body)
        self.content = self.text.encode() if (body is not None or text) else b""

    def json(self):
        return json.loads(self.text)

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


def test_mcp_client_handles_json_and_sse_replies(monkeypatch):
    mcp = TickTickMCP("tok", "https://mcp.example")
    sent = []

    def post(url, data, headers, timeout):
        msg = json.loads(data)
        sent.append((msg, dict(headers)))
        if msg["method"] == "initialize":
            return _HTTP(body={"jsonrpc": "2.0", "id": msg["id"], "result": {}}, headers={
                "Content-Type": "application/json", "Mcp-Session-Id": "s1"})
        if msg["method"] == "notifications/initialized":
            return _HTTP(status=202)
        reply = {"jsonrpc": "2.0", "id": msg["id"], "result": {
            "content": [{"type": "text", "text": "ignored"}],
            "structuredContent": {"result": [{"id": "a1", "fileName": "f.jpg", "downloadable": True}]}}}
        sse = f"event: message\ndata: {json.dumps({'jsonrpc': '2.0', 'method': 'notifications/progress'})}\n\n" \
              f"event: message\ndata: {json.dumps(reply)}\n\n"
        return _HTTP(text=sse, headers={"Content-Type": "text/event-stream"})

    monkeypatch.setattr(mcp._session, "post", post)
    assert mcp.attachments("p", "t") == [{"id": "a1", "fileName": "f.jpg", "downloadable": True}]
    assert [m["method"] for m, _ in sent] == ["initialize", "notifications/initialized", "tools/call"]
    assert sent[2][1]["Mcp-Session-Id"] == "s1"
    assert sent[2][0]["params"] == {"name": "get_task_attachments", "arguments": {"project_id": "p", "task_id": "t"}}
    assert mcp._session.headers["Authorization"] == "Bearer tok"


def test_mcp_tool_error_and_refused_token(monkeypatch):
    mcp = TickTickMCP("tok", "https://mcp.example")
    mcp._next_id = 1   # skip initialize
    monkeypatch.setattr(mcp._session, "post", lambda url, data, headers, timeout: _HTTP(body={
        "jsonrpc": "2.0", "id": json.loads(data)["id"],
        "result": {"isError": True, "content": [{"type": "text", "text": "premium required"}]}}))
    with pytest.raises(TickTickMCPError, match="premium required"):
        mcp.download_url("p", "t", "a")
    monkeypatch.setattr(mcp._session, "post", lambda url, data, headers, timeout: _HTTP(status=401, body={}))
    with pytest.raises(TickTickMCPError, match="401"):
        mcp.attachments("p", "t")


def test_reply_from_sse_picks_our_id():
    body = 'data: {"jsonrpc":"2.0","id":7,"result":{"a":1}}\n\ndata: {"jsonrpc":"2.0","id":8,"result":{"b":2}}\n\n'
    assert _reply_from_sse(body, 8) == {"jsonrpc": "2.0", "id": 8, "result": {"b": 2}}


# ---------------------------------------------------------------------------
# Full runs
# ---------------------------------------------------------------------------

INVOICE = "Faktura FV/12/2026 od Tauron, kwota 450,00 zł, termin płatności 20.12.2026, konto 12 1020 0000 0000 0000 0000 0000"


class FakeMCP:
    attachments_by_task = {"i": [{"id": "a1", "fileName": "IMG_1.jpg", "fileType": "IMAGE", "downloadable": True}]}
    fail = None
    calls = []

    def __init__(self, token, url=None):
        pass

    def attachments(self, pid, tid):
        FakeMCP.calls.append(("attachments", pid, tid))
        if FakeMCP.fail:
            raise TickTickMCPError(FakeMCP.fail)
        return FakeMCP.attachments_by_task.get(tid, [])

    def download_url(self, pid, tid, aid):
        FakeMCP.calls.append(("url", pid, tid, aid))
        return "https://files.example/a1"


def _claude(responses):
    sent = []

    class Fake:
        def __init__(self, api_key, **kwargs):
            queue = list(responses)

            def create(**kw):
                sent.append(kw)
                return queue.pop(0)
            self.messages = SimpleNamespace(create=create)
    return Fake, sent


def _verdict(*ids):
    return _response({"tasks": [{"task_id": i, "title_ok": True, "description_ok": True, "issues": []} for i in ids]})


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(main_mod, "LOG_DIR", tmp_path)
    monkeypatch.setattr(main_mod, "STATE_PATH", tmp_path / "triage_state.json")
    monkeypatch.setattr(main_mod, "load_triage_rules", lambda: RULES)
    monkeypatch.setattr(main_mod, "_now", lambda: NOW)
    monkeypatch.setattr(main_mod, "TickTickClient", OneTaskTickTick)
    monkeypatch.setattr(main_mod, "TickTickMCP", FakeMCP)
    monkeypatch.setattr(images, "download", lambda url: _png(800, 600))
    monkeypatch.setenv("TICKTICK_ACCESS_TOKEN", "x")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    monkeypatch.delenv("READ_IMAGES", raising=False)
    monkeypatch.delenv("OUTLOOK_ICS_URL", raising=False)
    FakeMCP.calls, FakeMCP.fail = [], None
    OneTaskTickTick.tasks = [{"id": "i", "projectId": "inbox123", "title": "zapłacić", "content": "", "priority": 0,
                              "tags": [], "etag": "e1", "createdTime": "2026-12-14T07:00:00+0100"}]
    return tmp_path


def test_image_text_is_added_before_the_tidy_up(env, monkeypatch):
    fake, sent = _claude([
        _response({"relevant": True, "text": INVOICE}),
        _response({"tasks": [_proposal("i", "Zapłacić fakturę FV/12/2026 (450,00 zł)", "personal", "high")]}),
        _verdict("i"),
    ])
    monkeypatch.setattr(main_mod.anthropic, "Anthropic", fake)
    main_mod.run()

    image_call = sent[0]["messages"][0]["content"]
    assert image_call[0]["type"] == "image" and image_call[0]["source"]["media_type"] == "image/jpeg"
    assert "Task title: zapłacić" in image_call[-1]["text"]
    assert FakeMCP.calls[0] == ("attachments", "inbox123", "i")   # the real Inbox id

    assert INVOICE in json.dumps(sent[1]["messages"], ensure_ascii=False)
    update = next(c[3] for c in OneTaskTickTick.instance.calls if c[0] == "update")
    assert update["title"] == "📌 Zapłacić fakturę FV/12/2026 (450,00 zł)"   # numbers from the image pass the guard
    assert update["content"].startswith(f"📷 Z obrazu:\n{INVOICE}")
    log = json.loads((env / "changes.jsonl").read_text().splitlines()[-1])
    assert any(n.startswith("image:") for n in log["guard_notes"])


def test_irrelevant_image_adds_nothing(env, monkeypatch):
    fake, sent = _claude([
        _response({"relevant": False, "text": ""}),
        _response({"tasks": [_proposal("i", "Zapłacić", "personal", "high")]}),
        _verdict("i"),
    ])
    monkeypatch.setattr(main_mod.anthropic, "Anthropic", fake)
    main_mod.run()
    update = next(c[3] for c in OneTaskTickTick.instance.calls if c[0] == "update")
    assert "📷" not in update["content"]


def test_task_without_images_costs_one_listing_and_no_claude_call(env, monkeypatch):
    OneTaskTickTick.tasks = [{**OneTaskTickTick.tasks[0], "id": "plain"}]
    fake, sent = _claude([_response({"tasks": [_proposal("plain", "Zapłacić", "personal", "high")]}),
                          _verdict("plain")])
    monkeypatch.setattr(main_mod.anthropic, "Anthropic", fake)
    main_mod.run()
    assert FakeMCP.calls == [("attachments", "inbox123", "plain")]
    assert len(sent) == 2   # proposal + verifier only


def test_images_are_read_once_per_task_version(env, monkeypatch):
    # Claude fails on the tidy-up, so the task stays unprocessed and comes back next run
    failed = SimpleNamespace(stop_reason="max_tokens", content=[])
    first, sent = _claude([_response({"relevant": True, "text": INVOICE}), failed])
    monkeypatch.setattr(main_mod.anthropic, "Anthropic", first)
    main_mod.run()
    second, sent = _claude([failed])   # no image call this time: only the tidy-up
    monkeypatch.setattr(main_mod.anthropic, "Anthropic", second)
    main_mod.run()
    assert len(sent) == 1
    assert [c[0] for c in FakeMCP.calls] == ["attachments", "url"]   # second run: from the cache
    assert INVOICE in json.dumps(sent[-1]["messages"], ensure_ascii=False)


def test_unreadable_attachments_wait_then_go_ahead(env, monkeypatch):
    FakeMCP.fail = "connection refused"
    fake, sent = _claude([_response({"tasks": [_proposal("i", "Zapłacić", "personal", "high")]}), _verdict("i")])
    monkeypatch.setattr(main_mod.anthropic, "Anthropic", fake)
    main_mod.run()
    assert sent == []                                         # waits for the next run
    note = next(c[1] for c in OneTaskTickTick.instance.calls if c[0] == "create")
    assert "attachments of 1 task(s) not read" in note["content"].splitlines()[0]

    monkeypatch.setattr(main_mod, "_now", lambda: NOW + timedelta(minutes=61))
    main_mod.run()
    assert len(sent) == 2                                     # after an hour: tidied without the image


def test_meetings_and_switch_off_skip_attachments(env, monkeypatch):
    OneTaskTickTick.tasks = [{**OneTaskTickTick.tasks[0], "content": "https://teams.microsoft.com/l/meetup-join/1"}]
    fake, _ = _claude([_response({"tasks": [_proposal("i", "Spotkanie", "meetings", "high")]}), _verdict("i")])
    monkeypatch.setattr(main_mod.anthropic, "Anthropic", fake)
    main_mod.run()
    assert FakeMCP.calls == []

    OneTaskTickTick.tasks = [{**OneTaskTickTick.tasks[0], "content": "", "id": "j"}]
    monkeypatch.setenv("READ_IMAGES", "off")
    fake, _ = _claude([_response({"tasks": [_proposal("j", "Zapłacić", "personal", "high")]}), _verdict("j")])
    monkeypatch.setattr(main_mod.anthropic, "Anthropic", fake)
    main_mod.run()
    assert FakeMCP.calls == []
