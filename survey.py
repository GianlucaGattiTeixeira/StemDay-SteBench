#!/usr/bin/env python3
"""Build a blind email survey: each question answered once plain and once with the STE 80 prompt.

Each call is one request with no extra context:
  plain variant: [user: question]
  ste80 variant: [system: STE80_PROMPT, user: question]   (same prompt as ask_openrouter.py)

Usage (PowerShell):
  $env:OPENROUTER_API_KEY = "sk-or-..."
  python survey.py
  python survey.py --model google/gemini-3.5-flash-lite --seed 42

Output (a new folder every run, nothing is overwritten):
  data/surveys/<YYYY-MM-DD_HHMMSS>/
    by_question.md   (1) every question with both answers, labeled PLAIN / STE 80
    email.txt        (2) plain-text email to copy and paste; answers shown as A / B
    answer_key.json  which letter is STE for each question
    results.jsonl    one line per answer (tokens, cost, finish reason)
    raw/<call>.json  exact request + every attempt's full HTTP response
"""
import argparse
import json
import os
import random
import re
import sys
from datetime import datetime

from ask_openrouter import (STE80_PROMPT, append_jsonl, chat_with_retries, fetch_generation,
                            now_iso, write_json)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_MODEL = "google/gemini-3.5-flash-lite"
VARIANTS = {"plain": None, "ste80": STE80_PROMPT}
LABELS = {"plain": "PLAIN", "ste80": "STE 80"}

EMAIL_INTRO = """\
Subject: Quick survey: which answer is easier to read? (5 minutes)

Hi,

I am testing two ways to write answers to technical and general questions.
Below are 3 questions. Each question has two answers: Answer A and Answer B.
Please read both answers and reply to this email with your choices.

There are no right or wrong choices. I want your honest opinion.
"""

EMAIL_QUESTIONS = """\
Your answers for question {n}:
  1. Which answer is easier to understand? (A / B):
  2. Which answer would you rather get? (A / B):
  3. Optional: did either answer leave out something important? (one line):
"""

EMAIL_OUTRO = """\
Thank you for your time!
Please reply to this email with your choices for each question.
"""


def ask(api_key, model, question, system, max_tokens, retries):
    messages = [{"role": "system", "content": system}] if system else []
    messages.append({"role": "user", "content": question})
    payload = {"model": model, "messages": messages, "max_tokens": max_tokens, "usage": {"include": True}}
    data, attempts = chat_with_retries(api_key, payload, retries, lambda a: None)
    return payload, data, attempts


def plain_text(md):
    """Light cleanup so markdown reads well when pasted into an email. Applied to both answers equally."""
    text = re.sub(r"^#{1,6}\s*", "", md, flags=re.M)          # headings -> plain lines
    text = re.sub(r"\*\*(.+?)\*\*|__(.+?)__", lambda m: m.group(1) or m.group(2), text)  # bold
    text = re.sub(r"^(\s*)[*+]\s+", r"\1- ", text, flags=re.M)  # bullets -> "-"
    text = re.sub(r"^\s*([-*_])\1{2,}\s*$", "", text, flags=re.M)  # horizontal rules
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", default=DEFAULT_MODEL, help=f"OpenRouter model id (default {DEFAULT_MODEL})")
    ap.add_argument("--questions", default=os.path.join(BASE_DIR, "survey_questions.json"))
    ap.add_argument("--out-dir", default=os.path.join(BASE_DIR, "data", "surveys"))
    ap.add_argument("--seed", type=int, default=None, help="seed for the A/B order (default: random)")
    ap.add_argument("--max-tokens", type=int, default=8000)
    ap.add_argument("--retries", type=int, default=5)
    args = ap.parse_args()

    api_key = os.environ.get("OPENROUTER_API_KEY")
    if not api_key:
        sys.exit('Set OPENROUTER_API_KEY first (PowerShell: $env:OPENROUTER_API_KEY = "sk-or-...")')
    with open(args.questions, encoding="utf-8") as f:
        questions = json.load(f)

    seed = args.seed if args.seed is not None else random.randrange(10**6)
    rng = random.Random(seed)
    out = os.path.join(args.out_dir, datetime.now().strftime("%Y-%m-%d_%H%M%S"))
    os.makedirs(os.path.join(out, "raw"))
    print(f"Model {args.model}, seed {seed}. Saving to {out}")

    answers = {}  # (question id, variant) -> answer text
    total_cost = 0.0
    for q in questions:
        for variant, system in VARIANTS.items():
            print(f"  {q['id']} [{variant}]", flush=True)
            payload, data, attempts = ask(api_key, args.model, q["question"], system,
                                          args.max_tokens, args.retries)
            stats = fetch_generation(api_key, data.get("id")) if data else None
            call_id = f"{q['id']}_{variant}"
            write_json(os.path.join(out, "raw", call_id + ".json"),
                       {"request": payload, "attempts": attempts, "generation_stats": stats})
            if data is None:
                sys.exit(f"FAILED {call_id}: {attempts[-1]['error']} (raw response in {out})")

            choice = data["choices"][0]
            usage = data.get("usage") or {}
            cost = ((stats or {}).get("data") or {}).get("total_cost") or usage.get("cost")
            total_cost += cost or 0
            if choice.get("finish_reason") == "length":
                print("    WARNING: hit --max-tokens, answer is truncated", file=sys.stderr)
            answers[q["id"], variant] = (choice.get("message") or {}).get("content") or ""
            append_jsonl(os.path.join(out, "results.jsonl"), {
                "question_id": q["id"], "variant": variant, "model": args.model,
                "served_model": data.get("model"), "question": q["question"], "system_prompt": system,
                "answer": answers[q["id"], variant], "finish_reason": choice.get("finish_reason"),
                "prompt_tokens": usage.get("prompt_tokens"), "completion_tokens": usage.get("completion_tokens"),
                "cost_usd": cost, "timestamp": now_iso()})

    # (1) by question, labeled
    lines = [f"# Survey answers by question\n\nModel: `{args.model}` · seed {seed} · {now_iso()}\n"]
    for n, q in enumerate(questions, 1):
        lines.append(f"\n---\n\n## Q{n} ({q['topic']}): {q['question']}\n")
        for variant in VARIANTS:
            lines.append(f"\n### {LABELS[variant]}\n\n{answers[q['id'], variant]}\n")
    with open(os.path.join(out, "by_question.md"), "w", encoding="utf-8") as f:
        f.write("".join(lines))

    # (2) blind email with random A/B order per question
    key = {"model": args.model, "seed": seed, "questions": {}}
    parts = [EMAIL_INTRO]
    for n, q in enumerate(questions, 1):
        order = list(VARIANTS)
        rng.shuffle(order)
        key["questions"][q["id"]] = {"A": order[0], "B": order[1], "ste80_is": "AB"[order.index("ste80")]}
        parts.append(f"\n{'=' * 60}\nQUESTION {n}: {q['question']}\n{'=' * 60}\n")
        for letter, variant in zip("AB", order):
            parts.append(f"\n----- Answer {letter} -----\n\n{plain_text(answers[q['id'], variant])}\n")
        parts.append("\n" + EMAIL_QUESTIONS.format(n=n))
    parts.append(f"\n{'=' * 60}\n\n{EMAIL_OUTRO}")
    with open(os.path.join(out, "email.txt"), "w", encoding="utf-8") as f:
        f.write("".join(parts))
    write_json(os.path.join(out, "answer_key.json"), key)

    print(f"Done. Cost ${total_cost:.4f}")
    print(f"  (1) {os.path.join(out, 'by_question.md')}")
    print(f"  (2) {os.path.join(out, 'email.txt')}")
    print(f"  key {os.path.join(out, 'answer_key.json')}")


if __name__ == "__main__":
    main()
