"""Grade a submitted day, update per-topic stats, expire unanswered days."""
import json
import logging
from datetime import date, datetime

from . import claude_client, config, db, schemas
from .store import unz, z

log = logging.getLogger("prep.grade")
EWMA_ALPHA = 0.4


def _rules() -> tuple[float, int]:
    """(pass_score, passes in a row needed to level up), read once per grading run."""
    return float(db.get_setting("pass_score")), max(1, int(float(db.get_setting("level_up_streak"))))


def _update_topic_score(conn, topic_id: int, score: float, rules: tuple[float, int]) -> tuple[str, str, int]:
    """Update the topic's score average and difficulty level. Returns (level_before, level_after, streak_after).

    A pass extends the streak; `streak_needed` passes in a row move the topic up a level.
    A fail (including blank or expired, which score 0) drops it a level and resets the streak.
    """
    pass_score, streak_needed = rules
    row = conn.execute("SELECT ewma_score, level, streak FROM topics WHERE id=?", (topic_id,)).fetchone()
    prev = row["ewma_score"]
    ewma = score if prev is None else (1 - EWMA_ALPHA) * prev + EWMA_ALPHA * score
    top = len(config.LEVELS) - 1
    before = min(row["level"], top)
    level, streak = before, row["streak"]
    if score >= pass_score:
        streak += 1
        if streak >= streak_needed and level < top:
            level, streak = level + 1, 0
    else:
        level, streak = max(level - 1, 0), 0
    conn.execute(
        "UPDATE topics SET ewma_score=?, last_score=?, level=?, streak=? WHERE id=?",
        (round(ewma, 2), score, level, streak, topic_id),
    )
    return config.LEVELS[before], config.LEVELS[level], streak


def _save_grade(conn, qid: int, score: float, feedback: str, change: tuple[str, str, int]) -> None:
    conn.execute(
        """INSERT OR REPLACE INTO grades(question_id, score, feedback_z, level_before, level_after, streak_after)
           VALUES (?,?,?,?,?,?)""",
        (qid, score, z(feedback), *change),
    )


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def grade_day(day: date) -> None:
    iso = day.isoformat()
    with db.tx() as conn:
        ds = conn.execute("SELECT * FROM daily_sets WHERE date=?", (iso,)).fetchone()
        if ds is None or ds["status"] != "submitted":
            return
        rows = conn.execute(
            """SELECT q.*, t.name AS topic, t.miss_summary, a.answer_z
               FROM questions q JOIN topics t ON t.id = q.topic_id
               LEFT JOIN answers a ON a.question_id = q.id
               WHERE q.date=? ORDER BY q.position""",
            (iso,),
        ).fetchall()

    answered, blank = [], []
    for r in rows:
        ans = (unz(r["answer_z"]) or "").strip()
        (answered if ans else blank).append((r, ans))

    results: dict[int, dict] = {}
    topic_updates: dict[int, str] = {}
    if answered:
        items = [
            {
                "position": r["position"], "topic_id": r["topic_id"], "topic": r["topic"],
                "qtype": r["qtype"], "difficulty": r["difficulty"], "prompt": unz(r["prompt_z"]), "rubric": unz(r["rubric_z"]),
                "model_answer": unz(r["model_answer_z"]), "answer": ans,
            }
            for r, ans in answered
        ]
        history = {r["topic_id"]: r["miss_summary"] for r, _ in answered}
        prompt = "Grade these answers.\n\n" + json.dumps(
            {"items": items, "topic_history": history}, indent=2
        )
        out = claude_client.run_json(
            prompt, task="grade", schema=schemas.GRADE, model=db.get_setting("model_grade")
        )
        results = {g["position"]: g for g in out["grades"]}
        topic_updates = {u["topic_id"]: u["miss_summary"][:300] for u in out["topic_updates"]}
        missing = [r["position"] for r, _ in answered if r["position"] not in results]
        if missing:
            raise claude_client.ClaudeError(f"grading missing positions {missing}")

    rules = _rules()
    with db.tx() as conn:
        for r, _ in answered:
            g = results[r["position"]]
            score = max(0.0, min(10.0, float(g["score"])))
            fb = g["feedback"]
            if g.get("missed_concepts"):
                fb += "\n\n**Missed concepts:** " + ", ".join(g["missed_concepts"])
            _save_grade(conn, r["id"], score, fb, _update_topic_score(conn, r["topic_id"], score, rules))
        for r, _ in blank:
            _save_grade(conn, r["id"], 0.0, "Left blank: counted as 0. Read the model answer.",
                        _update_topic_score(conn, r["topic_id"], 0.0, rules))
        for tid, summary in topic_updates.items():
            conn.execute("UPDATE topics SET miss_summary=? WHERE id=?", (summary, tid))
        conn.execute(
            "UPDATE daily_sets SET status='graded', graded_at=?, last_error=NULL WHERE date=?",
            (_now(), iso),
        )
    log.info("graded %s: %d answered, %d blank", iso, len(answered), len(blank))


def expire_day(day: date) -> None:
    """An open set from a past day that was never submitted: mark all skipped, score 0."""
    iso = day.isoformat()
    rules = _rules()
    with db.tx() as conn:
        ds = conn.execute("SELECT status FROM daily_sets WHERE date=?", (iso,)).fetchone()
        if ds is None or ds["status"] != "open":
            return
        rows = conn.execute("SELECT id, topic_id FROM questions WHERE date=?", (iso,)).fetchall()
        for r in rows:
            conn.execute(
                """INSERT INTO answers(question_id, skipped) VALUES (?, 1)
                   ON CONFLICT(question_id) DO UPDATE SET skipped=1""",
                (r["id"],),
            )
            _save_grade(conn, r["id"], 0.0, "Skipped (day expired). This topic will come back in review.",
                        _update_topic_score(conn, r["topic_id"], 0.0, rules))
        conn.execute("UPDATE daily_sets SET status='expired' WHERE date=?", (iso,))
    log.info("expired %s", iso)
