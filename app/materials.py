"""Find reading material for wrong answers (score < pass_score) and verify every URL loads."""
import json
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime

import httpx

from . import claude_client, db, schemas
from .store import unz, z

log = logging.getLogger("prep.materials")
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126 Safari/537.36"


def verify_url(url: str) -> bool:
    if not url.startswith(("http://", "https://")):
        return False
    try:
        with httpx.Client(follow_redirects=True, timeout=15, headers={"User-Agent": UA}) as c:
            r = c.get(url)
            return r.status_code < 400
    except httpx.HTTPError:
        return False


def find_materials(day: date) -> None:
    iso = day.isoformat()
    pass_score = float(db.get_setting("pass_score"))
    with db.tx() as conn:
        ds = conn.execute("SELECT status FROM daily_sets WHERE date=?", (iso,)).fetchone()
        if ds is None or ds["status"] != "graded":
            return
        rows = conn.execute(
            """SELECT q.id, q.position, q.qtype, q.prompt_z, t.name AS topic, g.score, g.feedback_z
               FROM questions q JOIN topics t ON t.id=q.topic_id JOIN grades g ON g.question_id=q.id
               WHERE q.date=? AND g.score < ? ORDER BY q.position""",
            (iso, pass_score),
        ).fetchall()

    stored: list[tuple] = []
    if rows:
        items = [
            {"position": r["position"], "topic": r["topic"], "qtype": r["qtype"],
             "question": unz(r["prompt_z"]), "score": r["score"], "grader_feedback": unz(r["feedback_z"])}
            for r in rows
        ]
        out = claude_client.run_json(
            "Find study materials for these missed questions.\n\n" + json.dumps(items, indent=2),
            task="materials", schema=schemas.MATERIALS, model=db.get_setting("model_materials"),
            tools=["WebSearch", "WebFetch"],
        )
        qid_by_pos = {r["position"]: r["id"] for r in rows}
        pending = []
        for item in out["items"]:
            qid = qid_by_pos.get(item["position"])
            if qid is None:
                continue
            stored.append((qid, None, "What you missed", item["note"], 1))
            for res in item["resources"][:4]:
                pending.append((qid, res["url"].strip(), res["title"].strip()))
        with ThreadPoolExecutor(max_workers=8) as pool:
            oks = list(pool.map(lambda p: verify_url(p[1]), pending))
        for (qid, url, title), ok in zip(pending, oks):
            stored.append((qid, url, title, None, int(ok)))
        log.info("materials %s: %d/%d urls verified", iso, sum(oks), len(oks))

    with db.tx() as conn:
        conn.execute(
            "DELETE FROM materials WHERE question_id IN (SELECT id FROM questions WHERE date=?)", (iso,)
        )
        for qid, url, title, note, verified in stored:
            conn.execute(
                "INSERT INTO materials(question_id, url, title, note_z, verified) VALUES (?,?,?,?,?)",
                (qid, url, title, z(note), verified),
            )
        conn.execute(
            "UPDATE daily_sets SET status='done', materials_at=?, last_error=NULL WHERE date=?",
            (datetime.now().isoformat(timespec="seconds"), iso),
        )
