from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import datetime, timedelta, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from zoneinfo import ZoneInfo

import anthropic

from .config import (
    get_env,
    load_allowed_projects,
    load_allowed_tags,
    load_few_shot_examples,
    load_system_prompt,
    load_triage_prompt,
    load_triage_rules,
    load_verifier_prompt,
)
from .filters import filter_tasks, is_meeting
from .ticktick_client import TickTickClient, build_update_payload, schedule_changes, task_version
from .agent import call_claude
from . import scheduler, triage

BATCH_SIZE = 10
INBOX_ID = "inbox"
LOG_DIR = Path(__file__).parent.parent / "logs"
LOG_DIR.mkdir(exist_ok=True)
STATE_PATH = LOG_DIR / "triage_state.json"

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
    return {
        "task_id": task.get("id", ""),
        "project_id": project_id,
        "list": project_names.get(project_id, ""),
        "meeting": is_meeting(task, meeting_project_ids),
        "in_inbox": triage_on and project_id == INBOX_ID,
        "title": task.get("title", ""),
        "description": task.get("content", "") or "",
        "priority": task.get("priority", 0) or 0,
        "tags": task.get("tags", []) or [],
    }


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
        tt.add_comment(api_pid, tid, triage.stayed_comment(decision.reason))
        logger.info("Triage: left %s in Inbox (%s)", tid, decision.reason)
    return triage.report_entry(result["title"], decision, name, now, when)


def _load_state() -> dict:
    try:
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def _update_report_note(tt, rules: dict, new_entries: list[dict], dry_run: bool, now: datetime) -> None:
    """Keep one TickTick note with recent triage moves; the scheduled planner reads it."""
    state = _load_state()
    entries = triage.prune_entries(state.get("entries", []) + new_entries, now)
    content = triage.render_report(entries, now)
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
        except Exception as exc:
            logger.warning("Report note %s could not be updated (%s); creating a new one.", note_id, exc)
            note_id = None
    if not note_id:
        created = tt.create_task({"title": title, "content": content, "projectId": note_pid, "kind": "NOTE"})
        note_id = created.get("id")
        state["note_project_id"] = note_pid
    state.update({"note_id": note_id, "entries": entries})
    STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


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


def run(dry_run: bool = False) -> None:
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

    # 2. Initialize clients
    tt = TickTickClient(access_token=get_env("TICKTICK_ACCESS_TOKEN"))
    claude = anthropic.Anthropic(api_key=get_env("ANTHROPIC_API_KEY"))

    # 3. Fetch tasks from allowed projects
    raw_tasks = tt.fetch_allowed_tasks(list(allowed_project_ids))
    logger.info("Fetched %d incomplete tasks across allowed projects.", len(raw_tasks))

    # 4. Filter: drop completed and emoji-prefixed tasks; give new Inbox tasks time to be finished
    workload = filter_tasks(raw_tasks, allowed_project_ids)
    young = [t for t in workload if t.get("projectId") == INBOX_ID and not triage.old_enough(t)]
    workload = [t for t in workload if t not in young]
    if young:
        logger.info("%d new Inbox task(s) left for the next run (created < %s ago).", len(young), triage.MIN_AGE)
    logger.info("%d tasks need processing.", len(workload))
    if not workload:
        logger.info("Nothing to do. Exiting.")
        _write_job_summary([], 0, len(raw_tasks), dry_run)
        return

    triage_text = examples = None
    if rules and any(t.get("projectId") == INBOX_ID for t in workload):
        triage_text = load_triage_prompt() + "\n\n" + triage.render_rules(rules, list_names)
        examples = triage.list_examples(raw_tasks, rules)

    # Busy time for scheduling Inbox tasks: every timed task, recurring ones expanded
    busy: list = []
    if rules and scheduler.config(rules).get("enabled") is not False \
            and any(t.get("projectId") == INBOX_ID for t in workload):
        cfg = scheduler.config(rules)
        busy = scheduler.busy_intervals(raw_tasks, now, now + timedelta(days=cfg["horizon_days"] + 1),
                                        ZoneInfo(cfg["timezone"]))

    batches = chunk(workload, BATCH_SIZE)
    logger.info("Processing %d batch(es) of up to %d tasks.", len(batches), BATCH_SIZE)

    all_results: list[dict] = []
    report_entries: list[dict] = []
    skipped_count = 0

    for batch_num, batch in enumerate(batches, start=1):
        logger.info("Batch %d/%d: sending %d tasks to Claude.", batch_num, len(batches), len(batch))
        agent_inputs = [_task_to_agent_input(t, project_names, meeting_project_ids, rules is not None) for t in batch]
        sources = {a["task_id"]: a for a in agent_inputs}
        results = call_claude(agent_inputs, system_prompt, few_shot, allowed_tags, claude, verifier_prompt,
                              triage_text, examples)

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
                except Exception as exc:
                    logger.error("Triage failed for task %s: %s (task stays in Inbox).", tid, exc)

            _log_change(current, result, dry_run=dry_run)
            all_results.append(result)
            logger.info("%s task %s: '%s' → '%s' | %s", "[dry run]" if dry_run else "Updated",
                        tid, result["old_title"], result["title"], result.get("reasoning", ""))

    if rules and report_entries:
        try:
            _update_report_note(tt, rules, report_entries, dry_run, now)
        except Exception as exc:
            logger.error("Could not update the triage report note: %s", exc)

    logger.info("Done. %d tasks %s, %d skipped.",
                len(all_results), "proposed" if dry_run else "updated", skipped_count)
    _write_job_summary(all_results, skipped_count, len(raw_tasks), dry_run)


def main() -> None:
    parser = argparse.ArgumentParser(description="TickTick AI Agent")
    parser.add_argument("--dry-run", action="store_true",
                        help="Call Claude and log the proposed changes without writing to TickTick.")
    args = parser.parse_args()
    run(dry_run=args.dry_run)


if __name__ == "__main__":
    main()
