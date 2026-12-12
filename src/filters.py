import re

import emoji as emoji_lib

COMPLETED_STATUS = 2

# A description with an online-meeting link marks a meeting, whatever list it is in.
MEETING_LINK_RE = re.compile(
    r"teams\.microsoft\.com|teams\.live\.com|zoom\.us|meet\.google\.com|webex\.com",
    re.IGNORECASE,
)


def is_meeting(task: dict, meeting_project_ids: set) -> bool:
    """True for tasks in a meetings list, or whose description has a meeting link."""
    if task.get("projectId") in meeting_project_ids:
        return True
    return bool(MEETING_LINK_RE.search(task.get("content") or ""))


def is_completed(task: dict) -> bool:
    return task.get("status") == COMPLETED_STATUS


def has_emoji_prefix(title: str) -> bool:
    """Return True if the title starts with an emoji (after stripping leading whitespace)."""
    stripped = title.lstrip()
    if not stripped:
        return False
    # emoji_list matches whole sequences (ZWJ, flags, variation selectors); the first must start at 0
    matches = emoji_lib.emoji_list(stripped[:16])
    return bool(matches) and matches[0]["match_start"] == 0


def is_in_allowed_project(task: dict, allowed_project_ids: set[str]) -> bool:
    return task.get("projectId") in allowed_project_ids


def filter_tasks(tasks: list[dict], allowed_project_ids: set[str]) -> list[dict]:
    """Apply all three filters and return only tasks the agent should process."""
    result = []
    for task in tasks:
        if is_completed(task):
            continue
        if not is_in_allowed_project(task, allowed_project_ids):
            continue
        if has_emoji_prefix(task.get("title", "")):
            continue
        result.append(task)
    return result
