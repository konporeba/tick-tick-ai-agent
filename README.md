# TickTick AI Agent

A Python agent that runs on a Raspberry Pi via cron, fetches unprocessed tasks from an allowlist of TickTick projects, and uses Claude (Haiku 5.5) to tidy them up: an emoji-prefixed title, a cleaned description with keywords, a priority and tags.

## How it works

1. Fetches tasks from allowed TickTick projects every 2 minutes.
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

A new Inbox task is picked up once it hasn't changed for 2 minutes (so you can finish typing), usually within 2–4 minutes of capture. The agent uses TickTick's modified time; if TickTick doesn't send one, it waits 2 minutes from when it first saw that version of the task. After tidying the task:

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

### Ways to capture

- **Type or dictate into the Inbox** in any TickTick app.
- **Forward an email** to your TickTick address (web app > Settings > Account > "Add tasks by email"; it looks like `todo+xxxxxxx@mail.ticktick.com`). Save it as a contact in Outlook and on your phone. The subject becomes the task, the body its description.
- **Meeting action items** from Wispr Flow arrive in the Inbox by themselves (see "Meeting action items" below).

### Images attached to tasks

Attach a photo or screenshot to a task (a letter, an invoice, a whiteboard, a handwritten list, an error on screen), and the agent reads it before tidying the task:

1. For each new task (meetings excepted), the agent lists its attachments through TickTick's MCP server, with the same API token.
2. Images (JPEG, PNG, GIF, WebP and iPhone HEIC) are downloaded, turned upright and shrunk to at most 1568 px, up to 3 per task.
3. Claude writes down what the images show that the task is about (`prompts/image_prompt.md`). It copies text, amounts, dates, account numbers and codes exactly, puts a to-do list one item per line, and describes a photo without text in one sentence.
4. That text is added to the description under `📷 Z obrazu:`, and the task is then tidied, filed and scheduled as usual. So a task titled "foto" with an invoice attached becomes "Zapłacić fakturę FV/12/2026 (450,00 zł)". If an image adds nothing (decorative or unreadable), nothing is added.

Details:

- **Read once:** each version of a task is read once, and the result is kept in `logs/triage_state.json`. Edit the task and it's read again.
- **When reading fails:** for example, the MCP server is down or the daily download limit is reached. The task then waits and is retried on every run for up to an hour, then goes ahead without the image text. The report note shows "attachments of N task(s) not read".
- **Requirements:** downloading attachments needs **TickTick Premium**, and TickTick limits download links per day.
- **Cost:** a task without attachments costs one attachment listing and no Claude call. One with images costs one extra Claude call.
- **Switch off:** set `READ_IMAGES=false` in `.env`.
- **Check:** `python -m scripts.check_ticktick` tests the MCP server and, if an Inbox task has a photo, a download.

### Forwarded emails

Before Claude sees an emailed Inbox task, code cleans it (`src/emails.py`):

- **Title:** `FW:`, `Fwd:`, `RE:`, `PD:`, `ODP:` and `WG:` prefixes are removed.
- **Description:** keeps your own note above the forward, one `📧 sender · date` line, and the forwarded message with its links and numbers.
- **Removed:** signatures (yours and the sender's), "Sent from my iPhone", external-sender banners, legal disclaimers, image placeholders and the older quoted thread.

The original text stays in `logs/changes.jsonl`. This is done in code rather than by Claude because the guards reject any rewrite that drops a number, and signatures are full of phone numbers.

An email counts as forwarded when its subject has a forward prefix or its body has a `From:`/`Od:` … `Subject:`/`Temat:` header block. A sign-off such as "Pozdrawiam" is cut only when at most 15 lines follow it, so a long message is never cut short. Forwarded meeting invites (a Teams link or "Meeting ID") are never cleaned, because their join details sit where a signature would.

### Outlook calendar as busy time

Set `OUTLOOK_ICS_URL` in `.env` to your calendar's published ICS link, and the scheduler avoids every Outlook meeting, not only those in the meetings list.

- **Get the link:** Outlook on the web > Settings > Calendar > Shared calendars > Publish a calendar. Choose your calendar and "Can view when I'm busy" (enough, and titles stay private), then Publish and copy the **ICS** link. If your company has switched publishing off, the option isn't there; ask IT, or keep copying meetings into the meetings list.
- **Check it:** `python -m scripts.check_calendar` lists the busy blocks for the next 7 days. Compare them with Outlook.
- **What blocks time:** busy and tentative meetings, including every occurrence of a recurring one. Out-of-office all-day events block the whole day. Free and cancelled events, and other all-day items, don't.
- **Privacy:** only start and end times are used. The link is a secret, because anyone with it can see your calendar.
- **Downloads and outages:** the calendar is downloaded at most every 15 minutes. If a download fails, the last copy (up to 24 hours old) is used. Without one, scheduling uses TickTick tasks only, and the report note shows "Outlook calendar not read".

### Meeting action items (Wispr Flow)

A scheduled Claude task, separate from the Pi, reads new Wispr Flow meeting notes and creates an Inbox task for each action item you own. Its instructions are in `routines/meeting_action_items.md`. It runs in the cloud because Wispr Flow is reachable only through its Claude connector.

- **Tasks:** each task is the action item in the meeting's language, with the meeting title, date and notes link in the description. Nothing is added.
- **Which items:** in your own meetings, items assigned to you and items with no owner. In notes shared by others, only items that name you. Unclear items are listed in the log note instead of becoming tasks.
- **No repeats:** every meeting is processed once, recorded in the TickTick note `🤖 Meeting action items`.
- **After that:** the Pi agent tidies, files and schedules the tasks like anything else in the Inbox.
- **Limits:** Wispr Flow must have finished the notes (finalized). Only meetings from the last 30 days are readable on your current Wispr Flow plan, which is enough for new meetings.

### Report note

The agent also keeps one TickTick note, `🤖 Inbox triage`, with the moves and scheduled times of the last 7 days, so a scheduled planner (e.g. a Claude skill using the TickTick MCP) can include them in its report. At the top it shows:

- **Health:** `✅ Agent last ran OK: <time>`. The note is rewritten at least hourly, so an older time means the agent has stopped. After a run with failed Claude calls it reads `⚠️ Agent last ran with errors`.
- **Waiting for your answer:** every task still in Inbox with a question, marked `⚠️ over 2 days` when it has waited that long.
- **Stuck tasks:** Inbox tasks not processed for over an hour.

## Failures and alerts

- **One failed Claude call doesn't stop the run.** The SDK retries rate limits, overload and network errors itself. If a batch still fails, it is logged and its tasks are retried on the next run, while the other batches and the report note go ahead.
- **A refused TickTick token fails the run** instead of looking like "nothing to do". The same applies when no list can be read.
- **After failing for 30 minutes** (at least 3 runs in a row), the agent creates one high-priority TickTick task, `⚠️ TickTick agent is failing`, with a reminder and the last error. It also prints one line to stderr, which cron writes to `logs/cron.log`. If the problem is the TickTick token, the task can't be created, so for an email too, add `MAILTO=you@example.com` at the top of your crontab (the Pi needs a working mail setup, e.g. `msmtp`).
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
| `OUTLOOK_ICS_URL` | Optional: published Outlook calendar (ICS) link, see "Outlook calendar as busy time" |
| `READ_IMAGES` | Optional: `false` stops reading images attached to tasks (default: on) |
| `TICKTICK_MCP_URL` | Optional: TickTick's MCP server address, if it changes (default `https://mcp.ticktick.com`) |

### 5. Schedule with cron

Add the following entry to your crontab (`crontab -e`) to run the agent every 2 minutes between 06:00 and 23:58:

```
*/2 6-23 * * * cd /path/to/tick-tick-ai-agent && python -m src.main >> logs/cron.log 2>&1
```

A run with nothing new makes a few TickTick reads and no Claude call, so frequent runs cost nothing. Replies to the agent's questions are read every 10 minutes, the Outlook calendar is downloaded at most every 15, and the report note is rewritten at most hourly unless something changed. If a run is still going when the next one starts (many tasks, a slow API), the new one skips itself.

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
2. Attach a photo of a document to one Inbox task, and run `python -m scripts.check_ticktick` again to check the attachment download.
3. Put a few test tasks in Inbox: one clear (`kupić mleko`), one ambiguous (`zadzwonić do Marka`) and one meeting with a Teams link. Forward one real email with a signature to your TickTick address. Wait 2 minutes.
   If you set `OUTLOOK_ICS_URL`, run `python -m scripts.check_calendar` too.
4. Run `python -m src.main --dry-run` and read `logs/agent.log` and `logs/changes.jsonl`. Check the titles, chosen lists, time slots and the text read from the photo.
5. Run `python -m src.main` once and check the tasks, comments and the `🤖 Inbox triage` note in TickTick.
6. Reply `praca` to the question on the ambiguous task, run again, and check that it moved.
7. Enable the cron job.

## Project structure

```
src/
  main.py                     Orchestration entry point
  ticktick_client.py          TickTick Open API client (read, update, move, comments, rate limiting)
  agent.py                    Claude API call, prompt assembly, guards on Claude's output
  filters.py                  Task filtering (emoji, completed, allowlist, meetings)
  triage.py                   Inbox triage decisions, answers to questions, comments and the report note
  health.py                   Failed-run counter and the alert task
  emails.py                   Cleans forwarded emails (signatures, disclaimers, quoted thread)
  calendar_busy.py            Busy time from the Outlook ICS link
  images.py                   Reads images attached to new tasks
  ticktick_mcp.py             Minimal client for TickTick's MCP server (attachments only)
routines/
  meeting_action_items.md     Instructions for the scheduled Claude task that collects meeting action items
  scheduler.py                Time slots for filed Inbox tasks (planner windows, busy time)
  config.py                   Loads env vars and YAML config files
prompts/system_prompt.md      Claude system prompt (edit to tune behavior)
prompts/verifier_prompt.md    Prompt for the check that rejects invented or dropped information
prompts/triage_prompt.md      Instructions for choosing a list for Inbox tasks
prompts/image_prompt.md       Instructions for writing down what an attached image shows
examples/
  few_shot.yaml               8 input/proposal examples injected into every call
  eval_set.yaml               12 edge-case examples for eval scoring
scripts/
  check_ticktick.py           Read-only connection check (token, lists, task fields, comments)
  check_calendar.py           Lists the Outlook busy blocks the scheduler will avoid
tests/
  test_filters.py             Unit tests for filtering logic
  test_agent.py               Unit tests for prompt assembly, guards and update payloads
  test_triage.py              Unit tests for Inbox triage decisions
  test_scheduler.py           Unit tests for time slots and busy-time detection
  test_main_flow.py           Tests for the full run (dry run, moves, comments)
  test_reliability.py         Tests for answers, failed Claude calls, health and alerts
  test_capture.py             Tests for email cleaning, the Outlook calendar and faster pickup
  test_images.py              Tests for reading attached images and the MCP client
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

- Scheduled at `*/2 6-23` (every 2 minutes, 06:00–23:58). Adjust the hours to match your timezone.
- Raspberry Pi cron is reliable for this workload — no cold-start delay or platform-imposed dormancy limits.
- Exit code is 1 when a run failed, so cron and monitoring tools can see it.
- Logs are written to `logs/agent.log` (rotated at 1 MB, 5 files kept) and a run summary to `logs/job_summary.md` after each execution. Log lines are also printed to the screen only when you run the agent by hand in a terminal; under cron they go to `agent.log` only, so `logs/cron.log` holds just crashes that happen before or outside logging.
