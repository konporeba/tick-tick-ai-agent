"""Inbox triage: decide which list an Inbox task belongs to, and build the report note.

Order of decisions for a task in Inbox:
  1. Meeting signal (meetings list rule or a Teams/Zoom/... link) -> meetings list.
  2. keyword_rules from config/triage_rules.local.yaml, if they point to exactly one list.
  3. Claude's choice, only when it is confident (and, if keywords matched several
     lists, only when Claude picked one of them).
  4. Otherwise the task stays in Inbox and gets a comment with Claude's question.
Moving never touches dates, times or duration (it is a separate API call).
"""
from __future__ import annotations

import logging
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

logger = logging.getLogger(__name__)

LIST_KEYS = ("work", "projects", "personal", "meetings")
STAY = "inbox"
MIN_AGE = timedelta(minutes=10)
EXAMPLES_PER_LIST = 8
REPORT_DAYS = 7
DEFAULT_REPORT_TITLE = "🤖 Inbox triage"


@dataclass
class Decision:
    target: str | None   # list key, or None to leave the task in Inbox
    reason: str
    source: str          # "meeting", "keyword", "model" or "unsure"


# ---------------------------------------------------------------------------
# Rules
# ---------------------------------------------------------------------------

def fold(text: str) -> str:
    """Lowercase and strip diacritics (Polish ł has no decomposition, so map it)."""
    text = (text or "").lower().replace("ł", "l")
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))


def keyword_matches(text: str, keyword_rules: dict) -> dict[str, str]:
    """{list_key: first matching keyword}. A keyword matches at the start of a word."""
    folded = fold(text)
    found: dict[str, str] = {}
    for key, words in (keyword_rules or {}).items():
        for word in words or []:
            if re.search(r"(?<!\w)" + re.escape(fold(word)), folded):
                found[key] = word
                break
    return found


def decide_target(source: dict, item: dict, rules: dict) -> Decision | None:
    """Where an Inbox task should go. None for tasks that are not in Inbox."""
    if not source.get("in_inbox"):
        return None
    lists = rules.get("lists", {})
    if source.get("meeting") and "meetings" in lists:
        return Decision("meetings", "meeting (online-meeting link or meeting details)", "meeting")

    text = f"{source.get('title', '')}\n{source.get('description', '')}"
    matches = keyword_matches(text, rules.get("keyword_rules", {}))
    matches = {k: w for k, w in matches.items() if k in lists}
    if len(matches) == 1:
        key, word = next(iter(matches.items()))
        return Decision(key, f"mentions '{word}'", "keyword")

    choice = item.get("target_list")
    confident = item.get("list_confidence") == "high"
    if choice in lists and confident and (not matches or choice in matches):
        return Decision(choice, (item.get("list_reason") or "").strip() or "best fit", "model")

    question = (item.get("question") or "").strip() or "Which list should this go to?"
    return Decision(None, question, "unsure")


def old_enough(task: dict, now: datetime | None = None) -> bool:
    """False for tasks created less than MIN_AGE ago (you may still be typing)."""
    created = task.get("createdTime")
    if not created:
        return True
    try:
        created_at = datetime.strptime(created, "%Y-%m-%dT%H:%M:%S%z")
    except ValueError:
        return True
    return (now or datetime.now(timezone.utc)) - created_at >= MIN_AGE


# ---------------------------------------------------------------------------
# Prompt pieces
# ---------------------------------------------------------------------------

def render_rules(rules: dict, list_names: dict[str, str]) -> str:
    """List definitions and boundary rules, appended to the system prompt (stable, cached)."""
    lines = ["## Lists for Inbox triage", ""]
    for key, spec in rules.get("lists", {}).items():
        lines.append(f"- `{key}` ({list_names.get(key, key)}): {spec.get('definition', '').strip()}")
    boundary = rules.get("boundary_rules") or []
    if boundary:
        lines += ["", "Boundary rules:"] + [f"- {b}" for b in boundary]
    return "\n".join(lines)


def list_examples(raw_tasks: list[dict], rules: dict) -> dict[str, list[str]]:
    """Recent task titles per list, as live examples. Notes and completed tasks are skipped."""
    by_project = {spec["project_id"]: key for key, spec in rules.get("lists", {}).items()}
    grouped: dict[str, list[dict]] = {}
    for t in raw_tasks:
        key = by_project.get(t.get("projectId"))
        if key and t.get("kind") != "NOTE" and t.get("status") != 2 and t.get("title"):
            grouped.setdefault(key, []).append(t)
    examples = {}
    for key, tasks in grouped.items():
        tasks.sort(key=lambda t: t.get("modifiedTime") or "", reverse=True)
        examples[key] = [t["title"] for t in tasks[:EXAMPLES_PER_LIST]]
    return examples


# ---------------------------------------------------------------------------
# Comments and report note
# ---------------------------------------------------------------------------

def moved_comment(list_name: str, reason: str, scheduled: str | None = None) -> str:
    text = f"🤖 Moved from Inbox to {list_name}: {reason}"
    if scheduled:
        text += f"\n🗓 Scheduled {scheduled}. Move it if another time suits you better."
    return text


def stayed_comment(question: str) -> str:
    return f"❓ Left in Inbox: {question}"


def report_entry(title: str, decision: Decision, list_name: str | None, now: datetime,
                 scheduled: str | None = None) -> dict:
    return {
        "ts": now.isoformat(timespec="minutes"),
        "title": title,
        "to": list_name,          # None = left in Inbox
        "reason": decision.reason,
        "scheduled": scheduled,   # e.g. "Mon 14.12 08:00–08:45, 45 min (estimate)"
    }


def prune_entries(entries: list[dict], now: datetime) -> list[dict]:
    cutoff = now - timedelta(days=REPORT_DAYS)
    kept = []
    for e in entries:
        try:
            if datetime.fromisoformat(e["ts"]) >= cutoff:
                kept.append(e)
        except (KeyError, ValueError):
            continue
    return kept


def render_report(entries: list[dict], now: datetime) -> str:
    """Note content the scheduled planner reads (newest first, last REPORT_DAYS days)."""
    day_ago = now - timedelta(days=1)
    recent = [e for e in entries if datetime.fromisoformat(e["ts"]) >= day_ago]
    filed = [e for e in recent if e["to"]]
    waiting = [e for e in recent if not e["to"]]
    counts: dict[str, int] = {}
    for e in filed:
        counts[e["to"]] = counts.get(e["to"], 0) + 1
    summary = ", ".join(f"{n} → {name}" for name, n in counts.items()) or "nothing filed"
    lines = [
        f"Updated {now.strftime('%Y-%m-%d %H:%M')}",
        f"Last 24 h: {len(filed)} filed ({summary}); {len(waiting)} left in Inbox.",
        "",
    ]
    for e in sorted(entries, key=lambda e: e["ts"], reverse=True):
        when = datetime.fromisoformat(e["ts"]).strftime("%a %d.%m %H:%M")
        where = f"→ {e['to']}" if e["to"] else "❓ left in Inbox"
        line = f"- {when} · {e['title']} {where} ({e['reason']})"
        if e.get("scheduled"):
            line += f" · 🗓 {e['scheduled']}"
        lines.append(line)
    return "\n".join(lines)
