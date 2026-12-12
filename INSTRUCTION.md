# How to run Infinity Labs

Infinity Labs is a software factory. It takes a requirement and a git repository, and on its own produces tested, committed code plus a report.
This page covers three things: **how to run it**, **how to start a job**, and **how to follow a job through each stage**.

You can drive it from a web dashboard or from the command line. Both run the same pipeline.

---

## 1. Run the factory

### What you need
- Python 3.9 or later and git. The factory itself has no packages to install.
- A model endpoint that speaks the OpenAI chat API (`/v1/chat/completions`). Any of these work:
  - **Ollama** on your machine (`http://localhost:11434/v1`, no key)
  - **Groq** free tier (`https://api.groq.com/openai/v1`, key from console.groq.com)
  - **OpenRouter** free models (`https://openrouter.ai/api/v1`, key from openrouter.ai)
  - any other OpenAI-compatible URL and key
- Node.js, for the browser check: it installs Playwright for itself on first use and uses Google Chrome if it is installed (otherwise run `npx playwright install chromium` once).
- Whatever the target project needs to build and test, e.g. Node and pnpm, Docker for a database, Xcode and the Android SDK for mobile apps.

### Get it
```bash
git clone <this repository's URL> software-factory
cd software-factory
cp config.example.json config.json
```
`config.json` is ignored by git. Keep keys out of it and put them in environment variables (see below).

### Point it at a model
In `config.json`, set `llm.base_url` and a list of models for each role. The first model in a list is used, and the
others are fallbacks when it fails or hits a rate limit:
```json
"llm": {
  "base_url": "https://api.groq.com/openai/v1",
  "models": {
    "default": ["openai/gpt-oss-120b", "qwen/qwen3.8-27b"],
    "analyze": ["openai/gpt-oss-120b"],
    "plan":    ["openai/gpt-oss-120b"],
    "build":   ["openai/gpt-oss-120b", "qwen/qwen3.8-27b"],
    "fix":     ["openai/gpt-oss-120b", "qwen/qwen3.8-27b"],
    "review":  ["openai/gpt-oss-120b"]
  }
}
```
```bash
export FACTORY_API_KEY=...          # the endpoint's key (not needed for Ollama)
python3 run.py ping                 # every role should answer "OK"; it also shows how long each takes
```
Switching to another provider takes one line: `export FACTORY_BASE_URL=...` (and `FACTORY_MODEL=model-a,model-b` to use
those models for every role).

### Check the factory works
```bash
bash tests/e2e.sh                   # full self-test against a scripted mock model; no endpoint needed
```

### Or use the dashboard
```bash
python3 dashboard.py                # then open http://localhost:8765
```
In the dashboard, **Providers & keys** (bottom left) takes each provider's URL and key and has a **Test** button.
Keys are saved in `~/factory-projects/.runs/settings.json`, outside every repository.
To run the dashboard in Docker instead, use `docker compose up -d --build`.

---

## 2. Start a job

A job needs two things: **a repository** (an existing one, or a new one from a starter) and **a requirement** (a
Markdown file, or text you paste).

### From the command line
```bash
python3 run.py run --repo ../target-repo --req ../target-repo/REQUIREMENT.md
```
- For a **private GitHub repository**, clone it first. To let the factory push and read issues, give it a token:
  `export FACTORY_GIT_TOKEN=<GitHub token with contents and issues access>`.
- If the repo has a remote, the factory works on its default branch (`main`) and **pushes after every task**.
  Without a remote, it works on a new branch `factory/run-HHMM`.
- The factory commits under its own git name (`git_name` / `git_email` in `config.json`, default "Software Factory").
- Before writing code it runs the project's install, database, type-check, test and build commands, and records
  which tests already pass. Commands it can't detect go in `config.json` under `commands`.

### From the dashboard
Click **New task** and go through the five steps:
1. **What to build**: type the requirement, or drop a PDF, Word or text file.
2. **Starter**: choose an **Existing repo** (a git URL; for a private repo, add an access token) or a new project from a
   starter (Python web app, native mobile app).
3. **Team**: pick a model for each agent (business analyst, planner, coder, fixer, tester, final reviewer), each with a
   fallback. The **Quick setups** fill all six at once.
4. **Design**: the analyst writes a high-level design and asks questions where the requirement is unclear. Answer them
   or let it decide; either way the decisions are written down.
5. **Launch**: check and start.

### Useful settings (`config.json`)
| Key | What it does |
|---|---|
| `max_tasks`, `max_fix_attempts` | How many tasks the plan may have, and fix attempts per task (default 8 and 3) |
| `watch_until`, `hard_stop` | Clock times (`"16:15"`) or durations (`"90m"`). After its work it watches for change requests until `watch_until` (empty: it doesn't wait), and it starts no new work after `hard_stop` (empty: no limit). |
| `cr_globs`, `cr_command` | Where change requests come from, besides GitHub issues (files such as `CHANGE_REQUEST*.md`, or a command's output) |
| `github_issues` | Pick up open GitHub issues as new stories (default on) |
| `floor` | `{"url": "...", "token": "..."}` for live status reports to a status screen; or set `FACTORY_FLOOR_URL` / `FACTORY_FLOOR_TOKEN` |
| `question_timeout_s` | How long the factory waits for an answer to its questions (default 180 seconds; `0` never waits, it decides at once) |
| `browser_check`, `app` | Turn the browser stage off (`false`), or say how to start the web app: `{"command": "pnpm run dev", "url": ""}` (`{port}` is replaced by a free port; with no URL, the factory reads it from the app's output) |
| `org` | Your company's UI package, registry and sign-in URL, filled into the standards in `standards/` |

---

## 3. Follow a job through each stage

### The stages
| Stage | What happens | What you see |
|---|---|---|
| **setup** | Opens the repo, detects the stack and its commands, starts the database, runs the existing tests to get a baseline | `setup` events in the log |
| **analyze** | The analyst turns the requirement into acceptance criteria, assumptions and open questions | `factory-logs/01-analysis.json` |
| **questions** (part of analyze) | If the analyst finds something unclear that changes what gets built, it asks up to 3 questions, each with options and the answer it would choose itself. The run shows **waiting_on_human** (on the big screen too), the Mac makes a sound, and the run page shows the questions with answer buttons. Answer there, or with `python3 run.py answer --repo <folder> --id Q1 --text "..."`. When the time is up, or if there's no time to wait, the factory uses its own answer. Every question, the answer and who gave it go into FACTORY.md. | Run page: purple panel at the top; FACTORY.md section 4 |
| **plan** | The planner splits the work into small tasks, each with files to change and how to test it. Code checks that every criterion is covered. | `factory-logs/02-plan.json`; tasks appear on the board |
| **build** | For each task: the coder writes edits, then the gates run (edits apply, standards rules, type check, lint, tests, build). If a gate fails, the fixer gets the exact errors, up to 3 times. A task that still fails has only its own files rolled back, and the run goes on. | One commit per task, `factory(T1): ...`, pushed to main |
| **acceptance** | A separate tester writes tests from the requirement, not from the code, and runs them. If they fail, a fix task is added. | Acceptance tests in the repo, results in the report |
| **browser** | The factory starts the app, opens it in a real browser (Chrome, through Playwright) and follows its links, taking a screenshot of every page. The tester then writes click-through flows from the acceptance criteria (go to a page, fill a field, click, expect the result) and they run like a person would. Failing flows and page errors become one fix task, then the failing flows run again. Skipped for projects without a web UI. | Run page: **Browser check** tab with every flow and screenshot; `factory-logs/screens/` |
| **review** | A final reviewer checks the whole change against every criterion; high-severity findings get one round of fixes | `factory-logs/03-review.json` |
| **watch** | Waits for change requests (new GitHub issues or files) until `watch_until`. Each one is re-planned, built, tested and reviewed, and the issue gets a comment and is closed. | `factory-logs/cr-*.json`, issue comments |

At the end it writes `FACTORY.md` and commits it together with `factory-logs/`.

### Watch it live
- **Dashboard**: the run page has tabs. **Tasks** is a board (to do, in progress, done, failed); click a card for its
  attempts, files, commit and last error. The other tabs are **Criteria**, **Change request**, **Assumptions**, **Live log**,
  **Report**, **Agents & cost** and **Requirement**.
- **Command line**, from another terminal:
  ```bash
  python3 run.py status --repo ../target-repo           # phase, and each task's status
  tail -f ../target-repo/.factory/log.jsonl             # every event, as it happens
  ```

### When something goes wrong
| Symptom | What the factory does by itself | What you can do |
|---|---|---|
| Endpoint returns 429 or 5xx, or times out | Backs off and retries, then switches to the role's next model | Add fallback models |
| A task fails 4 times | Rolls back that task's files and moves on | Later: `python3 run.py run --repo X --retry-task T3` |
| The process stops (crash, laptop closed) | State is saved after every step | `python3 run.py run --repo X --resume` |
| Push rejected because main moved | Rebases its commits on top and pushes again | Nothing |
| Time running out | Skips tasks it can't finish before `hard_stop` and still writes the report | Nothing |

### What it leaves in the repository
- **One commit per task** under the factory's own git name, so `git log` shows exactly what it did and in what order.
- **`FACTORY.md`**, written by code: how the factory works, what it built (criteria met or not, tasks, change requests),
  how it tested its own work, the decisions it made and why, and where it got stuck and what people did.
- **`factory-logs/`**: the full event log (`log.jsonl`), every prompt sent to a model with its reply (`prompts/`, one file
  per call), the coder's raw replies by task and attempt (`replies/`), and the analysis, plan and review JSON.
- The tests it added (unit tests per task, and the tester's acceptance tests).
