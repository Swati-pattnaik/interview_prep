"""The resume on the Profile page.

Saving a resume stores its text, then Claude reads it (task "resume") to:
- match the ML / DS / AI skills on it to topics in the taxonomy (they're marked on_resume and asked first),
- propose topics the taxonomy is missing, which are appended to data/taxonomy.local.yaml (git-ignored),
- list the projects, each with a bank of angles to probe. Every project becomes a topic in the
  "projects" track, so it gets a score, a difficulty level and reviews like any other topic.
"""
import io
import json
import logging
import re
import threading
from datetime import date, datetime

import yaml

from . import claude_client, config, db, schemas
from .selector import PROJECT_TRACK, TRACKS
from .store import unz, z

log = logging.getLogger("prep.profile")
MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_CHARS = 30_000
MIN_CHARS = 200
MAX_NEW_TOPICS = 15
MAX_PROJECTS = 8
MAX_ANGLES = 10
_lock = threading.Lock()


class ResumeError(ValueError):
    """A problem with the resume itself, worded for the person uploading it."""


def clean_text(text: str) -> str:
    text = re.sub(r"[ \t ]+", " ", text)
    text = re.sub(r"\n\s*\n\s*\n+", "\n\n", text).strip()
    if len(text) < MIN_CHARS:
        raise ResumeError("There's almost no text there. If it's a scanned PDF, paste the text instead.")
    return text[:MAX_CHARS]


def extract_text(filename: str, data: bytes) -> str:
    if len(data) > MAX_FILE_BYTES:
        raise ResumeError("That file is over 5 MB. Upload a smaller PDF, or paste the text.")
    if filename.lower().endswith(".pdf") or data[:5] == b"%PDF-":
        from pypdf import PdfReader
        try:
            reader = PdfReader(io.BytesIO(data))
            text = "\n".join(page.extract_text() or "" for page in reader.pages)
        except Exception as e:
            raise ResumeError(f"Couldn't read that PDF ({type(e).__name__}). Paste the text instead.") from e
    else:
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as e:
            raise ResumeError("Upload a PDF or a plain-text file, or paste the text.") from e
    return clean_text(text)


def save_resume(text: str, filename: str) -> None:
    """Store the resume text, replacing any earlier one. Call parse_resume() afterwards."""
    with db.tx() as conn:
        conn.execute(
            """INSERT INTO resume(id, filename, text_z, uploaded_at, status) VALUES (1, ?, ?, ?, 'reading')
               ON CONFLICT(id) DO UPDATE SET filename=excluded.filename, text_z=excluded.text_z,
               uploaded_at=excluded.uploaded_at, status='reading', last_error=NULL""",
            (filename, z(text), datetime.now().isoformat(timespec="seconds")))


def mark_reading() -> None:
    with db.tx() as conn:
        conn.execute("UPDATE resume SET status='reading', last_error=NULL WHERE id=1")


def remove_resume() -> None:
    """Forget the resume. Topics it added stay in the taxonomy; project history stays but they're no longer asked."""
    with db.tx() as conn:
        conn.execute("DELETE FROM resume")
        conn.execute("UPDATE projects SET active=0")
        conn.execute("UPDATE topics SET on_resume=0")


def parse_resume() -> None:
    """Have Claude read the saved resume and apply the result. Errors are stored on the resume row."""
    with _lock:
        with db.tx() as conn:
            row = conn.execute("SELECT text_z FROM resume WHERE id=1").fetchone()
            if row is None:
                return
            taxonomy: dict[str, list[str]] = {tr: [] for tr in TRACKS}
            for r in conn.execute("SELECT track, name FROM topics WHERE track != ? ORDER BY id", (PROJECT_TRACK,)):
                taxonomy.setdefault(r["track"], []).append(r["name"])
        try:
            out = claude_client.run_json(
                "Read this resume.\n\n" + json.dumps({"resume": unz(row["text_z"]), "taxonomy": taxonomy}, indent=1),
                task="resume", schema=schemas.RESUME, model=db.get_setting("model_generate"))
            _apply(out, taxonomy)
        except Exception as e:
            log.exception("reading the resume failed")
            with db.tx() as conn:
                conn.execute("UPDATE resume SET status='error', last_error=? WHERE id=1",
                             (f"{type(e).__name__}: {e}"[:1000],))


def _norm(name: str) -> str:
    return " ".join(str(name).split())


def _apply(out: dict, taxonomy: dict[str, list[str]]) -> None:
    by_name = {n.casefold(): (tr, n) for tr, names in taxonomy.items() for n in names}
    on_resume: list[tuple[str, str]] = []
    new_topics: list[tuple[str, str]] = []
    for item in out["topics"]:
        track, name = item["track"], _norm(item["name"])
        if track not in TRACKS or not name:
            continue
        hit = by_name.get(name.casefold())  # an existing topic, in whichever track it lives
        if hit:
            on_resume.append(hit)
        elif len(new_topics) < MAX_NEW_TOPICS:
            new_topics.append((track, name))
            by_name[name.casefold()] = (track, name)

    # File first: if taxonomy.local.yaml can't be updated, nothing in the database changes either.
    append_to_taxonomy(new_topics)

    with db.tx() as conn:
        for track, name in new_topics:
            conn.execute("INSERT OR IGNORE INTO topics(track, name) VALUES (?, ?)", (track, name))
        conn.execute("UPDATE topics SET on_resume=0")
        for track, name in on_resume + new_topics:
            conn.execute("UPDATE topics SET on_resume=1 WHERE track=? AND name=?", (track, name))

        conn.execute("UPDATE projects SET active=0")
        seen: set[str] = set()
        for p in out["projects"]:
            name = _norm(p["name"])[:80]
            if not name or name.casefold() in seen or len(seen) >= MAX_PROJECTS:
                continue
            seen.add(name.casefold())
            conn.execute("INSERT OR IGNORE INTO topics(track, name) VALUES (?, ?)", (PROJECT_TRACK, name))
            tid = conn.execute("SELECT id FROM topics WHERE track=? AND name=?", (PROJECT_TRACK, name)).fetchone()["id"]
            pr = conn.execute("SELECT id FROM projects WHERE topic_id=?", (tid,)).fetchone()
            if pr:  # same project on a new resume: keep asked angles, replace the unasked ones
                pid = pr["id"]
                conn.execute("UPDATE projects SET summary_z=?, active=1 WHERE id=?", (z(p["summary"]), pid))
                conn.execute("DELETE FROM project_angles WHERE project_id=? AND question_id IS NULL", (pid,))
            else:
                pid = conn.execute("INSERT INTO projects(topic_id, summary_z) VALUES (?, ?)",
                                   (tid, z(p["summary"]))).lastrowid
            asked = {r["angle"].casefold() for r in conn.execute(
                "SELECT angle FROM project_angles WHERE project_id=?", (pid,))}
            for angle in p["angles"][:MAX_ANGLES]:
                angle = _norm(angle)
                if angle and angle.casefold() not in asked:
                    conn.execute("INSERT INTO project_angles(project_id, angle) VALUES (?, ?)", (pid, angle))
                    asked.add(angle.casefold())

        conn.execute(
            "UPDATE resume SET status='done', parsed_at=?, summary_z=?, added_topics=?, last_error=NULL WHERE id=1",
            (datetime.now().isoformat(timespec="seconds"), z(out["summary"]), json.dumps(new_topics)))
    log.info("resume read: %d topics matched, %d added, %d projects", len(on_resume), len(new_topics), len(seen))


def _yaml_item(name: str, comment: str) -> str:
    """A list item that YAML reads back as exactly `name`, quoting only when it must."""
    for text in (name, json.dumps(name)):
        if yaml.safe_load(f"- {text}  # {comment}") == [name]:
            return f"  - {text}  # {comment}"
    raise ValueError(f"can't write topic name {name!r} to YAML")


LOCAL_HEADER = """# Your own topics, added from your resume on the Profile page. Read together with taxonomy.yaml.
# This file is git-ignored, so it never leaves your computer through git. Edit freely; restart to apply.
"""


def append_to_taxonomy(new_topics: list[tuple[str, str]]) -> None:
    """Append topics to their track's list in taxonomy.local.yaml, keeping the file's comments and order.

    That file is git-ignored: topics taken from your resume are personal, so they stay out of the shared taxonomy.yaml.
    """
    if not new_topics:
        return
    path = config.TAXONOMY_LOCAL_PATH
    lines = path.read_text().splitlines() if path.exists() else LOCAL_HEADER.splitlines()
    comment = f"from resume, {date.today().isoformat()}"
    for track, name in new_topics:
        try:
            start = next(i for i, line in enumerate(lines) if line.rstrip() == f"{track}:")
        except StopIteration:
            lines += ["", f"{track}:"]
            start = len(lines) - 1
        end = start + 1
        while end < len(lines) and (lines[end].startswith((" ", "\t")) or not lines[end].strip()):
            end += 1
        while end > start + 1 and not lines[end - 1].strip():
            end -= 1
        lines.insert(end, _yaml_item(name, comment))
    text = "\n".join(lines) + "\n"
    parsed = yaml.safe_load(text) or {}
    for track, name in new_topics:
        if name not in (parsed.get(track) or []):
            raise ValueError(f"updating {path} failed: {name!r} not found under {track} after the edit")
    path.write_text(text)


def load_profile() -> dict:
    """Everything the Profile page shows."""
    with db.tx() as conn:
        r = conn.execute("SELECT * FROM resume WHERE id=1").fetchone()
        topics = [dict(t) for t in conn.execute(
            "SELECT track, name, times_asked, ewma_score FROM topics WHERE on_resume=1 ORDER BY track, name")]
        projects = [dict(p) for p in conn.execute(
            """SELECT t.id topic_id, t.name, t.level, t.times_asked, t.ewma_score, p.id, p.summary_z,
                      (SELECT COUNT(*) FROM project_angles a WHERE a.project_id=p.id) angles,
                      (SELECT COUNT(*) FROM project_angles a WHERE a.project_id=p.id AND a.question_id IS NOT NULL) asked
               FROM projects p JOIN topics t ON t.id=p.topic_id WHERE p.active=1 ORDER BY p.id""")]
        for p in projects:
            p["summary"] = unz(p.pop("summary_z"))
            p["bank"] = [a["angle"] for a in conn.execute(
                "SELECT angle FROM project_angles WHERE project_id=? AND question_id IS NULL ORDER BY id", (p["id"],))]
    resume = None
    if r:
        resume = {k: r[k] for k in ("filename", "uploaded_at", "status", "parsed_at", "last_error")}
        resume["summary"] = unz(r["summary_z"])
        resume["added_topics"] = json.loads(r["added_topics"] or "[]")
        resume["chars"] = len(unz(r["text_z"]))
    return {"resume": resume, "topics": topics, "projects": projects}
