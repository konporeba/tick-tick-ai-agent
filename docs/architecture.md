# How it is built

[← Back to the README](../README.md)

One Python script that starts, does its work and ends. There is no server and no database: TickTick holds the tasks, and an emoji in the title says which ones the agent has handled.

## One run

```mermaid
sequenceDiagram
  participant A as Agent
  participant T as TickTick
  participant C as Claude
  A->>T: Unfinished tasks in the allowed lists
  Note over A: Keep those without an emoji.<br>None left? Stop here.
  A->>C: Up to 10 tasks at a time
  C-->>A: A suggestion for each
  Note over A: Apply the rules, throw out<br>added or lost numbers and links
  A->>C: Old and new text of each change
  C-->>A: Fine, or what is wrong
  Note over A: Choose the list and the time
  A->>T: Has the task changed meanwhile?
  A->>T: Update, move, comment
```

## Decisions worth knowing

- **Claude suggests and code decides.** The answer has to fit a JSON form set in the request, where tags and priorities can only be allowed values. Code then builds the final task from its parts.
- **A second look at every rewrite.** The writer and the checker are separate calls with separate instructions (`prompts/system_prompt.md`, `prompts/verifier_prompt.md`). A text that could not be checked is not saved.
- **The emoji is the memory.** There is no separate list of handled tasks, and it survives a new Raspberry Pi. It also means that a task you start with an emoji yourself is left alone.
- **Times are sent back unchanged.** Every update repeats the task's dates, reminders and repeats as they are in TickTick, and an error is logged if they come back different. Only a task being filed from the Inbox can get a new time.
- **You win over the agent.** Before saving, it reads the task again. If you changed it in the meantime, it waits for the next run.
- **Finding a time is plain code.** Claude only estimates the length. The slot comes from `src/scheduler.py`, so the same day always gives the same answer.
- **It costs little.** A run without new tasks makes no call. The instructions and examples are cached, and the model is Claude Haiku 5.5, which costs $0.10 per million tokens read and $0.50 per million written ([prices](https://platform.claude.com/docs/en/about-claude/pricing), December 2026).

## What leaves the Raspberry Pi

Claude gets the title, description, priority, tags and list name of new tasks. When it files the Inbox, it also gets up to 8 recent task titles from each list, but never your notes. Rules made from your real tasks stay in `config/triage_rules.local.yaml`, which Git ignores. Keys stay in `.env`.

## Where things are

| Part | Where |
| --- | --- |
| The run, step by step | `src/main.py` |
| Calls to Claude and the checks | `src/agent.py` |
| Which tasks to take, what is a meeting | `src/filters.py` |
| Choosing a list, comments, the note | `src/triage.py` |
| Finding a time | `src/scheduler.py` |
| TickTick API | `src/ticktick_client.py` |
| Settings and keys | `src/config.py` |
| Instructions for Claude | `prompts/` |
| Examples sent with every call | `examples/few_shot.yaml` |
| Lists, tags and filing rules | `config/` |

[PLAN.md](../PLAN.md) is the first plan of the project, kept for history. Much of it has changed since.

## Testing

```bash
pip install pytest
python -m pytest
```

The tests use a stand-in for TickTick and for Claude, so they need no keys and change nothing.

```bash
python tests/run_eval.py
```

The evaluation is different: it sends 12 difficult examples to the real Claude, which costs a few cents. Code checks the form of each result, and Claude scores its meaning, tags, priority and language. It also counts how often the checks had to overrule Claude. Run it after changing a prompt.
