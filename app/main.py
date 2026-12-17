"""FastAPI app: today's questions, reports, history, topic strength, settings. Runs the tick loop."""
import asyncio
import json
import logging
import os
import threading
from contextlib import asynccontextmanager
from datetime import date, datetime
from urllib.parse import quote

import markdown as md
from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from markupsafe import Markup
from pydantic import BaseModel

from . import config, db, generator, mailer, profile, scheduler, selector
from .store import unz, z

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("prep.web")


async def _tick_loop():
    while True:
        try:
            await asyncio.to_thread(scheduler.tick)
        except Exception:
            log.exception("tick failed")
        await asyncio.sleep(config.TICK_SECONDS)


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init_db()
    task = None if os.environ.get("NO_TICK") == "1" else asyncio.create_task(_tick_loop())
    yield
    if task:
        task.cancel()


app = FastAPI(lifespan=lifespan)
app.mount("/static", StaticFiles(directory=config.ROOT / "app" / "static"), name="static")
templates = Jinja2Templates(directory=config.ROOT / "app" / "templates")


def render_md(text: str | None) -> Markup:
    return Markup(md.markdown(text or "", extensions=["fenced_code", "tables", "sane_lists"]))


templates.env.filters["md"] = render_md


def day_label(iso: str) -> str:
    """'2026-12-16' -> 'Wednesday 16 December' (the year only when it isn't this year)."""
    d = date.fromisoformat(iso)
    return f"{d:%A} {d.day} {d:%B}" + ("" if d.year == date.today().year else f" {d.year}")

TRACK_LABEL = {
    "research_engineer": "Research Eng", "data_science": "Data Science",
    "llm_engineer": "LLM / AI Eng", "system_design": "System Design", "dsa": "DSA",
    "projects": "Your projects",
}
templates.env.globals["TRACK_LABEL"] = TRACK_LABEL
templates.env.globals["QTYPE_LABEL"] = {"concept": "Concept", "coding": "Coding", "design": "System design", "llm": "LLM practice", "project": "Project deep-dive"}


def _run_bg(fn, *args):
    threading.Thread(target=fn, args=args, daemon=True).start()


def _load_day(iso: str) -> tuple[dict | None, list[dict]]:
    with db.tx() as conn:
        ds = conn.execute("SELECT * FROM daily_sets WHERE date=?", (iso,)).fetchone()
        rows = conn.execute(
            """SELECT q.*, t.name topic, t.track, a.draft_z, a.answer_z, a.skipped, g.score, g.feedback_z,
                      g.level_before, g.level_after, g.streak_after
               FROM questions q JOIN topics t ON t.id=q.topic_id
               LEFT JOIN answers a ON a.question_id=q.id LEFT JOIN grades g ON g.question_id=q.id
               WHERE q.date=? ORDER BY q.position""", (iso,)).fetchall()
        mats = conn.execute(
            """SELECT m.* FROM materials m JOIN questions q ON q.id=m.question_id WHERE q.date=?
               ORDER BY m.id""", (iso,)).fetchall()
    by_q: dict[int, list] = {}
    for m in mats:
        by_q.setdefault(m["question_id"], []).append(
            {"url": m["url"], "title": m["title"], "note": unz(m["note_z"]), "verified": m["verified"]})
    qs = []
    for r in rows:
        qs.append({
            "id": r["id"], "position": r["position"], "slot": r["slot"], "qtype": r["qtype"],
            "difficulty": r["difficulty"], "title": r["title"], "topic": r["topic"], "track": r["track"],
            "prompt": unz(r["prompt_z"]), "rubric": unz(r["rubric_z"]), "model_answer": unz(r["model_answer_z"]),
            "draft": unz(r["draft_z"]) or "", "answer": unz(r["answer_z"]), "skipped": r["skipped"],
            "score": r["score"], "feedback": unz(r["feedback_z"]), "materials": by_q.get(r["id"], []),
            "level_before": r["level_before"], "level_after": r["level_after"], "streak_after": r["streak_after"],
        })
    return (dict(ds) if ds else None), qs


def load_mcqs(iso: str) -> list[dict]:
    """The day's quick-revision MCQs. `correct` is None until one is picked."""
    with db.tx() as conn:
        rows = conn.execute(
            """SELECT m.*, t.name topic, t.track FROM mcqs m JOIN topics t ON t.id=m.topic_id
               WHERE m.date=? ORDER BY m.position""", (iso,)).fetchall()
    return [{**dict(r), "options": json.loads(r["options"]),
             "correct": None if r["chosen"] is None else r["chosen"] == r["answer"]} for r in rows]


templates.env.globals["MCQ_KIND_LABEL"] = {
    "formula": "Formula", "definition": "Definition", "abbreviation": "Abbreviation", "fact": "Key fact"}


@app.get("/", response_class=HTMLResponse)
def today(request: Request):
    iso = date.today().isoformat()
    ds, qs = _load_day(iso)
    if ds and ds["status"] != "open":
        return RedirectResponse(f"/report/{iso}", status_code=303)
    return templates.TemplateResponse(request, "today.html", {
        "ds": ds, "qs": qs, "mcqs": load_mcqs(iso), "iso": iso, "day_label": day_label(iso), "generate_time": db.get_setting("generate_time"),
        "reminder_time": db.get_setting("reminder_time"),
        "reminder_interval": db.get_setting("reminder_interval_hours"),
        "reminder_end": db.get_setting("reminder_end_time"),
    })


@app.post("/generate-now")
def generate_now():
    def job():
        try:
            generator.generate_day(date.today())
        except Exception:
            log.exception("manual generation failed")
    _run_bg(job)
    return RedirectResponse("/?generating=1", status_code=303)


class Draft(BaseModel):
    question_id: int
    text: str


@app.post("/api/draft")
def save_draft(d: Draft):
    with db.tx() as conn:
        row = conn.execute(
            "SELECT ds.status FROM questions q JOIN daily_sets ds ON ds.date=q.date WHERE q.id=?",
            (d.question_id,)).fetchone()
        if row is None or row["status"] != "open":
            raise HTTPException(409, "set is not open")
        conn.execute(
            """INSERT INTO answers(question_id, draft_z) VALUES (?, ?)
               ON CONFLICT(question_id) DO UPDATE SET draft_z=excluded.draft_z""",
            (d.question_id, z(d.text)))
    return JSONResponse({"ok": True, "saved_at": datetime.now().strftime("%H:%M:%S")})


class McqPick(BaseModel):
    mcq_id: int
    choice: int


@app.post("/api/mcq")
def save_mcq_pick(p: McqPick):
    if not 0 <= p.choice < 4:
        raise HTTPException(422, "choice must be 0-3")
    with db.tx() as conn:
        row = conn.execute(
            "SELECT ds.status FROM mcqs m JOIN daily_sets ds ON ds.date=m.date WHERE m.id=?", (p.mcq_id,)).fetchone()
        if row is None or row["status"] != "open":
            raise HTTPException(409, "set is not open")
        conn.execute("UPDATE mcqs SET chosen=? WHERE id=?", (p.choice, p.mcq_id))
    return {"ok": True}


@app.post("/submit/{iso}")
async def submit(iso: str, request: Request):
    form = await request.form()
    now = datetime.now().isoformat(timespec="seconds")
    with db.tx() as conn:
        ds = conn.execute("SELECT status FROM daily_sets WHERE date=?", (iso,)).fetchone()
        if ds is None or ds["status"] != "open":
            raise HTTPException(409, "set is not open")
        for q in conn.execute("SELECT id FROM questions WHERE date=?", (iso,)).fetchall():
            text = str(form.get(f"answer_{q['id']}", "")).strip()
            conn.execute(
                """INSERT INTO answers(question_id, draft_z, answer_z, submitted_at, skipped) VALUES (?,?,?,?,?)
                   ON CONFLICT(question_id) DO UPDATE SET draft_z=excluded.draft_z, answer_z=excluded.answer_z,
                   submitted_at=excluded.submitted_at, skipped=excluded.skipped""",
                (q["id"], z(text), z(text), now, int(not text)))
        for m in conn.execute("SELECT id FROM mcqs WHERE date=?", (iso,)).fetchall():
            pick = str(form.get(f"mcq_{m['id']}", ""))
            if pick in ("0", "1", "2", "3"):
                conn.execute("UPDATE mcqs SET chosen=? WHERE id=?", (int(pick), m["id"]))
        conn.execute("UPDATE daily_sets SET status='submitted', submitted_at=? WHERE date=?", (now, iso))
    _run_bg(scheduler.process_pipeline, iso)
    return RedirectResponse(f"/report/{iso}", status_code=303)


@app.post("/retry/{iso}")
def retry(iso: str):
    _run_bg(scheduler.process_pipeline, iso)
    return RedirectResponse(f"/report/{iso}", status_code=303)


@app.get("/report/{iso}", response_class=HTMLResponse)
def report(iso: str, request: Request):
    ds, qs = _load_day(iso)
    if ds is None:
        raise HTTPException(404)
    if ds["status"] == "open" and iso == date.today().isoformat():
        return RedirectResponse("/", status_code=303)
    scores = [q["score"] for q in qs if q["score"] is not None]
    mcqs = load_mcqs(iso)
    return templates.TemplateResponse(request, "report.html", {
        "ds": ds, "qs": qs, "mcqs": mcqs, "mcq_right": sum(1 for m in mcqs if m["correct"]), "iso": iso, "day_label": day_label(iso), "pass_score": float(db.get_setting("pass_score")),
        "avg": (sum(scores) / len(scores)) if scores else None,
        "levels": config.LEVELS, "level_up_streak": db.get_setting("level_up_streak"),
    })


@app.get("/history", response_class=HTMLResponse)
def history(request: Request, track: str = "", q: str = "", max_score: float | None = None):
    sql = """SELECT q.id, q.date, q.position, q.title, q.qtype, q.slot, t.name topic, t.track, g.score, ds.status
             FROM questions q JOIN topics t ON t.id=q.topic_id JOIN daily_sets ds ON ds.date=q.date
             LEFT JOIN grades g ON g.question_id=q.id WHERE 1=1"""
    args: list = []
    if track:
        sql += " AND t.track=?"; args.append(track)
    if q:
        sql += " AND (q.title LIKE ? OR t.name LIKE ?)"; args += [f"%{q}%", f"%{q}%"]
    if max_score is not None:
        sql += " AND g.score <= ?"; args.append(max_score)
    sql += " ORDER BY q.date DESC, q.position LIMIT 500"
    with db.tx() as conn:
        rows = [dict(r) for r in conn.execute(sql, args)]
        days = [dict(r) for r in conn.execute(
            """SELECT ds.date, ds.status, AVG(g.score) avg FROM daily_sets ds
               LEFT JOIN questions q ON q.date=ds.date LEFT JOIN grades g ON g.question_id=q.id
               GROUP BY ds.date ORDER BY ds.date DESC LIMIT 60""")]
    return templates.TemplateResponse(request, "history.html", {
        "rows": rows, "days": days, "track": track, "q": q, "max_score": max_score})


@app.get("/q/{qid}", response_class=HTMLResponse)
def question_detail(qid: int, request: Request):
    with db.tx() as conn:
        r = conn.execute("SELECT date FROM questions WHERE id=?", (qid,)).fetchone()
    if r is None:
        raise HTTPException(404)
    ds, qs = _load_day(r["date"])
    q = next(x for x in qs if x["id"] == qid)
    return templates.TemplateResponse(request, "question.html", {
        "q": q, "ds": ds, "pass_score": float(db.get_setting("pass_score"))})


@app.get("/topics", response_class=HTMLResponse)
def topics(request: Request):
    with db.tx() as conn:
        # Projects show while on the current resume, or once they have history.
        rows = [dict(r) for r in conn.execute(
            """SELECT t.* FROM topics t LEFT JOIN projects p ON p.topic_id = t.id
               WHERE t.track != 'projects' OR p.active = 1 OR t.times_asked > 0
               ORDER BY t.track = 'projects', t.track, t.name""")]
    by_track: dict[str, list] = {}
    for r in rows:
        by_track.setdefault(r["track"], []).append(r)
    covered = sum(1 for r in rows if r["times_asked"] and r["track"] != "projects")
    total = sum(1 for r in rows if r["track"] != "projects")
    return templates.TemplateResponse(request, "topics.html", {
        "by_track": by_track, "covered": covered, "total": total})


def _track_choices() -> list[dict]:
    with db.tx() as conn:
        on = set(selector.active_tracks(conn))
        counts = dict(conn.execute("SELECT track, COUNT(*) FROM topics GROUP BY track").fetchall())
    return [{"key": tr, "label": TRACK_LABEL.get(tr, tr), "on": tr in on, "topics": counts.get(tr, 0)}
            for tr in selector.TRACKS]


@app.get("/profile", response_class=HTMLResponse)
def profile_page(request: Request, msg: str = ""):
    return templates.TemplateResponse(request, "profile.html", {
        **profile.load_profile(), "msg": msg, "n_project": config.N_PROJECT,
        "n_older": config.N_OLDER, "levels": config.LEVELS, "track_choices": _track_choices()})


@app.post("/profile/tracks")
async def profile_tracks(request: Request):
    chosen = set((await request.form()).getlist("track"))
    off = [tr for tr in selector.TRACKS if tr not in chosen]
    if len(off) == len(selector.TRACKS):
        return RedirectResponse("/profile?msg=" + quote("Choose at least one track.") + "#tracks", status_code=303)
    db.set_setting(selector.TRACKS_OFF_KEY, json.dumps(off))
    return RedirectResponse("/profile?msg=" + quote("Tracks saved. They apply from the next set of questions.")
                            + "#tracks", status_code=303)


def _parse_in_background():
    try:
        profile.parse_resume()
    except Exception:
        log.exception("reading the resume failed")


@app.post("/profile/resume")
async def profile_save(request: Request):
    form = await request.form()
    upload = form.get("file")
    pasted = str(form.get("text") or "").strip()
    try:
        if upload is not None and getattr(upload, "filename", ""):
            data = await upload.read(profile.MAX_FILE_BYTES + 1)
            text, name = profile.extract_text(upload.filename, data), upload.filename
        elif pasted:
            text, name = profile.clean_text(pasted), "Pasted text"
        else:
            raise profile.ResumeError("Choose a PDF or paste your resume first.")
    except profile.ResumeError as e:
        return RedirectResponse("/profile?msg=" + quote(str(e)), status_code=303)
    profile.save_resume(text, name)
    _run_bg(_parse_in_background)
    return RedirectResponse("/profile", status_code=303)


@app.post("/profile/reread")
def profile_reread():
    profile.mark_reading()
    _run_bg(_parse_in_background)
    return RedirectResponse("/profile", status_code=303)


@app.post("/profile/remove")
def profile_remove():
    profile.remove_resume()
    return RedirectResponse("/profile?msg=" + quote("Resume removed. Project questions stop from the next set."),
                            status_code=303)


@app.get("/api/profile/status")
def profile_status():
    with db.tx() as conn:
        r = conn.execute("SELECT status, last_error FROM resume WHERE id=1").fetchone()
    return {"status": r["status"] if r else None, "error": r["last_error"] if r else None}


SETTING_KEYS = ["email_from", "email_to", "generate_time", "reminder_time", "reminder_interval_hours",
                "reminder_end_time", "pass_score", "level_up_streak",
                "model_generate", "model_grade", "model_materials"]


@app.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request, msg: str = ""):
    vals = {k: db.get_setting(k) for k in SETTING_KEYS}
    return templates.TemplateResponse(request, "settings.html", {"vals": vals, "msg": msg})


@app.post("/settings")
async def settings_save(request: Request):
    form = await request.form()
    for k in SETTING_KEYS:
        if k in form:
            db.set_setting(k, str(form[k]).strip())
    return RedirectResponse("/settings?msg=Saved", status_code=303)


@app.post("/settings/test-email")
def test_email():
    try:
        mailer.send("Interview Prep test email", "If you can read this, email reminders work.")
        msg = "Test email sent"
    except Exception as e:
        msg = f"Email failed: {e}"
    return RedirectResponse(f"/settings?msg={msg}", status_code=303)


@app.post("/settings/regenerate")
def regenerate():
    def job():
        try:
            generator.regenerate_day(date.today())
        except Exception:
            log.exception("regenerate failed")
    _run_bg(job)
    return RedirectResponse("/?generating=1", status_code=303)


@app.get("/api/status")
def status():
    iso = date.today().isoformat()
    with db.tx() as conn:
        ds = conn.execute("SELECT status, last_error FROM daily_sets WHERE date=?", (iso,)).fetchone()
    return {"date": iso, "status": ds["status"] if ds else None,
            "error": ds["last_error"] if ds else (db.get_setting("gen_error") or None)}


@app.get("/api/day/{iso}/status")
def day_status(iso: str):
    with db.tx() as conn:
        ds = conn.execute("SELECT status, last_error FROM daily_sets WHERE date=?", (iso,)).fetchone()
    if ds is None:
        raise HTTPException(404)
    return {"status": ds["status"], "error": ds["last_error"]}
