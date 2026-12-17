"""Static configuration. Runtime-editable values live in the `settings` table (see db.get_setting)."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("PREP_DATA_DIR", ROOT / "data"))
DB_PATH = Path(os.environ.get("PREP_DB", DATA_DIR / "prep.db"))
TAXONOMY_PATH = ROOT / "data" / "taxonomy.yaml"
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

# Daily mix
N_NEW, N_RECENT, N_OLDER = 5, 2, 3
SET_SIZE = N_NEW + N_RECENT + N_OLDER
RECENT_DAYS = 7

# SMTP (overridable for local debugging with aiosmtpd)
SMTP_DEBUG = os.environ.get("SMTP_DEBUG") == "1"
SMTP_HOST = "localhost" if SMTP_DEBUG else "smtp.gmail.com"
SMTP_PORT = 1025 if SMTP_DEBUG else 465
