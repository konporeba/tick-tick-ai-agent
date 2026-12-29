# Features

[← Back to the README](../README.md)

[Tidying up](#tidying-up) · [Meetings](#meetings) · [Filing the Inbox](#filing-the-inbox) · [Finding a time](#finding-a-time) · [Following what it did](#following-what-it-did) · [What it does not do](#what-it-does-not-do)

## Tidying up

The agent works on unfinished tasks in the lists you allow, and only on those without an emoji at the start of the title. Each one gets:

- **One emoji** that shows what it is about.
- **A clear title** of at most 60 characters, in the language you wrote in.
- **A better description**, only when it needs one. A list of steps becomes a checklist. An empty description gets no invented text, only the keywords below.
- **2 to 5 keywords** under the description, to make searching easier.
- **A priority**, if you did not set one.
- **1 or 2 tags** from your own list in `config/allowed_tags.yaml`. If none fits, none is added.

### Rewriting without inventing

Claude may change the words but not the facts. Two checks enforce it:

1. **Code** refuses a title that adds a number, and a description that adds or drops a number or a link.
2. **A second call to Claude** reads the old and the new version of every changed text and looks for invented or lost steps, names, dates, advice and details.

If a title or a description fails, the original comes back. If the second check cannot run, the task is left alone until the next run.

## Meetings

A task is a meeting when it is in your meetings list, or when its description has a Teams, Zoom, Google Meet or Webex link. The agent adds an emoji and tags. The title, description, priority and time stay exactly as they are.

## Filing the Inbox

Off until you create `config/triage_rules.local.yaml`. Without it, tasks in the Inbox are only tidied.

A task waits at least 10 minutes in the Inbox first, so that you can finish typing. Then the first rule that fits decides:

1. **A meeting** goes to the meetings list.
2. **One of your keywords** sends the task to its list, if the keywords found point to only one list.
3. **Claude chooses**, using your description of each list and the latest task titles in it. Only a confident choice counts.
4. **Not sure:** the task stays in the Inbox, with a question in a comment.

To correct a choice or answer a question, drag the task to the right list. The agent does not read replies, and it does not touch the task again.

## Finding a time

Tasks filed to work, projects or personal get the earliest free slot.

| | Default |
| --- | --- |
| **Length** | Claude's estimate, from 15 minutes to 3 hours, or the length you wrote. 30 minutes when it cannot tell |
| **Work** | Monday to Friday, 8:00 to 17:00, with lunch from 12:30 to 13:00 kept free |
| **Personal and projects** | 17:00 to 22:00 on workdays, 8:00 to 22:00 at weekends |
| **Morning sport** | 6:00 to 8:00 is always left free |
| **How far** | Not sooner than 15 minutes from now, and up to 14 days ahead |

- **What counts as busy:** every task with a time in the allowed lists, future repeats included, and tasks filed in the same run. All-day tasks do not block time.
- **The date you chose:** a day you picked is kept, and only the hour is added. If that day is full, or no slot is free in the next 14 days, the date stays as it was. "Today, all day" is TickTick's default, so it counts as no choice.
- **Workouts** are filed but not scheduled, because you know best when to train.
- **Reminders:** an all-day reminder becomes one at the start time. A task without reminders gets none.

The hours can be changed, or scheduling switched off, in the `scheduling:` part of `config/triage_rules.local.yaml`.

## Following what it did

- **A comment on each task from the Inbox** says where it went and why, or asks the question.

  ```text
  🤖 Moved from Inbox to 🏠 Personal: mentions 'dentist'
  🗓 Scheduled Wed 16.12 18:00–19:00, 60 min (estimate). Move it if another time suits you better.
  ```

- **A note in TickTick**, `🤖 Inbox triage`, lists the last 7 days of filing. A planner, for example a Claude skill connected to TickTick, can read it.
- **`logs/changes.jsonl`** keeps every task before and after the change, so that you can put something back by hand.
- **`logs/job_summary.md`** describes the last run, including each time a check overruled Claude.

## What it does not do

- It does not delete or complete tasks.
- It does not read your calendar. A meeting in Outlook blocks time only when it is also a task in one of the allowed lists.
- It does not learn from corrections by itself. Add a keyword or a rule instead.
