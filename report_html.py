#!/usr/bin/env python3
"""Build a single self-contained HTML page from a report folder, to browse the results visually.

    python report_html.py                          # latest report, models of the latest run
    python report_html.py --report reports/2026-12-01_214944
    python report_html.py --models deepseek/deepseek-v4-flash openai/gpt-6-luna
    python report_html.py --all-models

Reads the report's summary.csv, per_question.csv and scored.csv (written by report.py), plus the
answer texts from data/runs/*/results.jsonl, and writes <report>/results.html.
It does no scoring of its own: every number comes from report.py's CSVs.
"""
import argparse
import csv
import glob
import json
import os
from collections import Counter, defaultdict
from statistics import mean, median

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
VARIANTS = ["plain", "ste80", "ste100"]
TEMPLATE = os.path.join(BASE_DIR, "report_html_template.html")


def read_csv(path):
    with open(path, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def num(v):
    if v in (None, ""):
        return None
    try:
        return float(v)
    except ValueError:
        return None


def latest_dir(pattern):
    dirs = sorted(d for d in glob.glob(pattern) if os.path.isdir(d))
    return dirs[-1] if dirs else None


def load_answers(data_dir):
    """(session, model, question, variant, run) -> answer text."""
    out = {}
    for path in glob.glob(os.path.join(data_dir, "runs", "*", "results.jsonl")):
        session = os.path.basename(os.path.dirname(path))
        with open(path, encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                r = json.loads(line)
                variant = "ste80" if r.get("variant") == "ste" else r.get("variant")
                key = (r.get("session_id") or session, r["model"], r["question_id"], variant, str(r["run"]))
                out[key] = {"answer": r.get("answer") or "", "provider": r.get("provider")}
    return out


def pooled(rows):
    """Per-variant totals across all selected models (same rules as report.py)."""
    out = {}
    for v in VARIANTS:
        rs = [r for r in rows if r["variant"] == v]
        ok = [r for r in rs if r["valid"] == "True"]
        costs = [num(r["cost_usd"]) for r in rs if num(r["cost_usd"]) is not None]
        med = lambda k: (median(x) if (x := [num(r[k]) for r in ok if num(r[k]) is not None]) else None)
        facts = [num(r["facts_kept"]) for r in ok if num(r["facts_kept"]) is not None]
        missing = Counter(x for r in ok for x in r["missing_facts"].split("; ") if x)
        out[v] = {
            "n": len(rs), "invalid": len(rs) - len(ok),
            "wrong": sum(1 for r in ok if r["wrong_claims"]),
            "cost": sum(costs) if costs else None,
            "billed_med": med("billed_tokens"), "answer_med": med("answer_tokens"),
            "reasoning_med": med("reasoning_tokens"), "latency_med": med("latency_s"),
            "facts_mean": mean(facts) if facts else None,
            "missing": missing.most_common(),
        }
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--report", help="report folder (default: latest under reports/)")
    ap.add_argument("--data-dir", default=os.path.join(BASE_DIR, "data"))
    ap.add_argument("--questions", default=os.path.join(BASE_DIR, "questions.json"))
    ap.add_argument("--models", nargs="+", help="models to show (default: models of the latest run)")
    ap.add_argument("--all-models", action="store_true", help="show every model in the report")
    ap.add_argument("--out", help="output file (default: <report>/results.html)")
    args = ap.parse_args()

    report = args.report or latest_dir(os.path.join(BASE_DIR, "reports", "*"))
    if not report:
        raise SystemExit("No report found. Run report.py first.")
    with open(os.path.join(report, "report_info.json"), encoding="utf-8") as f:
        info = json.load(f)

    latest_run = latest_dir(os.path.join(args.data_dir, "runs", "*"))
    session = {}
    if latest_run and os.path.exists(os.path.join(latest_run, "session.json")):
        with open(os.path.join(latest_run, "session.json"), encoding="utf-8") as f:
            session = json.load(f)

    summary = read_csv(os.path.join(report, "summary.csv"))
    per_q = read_csv(os.path.join(report, "per_question.csv"))
    scored = read_csv(os.path.join(report, "scored.csv"))

    if args.all_models:
        models = sorted({r["model"] for r in summary})
    else:
        models = args.models or session.get("args", {}).get("models") or sorted({r["model"] for r in summary})
    models = [m for m in models if any(r["model"] == m for r in summary)]
    if not models:
        raise SystemExit("None of the selected models are in this report.")
    keep = set(models)

    with open(args.questions, encoding="utf-8") as f:
        questions = json.load(f)
    qids = {r["question_id"] for r in scored}
    questions = [{"id": q["id"], "question": q["question"],
                  "facts": [g if isinstance(g, list) else [g] for g in q.get("facts", [])],
                  "must_not_say": [m["note"] if isinstance(m, dict) else m for m in q.get("must_not_say", [])]}
                 for q in questions if q["id"] in qids]

    texts = load_answers(args.data_dir)
    answers = []
    for r in scored:
        if r["model"] not in keep:
            continue
        t = texts.get((r["session_id"], r["model"], r["question_id"], r["variant"], r["run"]), {})
        answers.append({
            "model": r["model"], "q": r["question_id"], "v": r["variant"], "run": int(r["run"]),
            "session": r["session_id"], "valid": r["valid"] == "True", "finish": r["finish_reason"],
            "cost": num(r["cost_usd"]), "billed": num(r["billed_tokens"]), "prompt": num(r["prompt_tokens"]),
            "answer_tokens": num(r["answer_tokens"]), "reasoning": num(r["reasoning_tokens"]),
            "latency": num(r["latency_s"]), "words": num(r["words"]), "ste": num(r["ste_score"]),
            "facts": num(r["facts_kept"]),
            "missing": [x for x in r["missing_facts"].split("; ") if x],
            "wrong": [x for x in r["wrong_claims"].split("; ") if x],
            "text": t.get("answer", ""), "provider": t.get("provider"),
        })

    def slim(rows, extra):
        out = []
        for r in rows:
            if r["model"] not in keep:
                continue
            d = {k: r[k] for k in extra}
            for k in ("n", "invalid", "wrong_answers", "cost_usd_total", "billed_tokens_median", "billed_tokens_min",
                      "billed_tokens_max", "prompt_tokens_median", "answer_tokens_median", "reasoning_tokens_median",
                      "facts_kept_mean", "ste_score_mean", "latency_s_mean"):
                d[k] = num(r[k])
            for k in ("missing_facts", "billed_vs_plain", "answer_vs_plain", "reasoning_vs_plain", "facts_vs_plain"):
                d[k] = r[k]
            out.append(d)
        return out

    payload = {
        "report": os.path.basename(os.path.normpath(report)),
        "generated_at": info.get("generated_at"),
        "runs_read": info.get("runs_read", []),
        "session": {k: session.get(k) for k in ("session_id", "started_at", "finished_at", "status", "totals", "counts")},
        "budget": session.get("args", {}).get("budget"),
        "runs_per_cell": session.get("args", {}).get("runs"),
        "max_tokens": session.get("args", {}).get("max_tokens"),
        "prompts": session.get("variants", {}),
        "models": models,
        "variants": VARIANTS,
        "questions": questions,
        "summary": slim(summary, ["model", "variant"]),
        "per_question": slim(per_q, ["model", "question_id", "variant"]),
        "pooled": pooled([r for r in scored if r["model"] in keep]),
        "answers": answers,
    }

    with open(TEMPLATE, encoding="utf-8") as f:
        html = f.read()
    data = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
    html = html.replace("/*__DATA__*/null", data)

    out = args.out or os.path.join(report, "results.html")
    with open(out, "w", encoding="utf-8") as f:
        f.write(html)
    print(f"Wrote {out}  ({len(models)} models, {len(answers)} answers, {len(html) / 1024:.0f} KB)")


if __name__ == "__main__":
    main()
