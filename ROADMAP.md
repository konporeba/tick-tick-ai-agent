# Roadmap: proposed enhancements

Written after a code review on 2026-12-12. Grouped by goal and ordered by value within each group. "Now" items close gaps in how the agent works today; the rest are new features.

## 1. Fix first (gaps in the current behaviour)

### 1.1 Inbox questions can't be answered (Done)
A task Claude isn't sure about stays in Inbox with a `❓` question, but it also gets the emoji prefix. `filters.py` skips emoji-prefixed tasks, so the agent never looks at it again: you have to move it yourself, and unanswered questions pile up.
**Proposal:** every run, also check emoji-prefixed Inbox tasks that carry the agent's `❓` comment. Accept an answer as:
- a tag (`#work`, `#praca`, `#personal`, `#projects`), or
- a reply comment (`praca`, `work`, `prywatne` …), mapped by keyword rules.

Then file and schedule the task as usual. In the report note, list tasks waiting more than 2 days.

### 1.2 One failed Claude call stops the whole run (Done)
`call_claude` has no `try/except` around `client.messages.create`. A network error or API overload in one batch raises out of `run()`. Later batches and the report note are then lost for that run, and `job_summary.md` isn't written.
**Proposal:** catch `anthropic.APIError` per batch, log it, count those tasks as skipped and continue. Add one retry with a short backoff for overload (529) and rate limit (429) errors.

### 1.3 Silent failures (Done)
Also fixed: an expired TickTick token used to look like "nothing to do", because every list read failed quietly.

When the TickTick token expires or the Anthropic key runs out, the agent fails quietly in `logs/`, and new tasks stop being processed without you noticing.
**Proposal:** a health line at the top of the `🤖 Inbox triage` note ("Last successful run: 14:20"). After N consecutive failed runs, send an alert you'll see: a TickTick task with a reminder, or an email. Also report Inbox tasks older than 1 hour that are still unprocessed.

### 1.4 First live run (to do on the Pi)
Checklist: README, "6. First live run".
The new version has only run against fakes. Run `python -m scripts.check_ticktick`, then a few `--dry-run` runs on the Pi, and review `logs/changes.jsonl` before switching to live writes.

## 2. Collect new tasks without friction

### 2.1 Split multi-task captures
"kupić mleko, zadzwonić do dentysty, wysłać raport" captured as one Inbox entry should become three tasks. Claude proposes the split, and code checks that every fragment comes from the original text (same rule as the faithfulness guard). The original is completed, with a comment listing the new tasks.

### 2.2 Capture from meeting notes (Wispr Flow) (Done: routines/meeting_action_items.md, runs as a scheduled Claude task)
Action items from Wispr Flow meeting notes, and voice notes in the scratchpad, become Inbox tasks with a link back to the meeting. Only items assigned to you are taken, and each meeting is processed once (keep processed meeting IDs in state).

### 2.3 Capture from email (Done)
TickTick already gives you an address that forwards emails into the Inbox. Document it in the README, and teach the agent to clean forwarded emails: drop signatures and quoted history, and keep the sender, the subject and the link.

### 2.4 Outlook meetings without screenshots (Done: OUTLOOK_ICS_URL)
Meetings reach the meetings list only by hand or from screenshots, so the scheduler can't see the rest of your calendar. Read the calendar through an ICS subscription URL, or TickTick's subscribed-calendar API if it's exposed, and treat those events as busy time only (never as tasks).

### 2.5 Faster pickup (Done: 2-minute cron, 2-minute quiet period)
Inbox tasks wait 10 minutes and cron runs every 10 minutes, so pickup can take up to 20 minutes. Use a 5-minute cron for the Inbox only, with the 10-minute "still typing" wait unchanged. The full pass over all lists can stay at 10 minutes.

## 3. Manage the day

### 3.1 Roll over missed tasks
A task the agent scheduled that wasn't done ends up overdue. Each morning, move agent-scheduled tasks that are overdue (tracked in `changes.jsonl`) to the next free slot. Add a comment, and stop after 3 rollovers: the task then gets a `❓ Still relevant?` question instead.

### 3.2 Priority- and deadline-aware scheduling
Today every task gets the earliest free slot, whatever its priority.
- High-priority tasks should claim earlier slots.
- A deadline written in the text ("do piątku", "by Friday") should become an upper limit.
- If no slot fits before the deadline, say so in the comment instead of scheduling the task after it.

### 3.3 Don't fill the day to 100%
Add a daily cap per window (for example, 6 h of work tasks) and a 10–15 minute buffer between tasks, so one overrun doesn't push the rest of the day out.

### 3.4 Daily brief and evening review
Write a morning note or email that shows:
- today's timeline (meetings and scheduled tasks),
- your top 3 by priority,
- conflicts,
- tasks still waiting in Inbox.

An optional evening note lists what was done, what rolled over and what's waiting on your answer. This can feed the existing morning-brief and 3-day planner skills.

### 3.5 Weekly review of stale tasks
List tasks untouched for 30+ days, with no date, per list. Keep, schedule or delete is your call; the agent only lists them.

## 4. Learn from your corrections

### 4.1 Learn list choices
When you drag a filed task to a different list, the agent can see it on the next run: its list no longer matches `changes.jsonl`. Log these corrections, suggest new `keyword_rules` in the report note, and add recent corrections as live examples in the triage prompt.

### 4.2 Better duration estimates
Compare estimated lengths with what actually happened (completion time vs. scheduled start, or focus sessions). Adjust the default per list and per kind of task ("calls are usually 15 min").

### 4.3 Undo command
`python -m scripts.undo <task_id>` (or `--last-run`) restores title, description, priority, tags, list and dates from `logs/changes.jsonl`. The log already has the data.

## Suggested order

1. 1.1, 1.2, 1.3 and 1.4: reliability and the Inbox dead end.
2. 3.1 and 3.3: the schedule stays realistic.
3. 2.1 and 2.5: capture.
4. 4.1 and 4.3: trust and corrections.
5. Everything else as needed.
