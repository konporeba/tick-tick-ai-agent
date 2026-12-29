# Running it

[← Back to the README](../README.md)

Any computer that is on during the day will do. The project itself runs on a Raspberry Pi.

## Setting up

**1. Get the code**

```bash
git clone https://github.com/konporeba/tick-tick-ai-agent.git
cd tick-tick-ai-agent
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

**2. Add the keys**

```bash
cp .env.example .env
```

| In `.env` | Where to get it |
| --- | --- |
| `TICKTICK_ACCESS_TOKEN` | TickTick on the web: your picture, then **Settings > Account > API Token** |
| `ANTHROPIC_API_KEY` | [console.anthropic.com](https://console.anthropic.com), under API keys |

<details>
<summary>Using an app from developer.ticktick.com instead of a personal token</summary>

Register an app there with the redirect address `http://localhost:8080/callback`. Add its `TICKTICK_CLIENT_ID` and `TICKTICK_CLIENT_SECRET` to `.env` and run this once. It opens a browser and writes `TICKTICK_ACCESS_TOKEN` for you.

```bash
python get_refresh_token.py
```

</details>

**3. Choose the lists.** Replace the IDs in `config/allowed_projects.yaml` with your own. The ID is in the address when you open a list in TickTick on the web. Keep `inbox` as it is, and mark your meetings list with `role: meetings`. Tasks in other lists are never read.

**4. Choose the tags** in `config/allowed_tags.yaml`. The names have to match TickTick exactly. The text beside each tells Claude when to use it.

**5. Check the connection.** This only reads:

```bash
python -m scripts.check_ticktick
```

**6. See what it would do.** This calls Claude but changes nothing in TickTick:

```bash
python -m src.main --dry-run
```

> The first real run tidies every unfinished task without an emoji in the allowed lists, so look through the dry run first. To start small, allow a single list.

When you are happy with it, leave out `--dry-run`.

## Filing the Inbox

```bash
cp config/triage_rules.example.yaml config/triage_rules.local.yaml
```

Fill in the list IDs, describe each list in a sentence, and add keywords if some words always mean the same list. The `scheduling:` part holds the hours and the time zone. Git ignores this file, because it is likely to contain names from your real tasks.

## Every 10 minutes

Open the schedule with `crontab -e` and add this line, with your own path:

```cron
*/10 6-23 * * * cd /path/to/tick-tick-ai-agent && venv/bin/python -m src.main >> logs/cron.log 2>&1
```

It runs from 6:00 to 23:50, in the time zone of the computer. Do one run by hand first, because it creates the `logs/` folder that this line writes to.

## Logs

| File | What is in it |
| --- | --- |
| `logs/agent.log` | Everything the agent did. A new file starts at 1 MB, and 5 old ones are kept |
| `logs/job_summary.md` | The last run |
| `logs/changes.jsonl` | Each task before and after, dry runs included |
| `logs/cron.log` | Errors from before the agent could start its own log |

## Changing how it writes

The instructions are plain text in `prompts/`. They mention their owner by name, so put in yours. Priorities, titles and the use of tags are described in `prompts/system_prompt.md`. After a change, run the [evaluation](architecture.md#testing).
