"""Inbox triage: decide which list an Inbox task belongs to, and build the report note.

Order of decisions for a task in Inbox:
  1. Meeting signal (meetings list rule or a Teams/Zoom/... link) -> meetings list.
  2. keyword_rules from config/triage_rules.local.yaml, if they point to exactly one list.
  3. Claude's choice, only when it is confident (and, if keywords matched several
     lists, only when Claude picked one of them).
  4. Otherwise the task stays in Inbox and gets a comment with Claude's question.
     You answer with a comment ("praca", "work", "prywatne") or a tag (#work), and a
     later run files and schedules it (see answer_from_tags / answer_from_comments).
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
QUIET = timedelta(minutes=2)   # an Inbox task is picked up once it hasn't changed for this long
MIN_AGE = QUIET
EXAMPLES_PER_LIST = 8
REPORT_DAYS = 7
DEFAULT_REPORT_TITLE = "🤖 Inbox triage"
QUESTION_PREFIX = "❓ Left in Inbox"
AGENT_PREFIXES = ("🤖", "❓", "🗓", "🏃", "⚠️")   # comments the agent wrote, never read as answers
WAITING_WARN = timedelta(days=2)

# Words that answer "which list?" (matched as whole words, case and diacritics ignored).
# The list key itself always counts. Extend per list with `answer_words:` in the rules file.
DEFAULT_ANSWER_WORDS = {
    "work": ["work", "job", "praca", "pracy", "w pracy", "służbowe", "służbowo"],
    "projects": ["project", "projects", "projekt", "projekty", "projektowe"],
    "personal": ["personal", "private", "prywatne", "prywatnie", "prywatny", "prywatna", "dom"],
    "meetings": ["meeting", "spotkanie"],
}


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


def parse_time(value: str | None) -> datetime | None:
    """TickTick timestamps, with or without milliseconds ("2026-12-14T08:00:00.000+0000")."""
    for fmt in ("%Y-%m-%dT%H:%M:%S.%f%z", "%Y-%m-%dT%H:%M:%S%z"):
        try:
            return datetime.strptime(value or "", fmt)
        except ValueError:
            continue
    return None


def last_change(task: dict) -> datetime | None:
    """When the task was last edited (or created), if TickTick says so."""
    times = [t for t in (parse_time(task.get("modifiedTime")), parse_time(task.get("createdTime"))) if t]
    return max(times) if times else None


def old_enough(task: dict, now: datetime | None = None, min_age: timedelta = MIN_AGE) -> bool:
    """False for tasks changed less than min_age ago (by default: you may still be typing).

    True when TickTick gives no time; main.py then waits using its own first-seen record.
    """
    changed = last_change(task)
    if changed is None:
        return True
    return (now or datetime.now(timezone.utc)) - changed >= min_age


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


def stayed_comment(question: str, rules: dict | None = None) -> str:
    text = f"{QUESTION_PREFIX}: {question}"
    keys = [k for k in (rules or {}).get("lists", {}) if k != "meetings"]
    if keys:
        text += f"\nReply with a comment or add a tag ({', '.join(keys)}) and I'll file it."
    return text


# ---------------------------------------------------------------------------
# Answers to "which list?" questions
# ---------------------------------------------------------------------------

def answer_words(rules: dict) -> dict[str, list[str]]:
    lists = rules.get("lists", {})
    extra = rules.get("answer_words") or {}
    return {key: [key] + DEFAULT_ANSWER_WORDS.get(key, []) + list(extra.get(key) or []) for key in lists}


def _whole_word_matches(text: str, words: dict[str, list[str]]) -> dict[str, str]:
    folded = fold(text)
    found = {}
    for key, ws in words.items():
        for w in ws:
            if re.search(r"(?<!\w)" + re.escape(fold(w)) + r"(?!\w)", folded):
                found[key] = w
                break
    return found


def answer_from_tags(tags: list[str] | None, rules: dict) -> tuple[str, str] | None:
    """(list key, tag) when exactly one list is named by a tag such as #work or #praca."""
    words = answer_words(rules)
    hits = {}
    for tag in tags or []:
        folded = fold(tag).lstrip("#")
        for key, ws in words.items():
            if folded in {fold(w) for w in ws}:
                hits[key] = tag
    return next(iter(hits.items())) if len(hits) == 1 else None


def _comment_text(comment: dict) -> str:
    return (comment.get("title") or comment.get("content") or "").strip()


def has_question(comments: list[dict]) -> bool:
    return any(_comment_text(c).startswith(QUESTION_PREFIX) for c in comments or [])


def answer_from_comments(comments: list[dict], rules: dict) -> tuple[str, str] | None:
    """(list key, your words) from your newest reply after the agent's question.

    Only replies that name exactly one list count; agent comments are ignored.
    """
    ordered = sorted(comments or [], key=lambda c: c.get("createdTime") or "")   # stable if times are missing
    last_q = max((i for i, c in enumerate(ordered) if _comment_text(c).startswith(QUESTION_PREFIX)), default=-1)
    replies = [_comment_text(c) for c in ordered[last_q + 1:]]
    replies = [r for r in replies if r and not r.startswith(AGENT_PREFIXES)]
    words = answer_words(rules)
    for text in reversed(replies):
        found = _whole_word_matches(text, words)
        if len(found) == 1:
            key = next(iter(found))
            return key, text[:60]
    return None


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


def render_report(entries: list[dict], now: datetime, waiting: dict | None = None,
                  stuck: list[str] | None = None, answer_keys: list[str] | None = None,
                  problem: str | None = None) -> str:
    """Note content the scheduled planner reads (newest first, last REPORT_DAYS days).

    The first line doubles as a health check: the note is refreshed at least hourly,
    so an old time there means the agent has stopped running.
    """
    day_ago = now - timedelta(days=1)
    recent = [e for e in entries if datetime.fromisoformat(e["ts"]) >= day_ago]
    filed = [e for e in recent if e["to"]]
    waiting_tasks = waiting or {}
    left = [e for e in recent if not e["to"]]
    counts: dict[str, int] = {}
    for e in filed:
        counts[e["to"]] = counts.get(e["to"], 0) + 1
    summary = ", ".join(f"{n} → {name}" for name, n in counts.items()) or "nothing filed"
    lines = [
        (f"⚠️ Agent last ran with errors: {now.strftime('%Y-%m-%d %H:%M')} ({problem})" if problem else
         f"✅ Agent last ran OK: {now.strftime('%Y-%m-%d %H:%M')} (refreshed at least hourly)"),
        f"Last 24 h: {len(filed)} filed ({summary}); {len(left)} left in Inbox.",
    ]
    if stuck:
        lines.append(f"⚠️ Not processed for over 1 h (see logs/agent.log): {', '.join(stuck)}")
    if waiting_tasks:
        hint = f" — reply with a comment or a tag: {', '.join(answer_keys)}" if answer_keys else ""
        lines += ["", f"❓ Waiting for your answer{hint}"]
        for w in sorted(waiting_tasks.values(), key=lambda w: w.get("asked", "")):
            asked = datetime.fromisoformat(w["asked"])
            line = f"- {w.get('title', '?')} · since {asked.strftime('%a %d.%m')}"
            if now - asked >= WAITING_WARN:
                line += " ⚠️ over 2 days"
            lines.append(line)
    lines.append("")
    for e in sorted(entries, key=lambda e: e["ts"], reverse=True):
        when = datetime.fromisoformat(e["ts"]).strftime("%a %d.%m %H:%M")
        where = f"→ {e['to']}" if e["to"] else "❓ left in Inbox"
        line = f"- {when} · {e['title']} {where} ({e['reason']})"
        if e.get("scheduled"):
            line += f" · 🗓 {e['scheduled']}"
        lines.append(line)
    return "\n".join(lines)
