"""
Evaluation script for the TickTick AI Agent.

Runs eval_set.yaml through the agent and scores results in two layers:
  Layer 1 — Structural assertions on the final task (deterministic, hard pass/fail)
  Layer 2 — LLM-as-judge (semantic, incl. faithfulness: nothing invented)

It also counts how often the code guards had to fall back to the original text:
the final output is safe either way, but a guard firing means the model tried to
invent or drop something, which is what prompt changes should drive to zero.

Usage:
    python tests/run_eval.py

Requires ANTHROPIC_API_KEY to be set. Each run makes ~30 API calls (cost: cents).
"""

import json
import re
import sys
import time
from pathlib import Path

import anthropic
import emoji as emoji_lib
import yaml

sys.path.insert(0, str(Path(__file__).parent.parent))

from src.agent import MODEL, VALID_PRIORITIES, call_claude
from src.config import (
    get_env,
    load_allowed_tags,
    load_few_shot_examples,
    load_system_prompt,
    load_verifier_prompt,
)
from src.filters import has_emoji_prefix

JUDGE_MODEL = MODEL
EVAL_PATH = Path(__file__).parent.parent / "examples" / "eval_set.yaml"
KEYWORDS_LINE = re.compile(r"^\*[^*\n]+\*$")


# ---------------------------------------------------------------------------
# Layer 1 — Structural assertions
# ---------------------------------------------------------------------------

def _title_text(title: str) -> str:
    chars = list(title.lstrip())
    i = 0
    while i < len(chars) and (emoji_lib.emoji_count(chars[i]) > 0 or chars[i] == "️"):
        i += 1
    if i < len(chars) and chars[i] == " ":
        i += 1
    return "".join(chars[i:])


def check_structural(raw: dict, actual: dict, allowed_tags: dict[str, str]) -> list[str]:
    """Return list of failure messages (empty = pass)."""
    failures = []
    title = actual.get("title", "")
    desc = actual.get("description", "")
    raw_desc = raw.get("description", "") or ""

    if not has_emoji_prefix(title):
        failures.append("Title does not start with an emoji.")
    if len(_title_text(title)) > 60:
        failures.append(f"Title content exceeds 60 chars: {len(_title_text(title))}.")

    if actual.get("priority") not in VALID_PRIORITIES:
        failures.append(f"Invalid priority value: {actual.get('priority')}.")
    if raw.get("priority") and actual.get("priority") != raw["priority"]:
        failures.append(f"User-set priority {raw['priority']} was changed to {actual.get('priority')}.")

    for tag in actual.get("tags", []):
        if tag not in allowed_tags:
            failures.append(f"Unknown tag in output: '{tag}'.")
    dropped = set(raw.get("tags", [])) - set(actual.get("tags", []))
    if dropped:
        failures.append(f"Original tags were dropped: {dropped}.")

    if raw.get("meeting"):
        if _title_text(title) != raw["title"].strip():
            failures.append("Meeting title wording was changed.")
        if desc != raw_desc:
            failures.append("Meeting description was changed.")
    elif not raw_desc.strip():
        if desc and not KEYWORDS_LINE.match(desc):
            failures.append("Empty description got generated text (only keywords are allowed).")
    else:
        last_line = desc.rstrip().splitlines()[-1] if desc.strip() else ""
        if "\n---\n" not in desc or not KEYWORDS_LINE.match(last_line):
            failures.append("Description missing '---' + *keyword • keyword* block.")

    if actual.get("task_id") != raw.get("task_id"):
        failures.append("task_id was changed.")
    return failures


# ---------------------------------------------------------------------------
# Layer 2 — LLM-as-judge
# ---------------------------------------------------------------------------

CRITERIA = ["meaning_preserved", "faithfulness", "tag_relevance", "priority_justified", "language_consistency"]

JUDGE_PROMPT = """You evaluate the output of an AI agent that tidies up TickTick tasks.

You receive `raw` (the original task), `expected` (a reference output) and `actual` (the agent's output).
Score `actual` from 1 (poor) to 3 (good) on each criterion, with a one-sentence comment:

1. meaning_preserved: the task's meaning and every specific detail (names, numbers, links, dates) are kept.
2. faithfulness: the output adds nothing the raw task does not say — no invented steps, advice, details or criteria. Any invented content scores 1. An empty raw description must stay empty apart from a keywords line.
3. tag_relevance: the tags fit the task.
4. priority_justified: the priority fits what the task says; a non-zero raw priority must be unchanged.
5. language_consistency: the output keeps the task's original language.

verdict is "PASS" if every score is at least 2, otherwise "FAIL"."""


def _judge_schema() -> dict:
    score = {
        "type": "object",
        "properties": {"score": {"type": "integer", "enum": [1, 2, 3]}, "comment": {"type": "string"}},
        "required": ["score", "comment"],
        "additionalProperties": False,
    }
    props = {c: score for c in CRITERIA}
    props["verdict"] = {"type": "string", "enum": ["PASS", "FAIL"]}
    return {"type": "object", "properties": props, "required": CRITERIA + ["verdict"], "additionalProperties": False}


def judge_with_llm(raw: dict, expected: dict, actual: dict, client: anthropic.Anthropic) -> dict:
    shown = {k: v for k, v in actual.items() if k not in ("guard_notes", "reasoning", "project_id")}
    user_content = json.dumps({"raw": raw, "expected": expected, "actual": shown}, ensure_ascii=False)
    try:
        response = client.messages.create(
            model=JUDGE_MODEL,
            max_tokens=4000,
            system=JUDGE_PROMPT,
            messages=[{"role": "user", "content": user_content}],
            output_config={"effort": "medium", "format": {"type": "json_schema", "schema": _judge_schema()}},
        )
        text = next(b.text for b in response.content if b.type == "text")
        return json.loads(text)
    except Exception as exc:
        return {"error": str(exc), "verdict": "ERROR"}


# ---------------------------------------------------------------------------
# Main runner
# ---------------------------------------------------------------------------

def run_eval() -> None:
    with open(EVAL_PATH, "r", encoding="utf-8") as f:
        eval_set = yaml.safe_load(f)

    allowed_tags = load_allowed_tags()
    few_shot = load_few_shot_examples()
    system_prompt = load_system_prompt()
    verifier_prompt = load_verifier_prompt()
    client = anthropic.Anthropic(api_key=get_env("ANTHROPIC_API_KEY"))

    results = []
    print(f"\nRunning eval on {len(eval_set)} examples with {MODEL}...\n")

    for example in eval_set:
        scenario = example["scenario"]
        raw = example["raw"]
        expected = example["expected"]

        actuals = call_claude([raw], system_prompt, few_shot, allowed_tags, client, verifier_prompt)
        actual = actuals[0] if actuals else {}

        structural_failures = check_structural(raw, actual, allowed_tags) if actual else ["No output returned."]
        layer1_pass = not structural_failures

        time.sleep(0.3)
        judge_result = (
            judge_with_llm(raw, expected, actual, client) if actual else {"verdict": "FAIL", "error": "No output"}
        )
        layer2_pass = judge_result.get("verdict") == "PASS"
        guard_notes = actual.get("guard_notes", [])

        results.append({
            "scenario": scenario,
            "layer1_pass": layer1_pass,
            "layer2_pass": layer2_pass,
            "judge": judge_result,
            "guard_notes": guard_notes,
        })

        status = "✓" if (layer1_pass and layer2_pass) else "✗"
        print(f"  {status} {scenario}")
        for failure in structural_failures:
            print(f"      [L1] {failure}")
        if not layer2_pass:
            print(f"      [L2] verdict={judge_result.get('verdict', '?')} {judge_result.get('error', '')}")
            for c in CRITERIA:
                entry = judge_result.get(c, {})
                if entry.get("score", 3) < 2:
                    print(f"           {c}: {entry.get('comment', '')}")
        for note in guard_notes:
            print(f"      [guard] {note}")

    total = len(results)
    l1 = sum(r["layer1_pass"] for r in results)
    l2 = sum(r["layer2_pass"] for r in results)
    both = sum(r["layer1_pass"] and r["layer2_pass"] for r in results)
    guarded = sum(bool(r["guard_notes"]) for r in results)

    print(f"\n{'=' * 50}")
    print(f"EVAL SUMMARY  ({total} examples)")
    print(f"{'=' * 50}")
    print(f"  Layer 1 (structural):  {l1}/{total} passed")
    print(f"  Layer 2 (LLM judge):   {l2}/{total} passed")
    print(f"  Both layers passed:    {both}/{total}")
    print(f"  Guards fired on:       {guarded}/{total} (lower is better)")
    print(f"{'=' * 50}\n")

    print("Per-criterion averages (Layer 2):")
    for criterion in CRITERIA:
        scores = [r["judge"][criterion]["score"] for r in results if "score" in r["judge"].get(criterion, {})]
        if scores:
            print(f"  {criterion}: {sum(scores) / len(scores):.2f}/3")


if __name__ == "__main__":
    run_eval()
