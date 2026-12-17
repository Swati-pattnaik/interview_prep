# Interview Prep: daily ML / DS / LLM drill

A local web app at **http://127.0.0.1:8765** that runs in the background (launchd) and:

- **07:00**: picks 10 slots (**5 new topics, 2 from the last 7 days, 3 older covered topics**, weak and stale first; change the mix in `config.yaml`) and has Claude (`claude -p`, Opus) write the questions. Then emails you that they're ready.
- **12:00, 14:00, 16:00, 18:00, 20:00**: emails a reminder while today's set is unanswered or only partly answered (not submitted). Each email says how many you've drafted and when the next one comes. Submitting stops them. You can change the times and interval in Settings.
- **On submit**: Claude grades all 10 against rubrics (0–10, **<7 = wrong**), updates per-topic strength, finds reading for each wrong answer with web search (every URL is checked to load), and emails a report card.
- **Next day**: an unsubmitted set expires, its questions count as 0, and those topics come back in review.
- If the Mac is asleep when something is due, the app catches up when it wakes. It sends only the latest missed reminder, not a burst, and nothing after 20:30. It checks state every minute.

- **Difficulty** is per topic: easy → medium → hard → expert. Every topic starts easy, goes up a level after 2 passing answers in a row (changeable in Settings), and drops a level after a wrong or skipped answer.

- **Resume (optional, Profile page)**: upload a PDF or paste text. Claude matches your skills to topics (asked first), adds missing ones to `data/taxonomy.local.yaml` (git-ignored, so your resume details stay out of git), and builds a bank of angles for each project. Then one older-review slot a day becomes a question about one of your projects (5 new, 2 recent, 2 older, 1 project). Remove the resume to go back to 5/2/3.
- **Quick revision**: 5 multiple-choice questions a day on the basics (formulas, definitions, what abbreviations like MAPE or DPO stand for), on top of the written ones. They're marked the moment you submit, show the answer and an explanation on the report card, and don't count toward the average or topic levels. Topics you got wrong come back sooner. Set `mcq` in `config.yaml` (0 turns them off).
- **Tracks (Profile page)**: tick which tracks to practise: Research Eng, Data Science, LLM / AI Eng, System Design and DSA (data structures and algorithms, framed for ML, DS and AI coding rounds, always asked as coding questions). All are on by default; the next set uses only the ticked ones.

Tracks: ML Research Engineer, Data Scientist, LLM/AI Engineer, ML System Design (one design question every other day). At least 2 coding and 2 LLM questions a day.
Edit topics in `data/taxonomy.yaml` (shared) or `data/taxonomy.local.yaml` (your own, git-ignored); new topics are picked up on restart.
Change how many questions you get (new, recent and older reviews, minimum coding and LLM questions, quick-revision MCQs) in `config.yaml`, then `make restart`.

## Setup
```sh
make install   # venv + deps + DB + launchd service (starts at login, restarts on crash)
make email     # one-time: Gmail address + App Password → macOS Keychain
```
Gmail App Password: https://myaccount.google.com/apppasswords (needs 2-Step Verification).
Then open Settings → **Send test email**.

## Stopping the service
The app runs in the background until you stop it. From the project folder:
```sh
cd path/to/interview-prep
make stop        # stop now; stays stopped across logins and reboots
make start       # turn it back on
make uninstall   # remove the background service entirely (your data in data/prep.db is kept)
```
Without `make`, the same thing with launchctl:
```sh
launchctl disable gui/$(id -u)/com.interviewprep            # keep it from starting at login
launchctl bootout gui/$(id -u)/com.interviewprep            # stop it now
rm ~/Library/LaunchAgents/com.interviewprep.plist           # (optional) remove it completely
```
Check it's stopped with `make status` (prints "not running") or by opening http://127.0.0.1:8765 (it won't load).
Don't just `kill` the process: launchd restarts it automatically.

## Service control
| | |
|---|---|
| `make status` | is it running + today's state |
| `make stop` | stop it; stays stopped across logins until `make start` |
| `make start` / `make restart` | |
| `make uninstall` | remove the service (data kept) |
| `make logs` | tail `~/Library/Logs/interview-prep/app.log` |

## Storage
SQLite at `data/prep.db`. Every question, answer, rubric, model answer, feedback and note is stored **zlib-compressed** (about 5–10× smaller), and the DB is `VACUUM`ed monthly. Nothing is deleted.
Claude never sees raw history. Each topic keeps a bounded summary (score average, last seen, a ≤300-char "what you keep getting wrong"), so prompt size stays flat however long you use the app.

## Dev
```sh
make test                                  # uses fake Claude, no network
```
For manual testing, use a throwaway database. Without `PREP_DATA_DIR`, these commands run against your real `data/prep.db`, where they can expire today's set and send real emails (`FAKE_CLAUDE=1` alone doesn't prevent that).
```sh
export PREP_DATA_DIR=$(mktemp -d) FAKE_CLAUDE=1 PREP_PORT=8766   # applies to this terminal
.venv/bin/python -m uvicorn app.main:app --port 8766 --reload    # UI at http://127.0.0.1:8766
.venv/bin/python -m app.cli tick --now 2026-12-17T12:05          # simulate a time
.venv/bin/python -m app.cli regenerate                           # new set for today (if unsubmitted)
```
