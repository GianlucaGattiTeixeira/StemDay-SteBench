#!/usr/bin/env python3
"""Score every saved run and compare plain vs STE 80 vs STE 100 per model and per question.

    python report.py [--data-dir data] [--questions questions.json]

Reads data/runs/*/results.jsonl (all runs) and writes a NEW folder each time:
  reports/<YYYY-MM-DD_HHMMSS>/
    report_info.json  which runs were read, what was excluded and why
    scored.csv        one row per answer: tokens, cost, STE score, facts kept/missing, wrong claims
    summary.csv       one row per model+variant: median / min / max / mean per token metric, cost, deltas
    per_question.csv  same, split by question, so you see where STE helps and where it breaks
    answers.md        readable document: summary tables, then each question with every answer

Excluded from the stats (listed in report_info.json):
  - auto-router models (openrouter/...): a different model answers each call
  - answers to a question whose text changed in questions.json, or that is no longer there
  - answers made with a system prompt that differs from the current one for that variant

Token metrics (all counted separately, never merged away):
  billed_tokens    = prompt_tokens + completion_tokens  (everything the call cost)
  prompt_tokens    = input: question (+ STE system prompt)
  answer_tokens    = visible answer
  reasoning_tokens = hidden thinking (part of completion, billed)
Deltas vs plain compare MEDIANS, so one runaway answer does not drive the result.
Cost is the sum over ALL calls in the group, including truncated ones, because you paid for them.

Truncated (finish_reason=length) and empty answers are counted as "invalid" and left out of the stats.

questions.json fields read here (edit and re-run for free, no API calls):
  "facts":        each item is a string or a list of alternatives; any alternative counts as kept.
                  e.g. ["version", ["ttl", "time to live"]]
  "must_not_say": regexes (case-insensitive) for known wrong claims; a string, or
                  {"pattern": "...", "note": "why it is wrong"}. A match marks the answer as wrong.
"""
import argparse
import csv
import glob
import json
import os
import re
from collections import Counter, defaultdict
from datetime import datetime
from statistics import mean, median

from ask_openrouter import BASE_DIR, VARIANTS, variant_name
from ste_check import check

TOKENS = ["billed_tokens", "prompt_tokens", "answer_tokens", "reasoning_tokens"]
VARIANT_RANK = {v: i for i, v in enumerate(VARIANTS)}  # plain, ste80, ste100


# ---------- loading ----------

def load_records(data_dir):
    records, runs = [], []
    for path in sorted(glob.glob(os.path.join(data_dir, "runs", "*", "results.jsonl"))):
        session = os.path.basename(os.path.dirname(path))
        runs.append(session)
        with open(path, encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    r = json.loads(line)
                    r.setdefault("session_id", session)
                    r["variant"] = variant_name(r["variant"])  # old "ste" rows are STE 80
                    records.append(r)
    return records, runs


def exclusion_reason(r, questions_by_id):
    if r["model"].startswith("openrouter/"):
        return "auto-router model"
    q = questions_by_id.get(r["question_id"])
    if q is None:
        return "question no longer in questions.json"
    if q["question"] != r.get("question"):
        return "question text changed since this answer"
    if r["variant"] in VARIANTS and VARIANTS[r["variant"]] != r.get("system_prompt"):
        return "system prompt changed since this answer"
    return None


# ---------- scoring ----------

def facts_result(answer, facts):
    low = answer.lower()
    groups = [[f] if isinstance(f, str) else list(f) for f in facts]
    missing = [g[0] for g in groups if not any(alt.lower() in low for alt in g)]
    kept = 1 - len(missing) / len(groups) if groups else None
    return kept, missing


def wrong_claims(answer, rules):
    found = []
    for rule in rules:
        pattern, note = (rule, rule) if isinstance(rule, str) else (rule["pattern"], rule.get("note", rule["pattern"]))
        if re.search(pattern, answer, re.I):
            found.append(note)
    return found


def score_rows(records, questions_by_id):
    rows = []
    for r in records:
        q = questions_by_id.get(r["question_id"], {})
        answer = r.get("answer") or ""
        ste = check(answer)
        kept, missing = facts_result(answer, q.get("facts", []))
        wrong = wrong_claims(answer, q.get("must_not_say", []))
        prompt = r.get("prompt_tokens") or 0
        completion = r.get("completion_tokens") or 0
        answer_tokens = r.get("answer_tokens")
        rows.append({
            "session_id": r["session_id"],
            "model": r["model"], "question_id": r["question_id"], "variant": r["variant"], "run": r["run"],
            "valid": bool(answer) and r.get("finish_reason") != "length",
            "finish_reason": r.get("finish_reason"),
            "cost_usd": r.get("cost_usd"),
            "billed_tokens": prompt + completion,
            "prompt_tokens": prompt,
            # some providers report reasoning > completion; treat that answer count as unknown
            "answer_tokens": answer_tokens if answer_tokens is not None and answer_tokens >= 0 else None,
            "reasoning_tokens": r.get("reasoning_tokens") or 0,
            "completion_tokens": completion,
            "latency_s": r.get("latency_s"),
            "words": ste["words"], "ste_score": ste["score"], "ste_issues": len(ste["issues"]),
            "facts_kept": None if kept is None else round(kept, 2),
            "missing_facts": "; ".join(missing),
            "wrong_claims": "; ".join(wrong),
        })
    return rows


# ---------- stats ----------

def stats(vals):
    vals = [v for v in vals if v is not None]
    if not vals:
        return None
    return {"median": round(median(vals), 2), "min": round(min(vals), 2),
            "max": round(max(vals), 2), "mean": round(mean(vals), 2)}


def spread(st):
    return f"{st['median']:g} ({st['min']:g}-{st['max']:g})" if st else "-"


def pct(new, old):
    return f"{(new - old) / old * 100:+.0f}%" if new is not None and old else ""


def diff(new, old):
    return f"{new - old:+.2f}" if new is not None and old is not None else ""


def money(v):
    return "-" if v is None else f"${v:.4f}"


def summarize(rs):
    ok = [r for r in rs if r["valid"]]
    costs = [r["cost_usd"] for r in rs if r["cost_usd"] is not None]
    s = {"n": len(rs), "invalid": len(rs) - len(ok), "wrong_answers": sum(1 for r in ok if r["wrong_claims"]),
         "cost_usd_total": round(sum(costs), 6) if costs else None,
         "calls_without_cost": len(rs) - len(costs)}
    for m in TOKENS:
        st = stats([r[m] for r in ok])
        s[f"{m}_spread"] = spread(st)
        for k in ("median", "min", "max", "mean"):
            s[f"{m}_{k}"] = st[k] if st else None
    for m in ("facts_kept", "ste_score", "latency_s"):
        st = stats([r[m] for r in ok])
        s[f"{m}_mean"] = st["mean"] if st else None
    missing = Counter(x for r in ok for x in r["missing_facts"].split("; ") if x)
    s["missing_facts"] = "; ".join(f"{k} x{v}" for k, v in missing.most_common())
    return s


def grouped(rows, key_fn):
    groups = defaultdict(list)
    for r in rows:
        groups[key_fn(r)].append(r)
    out = {k: summarize(rs) for k, rs in groups.items()}
    for key, s in out.items():  # key always ends with the variant
        base = out.get(key[:-1] + ("plain",))
        if base is s:
            base = None
        s["billed_vs_plain"] = pct(s["billed_tokens_median"], base["billed_tokens_median"]) if base else ""
        s["answer_vs_plain"] = pct(s["answer_tokens_median"], base["answer_tokens_median"]) if base else ""
        s["reasoning_vs_plain"] = pct(s["reasoning_tokens_median"], base["reasoning_tokens_median"]) if base else ""
        s["facts_vs_plain"] = diff(s["facts_kept_mean"], base["facts_kept_mean"]) if base else ""
    return out


# ---------- output ----------

def write_csv(path, dicts):
    if not dicts:
        return
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(dicts[0]))
        w.writeheader()
        w.writerows(dicts)


def fmt(v):
    return "-" if v is None or v == "" else str(v)


def print_table(headers, rows):
    widths = [max(len(h), *(len(fmt(r[i])) for r in rows)) for i, h in enumerate(headers)]
    print("  ".join(h.ljust(w) for h, w in zip(headers, widths)))
    for r in rows:
        print("  ".join(fmt(v).ljust(w) for v, w in zip(r, widths)))


def md_table(headers, rows):
    cell = lambda v: fmt(v).replace("|", "\\|")
    lines = ["| " + " | ".join(headers) + " |", "|" + "---|" * len(headers)]
    lines += ["| " + " | ".join(cell(v) for v in r) + " |" for r in rows]
    return "\n".join(lines) + "\n"


SUMMARY_HEADERS = ["model", "variant", "n", "invalid", "wrong", "cost", "billed med (min-max)", "billed vs plain",
                   "prompt", "answer med (min-max)", "answer vs plain", "reasoning med (min-max)",
                   "reasoning vs plain", "facts", "facts vs plain", "ste"]


def summary_cells(model, variant, s):
    return [model, variant, s["n"], s["invalid"], s["wrong_answers"], money(s["cost_usd_total"]),
            s["billed_tokens_spread"], s["billed_vs_plain"], s["prompt_tokens_median"],
            s["answer_tokens_spread"], s["answer_vs_plain"], s["reasoning_tokens_spread"], s["reasoning_vs_plain"],
            s["facts_kept_mean"], s["facts_vs_plain"], s["ste_score_mean"]]


QUESTION_HEADERS = ["question", "variant", "n", "invalid", "wrong", "cost", "billed med (min-max)",
                    "billed vs plain", "answer med", "reasoning med", "facts", "facts vs plain", "missing facts"]


def question_cells(qid, variant, s):
    return [qid, variant, s["n"], s["invalid"], s["wrong_answers"], money(s["cost_usd_total"]),
            s["billed_tokens_spread"], s["billed_vs_plain"], s["answer_tokens_median"], s["reasoning_tokens_median"],
            s["facts_kept_mean"], s["facts_vs_plain"], s["missing_facts"]]


def quote(text):
    return "\n".join("> " + line if line.strip() else ">" for line in text.splitlines())


def write_markdown(path, records, rows, summary, per_q, qorder, excluded_counts):
    by_q = defaultdict(list)
    for rec, row in zip(records, rows):
        by_q[rec["question_id"]].append((rec, row))

    with open(path, "w", encoding="utf-8") as f:
        f.write(f"# STE benchmark: questions and answers\n\nGenerated {datetime.now():%Y-%m-%d %H:%M}.\n\n")
        f.write("- **plain**: only the question, no system prompt.\n")
        for name, prompt in VARIANTS.items():
            if prompt:
                f.write(f"- **{name}**: same question, with this system prompt:\n\n{quote(prompt)}\n\n")
        f.write("Tokens: billed = prompt + answer + reasoning. Values are median (min-max) over valid runs; "
                "\"vs plain\" compares medians. \"wrong\" = answers matching a must-not-say rule. "
                "Cost = sum over all calls, including invalid ones.\n")
        if excluded_counts:
            f.write("\nExcluded from this report: "
                    + "; ".join(f"{n} × {reason}" for reason, n in excluded_counts.items()) + ".\n")

        f.write("\n## Summary\n\n")
        f.write(md_table(SUMMARY_HEADERS, [summary_cells(m, v, s) for (m, v), s in summary]))

        f.write("\n## Per question\n")
        for model in sorted({k[0] for k, _ in per_q}):
            f.write(f"\n### {model}\n\n")
            f.write(md_table(QUESTION_HEADERS, [question_cells(q, v, s) for (m, q, v), s in per_q if m == model]))

        f.write("\n## Answers\n")
        for qid in qorder:
            if qid not in by_q:
                continue
            items = sorted(by_q[qid], key=lambda x: (x[0]["model"], x[0]["run"], VARIANT_RANK.get(x[0]["variant"], 9)))
            f.write(f"\n---\n\n### {qid}\n\n**Question:** {items[0][0]['question']}\n")
            for rec, row in items:
                f.write(f"\n#### {rec['model']} · run {rec['run']} · {rec['variant']}\n\n")
                served = rec.get("served_model")
                if served and served != rec["model"]:
                    f.write(f"Answered by: `{served}`  \n")
                f.write(f"Session `{rec['session_id']}`" + (f" · raw: `{rec['raw_file']}`" if rec.get("raw_file") else "")
                        + "  \n")
                f.write(f"Cost {money(row['cost_usd'])} · tokens: {row['billed_tokens']} billed = "
                        f"{row['prompt_tokens']} prompt + {fmt(row['answer_tokens'])} answer + "
                        f"{row['reasoning_tokens']} reasoning · STE score {row['ste_score']} · "
                        f"facts kept {fmt(row['facts_kept'])}")
                if row["missing_facts"]:
                    f.write(f" · missing: {row['missing_facts']}")
                f.write("\n\n")
                if row["wrong_claims"]:
                    f.write(f"**WRONG CLAIM:** {row['wrong_claims']}\n\n")
                if rec.get("answer"):
                    f.write(quote(rec["answer"]) + "\n")
                else:
                    f.write(f"_(no answer, finish_reason={rec.get('finish_reason')})_\n")
                if rec.get("finish_reason") == "length" and rec.get("answer"):
                    f.write("\n_(truncated: hit --max-tokens)_\n")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", default=os.path.join(BASE_DIR, "data"))
    ap.add_argument("--questions", default=os.path.join(BASE_DIR, "questions.json"))
    ap.add_argument("--reports-dir", default=os.path.join(BASE_DIR, "reports"))
    args = ap.parse_args()

    with open(args.questions, encoding="utf-8") as f:
        questions = json.load(f)
    questions_by_id = {q["id"]: q for q in questions}
    all_records, runs = load_records(args.data_dir)
    if not all_records:
        raise SystemExit(f"No results found under {os.path.join(args.data_dir, 'runs')}")

    records, excluded = [], []
    for r in all_records:
        reason = exclusion_reason(r, questions_by_id)
        if reason:
            excluded.append({"session_id": r["session_id"], "model": r["model"], "question_id": r["question_id"],
                             "variant": r["variant"], "run": r["run"], "reason": reason})
        else:
            records.append(r)
    excluded_counts = dict(Counter(e["reason"] for e in excluded))
    if not records:
        raise SystemExit(f"All {len(all_records)} results were excluded: {excluded_counts}")

    rows = score_rows(records, questions_by_id)
    qorder = [q["id"] for q in questions]
    qrank = {q: i for i, q in enumerate(qorder)}
    summary = sorted(grouped(rows, lambda r: (r["model"], r["variant"])).items(),
                     key=lambda kv: (kv[0][0], VARIANT_RANK.get(kv[0][1], 9)))
    per_q = sorted(grouped(rows, lambda r: (r["model"], r["question_id"], r["variant"])).items(),
                   key=lambda kv: (kv[0][0], qrank[kv[0][1]], VARIANT_RANK.get(kv[0][2], 9)))

    stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    out_dir, i = os.path.join(args.reports_dir, stamp), 1
    while os.path.exists(out_dir):
        out_dir, i = os.path.join(args.reports_dir, f"{stamp}_{i}"), i + 1
    os.makedirs(out_dir)

    write_csv(os.path.join(out_dir, "scored.csv"), rows)
    write_csv(os.path.join(out_dir, "summary.csv"), [{"model": m, "variant": v, **s} for (m, v), s in summary])
    write_csv(os.path.join(out_dir, "per_question.csv"),
              [{"model": m, "question_id": q, "variant": v, **s} for (m, q, v), s in per_q])
    write_markdown(os.path.join(out_dir, "answers.md"), records, rows, summary, per_q, qorder, excluded_counts)
    with open(os.path.join(out_dir, "report_info.json"), "w", encoding="utf-8") as f:
        json.dump({"generated_at": datetime.now().isoformat(), "runs_read": runs,
                   "answers_used": len(records), "answers_excluded": len(excluded),
                   "excluded_counts": excluded_counts, "excluded": excluded}, f, ensure_ascii=False, indent=2)

    print(f"Read {len(all_records)} answers from {len(runs)} run(s); used {len(records)}.")
    for reason, n in excluded_counts.items():
        print(f"  excluded {n}: {reason}")
    print("\nSUMMARY (tokens: median (min-max) over valid runs)\n")
    print_table(SUMMARY_HEADERS, [summary_cells(m.split("/")[-1], v, s) for (m, v), s in summary])
    for model in sorted({k[0] for k, _ in per_q}):
        print(f"\nPER QUESTION: {model}\n")
        print_table(QUESTION_HEADERS[:-1], [question_cells(q, v, s)[:-1] for (m, q, v), s in per_q if m == model])
    print(f"\nWrote {out_dir}")


if __name__ == "__main__":
    main()
