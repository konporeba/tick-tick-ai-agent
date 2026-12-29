<div align="center">

<img src="docs/images/logo.png" width="88" alt="">

# TickTick AI Agent

**Type the task any way you like. A few minutes later it is tidy, in the right list, and has a time in your day.**

A small Python agent that runs on a Raspberry Pi and looks after a TickTick Inbox.<br>
Claude suggests, and plain code decides what may be saved.

[All features](docs/features.md) · [How it is built](docs/architecture.md) · [Running it](docs/running-it.md)

</div>

![Seven rough Inbox notes on the left. On the right, the same tasks with clear titles, tags, a list and a time](docs/images/inbox.webp)

<sub>The pictures are illustrations, not TickTick screens. The tasks and Claude's answers are examples; the checks, lists and times come from running the agent's own code on them.</sub>

## Why it exists

Adding a task takes two seconds. Giving it a clear title, a list, tags, a priority and a free hour takes much longer, so the Inbox fills up with notes like *"swim"* and *"mleko chleb jajka"*. This agent does the second part.

## What happens to a task

### ✍️ It gets a clear title, and nothing you did not say

Titles and messy descriptions are rewritten in the task's own language. Every rewrite is then checked twice: code compares numbers and links, and a second call to Claude looks for anything added or lost. If a check fails, your own words stay. [More](docs/features.md#tidying-up)

![Two rewrites: a rambling note made short and saved, and one that lost a page number and was not saved](docs/images/rewrite.webp)

### 📂 It goes to the right list, or asks

Meetings are recognised by their link. Your own keywords come next, and Claude decides the rest. When it is not sure, the task stays in the Inbox with one short question in a comment. [More](docs/features.md#filing-the-inbox)

### 🗓️ It gets the first free time

Claude estimates how long the task takes, and code finds the earliest gap: work in work hours, private things after them, lunch and the morning workout left alone. Repeating tasks count as busy too. [More](docs/features.md#finding-a-time)

![Three days in a calendar, with four new tasks placed in the gaps between existing ones](docs/images/schedule.webp)

### 🔒 What you decided stays

| Yours | What the agent does |
| --- | --- |
| 🤝 **Meetings** | Adds an emoji and tags; title, description and time stay as they are |
| ⏰ **A time you set** | Never moves it |
| 🚩 **A priority you set** | Never changes it |
| 🏷️ **Your tags** | Never removes them |
| ✏️ **A task you are editing** | Leaves it for the next run |

Each filed task gets a comment saying where it went and why, and every change is written to a log with the task before and after. [More](docs/features.md#following-what-it-did)

## Under the hood

```mermaid
flowchart LR
  T[(TickTick)] -->|every 10 minutes| F[New tasks only]
  F --> C[Claude suggests]
  C --> G[Code checks<br>the rules]
  G --> V[Claude checks<br>the rewrites]
  V --> S[Code picks<br>list and time]
  S -->|update, move, comment| T
```

Claude never writes to TickTick. It fills in a fixed form, and code decides what to do with it. An emoji at the start of a title marks a task as handled, so none is processed twice, and a run with nothing new makes no call to Claude. [How it is built](docs/architecture.md)

| | Built with |
| --- | --- |
| **Agent** | Python, run by cron on a Raspberry Pi |
| **AI** | Claude Haiku 5.5, with answers in a fixed JSON form and prompt caching |
| **Tasks** | TickTick Open API |
| **Tests** | pytest without any network, and a separate evaluation with Claude as the judge |

## Try it

You need Python 3.10 or newer, a TickTick account and a key for the [Claude API](https://docs.claude.com/).

```bash
git clone https://github.com/konporeba/tick-tick-ai-agent.git
cd tick-tick-ai-agent
pip install -r requirements.txt
cp .env.example .env     # add your two keys
```

Put your own list IDs in `config/allowed_projects.yaml`, then see what it would do without changing anything in TickTick:

```bash
python -m src.main --dry-run
```

[Running it](docs/running-it.md) covers the keys, filing the Inbox and the schedule.

## Status

It is a personal project that runs on one Raspberry Pi. The prompts and default lists are set up for its owner, and they are plain text files, so they are easy to change.

## Licence

[MIT](LICENSE)
