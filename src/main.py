from __future__ import annotations

import argparse
import fcntl
import json
import logging
import os
import sys
from datetime import datetime, timedelta, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from zoneinfo import ZoneInfo

import anthropic

from .config import (
    get_env,
    load_allowed_projects,
    load_image_prompt,
    load_allowed_tags,
    load_few_shot_examples,
    load_system_prompt,
    load_triage_prompt,
    load_triage_rules,
    load_verifier_prompt,
    read_images_enabled,
)
from .filters import filter_tasks, has_emoji_prefix, is_meeting
from .ticktick_client import (TickTickAuthError, TickTickClient, build_update_payload, schedule_changes,
                              task_version)
from .agent import call_claude
from . import calendar_busy, emails, health, images, scheduler, triage
from .ticktick_mcp import TickTickMCP

BATCH_SIZE = 10
INBOX_ID = "inbox"
LOG_DIR = Path(__file__).parent.parent / "logs"
LOG_DIR.mkdir(exist_ok=True)
STATE_PATH = LOG_DIR / "triage_state.json"
NOTE_REFRESH = timedelta(minutes=55)   # the report note is rewritten at least this often (health line)
STUCK_AFTER = timedelta(hours=1)       # an Inbox task still unprocessed after this is reported
COMMENTS_EVERY = timedelta(minutes=10)  # how often replies to questions are fetched (tags: every run)
IMAGE_RETRY_FOR = timedelta(hours=1)    # a task whose images can't be read waits this long, then goes ahead

_handlers: list[logging.Handler] = [
    RotatingFileHandler(LOG_DIR / "agent.log", maxBytes=1_000_000, backupCount=5, encoding="utf-8"),
]
if sys.stdout.isatty():   # print when run by hand; under cron, agent.log is enough
    _handlers.append(logging.StreamHandler(sys.stdout))
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=_handlers,
)
logger = logging.getLogger(__name__)


def _log_change(original: dict, result: dict, dry_run: bool) -> None:
    """Append before/after of one task to logs/changes.jsonl (for review and undo)."""
    entry = {
        "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "dry_run": dry_run,
        "task_id": result["task_id"],
        "project_id": result["project_id"],
        "before": {k: original.get(k) for k in ("title", "content", "priority", "tags")},
        "after": {"title": result["title"], "content": result["description"],
                  "priority": result["priority"], "tags": result["tags"]},
        "reasoning": result.get("reasoning", ""),
        "guard_notes": result.get("guard_notes", []),
        "triage": result.get("triage_outcome"),
        "schedule_before": result.get("schedule_before"),   # to undo a scheduled time by hand
    }
    with open(LOG_DIR / "changes.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def chunk(lst: list, size: int) -> list[list]:
    return [lst[i : i + size] for i in range(0, len(lst), size)]


def _task_to_agent_input(task: dict, project_names: dict, meeting_project_ids: set, triage_on: bool) -> dict:
    project_id = task.get("projectId", "")
    meeting = is_meeting(task, meeting_project_ids)
    title, description = task.get("title", ""), task.get("content", "") or ""
    # Emails forwarded to TickTick: signatures, disclaimers and the old thread are cut in code
    # first, so Claude (and the guards) work from the cleaned text. Meetings are never cleaned.
    cleaned = emails.clean(task) if project_id == INBOX_ID and not meeting else None
    if cleaned:
        title, description = cleaned
    return {
        "task_id": task.get("id", ""),
        "project_id": project_id,
        "list": project_names.get(project_id, ""),
        "meeting": meeting,
        "in_inbox": triage_on and project_id == INBOX_ID,
        "title": title,
        "description": description,
        "priority": task.get("priority", 0) or 0,
        "tags": task.get("tags", []) or [],
        "email_cleaned": bool(cleaned),
    }


def _image_texts(workload: list[dict], state: dict, now: datetime, meeting_project_ids: set,
                 claude, problems: list[str]) -> tuple[dict[str, str], list[dict]]:
    """Text read from images attached to new tasks: ({task_id: text}, tasks to leave for a later run).

    Each version of a task is read once (cached in state["images"]). When reading fails,
    the task waits for the next run, for up to IMAGE_RETRY_FOR; then it goes ahead without.
    """
    cache_before = state.get("images", {})
    cache, texts, deferred = {}, {}, []
    mcp = None
    prompt = None
    failures = 0
    for t in workload:
        tid = t.get("id")
        if not tid or is_meeting(t, meeting_project_ids):
            continue
        version = task_version(t) or t.get("title", "")
        entry = dict(cache_before.get(tid) or {})
        if entry.get("version") != version:
            entry = {"version": version, "first_failure": entry.get("first_failure")}
        if "text" not in entry:
            try:
                if mcp is None:
                    mcp = TickTickMCP(get_env("TICKTICK_ACCESS_TOKEN"), os.environ.get("TICKTICK_MCP_URL"))
                    prompt = load_image_prompt()
                pid = t.get("realProjectId") or t.get("projectId")
                entry["text"] = images.read_task_images(mcp, claude, prompt, t, pid)
                entry.pop("first_failure", None)
            except Exception as exc:
                failures += 1
                first = entry.get("first_failure") or now.isoformat(timespec="seconds")
                entry["first_failure"] = first
                if now - datetime.fromisoformat(first) < IMAGE_RETRY_FOR:
                    logger.warning("Task %s: attachments not read (%s); trying again next run.", tid, exc)
                    deferred.append(t)
                else:
                    logger.error("Task %s: attachments still not read after %s (%s); going ahead without.",
                                 tid, IMAGE_RETRY_FOR, exc)
        if entry.get("text"):
            texts[tid] = entry["text"]
        cache[tid] = entry
    state["images"] = cache
    if failures:
        problems.append(f"attachments of {failures} task(s) not read")
    return texts, deferred


def _settled(workload: list[dict], state: dict, now: datetime, dry_run: bool) -> list[dict]:
    """Inbox tasks still being typed: changed less than triage.QUIET ago.

    TickTick's modifiedTime/createdTime are used when present. Without them, the agent
    remembers when it first saw each version (etag) of a task and waits from then on.
    """
    seen_before = state.get("seen", {})
    seen = {}
    waiting = []
    for t in workload:
        if t.get("projectId") != INBOX_ID:
            continue
        if triage.last_change(t) is not None:
            if not triage.old_enough(t, now):
                waiting.append(t)
            continue
        if dry_run:
            continue   # a dry run can't remember anything between runs
        version = task_version(t) or t.get("title", "")
        prev = seen_before.get(t["id"])
        since = prev["since"] if prev and prev.get("version") == version else now.isoformat(timespec="seconds")
        seen[t["id"]] = {"version": version, "since": since}
        if now - datetime.fromisoformat(since) < triage.QUIET:
            waiting.append(t)
    state["seen"] = seen
    return waiting


# ---------------------------------------------------------------------------
# Inbox triage
# ---------------------------------------------------------------------------

def _list_names(rules: dict, project_names: dict) -> dict[str, str]:
    return {key: project_names.get(spec["project_id"], key) for key, spec in rules.get("lists", {}).items()}


def _plan_slot(result: dict, source: dict, original: dict, decision, rules: dict,
               busy: list, now: datetime) -> scheduler.Slot | None:
    """A time slot for an Inbox task being filed, or None (no target, a meeting, already timed, no room)."""
    cfg = scheduler.config(rules)
    if not decision or not decision.target or source.get("meeting") or cfg.get("enabled") is False:
        return None
    proposal = result.get("triage") or {}
    slot = scheduler.plan(original, decision.target, proposal.get("duration_minutes"), busy, now, cfg,
                          sport=proposal.get("sport") is True)
    if proposal.get("sport") is True:
        result["unscheduled_note"] = "🏃 Workout: not scheduled, set the time yourself."
        return None
    if slot is None and scheduler.needs_time(original, now, ZoneInfo(cfg["timezone"]))[0] \
            and decision.target in scheduler.WINDOW_KIND:
        result.setdefault("guard_notes", []).append("no free slot found; date left as it was")
    return slot


def _apply_triage(tt, result: dict, decision, slot, api_pid: str, rules: dict,
                  list_names: dict, dry_run: bool, now: datetime) -> dict:
    """Move an Inbox task (or leave it with a question) and comment on it. Returns a report entry."""
    tid = result["task_id"]
    name = list_names.get(decision.target) if decision.target else None
    when = scheduler.describe(slot) if slot else None
    result["triage_outcome"] = {"to": decision.target, "reason": decision.reason,
                                "source": decision.source, "scheduled": when}

    if dry_run:
        logger.info("[dry run] triage %s: %s (%s, %s)%s", tid, name or "stays in Inbox", decision.source,
                    decision.reason, f", scheduled {when}" if when else "")
    elif decision.target:
        to_pid = rules["lists"][decision.target]["project_id"]
        tt.move_tasks([{"taskId": tid, "fromProjectId": api_pid, "toProjectId": to_pid}])
        comment = triage.moved_comment(name, decision.reason, when)
        if result.get("unscheduled_note"):
            comment += "\n" + result["unscheduled_note"]
        tt.add_comment(to_pid, tid, comment)
        logger.info("Triage: moved %s to %s (%s: %s)%s", tid, name, decision.source, decision.reason,
                    f", scheduled {when}" if when else "")
    else:
        tt.add_comment(api_pid, tid, triage.stayed_comment(decision.reason, rules))
        logger.info("Triage: left %s in Inbox (%s)", tid, decision.reason)
    return triage.report_entry(result["title"], decision, name, now, when)


def _load_state() -> dict:
    try:
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def _save_state(state: dict) -> None:
    STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def _update_report_note(tt, rules: dict, state: dict, new_entries: list[dict], dry_run: bool, now: datetime,
                        stuck: list[str] | None = None, problem: str | None = None) -> None:
    """Keep one TickTick note with recent triage moves and the agent's health; the planner reads it.

    Rewritten when something was filed, when there is a problem to show, and at least every
    NOTE_REFRESH otherwise, so an old "last ran" time in the note means the agent stopped.
    """
    entries = triage.prune_entries(state.get("entries", []) + new_entries, now)
    state["entries"] = entries
    last = state.get("note_updated")
    due = not last or now - datetime.fromisoformat(last) >= NOTE_REFRESH
    if not (new_entries or stuck or problem or due):
        return
    keys = [k for k in rules.get("lists", {}) if k != "meetings"]
    content = triage.render_report(entries, now, state.get("waiting"), stuck, keys, problem)
    report = rules.get("report") or {}
    title = report.get("title", triage.DEFAULT_REPORT_TITLE)
    note_pid = report.get("project_id") or rules["lists"]["personal"]["project_id"]

    if dry_run:
        logger.info("[dry run] report note would read:\n%s", content)
        return

    note_id = state.get("note_id")
    if note_id:
        try:
            tt.update_task(note_id, state.get("note_project_id", note_pid),
                           {"title": title, "content": content, "kind": "NOTE"})
        except TickTickAuthError:
            raise
        except Exception as exc:
            logger.warning("Report note %s could not be updated (%s); creating a new one.", note_id, exc)
            note_id = None
    if not note_id:
        created = tt.create_task({"title": title, "content": content, "projectId": note_pid, "kind": "NOTE"})
        note_id = created.get("id")
        state["note_project_id"] = note_pid
    state["note_id"] = note_id
    state["note_updated"] = now.isoformat(timespec="minutes")


def _file_answered(tt, task: dict, info: dict, key: str, said: str, tag: str | None, rules: dict,
                   list_names: dict, busy: list, now: datetime, dry_run: bool) -> dict:
    """Move (and schedule) an Inbox task whose question you answered. Returns a report entry."""
    tid = task["id"]
    api_pid = task.get("realProjectId") or INBOX_ID
    decision = triage.Decision(key, f"your answer: '{said}'", "answer")
    current = task if dry_run else tt.get_task(api_pid, tid)
    old_tags = current.get("tags") or []
    tags = [t for t in old_tags if t != tag]   # an answer tag has done its job
    result = {
        "task_id": tid, "project_id": INBOX_ID, "old_title": current.get("title", ""),
        "title": current.get("title", ""), "description": current.get("content") or "",
        "priority": current.get("priority", 0) or 0, "tags": tags,
        "reasoning": "you answered the agent's question",
        "triage": {"duration_minutes": info.get("duration"), "sport": info.get("sport")},
    }
    slot = None
    try:
        slot = _plan_slot(result, {"meeting": key == "meetings"}, current, decision, rules, busy, now)
    except Exception as exc:
        logger.error("Scheduling failed for task %s: %s (date left as it was).", tid, exc)

    if not dry_run and (slot or tags != old_tags):
        payload = build_update_payload(current, result["title"], result["description"], result["priority"], tags)
        if slot:
            payload.update(scheduler.schedule_fields(slot, scheduler.config(rules)["timezone"], current))
        tt.update_task(tid, api_pid, payload)
    if slot:
        busy.append((slot.start, slot.end))
        result["schedule_before"] = {k: current.get(k) for k in ("startDate", "dueDate", "isAllDay")}
    entry = _apply_triage(tt, result, decision, slot, api_pid, rules, list_names, dry_run, now)
    _log_change(current, result, dry_run=dry_run)
    return entry


def _check_answers(tt, raw_tasks: list[dict], state: dict, rules: dict, list_names: dict,
                   busy: list, now: datetime, dry_run: bool) -> list[dict]:
    """File Inbox tasks whose "which list?" question you answered with a tag or a comment.

    Tasks left in Inbox already have the emoji prefix, so the normal pass skips them;
    this pass is the only one that looks at them again.
    """
    waiting = state.setdefault("waiting", {})
    inbox = {t["id"]: t for t in raw_tasks if t.get("projectId") == INBOX_ID and t.get("id")}
    for tid in list(waiting):
        if tid not in inbox:   # you filed, completed or deleted it yourself
            del waiting[tid]
    # Emoji-prefixed Inbox tasks known to have no question (e.g. tidied while triage was off)
    not_waiting = {i for i in state.get("not_waiting", []) if i in inbox}
    entries = []
    last = state.get("comments_checked")
    read_replies = not last or now - datetime.fromisoformat(last) >= COMMENTS_EVERY
    if read_replies:
        state["comments_checked"] = now.isoformat(timespec="seconds")
    for tid, task in inbox.items():
        if tid in not_waiting or task.get("kind") == "NOTE" or not has_emoji_prefix(task.get("title", "")):
            continue
        api_pid = task.get("realProjectId") or INBOX_ID
        try:
            comments = None
            if tid not in waiting:   # asked before answers were read, or never asked
                comments = tt.get_comments(api_pid, tid)
                if not triage.has_question(comments):
                    not_waiting.add(tid)
                    continue
                waiting[tid] = {"title": task.get("title", ""), "asked": now.isoformat(timespec="minutes")}
            tag = None
            answer = triage.answer_from_tags(task.get("tags"), rules)
            if answer:
                tag = answer[1]
            else:
                if comments is None:
                    if not read_replies:
                        continue
                    comments = tt.get_comments(api_pid, tid)
                answer = triage.answer_from_comments(comments, rules)
            if answer is None:
                continue
            logger.info("Task %s: your answer '%s' → %s", tid, answer[1], answer[0])
            entries.append(_file_answered(tt, task, waiting[tid], answer[0], answer[1], tag, rules,
                                          list_names, busy, now, dry_run))
            del waiting[tid]
        except TickTickAuthError:
            raise
        except Exception as exc:
            logger.error("Could not check or file the answer for task %s: %s", tid, exc)
    state["not_waiting"] = sorted(not_waiting)
    return entries


# ---------------------------------------------------------------------------
# Run
# ---------------------------------------------------------------------------

def _write_job_summary(processed: list[dict], skipped: int, total_fetched: int, dry_run: bool) -> None:
    summary_path = LOG_DIR / "job_summary.md"
    lines = [
        "# TickTick Agent Run Summary" + (" (dry run, nothing written)" if dry_run else "") + "\n",
        f"- Tasks fetched: {total_fetched}",
        f"- Tasks processed: {len(processed)}",
        f"- Tasks skipped (concurrent edit or error): {skipped}\n",
        "## Changes\n",
    ]
    for item in processed:
        lines.append(f"- `{item['task_id']}`: {item.get('old_title', '?')} → {item['title']}")
        lines.append(f"  - Reasoning: {item.get('reasoning', '')}")
        outcome = item.get("triage_outcome")
        if outcome:
            where = f"moved to {outcome['to']}" if outcome["to"] else "left in Inbox"
            lines.append(f"  - Triage: {where} ({outcome['source']}: {outcome['reason']})")
            if outcome.get("scheduled"):
                lines.append(f"  - Scheduled: {outcome['scheduled']}")
        for note in item.get("guard_notes", []):
            lines.append(f"  - Guard: {note}")
        lines.append("")
    with open(summary_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    logger.info("Job summary written to %s", summary_path)


def _now() -> datetime:
    return datetime.now().astimezone()


def run(dry_run: bool = False) -> dict:
    """One pass. Returns {"claude_errors": n}; raises when TickTick can't be used at all."""
    logger.info("=== TickTick AI Agent starting%s ===", " (dry run)" if dry_run else "")
    now = _now()

    # 1. Load config
    allowed_projects = load_allowed_projects()
    allowed_tags = load_allowed_tags()
    few_shot = load_few_shot_examples()
    system_prompt = load_system_prompt()
    verifier_prompt = load_verifier_prompt()
    rules = load_triage_rules()
    allowed_project_ids = {p["id"] for p in allowed_projects}
    project_names = {p["id"]: p.get("name", "") for p in allowed_projects}
    meeting_project_ids = {p["id"] for p in allowed_projects if p.get("role") == "meetings"}
    list_names = _list_names(rules, project_names) if rules else {}
    if rules is None:
        logger.info("No config/triage_rules.local.yaml: Inbox triage is off (Inbox tasks are only tidied).")
    state = _load_state()

    # 2. Initialize clients (the SDK retries rate limits, overload and network errors itself)
    tt = TickTickClient(access_token=get_env("TICKTICK_ACCESS_TOKEN"))
    claude = anthropic.Anthropic(api_key=get_env("ANTHROPIC_API_KEY"), max_retries=4)

    # 3. Fetch tasks from allowed projects
    raw_tasks = tt.fetch_allowed_tasks(list(allowed_project_ids))
    logger.info("Fetched %d incomplete tasks across allowed projects.", len(raw_tasks))

    # 4. Filter: drop completed and emoji-prefixed tasks; give new Inbox tasks time to be finished
    workload = filter_tasks(raw_tasks, allowed_project_ids)
    young = _settled(workload, state, now, dry_run)
    workload = [t for t in workload if t not in young]
    if young:
        logger.info("%d Inbox task(s) changed less than %s ago; left for the next run.", len(young), triage.QUIET)
    logger.info("%d tasks need processing.", len(workload))

    # Busy time for scheduling Inbox tasks: every timed task (recurring ones expanded),
    # plus the Outlook calendar when OUTLOOK_ICS_URL is set
    busy: list = []
    problems: list[str] = []
    if rules and scheduler.config(rules).get("enabled") is not False:
        cfg = scheduler.config(rules)
        tz = ZoneInfo(cfg["timezone"])
        horizon = now + timedelta(days=cfg["horizon_days"] + 1)
        busy = scheduler.busy_intervals(raw_tasks, now, horizon, tz)
        ics_url = os.environ.get("OUTLOOK_ICS_URL")
        scheduling_needed = any(t.get("projectId") == INBOX_ID for t in workload) or state.get("waiting")
        if ics_url and scheduling_needed:
            try:
                outlook = calendar_busy.busy_intervals(ics_url, now, horizon, tz, LOG_DIR / "outlook.ics")
                busy = sorted(busy + outlook)
                logger.info("Outlook calendar: %d busy block(s) in the next %d days.", len(outlook), cfg["horizon_days"])
            except calendar_busy.CalendarUnavailable as exc:
                logger.error("%s Scheduling uses TickTick tasks only.", exc)
                problems.append("Outlook calendar not read")

    all_results: list[dict] = []
    report_entries: list[dict] = []
    skipped_count = 0
    claude_errors = 0

    # 5. Inbox tasks whose question you answered (a tag or a comment)
    if rules:
        report_entries += _check_answers(tt, raw_tasks, state, rules, list_names, busy, now, dry_run)

    # 6. Images attached to new tasks: what they show is added to the description
    image_texts: dict[str, str] = {}
    if workload and read_images_enabled():
        image_texts, deferred = _image_texts(workload, state, now, meeting_project_ids, claude, problems)
        workload = [t for t in workload if t not in deferred]

    triage_text = examples = None
    if rules and any(t.get("projectId") == INBOX_ID for t in workload):
        triage_text = load_triage_prompt() + "\n\n" + triage.render_rules(rules, list_names)
        examples = triage.list_examples(raw_tasks, rules)

    batches = chunk(workload, BATCH_SIZE)
    if batches:
        logger.info("Processing %d batch(es) of up to %d tasks.", len(batches), BATCH_SIZE)

    for batch_num, batch in enumerate(batches, start=1):
        logger.info("Batch %d/%d: sending %d tasks to Claude.", batch_num, len(batches), len(batch))
        agent_inputs = [_task_to_agent_input(t, project_names, meeting_project_ids, rules is not None) for t in batch]
        for a in agent_inputs:
            if a["task_id"] in image_texts:
                a["description"] = images.with_image_text(a["description"], image_texts[a["task_id"]])
                a["image_text"] = True
        sources = {a["task_id"]: a for a in agent_inputs}
        try:
            results = call_claude(agent_inputs, system_prompt, few_shot, allowed_tags, claude, verifier_prompt,
                                  triage_text, examples)
        except Exception as exc:
            # One failed call must not stop the run: later batches and the report note still go ahead
            claude_errors += 1
            skipped_count += len(batch)
            logger.error("Claude call for batch %d failed (%s: %s); its %d task(s) will be retried next run.",
                         batch_num, type(exc).__name__, exc, len(batch))
            continue
        if not results:
            claude_errors += 1   # nothing usable came back (already logged); retried next run

        for result in results:
            if sources[result["task_id"]].get("email_cleaned"):
                result.setdefault("guard_notes", []).append(
                    "email: signatures, disclaimers and the quoted thread removed (original in changes.jsonl)")
            if sources[result["task_id"]].get("image_text"):
                result.setdefault("guard_notes", []).append(f"image: text read from the attachment(s) added under '{images.IMAGE_HEADER}'")

        for result in results:
            tid = result["task_id"]
            original = next((t for t in batch if t.get("id") == tid), None)
            if original is None:
                skipped_count += 1
                continue
            api_pid = original.get("realProjectId") or result["project_id"]
            result["old_title"] = original.get("title", "")

            source = sources[tid]
            decision = triage.decide_target(source, result.get("triage") or {}, rules) if rules else None
            slot = None
            if decision:
                try:
                    slot = _plan_slot(result, source, original, decision, rules, busy, now)
                except Exception as exc:
                    logger.error("Scheduling failed for task %s: %s (date left as it was).", tid, exc)

            current = original
            if not dry_run:
                # Optimistic concurrency check: skip if the user edited the task mid-run
                try:
                    current = tt.get_task(api_pid, tid)
                except TickTickAuthError:
                    raise
                except Exception as exc:
                    logger.error("Could not re-fetch task %s: %s. Skipping.", tid, exc)
                    skipped_count += 1
                    continue
                if task_version(current) != task_version(original):
                    logger.warning("Task %s was modified mid-run (user edit detected). Skipping update.", tid)
                    skipped_count += 1
                    continue

                payload = build_update_payload(
                    current, result["title"], result["description"], result["priority"], result["tags"]
                )
                if slot:
                    payload.update(scheduler.schedule_fields(slot, scheduler.config(rules)["timezone"], current))
                try:
                    updated = tt.update_task(tid, api_pid, payload)
                except TickTickAuthError:
                    raise
                except Exception as exc:
                    logger.error("Failed to update task %s: %s", tid, exc)
                    skipped_count += 1
                    continue
                if slot:
                    sent = scheduler.parse_tt(payload["startDate"])
                    got = scheduler.parse_tt((updated or {}).get("startDate"))
                    if got and got != sent:
                        logger.error("Task %s: scheduled for %s but TickTick saved %s.", tid, sent, got)
                else:
                    changed = schedule_changes(current, updated or {})
                    if changed:
                        logger.error("Task %s: time fields changed after update: %s. Check it in TickTick.",
                                     tid, changed)

            if slot:
                busy.append((slot.start, slot.end))   # later Inbox tasks in this run must not overlap
                result["schedule_before"] = {k: current.get(k) for k in ("startDate", "dueDate", "isAllDay")}

            if decision:
                try:
                    report_entries.append(
                        _apply_triage(tt, result, decision, slot, api_pid, rules, list_names, dry_run, now))
                    if decision.target is None:   # wait for your answer (read by _check_answers)
                        proposal = result.get("triage") or {}
                        state.setdefault("waiting", {})[tid] = {
                            "title": result["title"], "asked": now.isoformat(timespec="minutes"),
                            "duration": proposal.get("duration_minutes"), "sport": proposal.get("sport") is True,
                        }
                except TickTickAuthError:
                    raise
                except Exception as exc:
                    logger.error("Triage failed for task %s: %s (task stays in Inbox).", tid, exc)

            _log_change(current, result, dry_run=dry_run)
            all_results.append(result)
            logger.info("%s task %s: '%s' → '%s' | %s", "[dry run]" if dry_run else "Updated",
                        tid, result["old_title"], result["title"], result.get("reasoning", ""))

    # Inbox tasks that should have been processed long ago (e.g. Claude keeps failing on them)
    done_ids = {r["task_id"] for r in all_results}
    stuck = [t.get("title", "") for t in workload
             if t.get("projectId") == INBOX_ID and t.get("id") not in done_ids
             and triage.old_enough(t, now, STUCK_AFTER)]
    if stuck:
        logger.warning("%d Inbox task(s) unprocessed for over %s: %s", len(stuck), STUCK_AFTER, stuck)

    if claude_errors:
        problems.insert(0, f"{claude_errors} Claude call(s) failed")
    if rules:
        try:
            _update_report_note(tt, rules, state, report_entries, dry_run, now, stuck, "; ".join(problems) or None)
        except TickTickAuthError:
            raise
        except Exception as exc:
            logger.error("Could not update the triage report note: %s", exc)
    if not dry_run:
        _save_state(state)

    logger.info("Done. %d tasks %s, %d skipped.",
                len(all_results), "proposed" if dry_run else "updated", skipped_count)
    _write_job_summary(all_results, skipped_count, len(raw_tasks), dry_run)
    return {"claude_errors": claude_errors}


# ---------------------------------------------------------------------------
# Health
# ---------------------------------------------------------------------------

def _alert_project() -> str:
    rules = load_triage_rules() or {}
    report = rules.get("report") or {}
    return report.get("project_id") or (rules.get("lists", {}).get("personal") or {}).get("project_id") or INBOX_ID


def _raise_alert(data: dict, now: datetime) -> None:
    """One TickTick task with a reminder, plus a line on stderr in case TickTick itself is the problem."""
    health.say(f"{data['failures']} runs in a row failed since {data.get('failing_since')}: {data.get('last_error')}")
    try:
        tt = TickTickClient(access_token=get_env("TICKTICK_ACCESS_TOKEN"))
        pid = _alert_project()
        tz = scheduler.config(load_triage_rules())["timezone"]
        created = tt.create_task(health.alert_task(data, pid, now, tz))
        data["alert"] = {"id": created.get("id"), "project_id": created.get("projectId") or pid}
        logger.warning("Alert task created in TickTick: %s", health.ALERT_TITLE)
    except Exception as exc:
        data["alert"] = {"id": None}   # don't retry every run; stderr already has it
        logger.error("Could not create the alert task in TickTick: %s", exc)


def _close_alert(alert: dict) -> None:
    health.say("Agent works again.")
    if not alert.get("id"):
        return
    try:
        tt = TickTickClient(access_token=get_env("TICKTICK_ACCESS_TOKEN"))
        tt.complete_task(alert["project_id"], alert["id"])
        logger.info("Agent works again: alert task completed.")
    except Exception as exc:
        logger.error("Could not complete the alert task %s: %s", alert["id"], exc)


def main() -> None:
    parser = argparse.ArgumentParser(description="TickTick AI Agent")
    parser.add_argument("--dry-run", action="store_true",
                        help="Call Claude and log the proposed changes without writing to TickTick.")
    args = parser.parse_args()

    # With a 2-minute cron a slow run (many tasks, a slow API) can overlap the next one
    with open(LOG_DIR / "agent.lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            logger.info("The previous run is still going; skipping this one.")
            return
        failed = _run_and_track(dry_run=args.dry_run)
    if failed:
        sys.exit(1)


def _run_and_track(dry_run: bool) -> bool:
    """One run, with failures counted in logs/health.json. Returns True when it failed."""
    if dry_run:   # dry runs don't count towards health or raise alerts
        run(dry_run=True)
        return False

    health_path = LOG_DIR / "health.json"
    data = health.load(health_path)
    now = _now()
    error = None
    try:
        stats = run()
        if stats.get("claude_errors"):
            error = f"{stats['claude_errors']} Claude call(s) failed (see logs/agent.log)"
    except Exception as exc:
        logger.exception("Run failed.")
        error = f"{type(exc).__name__}: {exc}"

    if error:
        if health.record_failure(data, now, error):
            _raise_alert(data, now)
    else:
        alert = health.record_success(data, now)
        if alert:
            _close_alert(alert)
    health.save(health_path, data)
    return error is not None

if __name__ == "__main__":
    main()
