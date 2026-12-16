"""Grade a submitted day, update per-topic stats, expire unanswered days."""
import json
import logging
from datetime import date, datetime

from . import claude_client, db, schemas
from .store import unz, z

log = logging.getLogger("prep.grade")
EWMA_ALPHA = 0.4


def _update_topic_score(conn, topic_id: int, score: float) -> None:
    row = conn.execute("SELECT ewma_score FROM topics WHERE id=?", (topic_id,)).fetchone()
    prev = row["ewma_score"]
    ewma = score if prev is None else (1 - EWMA_ALPHA) * prev + EWMA_ALPHA * score
    conn.execute(
        "UPDATE topics SET ewma_score=?, last_score=? WHERE id=?", (round(ewma, 2), score, topic_id)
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
                "qtype": r["qtype"], "prompt": unz(r["prompt_z"]), "rubric": unz(r["rubric_z"]),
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

    with db.tx() as conn:
        for r, _ in answered:
            g = results[r["position"]]
            score = max(0.0, min(10.0, float(g["score"])))
            fb = g["feedback"]
            if g.get("missed_concepts"):
                fb += "\n\n**Missed concepts:** " + ", ".join(g["missed_concepts"])
            conn.execute(
                "INSERT OR REPLACE INTO grades(question_id, score, feedback_z) VALUES (?,?,?)",
                (r["id"], score, z(fb)),
            )
            _update_topic_score(conn, r["topic_id"], score)
        for r, _ in blank:
            conn.execute(
                "INSERT OR REPLACE INTO grades(question_id, score, feedback_z) VALUES (?,?,?)",
                (r["id"], 0.0, z("Left blank: counted as 0. Read the model answer.")),
            )
            _update_topic_score(conn, r["topic_id"], 0.0)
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
            conn.execute(
                "INSERT OR REPLACE INTO grades(question_id, score, feedback_z) VALUES (?,?,?)",
                (r["id"], 0.0, z("Skipped (day expired). This topic will come back in review.")),
            )
            _update_topic_score(conn, r["topic_id"], 0.0)
        conn.execute("UPDATE daily_sets SET status='expired' WHERE date=?", (iso,))
    log.info("expired %s", iso)
