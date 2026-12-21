# Release 1.8.6

HiveMind 1.8.6 makes long unattended runs more reliable, keeps answers complete in a slow browser, lets you change settings in Telegram by tapping, and closes two security holes in packages.

## Long Runs

- **Single connection errors no longer end a run:** only four failed reconnects in a row do. Before, they were counted over the whole run, so the fourth one within hours ended it.
- **Compression shows its time:** when the model summarizes the older context, the status names the model, the expected time and its speed, and afterwards what it took. **Stop** now ends a running compression at once.
- **Up to 80 compressions per run** (`duo_max_compressions`, was 40). A saved 40 moves up once; any other value stays.
- **`HIVEMIND.md` in follow-up messages:** its full text goes in with the first message of a chat; later messages now tell the model that the file exists and still applies.

## Browser

- **Whole answers in a slow browser:** when a tab fell far behind a long run, parts of the answer were left out and the chat was saved with the hole. The missing parts now come from the run journal; only what the journal no longer has is reported as lost.
- **Web search status in the header:** while Websearch is on, the header says **Web: on** or **Web: offline** (SearXNG does not answer). A click checks again.

## Telegram

- **Settings without typing:** `/models` shows one button per model, and its number as the next message works too. `/planner`, `/preset`, `/ctx`, `/chat`, `/tools`, `/gate`, `/restrict`, `/decider`, `/git`, `/follow` and the `/shutdown` confirmation have buttons as well.
- **No web tools when they cannot work:** if web search is on but SearXNG does not answer (Docker not running), the run gets no web tools and the start note says so. Messages with a link keep them.
- `/tools` also knows `research` and `browser` (the level set in the browser). `/mode automap` is gone.
- `/cancel` also resets the model of the chat you are in, `/chat <id>` works for ids made of digits only, and presets with special characters in the name load.

## Security & Stability

- **Package updates:** `lxml-html-clean` (CVE-2026-141555) and `opentelemetry-api` (CVE-2026-126360) have a lowest safe version, so every install and update brings the fixed ones.
- **Broken requests get a clear answer:** a body that is not a JSON object is refused with 400 instead of an internal error. A settings value of the wrong type is refused by name, and one in a hand-edited `settings.json` falls back to its default while all other settings stay.
- **Quieter log:** the health checks while a model loads and three empty step messages are gone from `hivemind.log`.

## Upgrading

Run `update.bat` (Windows) or `./update.sh` (Linux). Your `settings.json`, presets, custom model profiles, and downloaded models stay intact.
