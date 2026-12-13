"""Minimal client for TickTick's MCP server, used only for task attachments.

TickTick's Open API (ticktick_client.py) has no attachment endpoints; its MCP server
does (get_task_attachments, get_task_attachment_download_url). It accepts the same
personal API token. This speaks just enough of the MCP "streamable HTTP" protocol
(JSON-RPC over POST, replies as JSON or as server-sent events) to call two tools.

Download URLs need TickTick Premium and have a daily limit.
"""
from __future__ import annotations

import json
import logging

import requests

logger = logging.getLogger(__name__)

DEFAULT_URL = "https://mcp.ticktick.com"
PROTOCOL_VERSION = "2025-06-18"


class TickTickMCPError(RuntimeError):
    pass


class TickTickMCP:
    def __init__(self, access_token: str, url: str | None = None):
        self.url = url or DEFAULT_URL
        self._session = requests.Session()
        self._session.headers.update({
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        })
        self._session_id: str | None = None
        self._next_id = 0

    # -- protocol ------------------------------------------------------------

    def _post(self, payload: dict) -> dict | None:
        headers = {"MCP-Protocol-Version": PROTOCOL_VERSION}
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
        resp = self._session.post(self.url, data=json.dumps(payload), headers=headers, timeout=30)
        if resp.status_code == 401:
            raise TickTickMCPError("TickTick MCP server refused the token (401).")
        resp.raise_for_status()
        self._session_id = resp.headers.get("Mcp-Session-Id", self._session_id)
        if "id" not in payload:   # a notification: no reply expected
            return None
        if "text/event-stream" in resp.headers.get("Content-Type", ""):
            return _reply_from_sse(resp.text, payload["id"])
        return resp.json() if resp.content else None

    def _request(self, method: str, params: dict) -> dict:
        self._next_id += 1
        reply = self._post({"jsonrpc": "2.0", "id": self._next_id, "method": method, "params": params})
        if not reply:
            raise TickTickMCPError(f"No reply to {method}.")
        if "error" in reply:
            raise TickTickMCPError(f"{method} failed: {reply['error'].get('message', reply['error'])}")
        return reply.get("result") or {}

    def _ensure_initialized(self) -> None:
        if self._next_id:
            return
        self._request("initialize", {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": "tick-tick-ai-agent", "version": "1"},
        })
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def call(self, tool: str, arguments: dict):
        self._ensure_initialized()
        result = self._request("tools/call", {"name": tool, "arguments": arguments})
        if result.get("isError"):
            text = " ".join(c.get("text", "") for c in result.get("content", []) if c.get("type") == "text")
            raise TickTickMCPError(f"{tool}: {text or 'error'}")
        if "structuredContent" in result:
            return result["structuredContent"]
        text = next((c.get("text") for c in result.get("content", []) if c.get("type") == "text"), None)
        try:
            return json.loads(text) if text else None
        except json.JSONDecodeError:
            return text

    def list_tools(self) -> list[str]:
        self._ensure_initialized()
        return [t["name"] for t in self._request("tools/list", {}).get("tools", [])]

    # -- attachments ---------------------------------------------------------

    def attachments(self, project_id: str, task_id: str) -> list[dict]:
        """[{"id", "fileName", "fileType", "size", "downloadable"}, ...]"""
        data = self.call("get_task_attachments", {"project_id": project_id, "task_id": task_id})
        if isinstance(data, dict):
            data = data.get("result", [])
        return data or []

    def download_url(self, project_id: str, task_id: str, attachment_id: str) -> str:
        data = self.call("get_task_attachment_download_url",
                         {"project_id": project_id, "task_id": task_id, "attachment_id": attachment_id})
        url = data.get("url") if isinstance(data, dict) else data
        if not url:
            raise TickTickMCPError("No download URL (TickTick Premium and a daily limit apply).")
        return url


def _reply_from_sse(text: str, request_id: int) -> dict | None:
    """The JSON-RPC reply with our id from a server-sent-events body."""
    for event in text.replace("\r\n", "\n").split("\n\n"):
        data = "\n".join(line[5:].lstrip() for line in event.split("\n") if line.startswith("data:"))
        if not data:
            continue
        try:
            msg = json.loads(data)
        except json.JSONDecodeError:
            continue
        if msg.get("id") == request_id:
            return msg
    return None
