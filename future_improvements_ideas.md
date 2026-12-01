# Future improvement ideas

Ideas considered but not applied yet. Each one is independent.

## Fact checking

- **LLM judge.** A second model grades each answer for correctness against a short
  reference answer. It catches errors that no `must_not_say` rule predicted. Cost: 1
  extra API call per answer. Judges can also be wrong, so spot-check their verdicts.
- **Reference answers.** Add a short `"reference"` (expected answer) per question in
  `questions.json` and show it in `answers.md` next to each answer. This makes manual
  review faster. The LLM judge needs it.

## Run reliability

- **Flag model mismatch.** In the report, exclude or mark rows where `served_model`
  differs from the requested `model`. Auto-routers are now blocked, but a provider can
  still serve a different variant.
- **Reasoning control.** Add a `--reasoning off|low|default` flag that is passed to
  OpenRouter's `reasoning` parameter. This tests whether STE still costs more billed
  tokens when the model cannot think at length. Not every free model supports it.
- **Report failures.** Add a data-quality section that lists truncated, empty, and
  token-anomaly rows (such as reasoning > completion) per model, shown before the
  averages.

## Scoring

- **Better STE score.** Score = % of sentences that pass all rules, instead of issues
  per 100 words. Today, plain and STE both score about 82: bullet lists pass easily,
  and short STE answers are punished hard for a single issue.

## Experiment design

- **"Be concise" control variant.** Add a variant with only `Be concise.` as the system
  prompt. This shows whether STE beats a simple brevity request. Without it, you
  cannot tell if the effect comes from STE or from any "be short" instruction.
- **STE in the user message.** Add a variant with the STE instruction inside the user
  message instead of the system prompt, to see if placement matters. Cost: +50% calls.
- **More questions.** Write about 10 more questions that stress STE: conditions
  (unless/only), exact flags and versions, and tradeoff questions. 5 questions is too
  few for a conclusion.
