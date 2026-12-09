# Release 1.7.7

The coder is now told what a context compression freed. After every
successful compression it receives a `[CONTEXT FREED]` notice with the
estimated compressed/available tokens and an explicit instruction not to
repeat searches/reads whose results are already summarized.

No settings are reset and no existing model has to be re-downloaded. Upgrade
with `update.bat` (Windows) or `./update.sh` (Linux).

## Compression Reports Freed Context to the Model

- **What the model sees (`core/duo_compress_cycle.py`):**
  - After a successful tool-context compression the coder receives a user-role notice such as:
    `[CONTEXT FREED] Compression replaced the older tool outputs with the summary above: ~49000 tokens compressed (84% smaller: ~58000 -> ~9000 est. tokens); ~51000 tokens of the ~60000-token window are free again. Do NOT repeat searches/reads whose results are summarized above; re-read a file only when you need its exact content to edit it.`
  - Before this, the compression summary header only said "previous tool calls compressed"; the `✅ Context compressed (X -> Y est. tokens)` message was a UI-only status/ctx_meter event and never entered the model context. The model therefore re-ran searches and reads whose results had just been summarized (the post-compression re-search loops).
- **Coverage and guards:**
  - The notice is appended through `_append_or_merge_user_msg`, so role alternation stays intact and it merges into a trailing user message when one exists.
  - It is emitted for the LLM summary, the partial/full escalation and the rule-based fallback, using the cycle's before/after estimates (`~` labelled) and the effective context limit.
  - A non-shrinking context and the NO-BLOAT restore path emit nothing; failed compressions keep their existing behaviour.
  - The no-repeat instruction keeps the edit-safety rule: re-read a file when its exact content is needed for an edit.

## Verification

- `python -m ruff check .` — clean.
- `python tests/run_regressions.py` — **476/476** standalone suites pass (new: `tests/test_compression_freed_notice.py`).
