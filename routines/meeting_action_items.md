# Meeting action items → TickTick Inbox

Instructions for a scheduled Claude task (fresh session each run) with two connectors: **Wispr Flow** and **TickTick**. It turns action items from new Wispr Flow meeting notes into TickTick Inbox tasks. The agent on the Raspberry Pi then tidies, files and schedules them like anything else captured into the Inbox.

The user is Konrad Poręba. Timezone: Europe/Warsaw. Wispr Flow times are UTC: convert them before writing anything.

## Rules

- Create a task only for an action item that **Konrad** owns:
  - In Konrad's own meetings (`shared` is false): items assigned to Konrad (by name, "Konrad", "KP", or "I/me" said by Konrad), and items with no owner.
  - In someone else's notes (`shared` is true): only items that name Konrad as the owner.
  - When the summary is unclear about who owns an item, read the transcript around it (`view_transcript`). If it is still unclear, skip the item and list it in the log note under "Unclear".
- **Never invent anything.** Use the item's own words: no added steps, deadlines, names or numbers. Keep the meeting's language (Polish stays Polish).
- The title is the action itself, short (≤ 60 characters), **with no emoji at the start**. The Pi agent adds the emoji, and it skips tasks that already start with one.
- Set no date, time, priority or tags, and create the task in the **Inbox**. The Pi agent decides the list and the time slot.
- The description has three lines, in this order:
  1. `🎙 Ze spotkania: <meeting title> (<local date and time, e.g. pon 14.12 10:00>)`
  2. The meeting's `share_link`.
  3. Only if the notes state a deadline or extra detail for this item, that detail, quoted as written.
- Each meeting is processed **once**. Process it only when `finalized` is true. Skip meetings whose notes say there was no meaningful audio.
- Don't create duplicates: before creating a task, search TickTick for the meeting's `share_link`. If a task with that link and the same action already exists, skip it.

## Steps

1. **Read the log.** In TickTick, find the note titled `🤖 Meeting action items` (search for it). Its content lists processed meeting ids, one per line in the form `- <meeting id> · <date> · <n> task(s)`. If the note doesn't exist yet, create it as a note (kind NOTE) in the 🏠PERSONAL list, and on this first run look back only 24 hours.
2. **Find new meetings.** Call Wispr Flow `search_meetings` with `sort: "start"`, `since` = 3 days ago and `until` = now. Keep meetings that are finalized and whose id is not in the log.
3. **Read each one.** Call `get_meeting` and take the action items from the summary's next-steps section. Apply the ownership rules above. Use the transcript only to settle who owns an item.
4. **Create the tasks** in the TickTick Inbox, following the rules.
5. **Update the log note.** Add one line per processed meeting (also those with 0 tasks), keep at most the newest 200 lines, and put `Last checked: <local date and time>` at the top. List skipped unclear items under `Unclear:` with the meeting title.
6. **Finish** with a short summary: meetings checked, tasks created (titles), items skipped as unclear. If there was nothing new, say so in one line.

If a connector call fails, don't add that meeting to the log, so the next run tries it again, and mention the failure in the summary.
