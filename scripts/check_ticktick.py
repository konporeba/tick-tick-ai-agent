"""
Read-only check of the TickTick connection. Writes nothing to TickTick.

Run on the Raspberry Pi after setting TICKTICK_ACCESS_TOKEN in .env:
    python -m scripts.check_ticktick

It checks that the token works, that the lists in config/allowed_projects.yaml
exist, which fields TickTick returns for tasks (etag / modifiedTime are needed to
detect your edits during a run), that the comments endpoint answers, and that
TickTick's MCP server (used to read images attached to tasks) accepts the token.
"""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from src.config import get_env, load_allowed_projects
from src.ticktick_client import TickTickClient
from src.ticktick_mcp import TickTickMCP

FIELDS_OF_INTEREST = ("etag", "modifiedTime", "startDate", "dueDate", "isAllDay", "timeZone", "kind", "items")


def check_attachments(token: str, tasks: list[dict]) -> None:
    """Images attached to tasks are read through TickTick's MCP server."""
    mcp = TickTickMCP(token, os.environ.get("TICKTICK_MCP_URL"))
    try:
        tools = mcp.list_tools()
    except Exception as exc:
        print(f"✗ TickTick MCP server ({mcp.url}) not usable: {exc}")
        print("  Images attached to tasks won't be read. Set TICKTICK_MCP_URL if the address changed,")
        print("  or READ_IMAGES=false in .env to stop trying.")
        return
    missing = {"get_task_attachments", "get_task_attachment_download_url"} - set(tools)
    if missing:
        print(f"✗ TickTick MCP server answers but lacks {sorted(missing)}: images won't be read.")
        return
    print(f"✓ TickTick MCP server works ({len(tools)} tools), attachments can be listed.")
    with_images = 0
    for t in tasks[:20]:
        atts = mcp.attachments(t.get("projectId") or "inbox", t["id"])
        if atts:
            with_images += 1
            a = atts[0]
            print(f"  '{t.get('title', '')}': {len(atts)} attachment(s), e.g. {a.get('fileName')} "
                  f"({a.get('fileType')}, downloadable: {a.get('downloadable')})")
            if a.get("downloadable"):
                try:
                    mcp.download_url(t.get("projectId") or "inbox", t["id"], a["id"])
                    print("  ✓ Download URL received.")
                except Exception as exc:
                    print(f"  ✗ No download URL: {exc} (TickTick Premium is needed; there is a daily limit)")
            break
    if not with_images:
        print("  (Attach a photo to an Inbox task and re-run to check downloading.)")


def main() -> None:
    tt = TickTickClient(access_token=get_env("TICKTICK_ACCESS_TOKEN"))

    projects = {p["id"]: p["name"] for p in tt.get_projects()}
    print(f"✓ Token works: {len(projects)} lists visible.")
    for p in load_allowed_projects():
        if p["id"] == "inbox" or p["id"] in projects:
            print(f"  ✓ {p['name']} ({p['id']})")
        else:
            print(f"  ✗ {p['name']} ({p['id']}) not found — check config/allowed_projects.yaml")

    inbox = tt.get_project_data("inbox")
    tasks = [t for t in inbox.get("tasks", []) if t.get("status") != 2]
    print(f"✓ Inbox readable: {len(tasks)} open tasks.")
    if not tasks:
        print("  (Add any task to Inbox and re-run to check task fields and comments.)")
        return
    if "attachments" in tasks[0]:
        print("  Note: tasks carry an 'attachments' field in the Open API too.")

    sample = tasks[0]
    # Moving a task out of Inbox may need the real inbox id ("inbox<number>"), not the alias "inbox".
    print(f"  Inbox tasks report projectId: {sample.get('projectId')!r}")
    full =tt.get_task(sample.get("projectId") or "inbox", sample["id"])
    for label, task in (("project data", sample), ("single task", full)):
        present = [f for f in FIELDS_OF_INTEREST if f in task]
        print(f"  Fields in {label}: {', '.join(present) or 'none of interest'}")
    if not any(k in sample and k in full for k in ("etag", "modifiedTime")):
        print("  ⚠ Neither etag nor modifiedTime is returned by both calls: edit detection mid-run won't work.")

    comments = tt.get_comments(full.get("projectId") or "inbox", sample["id"])
    print(f"✓ Comments endpoint works: {len(comments)} comment(s) on '{sample.get('title', '')}'.")
    if comments:
        # Answers to the agent's questions are read from "title" (or "content") and ordered by "createdTime"
        fields = sorted(comments[0])
        print(f"  Comment fields: {', '.join(fields)}")
        if not ({"title", "content"} & set(fields)):
            print("  ⚠ No 'title' or 'content' field: replies to the agent's questions can't be read.")
        if "createdTime" not in fields:
            print("  ⚠ No 'createdTime' field: replies are read in the order TickTick returns them.")
    else:
        print("  (Add a comment to that task and re-run to see the comment fields.)")

    check_attachments(get_env("TICKTICK_ACCESS_TOKEN"), tasks)


if __name__ == "__main__":
    main()
