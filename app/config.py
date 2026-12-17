"""Static configuration. Runtime-editable values live in the `settings` table (see db.get_setting)."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("PREP_DATA_DIR", ROOT / "data"))
DB_PATH = Path(os.environ.get("PREP_DB", DATA_DIR / "prep.db"))
TAXONOMY_PATH = Path(os.environ.get("PREP_TAXONOMY", ROOT / "data" / "taxonomy.yaml"))
# Topics added from your resume go here instead, so they stay out of git (see .gitignore).
TAXONOMY_LOCAL_PATH = Path(os.environ.get("PREP_TAXONOMY_LOCAL", ROOT / "data" / "taxonomy.local.yaml"))
PROMPTS_DIR = ROOT / "app" / "prompts"
LOG_DIR = Path.home() / "Library" / "Logs" / "interview-prep"

HOST = "127.0.0.1"
PORT = int(os.environ.get("PREP_PORT", "8765"))
APP_URL = f"http://{HOST}:{PORT}"

CLAUDE_BIN = os.environ.get("CLAUDE_BIN", str(Path.home() / ".local" / "bin" / "claude"))
CLAUDE_TIMEOUT_S = 900
FAKE_CLAUDE = os.environ.get("FAKE_CLAUDE") == "1"

TICK_SECONDS = 60  # cheap; also catches up quickly after sleep
KEYCHAIN_SERVICE = "interview-prep-gmail"

# Defaults; overridable from the settings page.
DEFAULTS = {
    "generate_time": "07:00",
    "reminder_time": "12:00",          # first reminder
    "reminder_interval_hours": "2",    # then every N hours...
    "reminder_end_time": "20:00",      # ...until this time (inclusive)
    "email_to": "",
    "email_from": "",
    "model_generate": "opus",
    "model_grade": "opus",
    "model_materials": "opus",
    "pass_score": "7",
    "level_up_streak": "2",     # passes in a row to move a topic up a level
}

# Per-topic difficulty; topics.level is an index into this list.
LEVELS = ["easy", "medium", "hard", "expert"]

# Daily mix: edited in config.yaml at the project root, read once at startup.
CONFIG_PATH = Path(os.environ.get("PREP_CONFIG", ROOT / "config.yaml"))
MIX_DEFAULTS = {"new": 5, "recent": 2, "older": 3, "recent_days": 7, "project": 1, "min_coding": 2, "min_llm": 2,
                "mcq": 5}
MAX_MCQ = 20


def load_daily_mix(path: Path = CONFIG_PATH) -> dict:
    """Read `daily_mix` from config.yaml, fill in defaults for missing keys, and check the values.

    Raises ValueError naming the file and the bad key, so a typo fails at startup instead of mid-generation.
    """
    import yaml

    mix = dict(MIX_DEFAULTS)
    if not path.exists():
        return mix
    data = yaml.safe_load(path.read_text()) or {}
    given = data.get("daily_mix") or {}
    if not isinstance(given, dict):
        raise ValueError(f"{path}: daily_mix must be a mapping of the keys {', '.join(MIX_DEFAULTS)}")
    unknown = set(given) - set(MIX_DEFAULTS)
    if unknown:
        raise ValueError(f"{path}: unknown daily_mix key(s) {', '.join(sorted(unknown))}; "
                         f"expected {', '.join(MIX_DEFAULTS)}")
    for key, value in given.items():
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"{path}: daily_mix.{key} must be a whole number of 0 or more, got {value!r}")
        mix[key] = value
    total = mix["new"] + mix["recent"] + mix["older"]
    if total < 1:
        raise ValueError(f"{path}: new + recent + older must be at least 1")
    if mix["recent_days"] < 1:
        raise ValueError(f"{path}: daily_mix.recent_days must be at least 1")
    if "project" not in given:
        mix["project"] = min(mix["project"], mix["older"])  # the default never blocks a smaller `older`
    elif mix["project"] > mix["older"]:
        raise ValueError(f"{path}: daily_mix.project ({mix['project']}) replaces older slots, "
                         f"so it can't be more than older ({mix['older']})")
    if mix["mcq"] > MAX_MCQ:
        raise ValueError(f"{path}: daily_mix.mcq can be at most {MAX_MCQ}, got {mix['mcq']}")
    if mix["min_coding"] + mix["min_llm"] > total:
        raise ValueError(f"{path}: min_coding + min_llm ({mix['min_coding'] + mix['min_llm']}) "
                         f"is more than the {total} questions a day")
    return mix


DAILY_MIX = load_daily_mix()
N_NEW, N_RECENT, N_OLDER = DAILY_MIX["new"], DAILY_MIX["recent"], DAILY_MIX["older"]
SET_SIZE = N_NEW + N_RECENT + N_OLDER
RECENT_DAYS = DAILY_MIX["recent_days"]
N_PROJECT = DAILY_MIX["project"]  # taken from N_OLDER when a resume is saved
MIN_CODING, MIN_LLM = DAILY_MIX["min_coding"], DAILY_MIX["min_llm"]
N_MCQ = DAILY_MIX["mcq"]  # quick multiple-choice revision questions, on top of SET_SIZE

# SMTP (overridable for local debugging with aiosmtpd)
SMTP_DEBUG = os.environ.get("SMTP_DEBUG") == "1"
SMTP_HOST = "localhost" if SMTP_DEBUG else "smtp.gmail.com"
SMTP_PORT = 1025 if SMTP_DEBUG else 465
