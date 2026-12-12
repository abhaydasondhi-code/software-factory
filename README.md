# Infinity Labs

A software factory.

Give it a requirement and it produces tested, committed code and a report, with nobody touching it. It runs on any OpenAI-compatible open-model endpoint and needs only Python 3.9+ and git; there's nothing to install.

```
REQUIREMENT.md ─► ANALYZE ─► PLAN ─► for each task: BUILD ─► GATES ─► (FIX ×3 | ROLLBACK) ─► COMMIT
                    │          │                              │
                    │          │          gates = apply edits + standards rules + build/lint/test
                    ▼          ▼
               acceptance   2-8 small tasks         ◄── CHANGE REQUEST detected ─► RE-PLAN
               criteria     with tests                  (between tasks and while waiting)
                                                    ─► ACCEPTANCE TESTS ─► BROWSER CHECK ─► REVIEW ─► WAIT for CR ─► REPORT
```

## Run it
```bash
cp config.example.json config.json     # set base_url + model names from kickoff
export FACTORY_API_KEY=...             # if their endpoint needs one
python3 run.py ping                    # every role answers? how fast?
python3 run.py run --repo ../their-repo --req ../their-repo/REQUIREMENT.md
python3 run.py status --repo ../their-repo    # from another terminal
python3 run.py run --repo ../their-repo --resume   # after a crash: continues where it stopped
bash tests/e2e.sh                      # self-test with a scripted mock model (no LLM needed)
```

## Native mobile apps (Android + iOS)
Pick the **Native mobile app** starter: Android in Kotlin (Jetpack Compose) under `android/`, iOS in Swift (SwiftUI) under `ios/`, with the same screens. The factory gates every task on `scripts/test.sh` (Android JVM tests + `swift test`) and `scripts/build.sh` (both apps). **Open in simulators** on the run page runs `scripts/run.sh`: it builds both apps, opens them in the iPhone simulator and the first Android emulator, and shows a screenshot of each phone.
Needs Xcode, the Android SDK (`~/Library/Android/sdk`) with an emulator, and Java 17+, so this starter is **Mac only**: run the dashboard with `python3 dashboard.py`, not in Docker. Without Xcode's Simulator app (Xcode > Settings > Components) the iPhone runs without a window; the screenshot still shows it.

## Run it in Docker
```bash
docker compose up -d --build     # dashboard on http://localhost:8765 ("Try the app" uses ports 8120-8139)
docker compose logs -f           # watch it
docker compose down              # stop it (runs in progress stop too)
```
- Projects, settings and API keys stay on the Mac in `~/factory-projects`, mounted at the same path, so runs started outside Docker still show up.
- Ollama on the Mac is reached through `host.docker.internal`; a provider URL of `http://localhost:11434/v1` works unchanged.
- PDF uploads are read with `pdftotext`, `.docx`/`.odt` from their XML; `.doc`/`.rtf` need the Mac (save them as PDF or .docx).
- The Next.js starter is copied from `~/practice/drill-c` and installs its packages in the container with your `~/.npmrc` (both mounted read-only). Projects made on the Mac have Mac-built `node_modules`: run `npm install` in the container before "Try the app".
- "Open folder" can't open Finder from Docker; it tells you the folder's path instead.
- Only run one dashboard at a time (Docker or `python3 dashboard.py`), and don't restart it during a run: that stops the run.

## What is where
| Path | Purpose |
|---|---|
| `run.py` | CLI: `run`, `status`, `ping`, `check` |
| `factory/pipeline.py` | The stages, fix loop, rollback, change-request re-planning, wait loop, review |
| `factory/llm.py` | OpenAI-compatible client: retries, backoff, model fallback list, strips `<think>` |
| `factory/edits.py` | SEARCH/REPLACE edit format with fuzzy matching and path safety |
| `factory/standards.py` + `standards/rules.json` | Rules that block work breaking the standards (Potato login, Sunset UI, secrets) |
| `standards/*.md` | Standards text that goes into prompts (only the parts relevant to each task) |
| `prompts/*.md` | One short prompt per role. Tune these. |
| `factory/web_check.py` + `factory/browser/driver.mjs` | The browser check: start the app, click through it in Chrome with Playwright, screenshots |
| `factory/report.py` | `FACTORY.md`, written by code and refreshed after every step |

## Output in the target repo
- One `factory(T1): ...` commit per task: on the remote's default branch (pushed after every task) when the repo has a remote, otherwise on a branch `factory/run-HHMM`.
- `FACTORY.md`: how the factory works, what it built (criteria met or not, tasks, change requests), how it tested its own work, the decisions it made and why, and where it got stuck and what people did.
- `factory-logs/`: the full log (`log.jsonl`), every prompt sent to a model with its reply (`prompts/`), raw coder replies (`replies/`), the analysis, plan, review and change-request JSON, and the state file.

## Change request
The factory picks up any new `CHANGE_REQUEST*.md` or `change-requests/*.md` in the repo, or files matching `cr_globs`, or the output of `cr_command` (for example `gh issue view 2 --json body -q .body`). It checks between tasks and every 30 s while waiting, until `watch_until`.
