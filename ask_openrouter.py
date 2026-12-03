#!/usr/bin/env python3
"""Ask OpenRouter models each question with and without an STE-80 system prompt, and store everything.

Each call is exactly one request with no extra context:
  plain  variant: [user: question]
  ste80  variant: [system: STE80_PROMPT, user: question]   (80% STE + keep identifiers/conditions)
  ste100 variant: [system: STE100_PROMPT, user: question]  (the article's strict one-liner)

Limit spending with --budget 2.00 (stops this session once its cost reaches $2.00).

Usage (PowerShell):
  $env:OPENROUTER_API_KEY = "sk-or-..."
  python ask_openrouter.py --list-free                         # show free model ids
  python ask_openrouter.py --models a/model b/model:free       # run the benchmark
  python ask_openrouter.py --models a/model@low b/model@high   # set the reasoning effort per model
  python report.py                                             # score + summarize

Storage (nothing is ever overwritten; every run gets its own dated folder):
  data/runs/<YYYY-MM-DD_HHMMSS>/
    session.json    this run: options, questions, prompts, progress, total tokens and $
    results.jsonl   one line per good answer (readable index, rebuildable from raw/)
    errors.jsonl    one line per failed attempt (each retry too)
    raw/<call>.json exact request + every attempt's full HTTP response + generation stats

Resume: calls already answered in ANY earlier run are skipped. A call is identified by
model + question text + system prompt + variant + run number, so editing a question or the
STE prompt makes new calls instead of reusing old answers.
The API key is never written to disk. Only the standard library is used.
"""
import argparse
import glob
import hashlib
import http.client
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
API = os.environ.get("STE_BENCH_API_BASE", "https://openrouter.ai/api/v1")  # override only for testing

STE80_PROMPT = (
    "Write about 80% of the way to ASD-STE100 Simplified Technical English: "
    "short sentences, active voice, one instruction per sentence, no filler. "
    "Keep every identifier, file name, version number, command, flag, and error "
    "message exactly as written. Keep every condition: if, unless, only, not. "
    "If a tradeoff matters, state it in one sentence instead of removing it. "
    "Do not claim formal ASD-STE100 compliance."
)
# The article's strict mode, word for word: no protection for identifiers or conditions.
STE100_PROMPT = "Write in strict ASD-STE100 Simplified Technical English."

# variant name -> system prompt (None = no system message at all)
VARIANTS = {"plain": None, "ste80": STE80_PROMPT, "ste100": STE100_PROMPT}
# old variant names in saved data -> current name (the first runs called STE 80 just "ste")
VARIANT_ALIASES = {"ste": "ste80"}


# allowed values for the "@effort" suffix of a --models id (OpenRouter's reasoning.effort)
REASONING_EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh")


def split_model(label):
    """'some/model@low' -> ('some/model', 'low'); 'some/model' -> ('some/model', None).

    The full label (suffix included) is what gets saved as "model", so runs of the same
    model at different efforts stay separate in results, resume and reports."""
    api_id, sep, effort = label.rpartition("@")
    return (api_id, effort) if sep else (label, None)


def variant_name(name):
    return VARIANT_ALIASES.get(name, name)

RETRYABLE_HTTP = (408, 429, 500, 502, 503, 504)
NETWORK_ERRORS = (OSError, http.client.HTTPException)  # URLError, timeouts, dropped connections


# ---------- helpers ----------

def now_iso():
    return datetime.now(timezone.utc).isoformat()


def short_hash(text):
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()[:12]


def call_key(model, question, system_prompt, variant, run):
    return (model, short_hash(question), short_hash(system_prompt), variant, run)


def write_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)  # atomic: a crash never leaves a half-written file


def append_jsonl(path, obj):
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(obj, ensure_ascii=False) + "\n")


def safe_name(text):
    return "".join(c if c.isalnum() or c in "-." else "_" for c in text)


# ---------- API ----------

def api_call(method, path, api_key=None, payload=None, timeout=300):
    """One HTTP request. Returns (status, headers, body); body is parsed JSON when possible, else text."""
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    data = None
    if payload is not None:
        data = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(API + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status, hdrs, raw = resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as e:
        status, hdrs, raw = e.code, dict(e.headers or {}), e.read()
    text = raw.decode("utf-8", errors="replace")
    try:
        return status, hdrs, json.loads(text)
    except json.JSONDecodeError:
        return status, hdrs, text


def retry_after(headers):
    for k, v in headers.items():
        if k.lower() == "retry-after":
            try:
                return min(float(v), 120)
            except ValueError:
                return None
    return None


def chat_with_retries(api_key, payload, retries, on_failed_attempt):
    """Returns (response_body or None, attempts). Every attempt keeps its full HTTP response."""
    attempts = []
    for n in range(1, retries + 1):
        started, t0 = now_iso(), time.monotonic()
        try:
            status, hdrs, body = api_call("POST", "/chat/completions", api_key, payload)
            error = None
        except NETWORK_ERRORS as e:
            status, hdrs, body, error = None, {}, None, f"{type(e).__name__}: {e}"
        latency = round(time.monotonic() - t0, 2)
        # OpenRouter can answer HTTP 200 with an error object (common on free models)
        ok = status == 200 and isinstance(body, dict) and bool(body.get("choices")) and "error" not in body
        if not ok and error is None:
            detail = body.get("error", body) if isinstance(body, dict) else body
            error = f"HTTP {status}: {str(detail)[:300]}"
        attempt = {"attempt": n, "started_at": started, "latency_s": latency, "http_status": status,
                   "headers": hdrs, "body": body, "error": error}
        attempts.append(attempt)
        if ok:
            return body, attempts
        on_failed_attempt(attempt)
        retryable = status is None or status == 200 or status in RETRYABLE_HTTP
        if not retryable or n == retries:
            return None, attempts
        wait = retry_after(hdrs) or 10 * 2 ** (n - 1)
        print(f"    {error} -> retry in {wait:g}s", file=sys.stderr)
        time.sleep(wait)
    return None, attempts


def fetch_generation(api_key, gen_id, tries=4):
    """Exact billed cost and native token counts. Free to call; can take a few seconds to appear."""
    if not gen_id:
        return {"unavailable": True, "reason": "no generation id"}
    last = {}
    for n in range(1, tries + 1):
        time.sleep(1.5 * n)
        try:
            status, _, body = api_call("GET", f"/generation?id={urllib.parse.quote(gen_id)}", api_key, timeout=30)
        except NETWORK_ERRORS as e:
            last = {"error": f"{type(e).__name__}: {e}"}
            continue
        if status == 200 and isinstance(body, dict) and body.get("data"):
            return body
        last = {"http_status": status, "body": body}
    return {"unavailable": True, **last}


def list_free_models():
    _, _, body = api_call("GET", "/models")
    for m in sorted(body["data"], key=lambda m: m["id"]):
        p = m.get("pricing") or {}
        try:
            free = float(p.get("prompt", 1)) == 0 and float(p.get("completion", 1)) == 0
        except ValueError:
            free = False
        if free and not m["id"].startswith("openrouter/"):  # skip auto-routers
            print(f"{m['id']:60} context={m.get('context_length')}")


# ---------- storage ----------

def load_questions(path, only=None):
    if not os.path.exists(path):
        sys.exit(f"Questions file not found: {path}")
    with open(path, encoding="utf-8") as f:
        questions = json.load(f)
    ids = [q["id"] for q in questions]
    dupes = {i for i in ids if ids.count(i) > 1}
    if dupes:
        sys.exit(f"Duplicate question ids in {path}: {sorted(dupes)}")
    if only:
        unknown = [i for i in only if i not in ids]
        if unknown:
            sys.exit(f"Unknown question id(s) for --only: {', '.join(unknown)}. Available: {', '.join(ids)}")
        questions = [q for q in questions if q["id"] in only]
    return questions


def load_done(data_dir):
    """Keys of every answered call in every earlier run."""
    done = set()
    for path in glob.glob(os.path.join(data_dir, "runs", "*", "results.jsonl")):
        with open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    r = json.loads(line)
                    done.add(call_key(r["model"], r["question"], r.get("system_prompt"),
                                      variant_name(r["variant"]), r["run"]))
                except (json.JSONDecodeError, KeyError):
                    pass
    return done


def new_session_dir(data_dir):
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    path, i = os.path.join(data_dir, "runs", stamp), 1
    while os.path.exists(path):
        path, i = os.path.join(data_dir, "runs", f"{stamp}_{i}"), i + 1
    os.makedirs(os.path.join(path, "raw"))
    return os.path.basename(path), path


# ---------- main ----------

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--models", nargs="+", help="OpenRouter model ids, e.g. some/model or some/model:free")
    ap.add_argument("--questions", default=os.path.join(BASE_DIR, "questions.json"))
    ap.add_argument("--only", nargs="+", metavar="ID",
                    help="ask only these question ids from the questions file, e.g. --only force-push")
    ap.add_argument("--data-dir", default=os.path.join(BASE_DIR, "data"))
    ap.add_argument("--runs", type=int, default=3, help="samples per model/question/variant (default 3)")
    ap.add_argument("--max-tokens", type=int, default=8000,
                    help="cap per answer, includes reasoning tokens (default 8000)")
    ap.add_argument("--delay", type=float, default=4.0, help="seconds between calls (free tier is rate limited)")
    ap.add_argument("--retries", type=int, default=5, help="attempts per call (default 5)")
    ap.add_argument("--max-fails", type=int, default=2,
                    help="skip a model for this session after this many failed calls in a row (default 2)")
    ap.add_argument("--budget", type=float, default=None, metavar="USD",
                    help="stop this session once its total cost reaches USD, e.g. --budget 2.00 "
                         "(the call in progress still finishes, so it can overshoot by one call)")
    ap.add_argument("--no-generation-stats", action="store_true",
                    help="do not fetch exact cost/native tokens after each call")
    ap.add_argument("--list-free", action="store_true", help="print free model ids and exit")
    args = ap.parse_args()

    if args.list_free:
        list_free_models()
        return
    if not args.models:
        ap.error("--models is required (use --list-free to find ids)")
    routers = [m for m in args.models if m.startswith("openrouter/")]
    if routers:
        ap.error(f"{', '.join(routers)}: auto-router ids pick a different model on each call, "
                 "which breaks the comparison. Name a specific model instead.")
    bad = [m for m in args.models if split_model(m)[1] not in (None, *REASONING_EFFORTS)]
    if bad:
        ap.error(f"{', '.join(bad)}: unknown reasoning effort. Use @{', @'.join(REASONING_EFFORTS)}.")

    api_key = os.environ.get("OPENROUTER_API_KEY")
    if not api_key:
        sys.exit('Set OPENROUTER_API_KEY first (PowerShell: $env:OPENROUTER_API_KEY = "sk-or-...")')

    questions = load_questions(args.questions, args.only)
    done = load_done(args.data_dir)
    todo = [(run, model, q, variant)
            for run in range(1, args.runs + 1)  # run outermost: a partial run still has balanced data
            for model in args.models
            for q in questions
            for variant in VARIANTS
            if call_key(model, q["question"], VARIANTS[variant], variant, run) not in done]
    if not todo:
        print(f"Nothing to do: all {len(done)} matching calls are already saved under {args.data_dir}")
        return

    session_id, session_dir = new_session_dir(args.data_dir)
    results_path = os.path.join(session_dir, "results.jsonl")
    errors_path = os.path.join(session_dir, "errors.jsonl")
    session_path = os.path.join(session_dir, "session.json")
    session = {
        "session_id": session_id,
        "status": "running",
        "started_at": now_iso(),
        "finished_at": None,
        "api_base": API,
        "args": {k: v for k, v in vars(args).items() if k != "list_free"},
        "variants": VARIANTS,
        "questions": questions,
        "planned_calls": len(todo),
        "already_saved_before": len(done),
        "counts": {"ok": 0, "failed": 0, "skipped": 0, "truncated": 0, "failed_attempts": 0},
        "totals": {"prompt_tokens": 0, "completion_tokens": 0, "reasoning_tokens": 0,
                   "cost_usd": 0.0, "calls_without_cost": 0},
        "skipped_models": [],
    }
    write_json(session_path, session)
    print(f"{len(todo)} calls to make ({len(done)} already saved). Saving to {session_dir}")

    fails_in_a_row = {}  # model -> consecutive failures
    status = "finished"
    try:
        for i, (run, model, q, variant) in enumerate(todo, 1):
            if args.budget is not None and session["totals"]["cost_usd"] >= args.budget:
                status = "budget_reached"
                print(f"BUDGET REACHED: ${session['totals']['cost_usd']:.4f} >= ${args.budget:g}. "
                      f"Stopping with {len(todo) - i + 1} calls left; re-run to continue.")
                break
            if model in session["skipped_models"]:
                session["counts"]["skipped"] += 1
                continue
            print(f"[{i}/{len(todo)}] run {run} {model} {q['id']} [{variant}]", flush=True)
            system = VARIANTS[variant]
            messages = [{"role": "system", "content": system}] if system else []
            messages.append({"role": "user", "content": q["question"]})
            api_model, effort = split_model(model)
            payload = {"model": api_model, "messages": messages, "max_tokens": args.max_tokens,
                       "usage": {"include": True}}  # ask OpenRouter to put the cost in the response
            if effort:
                payload["reasoning"] = {"effort": effort}

            call_id = f"{datetime.now().strftime('%H%M%S')}_{safe_name(model)}_{q['id']}_{variant}_r{run}_{uuid.uuid4().hex[:6]}"
            raw_rel = f"raw/{call_id}.json"
            context = {"call_id": call_id, "session_id": session_id, "model": model,
                       "question_id": q["id"], "variant": variant, "run": run}

            def on_failed_attempt(a):
                session["counts"]["failed_attempts"] += 1
                append_jsonl(errors_path, {**context, "timestamp": a["started_at"], "attempt": a["attempt"],
                                           "http_status": a["http_status"], "error": a["error"],
                                           "body": a["body"], "raw_file": raw_rel})

            started = now_iso()
            data, attempts = chat_with_retries(api_key, payload, args.retries, on_failed_attempt)
            stats = None
            if data is not None and not args.no_generation_stats:
                stats = fetch_generation(api_key, data.get("id"))
            write_json(os.path.join(session_dir, raw_rel), {
                **context, "status": "ok" if data is not None else "failed",
                "started_at": started, "finished_at": now_iso(),
                "request": {"method": "POST", "url": API + "/chat/completions", "body": payload},
                "attempts": attempts, "generation_stats": stats,
            })

            if data is None:
                session["counts"]["failed"] += 1
                print(f"    FAILED: {attempts[-1]['error']}", file=sys.stderr)  # not in results, so a re-run retries it
                fails_in_a_row[model] = fails_in_a_row.get(model, 0) + 1
                if fails_in_a_row[model] >= args.max_fails:
                    session["skipped_models"].append(model)
                    print(f"    SKIPPING {model} for this session after {args.max_fails} failures in a row. "
                          "Re-run later to fill in its missing calls.", file=sys.stderr)
                write_json(session_path, session)
                continue
            fails_in_a_row[model] = 0

            usage = data.get("usage") or {}
            gen = (stats or {}).get("data") or {}
            reasoning_tokens = (usage.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0
            completion_tokens = usage.get("completion_tokens") or 0
            cost, cost_source = gen.get("total_cost"), "generation_stats"
            if cost is None:
                cost, cost_source = usage.get("cost"), "response_usage"
            if cost is None:
                cost_source = None
            choice = data["choices"][0]
            msg = choice.get("message") or {}
            record = {
                **context,
                "raw_file": raw_rel,
                "served_model": data.get("model"),    # what actually answered
                "reasoning_effort": effort,           # None = the model's default
                "provider": data.get("provider") or gen.get("provider_name"),
                "question": q["question"],
                "question_hash": short_hash(q["question"]),
                "system_prompt": system,
                "system_prompt_hash": short_hash(system),
                "answer": msg.get("content"),
                "reasoning": msg.get("reasoning"),
                "finish_reason": choice.get("finish_reason"),
                "prompt_tokens": usage.get("prompt_tokens"),
                "completion_tokens": completion_tokens,
                "reasoning_tokens": reasoning_tokens,
                "answer_tokens": completion_tokens - reasoning_tokens,  # the visible answer only
                "cached_prompt_tokens": (usage.get("prompt_tokens_details") or {}).get("cached_tokens"),
                "native_tokens_prompt": gen.get("native_tokens_prompt"),
                "native_tokens_completion": gen.get("native_tokens_completion"),
                "native_tokens_reasoning": gen.get("native_tokens_reasoning"),
                "cost_usd": cost,
                "cost_source": cost_source,
                "latency_s": attempts[-1]["latency_s"],
                "attempts": len(attempts),
                "generation_id": data.get("id"),
                "timestamp": now_iso(),
            }
            append_jsonl(results_path, record)

            c, t = session["counts"], session["totals"]
            c["ok"] += 1
            t["prompt_tokens"] += record["prompt_tokens"] or 0
            t["completion_tokens"] += completion_tokens
            t["reasoning_tokens"] += reasoning_tokens
            if cost is None:
                t["calls_without_cost"] += 1
                if args.budget is not None:
                    print("    WARNING: cost unknown for this call, so --budget cannot count it", file=sys.stderr)
            else:
                t["cost_usd"] = round(t["cost_usd"] + cost, 8)
            if record["finish_reason"] == "length":
                c["truncated"] += 1
                print("    WARNING: hit --max-tokens, answer is truncated", file=sys.stderr)
            print(f"    ok: {completion_tokens} tokens, ${cost if cost is not None else '?'} "
                  f"(session total ${t['cost_usd']:.4f})")
            write_json(session_path, session)
            time.sleep(args.delay)
        session["status"] = status
    except KeyboardInterrupt:
        session["status"] = "interrupted"
        print("\nInterrupted. Everything finished so far is saved; re-run the same command to continue.")
    finally:
        session["finished_at"] = now_iso()
        write_json(session_path, session)

    c, t = session["counts"], session["totals"]
    print(f"Done ({session['status']}). {c['ok']} ok, {c['failed']} failed, {c['skipped']} skipped. "
          f"Tokens: {t['prompt_tokens']} prompt + {t['completion_tokens']} completion. Cost: ${t['cost_usd']:.4f}")
    if session["skipped_models"]:
        print(f"Skipped models: {', '.join(session['skipped_models'])}")
    print(f"Saved in {session_dir}. Next: python report.py")


if __name__ == "__main__":
    main()
