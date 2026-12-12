import time
import logging
import requests

logger = logging.getLogger(__name__)

BASE_URL = "https://api.ticktick.com/open/v1"
RATE_LIMIT_DELAY = 0.2  # seconds between update calls
MAX_RETRIES = 3

# Time fields the agent never changes. Every update sends them back exactly as
# they are in TickTick, so an update can never move, resize or reschedule a task.
SCHEDULE_FIELDS = ("startDate", "dueDate", "isAllDay", "timeZone", "reminders", "repeatFlag")


def build_update_payload(current: dict, title: str, content: str, priority: int, tags: list[str]) -> dict:
    payload = {"title": title, "content": content, "priority": priority, "tags": tags}
    for field in SCHEDULE_FIELDS:
        if field in current:
            payload[field] = current[field]
    return payload


def task_version(task: dict):
    """A value that changes whenever the task is edited: etag if TickTick returns one, else modifiedTime."""
    return task.get("etag") or task.get("modifiedTime")


def schedule_changes(before: dict, after: dict) -> list[str]:
    """Names of time fields that differ between two versions of a task (fields missing on either side are skipped)."""
    return [f for f in SCHEDULE_FIELDS if f in before and f in after and before[f] != after[f]]


class TickTickAuthError(RuntimeError):
    """The token was refused. Never swallowed: every later call would fail the same way."""


class TickTickClient:
    def __init__(self, access_token: str):
        self._session = requests.Session()
        self._session.headers.update({"Authorization": f"Bearer {access_token}"})
        logger.info("TickTick client initialized.")

    def _request(self, method: str, path: str, **kwargs) -> dict:
        url = f"{BASE_URL}{path}"
        for attempt in range(MAX_RETRIES):
            resp = self._session.request(method, url, timeout=15, **kwargs)
            if resp.status_code == 401:
                raise TickTickAuthError(
                    "TickTick access token is invalid or expired. Create a new personal API token "
                    "(TickTick web > Settings > Account > API Token) and update TICKTICK_ACCESS_TOKEN in .env."
                )
            if resp.status_code == 429:
                wait = 2 ** attempt
                logger.warning("Rate limited (429). Waiting %ss before retry.", wait)
                time.sleep(wait)
                continue
            resp.raise_for_status()
            return resp.json() if resp.content else {}
        raise RuntimeError(f"Request to {path} failed after {MAX_RETRIES} retries.")

    def get_projects(self) -> list[dict]:
        return self._request("GET", "/project")

    def get_project_data(self, project_id: str) -> dict:
        return self._request("GET", f"/project/{project_id}/data")

    def get_task(self, project_id: str, task_id: str) -> dict:
        return self._request("GET", f"/project/{project_id}/task/{task_id}")

    def move_tasks(self, moves: list[dict]) -> list[dict]:
        """Move tasks between lists. Each move: {"taskId", "fromProjectId", "toProjectId"}.

        Returns [{"id", "etag"}, ...]. The task keeps its dates, times and duration.
        """
        time.sleep(RATE_LIMIT_DELAY)
        return self._request("POST", "/task/move", json=moves)

    def get_comments(self, project_id: str, task_id: str) -> list[dict]:
        return self._request("GET", f"/project/{project_id}/task/{task_id}/comments") or []

    def add_comment(self, project_id: str, task_id: str, text: str) -> dict:
        time.sleep(RATE_LIMIT_DELAY)
        return self._request("POST", f"/project/{project_id}/task/{task_id}/comment", json={"title": text})

    def complete_task(self, project_id: str, task_id: str) -> dict:
        time.sleep(RATE_LIMIT_DELAY)
        return self._request("POST", f"/project/{project_id}/task/{task_id}/complete")

    def create_task(self, payload: dict) -> dict:
        time.sleep(RATE_LIMIT_DELAY)
        return self._request("POST", "/task", json=payload)

    def update_task(self, task_id: str, project_id: str, payload: dict) -> dict:
        time.sleep(RATE_LIMIT_DELAY)
        return self._request("POST", f"/task/{task_id}", json={**payload, "id": task_id, "projectId": project_id})

    def fetch_allowed_tasks(self, allowed_project_ids: list[str]) -> list[dict]:
        """Fetch all tasks from allowed projects, returning only incomplete ones (status != 2).

        A list that can't be read is logged and skipped; a refused token, or no list
        readable at all, raises (so the run counts as failed instead of "nothing to do").
        """
        tasks = []
        failures = 0
        for pid in allowed_project_ids:
            try:
                data = self.get_project_data(pid)
                project_tasks = data.get("tasks", [])
                for task in project_tasks:
                    # The Inbox is configured as "inbox" but tasks carry the real id
                    # ("inbox<number>"); keep it for moves and comments.
                    task["realProjectId"] = task.get("projectId") or pid
                    task["projectId"] = pid
                    if task.get("status") != 2:
                        tasks.append(task)
            except TickTickAuthError:
                raise
            except Exception as exc:
                failures += 1
                logger.error("Failed to fetch tasks for project %s: %s", pid, exc)
        if allowed_project_ids and failures == len(allowed_project_ids):
            raise RuntimeError(f"Could not read any of the {failures} TickTick lists.")
        return tasks
