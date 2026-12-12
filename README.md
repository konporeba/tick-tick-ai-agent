# TickTick AI Agent

A Python agent that runs on a Raspberry Pi via cron, fetches unprocessed tasks from an allowlist of TickTick projects, and uses Claude (Haiku 5.5) to tidy them up: an emoji-prefixed title, a cleaned description with keywords, a priority and tags.

## How it works

1. Fetches tasks from allowed TickTick projects every 10 minutes.
2. Filters out completed tasks and tasks already processed (identified by an emoji prefix in the title).
3. Sends unprocessed tasks to Claude in batches of up to 10. Claude returns a *proposal* per task in a JSON schema the API enforces (tags and priorities can only be allowed values).
4. Code assembles the final task from the proposal and applies the guards below; changed titles and descriptions are checked by a second Claude call.
5. Updates each task in TickTick via the Open API.

The emoji prefix is the idempotency marker: once a task has been processed, it won't be touched again.

### Guards (enforced in code, not only in the prompt)

- **Improve the wording, never add facts.** Claude may rewrite titles and messy descriptions freely. Code rejects any rewrite that adds or drops numbers or links, and a second Claude call (the verifier, `prompts/verifier_prompt.md`) checks every changed title and description for added or lost information: new steps, advice, names, dates, tools, or dropped details. A rejected field falls back to the user's original text. An empty description stays empty (only the keywords line is added).
- **Meetings are never changed.** Tasks in a list marked `role: meetings` in `config/allowed_projects.yaml` (💼WORK MEETINGS), or whose description has a Teams/Zoom/Meet/Webex link, keep their title wording, description and priority exactly; only the emoji prefix and tags are added.
- **Times and durations are never changed, except when an Inbox task is filed.** Every other update sends `startDate`, `dueDate`, `isAllDay`, `timeZone`, `reminders` and `repeatFlag` back exactly as they are in TickTick, and the agent logs an error if they differ after the update. Only an Inbox task without a time, being moved to a list, gets a slot (see below); a task that already has a time, any meeting and any task outside the Inbox keep theirs.
- **User choices are kept.** A non-zero priority set by the user is never changed; existing tags are never removed.

### Tags

Tags are emoji tags (e.g. `📊-reporting`, `🏠-home`, `❤️-health`) defined in `config/allowed_tags.yaml`. Each tag maps to a short description of which tasks belong under it; the descriptions are added to the system prompt, so to change how Claude tags tasks, edit the description, not the prompt. Tag names must match TickTick exactly (no spaces; emoji and label joined with a hyphen).

Each time a guard overrides Claude, it is logged and listed in `logs/job_summary.md`. Every change (also in dry runs) is appended to `logs/changes.jsonl` with the task before and after, for review and undo.

## Inbox triage

Capture tasks quickly into the Inbox; the agent files them. It is switched on by `config/triage_rules.local.yaml` (copy `config/triage_rules.example.yaml`; the `.local` file is gitignored because it contains names from your real tasks).

For each Inbox task that is at least 10 minutes old (so you can finish typing), after tidying it:

1. A meeting (meetings list rule or a Teams/Zoom/Meet/Webex link) goes to the meetings list.
2. If the task contains a `keyword_rules` word for exactly one list, it goes there.
3. Otherwise Claude chooses, using the list definitions, the boundary rules and recent task titles from each list (notes are never sent). Only a confident choice is moved.
4. If Claude is not confident, the task stays in Inbox with a comment asking one question.

Every moved task gets a comment explaining the move (`🤖 Moved from Inbox to …`). To correct a move, drag the task to the right list.

### Answering the agent's questions

When a task stays in Inbox with `❓ Left in Inbox: Prywatnie czy w pracy?`, answer in either of these ways:

- **Reply with a comment:** `praca`, `w pracy`, `work`, `prywatne`, `personal`, `projekt` …
- **Add a tag:** `#work`, `#praca`, `#personal` … The tag is removed once the task is filed.

On the next run the agent moves the task and schedules it with the length Claude estimated when it asked. The comment says it was your answer. Only a reply that names exactly one list counts, and the agent's own comments are never read as answers. You can add your own words per list under `answer_words:` in `config/triage_rules.local.yaml`. Moving the task yourself works too: the agent then stops waiting for it.

### Scheduling filed tasks

A task moved to work, projects or personal also gets a time slot, following the 3-day planner's rules:

- **Length:** Claude estimates it (15, 30, 45, 60, 90, 120 or 180 min; 30 when it can't tell, or a length you wrote in the description).
- **Work:** Monday–Friday 08:00–17:00, lunch 12:30–13:00 kept free.
- **Personal and projects:** 17:00–22:00 on workdays, 08:00–22:00 at weekends.
- **Workouts:** 06:00–08:00 every day is left free for sport, and workouts (gym, swimming, running, cycling) are filed but never scheduled: you pick their time, and the comment says so. Once a workout has a time, it blocks that time like any other task. Claude marks a task as a workout only when it is the session itself, not "find a gym" or "buy shoes".
- **Free time only:** the earliest slot that doesn't overlap any timed task in the configured lists, including future repeats of recurring tasks, and other tasks filed in the same run. All-day tasks don't block time. Never sooner than 15 minutes from now; up to 14 days ahead.
- **Which date counts:** no date, or TickTick's default "today, all day", means "find the earliest slot". Another all-day date you picked ("jutro", "w piątek") is kept and only the hour is chosen; if that day is full, the date is left as it is. A task with a time already set is never moved.
- **Reminders:** an all-day reminder becomes a reminder at the start time; a task without reminders gets none.

The comment on the task says when it was scheduled and that the length is an estimate (`🗓 Scheduled Mon 14.12 09:00–10:00, 60 min (estimate)`). `logs/changes.jsonl` keeps the old dates under `schedule_before`. Windows can be changed, or scheduling switched off, in the `scheduling:` section of `config/triage_rules.local.yaml`.

The agent only sees TickTick. Outlook meetings block time only once they are in the meetings list; events from calendars subscribed in TickTick are not read.

### Report note

The agent also keeps one TickTick note, `🤖 Inbox triage`, with the moves and scheduled times of the last 7 days, so a scheduled planner (e.g. a Claude skill using the TickTick MCP) can include them in its report. At the top it shows:

- **Health:** `✅ Agent last ran OK: <time>`. The note is rewritten at least hourly, so an older time means the agent has stopped. After a run with failed Claude calls it reads `⚠️ Agent last ran with errors`.
- **Waiting for your answer:** every task still in Inbox with a question, marked `⚠️ over 2 days` when it has waited that long.
- **Stuck tasks:** Inbox tasks not processed for over an hour.

## Failures and alerts

- **One failed Claude call doesn't stop the run.** The SDK retries rate limits, overload and network errors itself. If a batch still fails, it is logged and its tasks are retried on the next run, while the other batches and the report note go ahead.
- **A refused TickTick token fails the run** instead of looking like "nothing to do". The same applies when no list can be read.
- **After 3 failed runs in a row** (30 minutes), the agent creates one high-priority TickTick task, `⚠️ TickTick agent is failing`, with a reminder and the last error. It also prints one line to stderr, which cron writes to `logs/cron.log`. If the problem is the TickTick token, the task can't be created, so for an email too, add `MAILTO=you@example.com` at the top of your crontab (the Pi needs a working mail setup, e.g. `msmtp`).
- **When a run succeeds again,** the alert task is completed automatically.

Counters are kept in `logs/health.json`. Dry runs don't count.

## Setup

### 1. Clone and install dependencies

```bash
pip install -r requirements.txt
```

### 2. Configure allowed projects

Edit `config/allowed_projects.yaml` and replace the placeholder IDs with your real TickTick project IDs. You can find them in the TickTick web app URL when viewing a project, or by calling the `/project` API endpoint.

### 3. Get a TickTick API token

The simplest option is a personal API token: in the TickTick web app, click your avatar, then **Settings > Account > API Token**, and create one. It is sent as a Bearer token, like an OAuth token. The same token also works with TickTick's MCP server (`https://mcp.ticktick.com`), which Claude uses.

Alternatively, register an app at [developer.ticktick.com](https://developer.ticktick.com) and run the one-time OAuth flow (`python get_refresh_token.py`, opens a browser).

Check the connection (read-only, writes nothing):

```bash
python -m scripts.check_ticktick
```

It also prints the fields TickTick returns for comments. The agent reads your answers from `title` (or `content`) and orders them by `createdTime`, so add a comment to an Inbox task first and check that those fields are there.

### 4. Configure credentials

Copy `.env.example` to `.env` and fill in your credentials:

```bash
cp .env.example .env
```

| Variable | Description |
|---|---|
| `TICKTICK_ACCESS_TOKEN` | Personal API token (or an OAuth access token) |
| `ANTHROPIC_API_KEY` | Your Anthropic API key |

### 5. Schedule with cron

Add the following entry to your crontab (`crontab -e`) to run the agent every 10 minutes between 06:00 and 23:50:

```
*/10 6-23 * * * cd /path/to/tick-tick-ai-agent && python -m src.main >> logs/cron.log 2>&1
```

The agent writes `logs/agent.log` itself, so cron output goes to `logs/cron.log` (it only catches crashes before logging starts). If you use a virtual environment, replace `python` with its interpreter, e.g. `venv/bin/python`.

To run the agent manually:

```bash
python -m src.main
```

To see what the agent would change without writing anything to TickTick:

```bash
python -m src.main --dry-run
```

### 6. First live run

Before you enable the cron job:

1. Run `python -m scripts.check_ticktick` and fix anything marked ✗ or ⚠.
2. Put a few test tasks in Inbox: one clear (`kupić mleko`), one ambiguous (`zadzwonić do Marka`) and one meeting with a Teams link. Wait 10 minutes.
3. Run `python -m src.main --dry-run` and read `logs/agent.log` and `logs/changes.jsonl`. Check the titles, chosen lists and time slots.
4. Run `python -m src.main` once and check the tasks, comments and the `🤖 Inbox triage` note in TickTick.
5. Reply `praca` to the question on the ambiguous task, run again, and check that it moved.
6. Enable the cron job.

## Project structure

```
src/
  main.py                     Orchestration entry point
  ticktick_client.py          TickTick Open API client (read, update, move, comments, rate limiting)
  agent.py                    Claude API call, prompt assembly, guards on Claude's output
  filters.py                  Task filtering (emoji, completed, allowlist, meetings)
  triage.py                   Inbox triage decisions, answers to questions, comments and the report note
  health.py                   Failed-run counter and the alert task
  scheduler.py                Time slots for filed Inbox tasks (planner windows, busy time)
  config.py                   Loads env vars and YAML config files
prompts/system_prompt.md      Claude system prompt (edit to tune behavior)
prompts/verifier_prompt.md    Prompt for the check that rejects invented or dropped information
prompts/triage_prompt.md      Instructions for choosing a list for Inbox tasks
examples/
  few_shot.yaml               8 input/proposal examples injected into every call
  eval_set.yaml               12 edge-case examples for eval scoring
scripts/
  check_ticktick.py           Read-only connection check (token, lists, task fields, comments)
tests/
  test_filters.py             Unit tests for filtering logic
  test_agent.py               Unit tests for prompt assembly, guards and update payloads
  test_triage.py              Unit tests for Inbox triage decisions
  test_scheduler.py           Unit tests for time slots and busy-time detection
  test_main_flow.py           Tests for the full run (dry run, moves, comments)
  test_reliability.py         Tests for answers, failed Claude calls, health and alerts
  run_eval.py                 Eval runner: structural assertions + LLM-as-judge
config/
  allowed_tags.yaml           Allowed emoji tags, each with guidance on which tasks belong under it
  allowed_projects.yaml       Project IDs the agent is permitted to touch (and which list holds meetings)
  triage_rules.example.yaml   Template for Inbox triage rules (copy to triage_rules.local.yaml)
```

## Running tests

```bash
pytest tests/ -v
```

## Running the evaluation

```bash
python tests/run_eval.py
```

This runs the 12 eval examples through the full agent pipeline and outputs a score table with structural (Layer 1) and LLM-as-judge (Layer 2) results, including a faithfulness score (nothing invented) and how often the guards had to override Claude.

## Tuning the prompt

Edit `prompts/system_prompt.md` directly — no code changes needed. After editing, run the eval to check for regressions:

```bash
python tests/run_eval.py
```

## Cost estimate

Using Claude Haiku 5.5 ($0.10 / $0.50 per million input/output tokens) with prompt caching:
- Runs with 0 new tasks: $0 (no Claude call made).
- A run with a few new tasks: a fraction of a cent.
- Realistic monthly cost: well under $1 depending on task volume.

## Cron notes

- Scheduled at `*/10 6-23` (every 10 minutes, 06:00–23:50). Adjust the hours to match your timezone.
- Raspberry Pi cron is reliable for this workload — no cold-start delay or platform-imposed dormancy limits.
- Exit code is 1 when a run failed, so cron and monitoring tools can see it.
- Logs are written to `logs/agent.log` (rotated at 1 MB, 5 files kept) and a run summary to `logs/job_summary.md` after each execution. Log lines are also printed to the screen only when you run the agent by hand in a terminal; under cron they go to `agent.log` only, so `logs/cron.log` holds just crashes that happen before or outside logging.
