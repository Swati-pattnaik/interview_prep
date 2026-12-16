"""Generate a day's question set: selector picks slots, Claude writes the questions."""
import json
import logging
import threading
from datetime import date, datetime

from . import claude_client, db, schemas, selector
from .store import z

log = logging.getLogger("prep.generate")


def has_set(day: date) -> bool:
    with db.tx() as conn:
        return conn.execute("SELECT 1 FROM daily_sets WHERE date=?", (day.isoformat(),)).fetchone() is not None


_gen_lock = threading.RLock()


def generate_day(day: date, salt: int = 0) -> None:
    """Generate once per day; concurrent callers (tick + button) are serialized."""
    with _gen_lock:
        if has_set(day):
            return
        try:
            _generate(day, salt)
            db.set_setting("gen_error", "")
        except Exception as e:
            db.set_setting("gen_error", f"{datetime.now():%H:%M} {type(e).__name__}: {e}"[:1000])
            raise


def _generate(day: date, salt: int) -> None:
    with db.tx() as conn:
        slots = selector.select_slots(conn, day, salt)

    claude_input = [
        {k: s[k] for k in ("position", "slot", "track", "topic", "qtype", "difficulty",
                           "previous_question", "miss_summary")}
        for s in slots
    ]
    prompt = (
        "Write today's interview questions for these slots:\n\n"
        + json.dumps(claude_input, indent=2)
    )
    out = claude_client.run_json(
        prompt, task="generate", schema=schemas.GENERATE, model=db.get_setting("model_generate")
    )
    by_pos = {q["position"]: q for q in out["questions"]}
    missing = [s["position"] for s in slots if s["position"] not in by_pos]
    if missing:
        raise claude_client.ClaudeError(f"generation missing positions {missing}")

    iso = day.isoformat()
    with db.tx() as conn:
        if conn.execute("SELECT 1 FROM daily_sets WHERE date=?", (iso,)).fetchone():
            return  # someone else won the race
        conn.execute(
            "INSERT INTO daily_sets(date, status, generated_at) VALUES (?, 'open', ?)",
            (iso, datetime.now().isoformat(timespec="seconds")),
        )
        for s in slots:
            q = by_pos[s["position"]]
            conn.execute(
                """INSERT INTO questions(date, position, slot, topic_id, qtype, difficulty, title,
                   prompt_z, rubric_z, model_answer_z, parent_question_id)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (iso, s["position"], s["slot"], s["topic_id"], s["qtype"], s["difficulty"],
                 q["title"].strip(), z(q["prompt"]), z(q["rubric"]), z(q["model_answer"]),
                 s["parent_question_id"]),
            )
            conn.execute(
                "UPDATE topics SET times_asked = times_asked + 1, last_seen = ? WHERE id = ?",
                (iso, s["topic_id"]),
            )
    log.info("generated %d questions for %s", len(slots), iso)


def regenerate_day(day: date) -> None:
    """Throw away an unanswered set for `day` and generate a fresh one (settings page button)."""
    with _gen_lock:
        _delete_open_set(day)
        generate_day(day, salt=int(datetime.now().timestamp()))


def _delete_open_set(day: date) -> None:
    iso = day.isoformat()
    with db.tx() as conn:
        row = conn.execute("SELECT status FROM daily_sets WHERE date=?", (iso,)).fetchone()
        if row is None:
            pass
        elif row["status"] != "open":
            raise ValueError("can only regenerate an open (unsubmitted) set")
        else:
            qids = [r["id"] for r in conn.execute("SELECT id FROM questions WHERE date=?", (iso,))]
            topic_ids = [r["topic_id"] for r in conn.execute("SELECT topic_id FROM questions WHERE date=?", (iso,))]
            conn.executemany("DELETE FROM answers WHERE question_id=?", [(q,) for q in qids])
            conn.execute("DELETE FROM questions WHERE date=?", (iso,))
            conn.execute("DELETE FROM daily_sets WHERE date=?", (iso,))
            # roll back bookkeeping so the topics don't look asked
            for tid in topic_ids:
                prev = conn.execute(
                    "SELECT MAX(date) d FROM questions WHERE topic_id=?", (tid,)
                ).fetchone()["d"]
                conn.execute(
                    "UPDATE topics SET times_asked = MAX(times_asked - 1, 0), last_seen = ? WHERE id=?",
                    (prev, tid),
                )
