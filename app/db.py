"""SQLite schema, connection helper, taxonomy seeding and settings."""
import sqlite3
from contextlib import contextmanager

import yaml

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS topics (
    id INTEGER PRIMARY KEY,
    track TEXT NOT NULL,
    name TEXT NOT NULL,
    times_asked INTEGER NOT NULL DEFAULT 0,
    ewma_score REAL,               -- exponentially weighted avg of scores (0-10)
    last_seen TEXT,                -- ISO date
    last_score REAL,
    miss_summary TEXT,             -- <=300 chars: what the user keeps getting wrong
    level INTEGER NOT NULL DEFAULT 0,   -- index into config.LEVELS
    streak INTEGER NOT NULL DEFAULT 0,  -- passes in a row at the current level
    UNIQUE(track, name)
);
CREATE TABLE IF NOT EXISTS daily_sets (
    date TEXT PRIMARY KEY,
    status TEXT NOT NULL,          -- open | submitted | graded | done | expired
    generated_at TEXT,
    ready_email_sent INTEGER NOT NULL DEFAULT 0,
    reminder_sent INTEGER NOT NULL DEFAULT 0,
    last_reminder_at TEXT,         -- ISO datetime of the last reminder email
    submitted_at TEXT,
    graded_at TEXT,
    materials_at TEXT,
    last_error TEXT
);
CREATE TABLE IF NOT EXISTS questions (
    id INTEGER PRIMARY KEY,
    date TEXT NOT NULL REFERENCES daily_sets(date),
    position INTEGER NOT NULL,
    slot TEXT NOT NULL,            -- new | recent | older
    topic_id INTEGER NOT NULL REFERENCES topics(id),
    qtype TEXT NOT NULL,           -- concept | coding | design | llm
    difficulty TEXT NOT NULL,
    title TEXT NOT NULL,
    prompt_z BLOB NOT NULL,
    rubric_z BLOB,
    model_answer_z BLOB,
    parent_question_id INTEGER REFERENCES questions(id)
);
CREATE INDEX IF NOT EXISTS idx_questions_date ON questions(date);
CREATE INDEX IF NOT EXISTS idx_questions_topic ON questions(topic_id);
CREATE TABLE IF NOT EXISTS answers (
    question_id INTEGER PRIMARY KEY REFERENCES questions(id),
    draft_z BLOB,
    answer_z BLOB,
    submitted_at TEXT,
    skipped INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS grades (
    question_id INTEGER PRIMARY KEY REFERENCES questions(id),
    score REAL NOT NULL,
    feedback_z BLOB,
    level_before TEXT,             -- topic level before this grade was applied
    level_after TEXT,
    streak_after INTEGER
);
CREATE TABLE IF NOT EXISTS materials (
    id INTEGER PRIMARY KEY,
    question_id INTEGER NOT NULL REFERENCES questions(id),
    url TEXT,
    title TEXT,
    note_z BLOB,
    verified INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
"""


def connect() -> sqlite3.Connection:
    config.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(config.DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


@contextmanager
def tx():
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    with tx() as conn:
        conn.executescript(SCHEMA)
        migrate(conn)
        seed_topics(conn)


def migrate(conn: sqlite3.Connection) -> None:
    added = {
        "daily_sets": [("last_reminder_at", "TEXT")],
        "topics": [("level", "INTEGER NOT NULL DEFAULT 0"), ("streak", "INTEGER NOT NULL DEFAULT 0")],
        "grades": [("level_before", "TEXT"), ("level_after", "TEXT"), ("streak_after", "INTEGER")],
    }
    for table, columns in added.items():
        cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
        for name, decl in columns:
            if name not in cols:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")


def seed_topics(conn: sqlite3.Connection) -> None:
    if not config.TAXONOMY_PATH.exists():
        return
    taxonomy = yaml.safe_load(config.TAXONOMY_PATH.read_text())
    for track, topics in taxonomy.items():
        for name in topics:
            conn.execute(
                "INSERT OR IGNORE INTO topics(track, name) VALUES (?, ?)", (track, name)
            )


def get_setting(key: str) -> str:
    with tx() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    if row is not None and row["value"] not in (None, ""):
        return row["value"]
    return config.DEFAULTS.get(key, "")


def set_setting(key: str, value: str) -> None:
    with tx() as conn:
        conn.execute(
            "INSERT INTO settings(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )


def maintenance() -> None:
    conn = connect()
    try:
        conn.execute("PRAGMA optimize")
        conn.execute("VACUUM")
    finally:
        conn.close()
