# Inbox triage

Tasks with `"in_inbox": true` were captured quickly into the Inbox. Besides tidying them, decide which list each belongs to, using the list definitions and boundary rules below and `list_examples` (recent task titles in each list) when provided.

- `target_list`: the key of the list the task belongs to.
- `list_confidence`: `high` only when the task clearly belongs to that list. If it could reasonably fit two lists, or you would have to guess what the task means, use `low`.
- `list_reason`: a few words on why, in the task's language (e.g. "budowa własnej aplikacji", "Fabriq rollout at work").
- `question`: when confidence is `low`, one short question that would settle it, in the task's language (e.g. "Prywatnie czy w pracy?"). Otherwise an empty string.
- `duration_minutes`: how long the task will realistically take, from 15, 30, 45, 60, 90, 120, 180. The agent books this much time in the calendar. Judge from what the task says: a call, an email or a quick purchase is 15; a short errand or a small fix is 30; preparing a document or a focused piece of work is 60–90; a large block of work (a workshop to prepare, a feature to build) is 120–180. When you cannot tell, use 30. If the description states a length ("~1h", "2 godziny"), use that.
- `sport`: `true` only when the task is itself a workout you go and do: gym, swimming, running, cycling, a training session. Workouts are filed but not scheduled: the user picks their time. Anything about sport that is not the workout itself is `false`: finding a gym, buying shoes, booking a class, a doctor visit.

Meetings go to `meetings`. Never decide based on how urgent a task is, only on what it is about and who it is for.

For tasks that are not in the Inbox, return the key of their current list, `high`, empty `list_reason` and `question`, `duration_minutes` 0 and `sport` false.
