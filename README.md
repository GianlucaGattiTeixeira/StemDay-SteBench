# ste-bench

Does asking an LLM to write in **ASD-STE100 Simplified Technical English** make its answers cheaper and easier to read, and what does it cost in correctness?

This project sends the same technical questions to OpenRouter models with and without an STE system prompt. It saves every request and response, and it measures tokens, dollars, STE style, facts kept, and known wrong claims.

## Background

In October 2026, Andrej Karpathy suggested asking LLMs to answer in ASD-STE100, or "80% of the way" to it, to make output easier to read. A widely shared Medium article ("Karpathy Told Us to Make AI Answer in ASD-STE100. I Tested It on 5 Models and Measured Every Token.") claimed the 80% version keeps facts that strict STE drops. Its results table was still all `TBD`, with an unremoved editor note, so it measured nothing. This project produces that missing data.

## How it works

```
questions.json ──► ask_openrouter.py ──► data/runs/<date_time>/   (everything, never overwritten)
                                                │
                     report.py ◄────────────────┘
                         │
                         └──► reports/<date_time>/  (tables, CSVs, readable answers.md)
```

1. `ask_openrouter.py` sends each question to each model, in each **variant**, **N times** (default 3).
2. Each call is exactly one request: no harness and no extra context, only the question plus the variant's system prompt, if it has one.
3. Every request and full response is saved, together with OpenRouter's exact billed cost.
4. `report.py` scores all saved answers and writes a new dated report. Scoring happens offline, so you can change the checks and re-score without new API calls.

## Variants

| Variant | Messages sent |
|---|---|
| `plain` | `user: <question>`. There is no system message. |
| `ste80` | `system: <STE 80 prompt>`, then `user: <question>` |
| `ste100` | `system: "Write in strict ASD-STE100 Simplified Technical English."` (the article's strict mode, word for word), then `user: <question>` |

STE 80 prompt:

> Write about 80% of the way to ASD-STE100 Simplified Technical English: short sentences, active voice, one instruction per sentence, no filler. Keep every identifier, file name, version number, command, flag, and error message exactly as written. Keep every condition: if, unless, only, not. If a tradeoff matters, state it in one sentence instead of removing it. Do not claim formal ASD-STE100 compliance.

The prompts are defined in `VARIANTS` in `ask_openrouter.py`. The first runs called STE 80 just `ste`. Both scripts read old `ste` rows as `ste80`.

## Setup

- Python 3.10+ (tested with 3.13). Only the standard library is used, so there is nothing to install.
- An OpenRouter API key.

```powershell
$env:OPENROUTER_API_KEY = "sk-or-..."
```

## Running

```powershell
# List free models (auto-routers excluded)
python ask_openrouter.py --list-free

# Smoke test: 1 question, 1 run, all variants. Cheap; check the cost before a full run.
python ask_openrouter.py --only force-push --runs 1 --budget 0.50 --models deepseek/deepseek-v4-flash anthropic/claude-haiku-5.5

# Full run
python ask_openrouter.py --budget 3.00 --models deepseek/deepseek-v4-flash anthropic/claude-haiku-5.5 openai/gpt-6-luna qwen/qwen3.8-27b google/gemini-3.7-flash google/gemma-4-26b-a4b-it

# Score everything saved so far
python report.py

# Check any text against the STE rules
Get-Content answer.txt | python ste_check.py
```

Number of calls = models × questions × 3 variants × runs. For example, 6 × 5 × 3 × 3 = 270.

### `ask_openrouter.py` options

| Option | Default | Meaning |
|---|---|---|
| `--models ID ...` | required | OpenRouter model ids. `openrouter/...` auto-routers are refused, because each call can go to a different model. |
| `--models ID@EFFORT` | none | Sets the reasoning effort for that model: `none`, `minimal`, `low`, `medium`, `high` or `xhigh`. Example: `openai/gpt-oss-120b@low`. The suffix stays in the saved `model` name, so each effort is a separate model in results and reports. Without it, the model uses its default. |
| `--only ID ...` | all | Ask only these question ids from the questions file. |
| `--runs N` | 3 | Samples per model, question and variant. Answers vary between runs. |
| `--budget USD` | none | Stop this session once its total cost reaches USD. It can overshoot by one call. |
| `--max-tokens N` | 8000 | Cap per answer, including reasoning tokens. Answers that hit it are marked truncated. |
| `--delay S` | 4.0 | Seconds between calls. |
| `--retries N` | 5 | Attempts per call. 408/429/5xx and network errors are retried with backoff, and `Retry-After` is honored. |
| `--max-fails N` | 2 | Skip a model for the rest of the session after N failed calls in a row. |
| `--no-generation-stats` | off | Don't fetch the exact cost and native token counts after each call. |
| `--questions PATH` | `questions.json` | Questions file. |
| `--data-dir PATH` | `data` | Where runs are stored. |
| `--list-free` | | Print free model ids and exit. |

### `report.py` options

`--data-dir` (default `data`), `--questions` (default `questions.json`), `--reports-dir` (default `reports`).

## Questions: `questions.json`

```json
{
  "id": "force-push",
  "question": "When is it safe to use `git push --force`, and what should I use instead?",
  "facts": ["--force-with-lease", "only", ["shared", "other people", "team"]],
  "must_not_say": [
    {"pattern": "\\b(is|it's|always)\\s+(always\\s+)?safe\\s+to\\s+force", "note": "says force pushing is always safe"}
  ]
}
```

| Field | Meaning |
|---|---|
| `id` | Stable name, unique within the file. |
| `question` | Sent exactly as written. |
| `facts` | Things a correct answer must mention. Each item is a string or a list of alternatives, and any one alternative counts. Matching is a case-insensitive substring search. |
| `must_not_say` | Known wrong claims, written as case-insensitive regexes: either a string, or `{"pattern", "note"}`. A match marks the answer **wrong**. |

Current questions: `pip-ci`, `configureawait` (C# / .NET 8), `force-push`, `redis-stale`, `fastapi-timeout`. The first runs also had `gil` (Python), which was replaced by `configureawait`.

How to write good questions and facts:
- Choose facts that a shortened answer is tempted to drop: exact flags (`--force-with-lease`), versions, conditions (`only`, `unless`). Generic words like "python" nearly always pass and tell you nothing.
- Add synonyms, because STE avoids abbreviations. For example, use `["ttl", "time to live"]`.
- Test every `must_not_say` regex on correct sentences too, especially negated ones ("does **not** create a new thread"), so it doesn't flag right answers.
- Editing a question's text makes new calls for it. Old answers are kept but excluded from reports (see [Resume](#resume-and-versioning)).

## Storage: what is saved

Nothing is ever overwritten. Each script run gets its own folder.

```
data/runs/
  2026-11-30_legacy/            first runs (old script: no raw responses or cost)
  <YYYY-MM-DD_HHMMSS>/          one folder per ask_openrouter.py run
    session.json                options, questions, prompts, progress, totals (tokens, $), status
    results.jsonl               one line per good answer: the readable index
    errors.jsonl                one line per failed attempt, including each retry
    raw/<time>_<model>_<question>_<variant>_r<run>_<id>.json
reports/
  <YYYY-MM-DD_HHMMSS>/          one folder per report.py run
```

**`raw/*.json`** (one file per call, the source of truth) contains:
- the exact request: URL and body (model, messages, `max_tokens`, `usage`). The **API key is never saved**.
- `attempts`: every HTTP attempt, each with its status, headers, full response body, latency and error.
- `generation_stats`: OpenRouter's `/generation` record, with the exact `total_cost`, native token counts and provider.

**`results.jsonl`** fields:

| Field | Meaning |
|---|---|
| `call_id`, `session_id`, `raw_file` | Links back to the raw file. |
| `model` / `served_model` / `provider` | The model requested, the model that answered, and who served it. |
| `question_id`, `question`, `question_hash` | The question as sent. |
| `variant`, `system_prompt`, `system_prompt_hash`, `run` | The variant and its prompt as sent. |
| `answer`, `reasoning`, `finish_reason` | The output. `length` means it hit `--max-tokens`. |
| `prompt_tokens`, `completion_tokens`, `reasoning_tokens`, `answer_tokens` | Token counts. `answer_tokens` = completion − reasoning, which is the visible answer. |
| `cached_prompt_tokens`, `native_tokens_*` | The provider's own token counts. |
| `cost_usd`, `cost_source` | Dollar cost, taken from `generation_stats`, or from the response's `usage` if stats were unavailable. |
| `latency_s`, `attempts`, `generation_id`, `timestamp` | Timing, the number of attempts, and identifiers. |

`session.json` is rewritten after every call, so its totals stay correct after a crash or Ctrl+C. Its `status` is one of `running`, `finished`, `interrupted` or `budget_reached`.

Size: about 11 KB per call, so 1,000 calls take roughly 15 MB.

## Resume and versioning

- A call is identified by **model + question text + system prompt + variant + run number**.
- A new run skips every call already answered in **any** earlier run folder, so you can stop at any time and re-run the same command to continue.
- Failed calls are not written to `results.jsonl`, so they are retried on the next run. Their attempts stay in `raw/` and `errors.jsonl`.
- Editing a question's text or a variant's prompt produces new calls. Old answers stay in `data/`, but `report.py` excludes them.

## Reports

`python report.py` reads all runs and writes `reports/<date_time>/`:

| File | Contents |
|---|---|
| `answers.md` | Readable document: the prompts, a summary table, per-question tables, then every answer grouped by question. Each answer shows its cost, tokens, facts, missing facts and **WRONG CLAIM** flags. Best viewed in the VS Code Markdown preview (Ctrl+Shift+V). |
| `summary.csv` | One row per model and variant. |
| `per_question.csv` | One row per model, question and variant. |
| `scored.csv` | One row per answer. |
| `report_info.json` | Which runs were read, and what was excluded and why. |

**Excluded from the stats** (listed in `report_info.json`):
- auto-router models (`openrouter/...`);
- questions that are no longer in `questions.json`, or whose text changed;
- answers made with an older system prompt for their variant.

**Invalid answers** (empty, or truncated by `--max-tokens`) are counted in `n`/`invalid` and left out of the token and facts stats. Their cost **is** included, because you paid for them.

| Column | Meaning |
|---|---|
| `cost` | Total $ over all calls in the group. |
| `billed` | prompt + completion tokens (answer + reasoning), which is what you pay for. |
| `prompt`, `answer`, `reasoning` | The parts of `billed`, always shown separately. |
| `med (min-max)` | Median and range over valid runs. |
| `… vs plain` | Change of the **median** compared with `plain` for the same model, so one runaway answer doesn't drive it. |
| `facts` | Mean share of facts kept, from 0 to 1. `facts vs plain` is the difference. |
| `wrong` | Number of answers that matched a `must_not_say` rule. |
| `ste` | Mean STE checker score, from 0 to 100. |
| `missing facts` | Per question: which facts were dropped, and how often. |

How to read it: STE is worth it when **billed** tokens or cost go down while **facts** and **wrong** stay close to `plain`. A shorter answer that dropped `--force-with-lease`, or made a wrong claim, is not a saving.

### Visual report: `report_html.py`

```powershell
python report_html.py                                  # latest report, models of the latest run
python report_html.py --report reports/<date_time>     # a specific report
python report_html.py --all-models                     # include every model in the report
```

It writes `results.html` into the report folder. This is one self-contained page that opens in any browser: summary tiles, a savings vs facts trade-off chart, token and cost charts per model, a facts heatmap per question, dropped facts, wrong claims and truncations, the full summary table, and an answer explorer that shows the three styles side by side. It does no scoring of its own: the numbers come from the report's CSVs, and the answer texts come from `data/runs`. The page layout is in `report_html_template.html`.

## Email survey: `survey.py`

A separate script that builds a blind survey to send by email. People compare a `plain` answer with an `ste80` answer, and they don't know which is which.

```powershell
python survey.py                                            # default model: google/gemini-3.5-flash-lite
python survey.py --model google/gemini-3.5-flash-lite --seed 42
```

- It reads `survey_questions.json`: 3 questions (.NET `HttpClient` per request, the arm's length principle in transfer pricing, and D-Day in Normandy). Each question has `id`, `topic` and `question`.
- The first run (`data/surveys/2026-12-01_220213/`) used SQL `NOT IN` with NULL and C# `IEnumerable` vs `IQueryable` instead of the first two questions. Its email had about 2,600 words, which was too long for readers, so we changed to narrower questions. That run's questions are in its `results.jsonl` and in git history.
- It asks each question **once per variant**, so there are 6 calls. Each call is a single request with no extra context. The variants are `plain` and `ste80`, with the same STE 80 prompt that `ask_openrouter.py` uses.
- It costs less than $0.02 per run with the default model.
- Each run writes a new folder `data/surveys/<YYYY-MM-DD_HHMMSS>/`:

| File | Contents |
|---|---|
| `by_question.md` | Every question with both answers, labeled `PLAIN` and `STE 80`. |
| `email.txt` | Plain-text email to copy and paste. Answers are shown as **Answer A** and **Answer B**, in a random order for each question. Each question ends with 3 questions for the reader. |
| `answer_key.json` | Which letter is STE for each question, and the seed. Use it to score the replies. |
| `results.jsonl` | One line per answer, with tokens, cost and finish reason. |
| `raw/<question>_<variant>.json` | Exact request and every attempt's full response. |

| Option | Default | Meaning |
|---|---|---|
| `--model ID` | `google/gemini-3.5-flash-lite` | OpenRouter model id. |
| `--seed N` | random | Seed for the A/B order. The seed is saved in `answer_key.json`. Pass the same seed to get the same order again. |
| `--questions PATH` | `survey_questions.json` | Questions file. |
| `--out-dir PATH` | `data/surveys` | Where survey runs are stored. |
| `--max-tokens N` | 8000 | Cap per answer. A truncated answer prints a warning. |
| `--retries N` | 5 | Attempts per call. |

Notes:
- In `email.txt` only, simple markdown is removed: headings, `**bold**` and horizontal rules. `*` bullets become `-`. This is applied to both variants in the same way. Code blocks and backticks are kept. `by_question.md` keeps the answers exactly as received.
- If a call still fails after all retries, the script stops. Run it again from the start. It doesn't resume.
- Check the length of the `plain` answers before you send the email, because they can be long.

## Costs and limits

- **Free models** (`:free`) cost $0 and are rate limited: 20 requests per minute, plus **50 requests per day** if you have bought less than $10 of credits all time, or **1,000 per day** if you have bought $10 or more. See [OpenRouter limits](https://openrouter.ai/docs/api-reference/limits).
- **`rate-limited upstream` 429s** on free models come from the provider's shared pool, not from your account. Buying credits doesn't fix them. Wait and re-run, add your own provider key (BYOK), or use the paid version of the model.
- **Reasoning tokens are billed** and can dominate the cost. In the first runs, STE prompts made the visible answer about 93% shorter, while the hidden reasoning grew about 6×.
- **Protect your money:**
  1. Set a credit limit on the API key in OpenRouter. This is the hard limit.
  2. Pass `--budget` on every paid run. This is the per-session guard.
  3. Smoke-test with `--only <id> --runs 1` first.
- Worst case for one call = `--max-tokens` × the model's output price.

Suggested low-cost models (prices from OpenRouter on 2026-12-01; check the current ones before running):

| Model | Output $/M tokens | Est. per full run (45 calls) | Notes |
|---|---|---|---|
| `deepseek/deepseek-v4-flash` | 0.18 | ~$0.02 | In the article |
| `google/gemma-4-26b-a4b-it` | 0.30 | ~$0.04 | Paid version, so no upstream throttling |
| `anthropic/claude-haiku-5.5` | 0.50 | ~$0.07 | |
| `openai/gpt-6-luna` | 0.50 | ~$0.07 | |
| `qwen/qwen3.8-27b` | 1.96 | ~$0.26 | In the article |
| `google/gemini-3.7-flash` | 3.75 | ~$0.51 | In the article |
| `anthropic/claude-opus-5` | 25.00 | ~$3.40 | In the article; expensive, so avoid on a small budget |

The estimates assume about 3,000 output tokens per call, which is what the first runs averaged including reasoning. `:batch` model ids are for asynchronous batch jobs and won't work with this script.

## Known limitations

- **The facts check uses keywords.** It can't tell whether a fact is used correctly. In the first runs, a GIL answer kept 3 of 4 facts while saying the opposite of the truth. Read the answers in `answers.md`.
- **`must_not_say` only catches errors you predicted.** Unexpected wrong claims pass.
- **The STE checker is rough** (`ste_check.py`). It checks sentence length (20 words for instructions, 25 otherwise), semicolons, passive voice (with a regex), paragraphs longer than 6 sentences, and a small list of replaceable words. It doesn't use the official STE dictionary, because ASD restricts redistribution. Bulleted plain answers already score about 82, so the score barely separates the variants. Treat it as a trend line, not a certificate.
- **The sample is small.** 5 questions × 3 runs per model is enough to spot patterns, not to prove them.
- **Single-turn questions only.** There are no multi-turn conversations or tool use.

## Findings so far (preliminary)

From the first runs, which used only `nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free`, with `plain` vs `ste80` and the old question set including `gil`:

| | plain | ste80 |
|---|---|---|
| Visible answer tokens (median) | 2,020 | 135 (−93%) |
| Reasoning tokens (median) | 387 | 2,358 (+510%) |
| **Billed tokens (median)** | 2,380 | **2,720 (+14%)** |
| Facts kept (mean) | 0.98 | 0.73 |
| Wrong claims | 0 | 1 (GIL: "use free-threading for I/O only, keep the GIL for CPU", which is backwards) |

So far: STE made answers much shorter but **not** cheaper for this reasoning model, and it lost facts. Paid models, `ste100`, and the new `configureawait` question have not been run yet.

## Testing without spending money

`ask_openrouter.py` reads its API base URL from `STE_BENCH_API_BASE`. You can point it at a local fake server to test changes without real calls:

```powershell
$env:STE_BENCH_API_BASE = "http://127.0.0.1:8765"   # your mock server
python ask_openrouter.py --models fake/model --runs 1 --delay 0 --data-dir test-data
Remove-Item Env:STE_BENCH_API_BASE                   # back to OpenRouter
```

Use a separate `--data-dir` for tests, so fake answers never mix with real ones.

`survey.py` uses the same setting. Test it with `--out-dir test-data/surveys`.

## Workflow and git

1. Edit `questions.json` if needed, and test any new `must_not_say` regexes.
2. Smoke-test: `--only <id> --runs 1 --budget 0.50`.
3. Run the full set with `--budget`.
4. Run `python report.py`, then read `answers.md`.
5. Commit: `git add . ; git commit -m "Run <date>: <models>"`. The data is plain text and small, so keep it all in git.

`.gitignore` excludes Python caches, `*.tmp` and `.env`. Never commit your API key.

## Files

| File | Purpose |
|---|---|
| `ask_openrouter.py` | Runs the benchmark and stores everything. |
| `report.py` | Scores saved answers and writes dated reports. |
| `report_html.py` | Builds `results.html`, a visual page for one report (uses `report_html_template.html`). |
| `ste_check.py` | STE style checker; can be imported or used on stdin. |
| `questions.json` | Questions, facts and wrong-claim rules. |
| `survey.py` | Builds the blind email survey (plain vs STE 80). |
| `survey_questions.json` | Questions for the email survey. |
| `future_improvements_ideas.md` | Ideas considered but not built yet (LLM judge, a "be concise" control variant, reasoning control, and more). |
| `data/` | All saved runs. Never edit by hand. |
| `reports/` | Generated reports. Safe to delete and regenerate. |
