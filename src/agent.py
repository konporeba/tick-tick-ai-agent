"""Claude calls, prompt assembly and the guards on Claude's output.

Flow per batch:
  1. Claude *proposes* fields per task (emoji, title, description, keywords, priority, tags).
  2. `finalize_task` applies the objective rules in code: meetings untouched, empty
     descriptions stay empty, no numbers or links added or dropped, user priority kept.
  3. A second Claude call (the verifier) checks every changed title and description for
     invented or dropped information. Rejected fields fall back to the user's original.
Rewording is allowed; adding facts is not.
"""
from __future__ import annotations

import json
import logging
import re

import anthropic
import emoji as emoji_lib

from .filters import has_emoji_prefix

logger = logging.getLogger(__name__)

MODEL = "claude-haiku-5-5"
EFFORT = "low"
VERIFIER_EFFORT = "medium"     # judging faithfulness benefits from a little more thinking
TOKENS_PER_TASK = 800          # room for adaptive thinking plus the JSON per task
MIN_MAX_TOKENS = 4000

VALID_PRIORITIES = (0, 1, 3, 5)
DESCRIPTION_MODES = ("unchanged", "cleaned", "checklist")
MAX_TITLE_CHARS = 60
MAX_KEYWORDS = 5
DEFAULT_EMOJI = "📌"
TRIAGE_TARGETS = ("work", "projects", "personal", "meetings", "inbox")
TRIAGE_FIELDS = ("target_list", "list_confidence", "list_reason", "question", "duration_minutes", "sport")
DURATION_CHOICES = (0, 15, 30, 45, 60, 90, 120, 180)   # 0 = not an Inbox task

_URL_RE = re.compile(r"https?://[^\s)>\]]+")
_WORD_RE = re.compile(r"\w+", re.UNICODE)
_ENUMERATOR_RE = re.compile(r"(^[ \t]*|[\s,;:(])(\d{1,2})[.)](?=\s)", re.MULTILINE)


# ---------------------------------------------------------------------------
# Prompt assembly
# ---------------------------------------------------------------------------

def render_allowed_tags(allowed_tags: dict[str, str]) -> str:
    tag_list = "\n".join(f'  "{t}": {desc}' for t, desc in allowed_tags.items())
    return f"## Allowed Tags\n\nTag name → which tasks belong under it.\n\n```yaml\n{tag_list}\n```"


def build_output_schema(allowed_tags: dict[str, str]) -> dict:
    item = {
        "type": "object",
        "properties": {
            "task_id": {"type": "string"},
            "emoji": {"type": "string"},
            "title": {"type": "string"},
            "description_mode": {"type": "string", "enum": list(DESCRIPTION_MODES)},
            "description_body": {"type": "string"},
            "keywords": {"type": "array", "items": {"type": "string"}},
            "priority": {"type": "integer", "enum": list(VALID_PRIORITIES)},
            "tags": {"type": "array", "items": {"type": "string", "enum": list(allowed_tags)}},
            "reasoning": {"type": "string"},
            "target_list": {"type": "string", "enum": list(TRIAGE_TARGETS)},
            "list_confidence": {"type": "string", "enum": ["high", "low"]},
            "list_reason": {"type": "string"},
            "question": {"type": "string"},
            "duration_minutes": {"type": "integer", "enum": list(DURATION_CHOICES)},
            "sport": {"type": "boolean"},
        },
        "required": [
            "task_id", "emoji", "title", "description_mode", "description_body",
            "keywords", "priority", "tags", "reasoning",
            "target_list", "list_confidence", "list_reason", "question", "duration_minutes", "sport",
        ],
        "additionalProperties": False,
    }
    return {
        "type": "object",
        "properties": {"tasks": {"type": "array", "items": item}},
        "required": ["tasks"],
        "additionalProperties": False,
    }


VERIFIER_SCHEMA = {
    "type": "object",
    "properties": {
        "tasks": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "task_id": {"type": "string"},
                    "title_ok": {"type": "boolean"},
                    "description_ok": {"type": "boolean"},
                    "issues": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["task_id", "title_ok", "description_ok", "issues"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["tasks"],
    "additionalProperties": False,
}


def model_view(task: dict) -> dict:
    """The fields Claude sees for one task (project ids stay on our side)."""
    return {
        "task_id": task["task_id"],
        "list": task.get("list", ""),
        "meeting": bool(task.get("meeting", False)),
        "in_inbox": bool(task.get("in_inbox", False)),
        "title": task.get("title", ""),
        "description": task.get("description", ""),
        "priority": task.get("priority", 0),
        "tags": task.get("tags", []),
    }


def _dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False)


def build_messages(
    tasks: list[dict],
    system_prompt: str,
    few_shot: list[dict],
    allowed_tags: dict[str, str],
    triage_text: str | None = None,
    list_examples: dict | None = None,
) -> tuple[list[dict], list[dict]]:
    system_text = system_prompt + "\n\n" + render_allowed_tags(allowed_tags)
    if triage_text:
        system_text += "\n\n" + triage_text
    system = [
        {
            "type": "text",
            "text": system_text,
            "cache_control": {"type": "ephemeral"},
        }
    ]

    messages = []
    for i, pair in enumerate(few_shot):
        messages.append({"role": "user", "content": _dumps({"tasks": [pair["raw"]]})})
        is_last = i == len(few_shot) - 1
        assistant_content = [
            {
                "type": "text",
                "text": _dumps({"tasks": [pair["expected"]]}),
                **({"cache_control": {"type": "ephemeral"}} if is_last else {}),
            }
        ]
        messages.append({"role": "assistant", "content": assistant_content})

    batch = {"tasks": [model_view(t) for t in tasks]}
    if list_examples:
        batch = {"list_examples": list_examples, **batch}
    messages.append({"role": "user", "content": _dumps(batch)})
    return system, messages


# ---------------------------------------------------------------------------
# Objective checks (numbers and links)
# ---------------------------------------------------------------------------

def _strip_list_markers(text: str) -> str:
    """Remove list markers like "1." or "2)", but keep a number that ends a sentence ("step 6. Then ...").

    At the start of a line it is always a marker. Within a line it is one only when it
    is part of a count: 1, 2, 3, ...
    """
    markers: list[re.Match] = []
    run: list[re.Match] = []
    for m in _ENUMERATOR_RE.finditer(text):
        if m.start() == 0 or text[m.start() - 1] == "\n" or "\n" in m.group(1):
            markers.append(m)
        elif int(m.group(2)) == 1:
            markers += run if len(run) > 1 else []
            run = [m]
        elif run and int(m.group(2)) == len(run) + 1:
            run.append(m)
    markers += run if len(run) > 1 else []
    for m in sorted(markers, key=lambda m: m.start(), reverse=True):
        text = text[:m.start(2)] + text[m.end():]
    return text


def _numbers(text: str) -> set[str]:
    """Numbers that carry meaning; list markers like "1." or "2)" are ignored."""
    text = _strip_list_markers(_URL_RE.sub(" ", text))
    return {w for w in _WORD_RE.findall(text.lower()) if any(ch.isdigit() for ch in w)}


def _urls(text: str) -> set[str]:
    return {u.rstrip(".,;:") for u in _URL_RE.findall(text)}


def title_problem(orig_title: str, orig_desc: str, title: str) -> str | None:
    if not title:
        return "empty title"
    if has_emoji_prefix(title):
        return "title text starts with an emoji"
    if len(title) > MAX_TITLE_CHARS:
        return f"title longer than {MAX_TITLE_CHARS} chars"
    added = _numbers(title) - _numbers(f"{orig_title}\n{orig_desc}")
    if added:
        return f"title adds numbers {sorted(added)}"
    return None


def description_problem(orig_desc: str, body: str) -> str | None:
    if not body.strip():
        return "rewrite is empty"
    added_urls = _urls(body) - _urls(orig_desc)
    if added_urls:
        return f"adds links {sorted(added_urls)}"
    dropped_urls = _urls(orig_desc) - _urls(body)
    if dropped_urls:
        return f"drops links {sorted(dropped_urls)}"
    added_numbers = _numbers(body) - _numbers(orig_desc)
    if added_numbers:
        return f"adds numbers {sorted(added_numbers)}"
    dropped_numbers = _numbers(orig_desc) - _numbers(body)
    if dropped_numbers:
        return f"drops numbers {sorted(dropped_numbers)}"
    return None


# ---------------------------------------------------------------------------
# Assembling the final task
# ---------------------------------------------------------------------------

def _coerce_priority(value) -> int:
    """Coerce an invalid priority to the nearest valid one."""
    try:
        v = int(value)
    except (TypeError, ValueError):
        logger.warning("Invalid priority value '%s', defaulting to 1.", value)
        return 1
    if v in VALID_PRIORITIES:
        return v
    nearest = min(VALID_PRIORITIES, key=lambda p: abs(p - v))
    logger.warning("Priority %s is not valid, coercing to %s.", v, nearest)
    return nearest


def _is_single_emoji(text: str) -> bool:
    return bool(text) and emoji_lib.purely_emoji(text) and emoji_lib.emoji_count(text) == 1


def _clean_keywords(keywords) -> list[str]:
    cleaned: list[str] = []
    for kw in keywords or []:
        kw = str(kw).strip().strip("*_•").strip()
        if kw and kw.lower() not in (c.lower() for c in cleaned):
            cleaned.append(kw)
    return cleaned[:MAX_KEYWORDS]


def assemble_description(body: str, keywords: list[str]) -> str:
    body = body.rstrip()
    kw_line = f"*{' • '.join(keywords)}*" if keywords else ""
    if body and kw_line:
        return f"{body}\n---\n{kw_line}"
    return body or kw_line


def _render(result: dict) -> None:
    """(Re)build the final title and description from the result's parts."""
    result["title"] = f"{result['_emoji']} {result['_title_text']}"
    if result["_meeting"]:
        result["description"] = result["_orig_desc"]
    else:
        result["description"] = assemble_description(result["_body"], result["_keywords"])


def finalize_task(item: dict, source: dict, allowed_tags) -> dict:
    """Turn Claude's proposal into the task we write, applying the objective rules.

    The result keeps its parts (`_title_text`, `_body`, ...) so the verifier step can
    revert a single field; `public_result` strips them before the result leaves this module.
    """
    notes: list[str] = []
    meeting = bool(source.get("meeting"))
    orig_title = (source.get("title") or "").strip()
    orig_desc = source.get("description") or ""

    emoji = (item.get("emoji") or "").strip()
    if not _is_single_emoji(emoji):
        notes.append(f"invalid emoji {emoji!r}, used {DEFAULT_EMOJI}")
        emoji = DEFAULT_EMOJI

    # Title
    title_text = (item.get("title") or "").strip()
    if meeting:
        if title_text != orig_title:
            notes.append("meeting: kept original title")
        title_text = orig_title
    else:
        problem = title_problem(orig_title, orig_desc, title_text)
        if problem:
            notes.append(f"kept original title ({problem})")
            title_text = orig_title

    # Description body (meetings keep their description verbatim, see _render)
    mode = item.get("description_mode")
    body = (item.get("description_body") or "").strip()
    if meeting:
        if mode != "unchanged" or body:
            notes.append("meeting: kept original description")
        body = orig_desc
    elif not orig_desc.strip():
        if body:
            notes.append("original description empty: dropped generated text")
        body = ""
    elif mode not in ("cleaned", "checklist"):
        body = orig_desc
    else:
        problem = description_problem(orig_desc, body)
        if problem:
            notes.append(f"kept original description ({problem})")
            body = orig_desc

    # Priority: a user-set priority and meeting priorities are never changed
    orig_priority = source.get("priority") or 0
    if meeting or orig_priority != 0:
        if _coerce_priority(item.get("priority")) != orig_priority:
            notes.append(f"kept priority {orig_priority}")
        priority = orig_priority
    else:
        priority = _coerce_priority(item.get("priority"))

    # Tags: only allowed ones, never drop the user's existing tags
    tags: list[str] = []
    for tag in item.get("tags") or []:
        if tag not in allowed_tags:
            notes.append(f"dropped unknown tag {tag!r}")
        elif tag not in tags:
            tags.append(tag)
    for orig_tag in source.get("tags") or []:
        if orig_tag not in tags:
            tags.append(orig_tag)

    result = {
        "task_id": source["task_id"],
        "project_id": source.get("project_id", ""),
        "priority": priority,
        "tags": tags,
        "reasoning": item.get("reasoning", ""),
        "triage": {f: item.get(f, "") for f in TRIAGE_FIELDS},
        "guard_notes": notes,
        "_meeting": meeting,
        "_emoji": emoji,
        "_title_text": title_text,
        "_orig_title": orig_title,
        "_body": body,
        "_orig_desc": orig_desc,
        "_keywords": _clean_keywords(item.get("keywords")),
    }
    _render(result)
    return result


def needs_verification(result: dict) -> bool:
    if result["_meeting"]:
        return False
    return result["_title_text"] != result["_orig_title"] or result["_body"].strip() != result["_orig_desc"].strip()


def verification_request(result: dict) -> dict:
    body_changed = result["_body"].strip() != result["_orig_desc"].strip()
    return {
        "task_id": result["task_id"],
        "original_title": result["_orig_title"],
        "new_title": result["_title_text"],
        "original_description": result["_orig_desc"],
        "new_description": result["_body"] if body_changed else None,
    }


def apply_verdict(result: dict, verdict: dict) -> None:
    """Revert any field the verifier rejected to the user's original."""
    issues = "; ".join(verdict.get("issues") or []) or "no reason given"
    if not verdict.get("title_ok", False) and result["_title_text"] != result["_orig_title"]:
        result["guard_notes"].append(f"verifier kept original title ({issues})")
        result["_title_text"] = result["_orig_title"]
    if not verdict.get("description_ok", False) and result["_body"].strip() != result["_orig_desc"].strip():
        result["guard_notes"].append(f"verifier kept original description ({issues})")
        result["_body"] = result["_orig_desc"]
    _render(result)


def public_result(result: dict) -> dict:
    return {k: v for k, v in result.items() if not k.startswith("_")}


# ---------------------------------------------------------------------------
# Claude calls
# ---------------------------------------------------------------------------

def _json_reply(response, label: str) -> dict | None:
    if response.stop_reason != "end_turn":
        logger.error("%s stopped with '%s'.", label, response.stop_reason)
        return None
    text = next((b.text for b in response.content if b.type == "text"), None)
    if text is None:
        logger.error("%s response has no text block.", label)
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        logger.error("Could not parse %s response: %s\nRaw: %s", label, exc, text)
        return None


def verify_changes(results: list[dict], verifier_prompt: str, client: anthropic.Anthropic) -> dict | None:
    """Ask Claude whether each changed title/description adds or drops information.

    Returns {task_id: verdict}, or None if the check could not be run.
    """
    requests = [verification_request(r) for r in results]
    response = client.messages.create(
        model=MODEL,
        max_tokens=max(MIN_MAX_TOKENS, len(requests) * TOKENS_PER_TASK),
        system=[{"type": "text", "text": verifier_prompt, "cache_control": {"type": "ephemeral"}}],
        messages=[{"role": "user", "content": _dumps({"tasks": requests})}],
        output_config={
            "effort": VERIFIER_EFFORT,
            "format": {"type": "json_schema", "schema": VERIFIER_SCHEMA},
        },
    )
    data = _json_reply(response, "Verifier")
    if data is None:
        return None
    return {v["task_id"]: v for v in data.get("tasks", []) if isinstance(v, dict) and "task_id" in v}


def call_claude(
    tasks: list[dict],
    system_prompt: str,
    few_shot: list[dict],
    allowed_tags: dict[str, str],
    client: anthropic.Anthropic,
    verifier_prompt: str,
    triage_text: str | None = None,
    list_examples: dict | None = None,
) -> list[dict]:
    """Propose, check and verify a batch of agent inputs; return finalized tasks.

    Tasks missing from a response, or whose changes could not be verified, are left
    out and retried on the next run.
    """
    if not tasks:
        return []

    system, messages = build_messages(tasks, system_prompt, few_shot, allowed_tags, triage_text, list_examples)
    response = client.messages.create(
        model=MODEL,
        max_tokens=max(MIN_MAX_TOKENS, len(tasks) * TOKENS_PER_TASK),
        system=system,
        messages=messages,
        output_config={
            "effort": EFFORT,
            "format": {"type": "json_schema", "schema": build_output_schema(allowed_tags)},
        },
    )
    data = _json_reply(response, "Claude")
    if data is None:
        return []

    source_by_id = {t["task_id"]: t for t in tasks}
    allowed = set(allowed_tags)
    results = []
    for item in data.get("tasks", []):
        tid = item.get("task_id")
        if tid not in source_by_id:
            logger.warning("Response contains unknown task_id '%s', skipping.", tid)
            continue
        results.append(finalize_task(item, source_by_id[tid], allowed))

    to_verify = [r for r in results if needs_verification(r)]
    if to_verify:
        verdicts = verify_changes(to_verify, verifier_prompt, client)
        for r in to_verify:
            verdict = (verdicts or {}).get(r["task_id"])
            if verdict is None:
                logger.warning("Task %s: rewrite could not be verified; will retry next run.", r["task_id"])
                results.remove(r)
            else:
                apply_verdict(r, verdict)

    for r in results:
        for note in r["guard_notes"]:
            logger.info("Guard on task %s: %s", r["task_id"], note)

    missing = set(source_by_id) - {r["task_id"] for r in results}
    if missing:
        logger.warning("Tasks not finalized (will retry next run): %s", missing)
    return [public_result(r) for r in results]
