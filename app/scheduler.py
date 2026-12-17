"""Idempotent state machine run every config.TICK_SECONDS (60s), including right after startup.

Checks state instead of relying on exact cron times, so a sleeping Mac or a restart
just catches up on the next tick. Every step sets a flag, so repeats are no-ops.
"""
import logging
import threading
from datetime import date, datetime, time, timedelta

from . import db, generator, grader, mailer, materials
from .store import unz

log = logging.getLogger("prep.tick")
_lock = threading.Lock()


def _hhmm(s: str) -> time:
    h, m = s.split(":")
    return time(int(h), int(m))


def _set_error(iso: str, err: Exception) -> None:
    with db.tx() as conn:
        conn.execute("UPDATE daily_sets SET last_error=? WHERE date=?", (f"{type(err).__name__}: {err}"[:2000], iso))


def process_pipeline(iso: str) -> None:
    """submitted -> graded -> done (+ report email). Safe to call repeatedly."""
    day = date.fromisoformat(iso)
    try:
        grader.grade_day(day)
        materials.find_materials(day)
    except Exception as e:
        log.exception("pipeline failed for %s", iso)
        _set_error(iso, e)
        return
    with db.tx() as conn:
        ds = conn.execute("SELECT status FROM daily_sets WHERE date=?", (iso,)).fetchone()
        if ds["status"] != "done" or db_flag(conn, f"report_sent:{iso}"):
            return
        stats = conn.execute(
            """SELECT AVG(g.score) avg, SUM(g.score < ?) wrong FROM grades g
               JOIN questions q ON q.id=g.question_id WHERE q.date=?""",
            (float(db.get_setting("pass_score")), iso),
        ).fetchone()
        mcq = conn.execute("SELECT COUNT(*) n, COALESCE(SUM(chosen = answer), 0) r FROM mcqs WHERE date=?",
                           (iso,)).fetchone()
    try:
        if db.get_setting("email_from"):
            mailer.send_report(iso, stats["avg"] or 0, stats["wrong"] or 0, mcq["r"], mcq["n"])
    except Exception as e:
        log.warning("report email failed: %s", e)
    with db.tx() as conn:
        set_flag(conn, f"report_sent:{iso}")


def db_flag(conn, key: str) -> bool:
    return conn.execute("SELECT 1 FROM settings WHERE key=?", (key,)).fetchone() is not None


def set_flag(conn, key: str) -> None:
    conn.execute("INSERT OR IGNORE INTO settings(key, value) VALUES (?, '1')", (key,))


REMINDER_GRACE = timedelta(minutes=30)  # a Mac waking up to 30 min after the last slot still sends it


def due_reminder_slot(now: datetime) -> datetime | None:
    """Most recent reminder slot (reminder_time + k * interval, up to reminder_end_time) at or before now.

    None before the first slot or after the last slot plus grace.
    """
    start = datetime.combine(now.date(), _hhmm(db.get_setting("reminder_time")))
    end = datetime.combine(now.date(), _hhmm(db.get_setting("reminder_end_time")))
    interval = timedelta(hours=float(db.get_setting("reminder_interval_hours")))
    if now < start or start > end or now > end + REMINDER_GRACE:
        return None
    k = int((min(now, end) - start) / interval)
    return start + k * interval


def tick(now: datetime | None = None) -> None:
    if not _lock.acquire(blocking=False):
        log.info("tick already running; skipping")
        return
    try:
        _tick(now or datetime.now())
    finally:
        _lock.release()


def _tick(now: datetime) -> None:
    today = now.date()
    iso = today.isoformat()

    # 1. Expire unsubmitted sets from previous days (fresh set each day).
    with db.tx() as conn:
        stale = [r["date"] for r in conn.execute(
            "SELECT date FROM daily_sets WHERE status='open' AND date<?", (iso,))]
        pending = [r["date"] for r in conn.execute(
            "SELECT date FROM daily_sets WHERE status IN ('submitted','graded')")]
    for d in stale:
        grader.expire_day(date.fromisoformat(d))

    # 2. Finish grading / materials for any submitted set (retry path).
    for d in pending:
        process_pipeline(d)

    # 3. Generate today's set at/after generate_time.
    if now.time() >= _hhmm(db.get_setting("generate_time")) and not generator.has_set(today):
        try:
            generator.generate_day(today)
        except Exception:
            log.exception("generation failed for %s; will retry next tick", iso)
            return

    with db.tx() as conn:
        ds = conn.execute("SELECT * FROM daily_sets WHERE date=?", (iso,)).fetchone()
    if ds is None or not db.get_setting("email_from"):
        _maintenance(now)
        return  # emails wait until `make email` is done; the ready email then goes out on the next tick
    slot = due_reminder_slot(now)
    ds = dict(ds)
    emailed = False

    # 4. "Ready" email (once). If it only goes out after the first reminder time, it counts as that slot's reminder.
    if not ds["ready_email_sent"] and ds["status"] == "open":
        with db.tx() as conn:
            titles = [r["title"] for r in conn.execute(
                "SELECT title FROM questions WHERE date=? ORDER BY position", (iso,))]
            n_mcq = conn.execute("SELECT COUNT(*) FROM mcqs WHERE date=?", (iso,)).fetchone()[0]
        try:
            mailer.send_ready(iso, titles, n_mcq)
            with db.tx() as conn:
                conn.execute(
                    "UPDATE daily_sets SET ready_email_sent=1, last_reminder_at=COALESCE(?, last_reminder_at) WHERE date=?",
                    (now.isoformat(timespec="seconds") if slot else None, iso),
                )
        except Exception as e:
            log.warning("ready email failed: %s", e)
        emailed = True  # never send two emails in one tick

    # 5. Reminders every `reminder_interval_hours` from reminder_time until reminder_end_time,
    #    while the set is unanswered or only partially answered (i.e. not submitted).
    last = ds["last_reminder_at"]
    if (not emailed and slot and ds["status"] == "open"
            and (last is None or datetime.fromisoformat(last) < slot)):
        with db.tx() as conn:
            drafted = sum(
                1 for r in conn.execute(
                    "SELECT a.draft_z FROM answers a JOIN questions q ON q.id=a.question_id WHERE q.date=?",
                    (iso,))
                if (unz(r["draft_z"]) or "").strip()
            )
        nxt = slot + timedelta(hours=float(db.get_setting("reminder_interval_hours")))
        end = datetime.combine(today, _hhmm(db.get_setting("reminder_end_time")))
        try:
            mailer.send_reminder(iso, drafted, nxt.strftime("%H:%M") if nxt <= end else None)
            with db.tx() as conn:
                conn.execute(
                    "UPDATE daily_sets SET reminder_sent=1, last_reminder_at=? WHERE date=?",
                    (now.isoformat(timespec="seconds"), iso))
        except Exception as e:
            log.warning("reminder email failed: %s", e)

    _maintenance(now)


def _maintenance(now: datetime) -> None:
    """Monthly VACUUM."""
    month = now.strftime("%Y-%m")
    with db.tx() as conn:
        done = db_flag(conn, f"vacuum:{month}")
    if not done:
        db.maintenance()
        with db.tx() as conn:
            set_flag(conn, f"vacuum:{month}")
