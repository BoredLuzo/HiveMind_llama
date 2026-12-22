# Release 1.8.7

HiveMind 1.8.7 fixes the Telegram `/ctx` Planner override, makes `apply_patch` tolerant of miscounted `@@` hunk headers, hardens settings and request validation, and improves skills management and streaming.

## Telegram

- **Disabled Planner stays off:** `/ctx` no longer forces `duo_planner: true` on phone runs when Planner is turned off in desktop settings. The run start note also omits Planner when it is disabled.
- **Cleaner command handling:** `/planner Off` (mixed case) clears `planner_model`, `/ctx 0k` clears context overrides instead of saving `0`, and non-ASCII digits (such as `²`) are rejected cleanly in `/ctx` and `/chat`.

## Skills & Learning

- **Delete a skill:** every skill in the list now has a **Delete skill** button that confirms the exact file or folder before deleting.
- **Safe folder deletion:** `delete_skill()` only removes a folder when it is a direct `<root>/<slug>/SKILL.md` child and not a link. Top-level `.hivemind/skills/SKILL.md` files are no longer mislabelled as folders.
- **Skills only from repeated notes:** a single run's note no longer becomes a skill right away; it must come up at least twice, and the writer only includes what follows from the note.
- **More room for `skills_thinking`:** Low, Medium and High now use 1024, 4096 and 8192 tokens with matching context and time limits, and the budget now reaches `llama.cpp` so models do not exhaust the response room while thinking.

## Code Editing & Browser

- **Tolerant `apply_patch` hunk headers:** unified diffs with off-by-one or omitted line counts in `@@ ... @@` apply cleanly when the context matches uniquely, while genuinely truncated hunks are still rejected.
- **Complete multi-edit streaming:** `edit_file` calls with multiple changes stream every block into the code panel, including when a model emits `new_text` before `old_text`.
- **Longer run journal buffer:** open streams keep up to 8 MB / 100,000 frames in the run journal, while `/run/journal` tab reload/reattach replays up to the latest 20,000 frames.
- **Cleaner header & narrow windows:** the mode-models chip is removed from the header (models remain in the Agents tab), narrow windows (such as 150 % scaling) no longer show a horizontal scrollbar over the chat or cover the send button, `#h-web` switches to `offline` on network errors, and run times no longer format as `8m 60s`.

## Security & Stability

- **Stricter settings validation:** rejects `None` for non-nullable defaults, non-boolean strings for boolean keys, empty/non-integer strings and booleans for integer keys, and `NaN`/`Inf` for floats. A corrupt `agents: null` in `settings.json` no longer wipes other settings, and `git_token: null` cannot clear a saved token.
- **Request body guards:** `POST /documents/extract` accepts `Content-Type: text/plain`, malformed JSON without a `Content-Type` header returns `400` instead of `500`, and `POST /context/editor` keeps its 256 KB `413` cap.

## Upgrading

Run `update.bat` (Windows) or `./update.sh` (Linux). Your `settings.json`, presets, custom model profiles, and downloaded models stay intact.
