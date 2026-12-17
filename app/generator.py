"""Generate a day's question set: selector picks slots, Claude writes the questions."""
import json
import logging
import random
import threading
from datetime import date, datetime

from . import claude_client, config, db, schemas, selector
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
        mcq_slots = selector.select_mcq_topics(conn, day, {s["topic_id"] for s in slots}, salt) if config.N_MCQ else []
        avoid = selector.recent_mcq_questions(conn, day) if mcq_slots else []

    claude_input = []
    for s in slots:
        item = {k: s[k] for k in ("position", "slot", "track", "topic", "qtype", "difficulty",
                                  "previous_question", "miss_summary")}
        if s["slot"] == "project":
            item.update({k: s[k] for k in ("project_summary", "angle", "previous_questions")})
        claude_input.append(item)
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
    mcqs = _write_mcqs(day, salt, mcq_slots, avoid) if mcq_slots else []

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
            cur = conn.execute(
                """INSERT INTO questions(date, position, slot, topic_id, qtype, difficulty, title,
                   prompt_z, rubric_z, model_answer_z, parent_question_id)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (iso, s["position"], s["slot"], s["topic_id"], s["qtype"], s["difficulty"],
                 q["title"].strip(), z(q["prompt"]), z(q["rubric"]), z(q["model_answer"]),
                 s["parent_question_id"]),
            )
            if s.get("angle_id"):  # mark this angle in the project's bank as used
                conn.execute("UPDATE project_angles SET question_id=? WHERE id=?", (cur.lastrowid, s["angle_id"]))
            conn.execute(
                "UPDATE topics SET times_asked = times_asked + 1, last_seen = ? WHERE id = ?",
                (iso, s["topic_id"]),
            )
        conn.executemany(
            """INSERT INTO mcqs(date, position, topic_id, kind, question, options, answer, explanation)
               VALUES (?,?,?,?,?,?,?,?)""",
            [(iso, m["position"], m["topic_id"], m["kind"], m["question"], json.dumps(m["options"]),
              m["answer"], m["explanation"]) for m in mcqs],
        )
    log.info("generated %d questions and %d MCQs for %s", len(slots), len(mcqs), iso)


def _write_mcqs(day: date, salt: int, mcq_slots: list[dict], avoid: list[str]) -> list[dict]:
    """Ask Claude for the quick-revision MCQs, check them, and shuffle each one's options
    (models tend to put the right answer first)."""
    prompt = "Write today's quick-revision MCQs.\n\n" + json.dumps(
        {"slots": [{k: s[k] for k in ("position", "track", "topic")} for s in mcq_slots], "avoid": avoid},
        indent=2, ensure_ascii=False)
    out = claude_client.run_json(prompt, task="mcq", schema=schemas.MCQ, model=db.get_setting("model_generate"))
    by_pos = {m["position"]: m for m in out["mcqs"]}
    rng = random.Random(day.toordinal() * 31 + salt)
    mcqs = []
    for s in mcq_slots:
        m = by_pos.get(s["position"])
        if m is None:
            raise claude_client.ClaudeError(f"MCQ generation missing position {s['position']}")
        options = [str(o).strip() for o in m["options"]]
        answer = int(m["answer"])
        if len(options) != 4 or len(set(options)) != 4 or not 0 <= answer < 4:
            raise claude_client.ClaudeError(f"MCQ {s['position']} needs 4 distinct options and an answer index 0-3")
        order = list(range(4))
        rng.shuffle(order)
        mcqs.append({**s, "kind": m["kind"], "question": m["question"].strip(),
                     "options": [options[i] for i in order], "answer": order.index(answer),
                     "explanation": m["explanation"].strip()})
    return mcqs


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
            conn.executemany("UPDATE project_angles SET question_id=NULL WHERE question_id=?", [(q,) for q in qids])
            conn.execute("DELETE FROM questions WHERE date=?", (iso,))
            conn.execute("DELETE FROM mcqs WHERE date=?", (iso,))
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
