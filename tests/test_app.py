from collections import Counter
from datetime import date, datetime, timedelta

from app import db, generator, grader, scheduler, selector
from app.store import unz, z

D0 = date(2026, 12, 16)


def answer_all(iso: str, text_for_position):
    """Submit answers directly (what POST /submit does)."""
    with db.tx() as conn:
        for q in conn.execute("SELECT id, position FROM questions WHERE date=?", (iso,)).fetchall():
            t = text_for_position(q["position"])
            conn.execute("INSERT OR REPLACE INTO answers(question_id, answer_z, skipped) VALUES (?,?,?)",
                         (q["id"], z(t), int(not t)))
        conn.execute("UPDATE daily_sets SET status='submitted' WHERE date=?", (iso,))


def slots_of(iso):
    with db.tx() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT q.*, t.track FROM questions q JOIN topics t ON t.id=q.topic_id WHERE date=?", (iso,))]


def test_compression_roundtrip():
    s = "attention is all you need " * 200 + "üñí"
    b = z(s)
    assert unz(b) == s and len(b) < len(s) / 10


def test_first_day_is_all_new_with_quotas():
    with db.tx() as conn:
        slots = selector.select_slots(conn, D0)
    assert len(slots) == 10
    assert all(s["slot"] == "new" for s in slots)
    types = Counter(s["qtype"] for s in slots)
    assert types["coding"] >= 2 and types["llm"] >= 2
    assert sum(s["track"] == "system_design" for s in slots) <= selector.design_allowed(D0)
    assert len({s["topic_id"] for s in slots}) == 10


def test_mix_after_two_weeks():
    """After history exists: 5 new / 2 recent (last 7 days) / 3 older."""
    day = D0
    for _ in range(12):
        scheduler.tick(datetime.combine(day, datetime.min.time()).replace(hour=7, minute=5))
        answer_all(day.isoformat(), lambda p: "word " * (p % 11))  # varied scores
        scheduler.process_pipeline(day.isoformat())
        day += timedelta(days=1)
    with db.tx() as conn:
        slots = selector.select_slots(conn, day)
    c = Counter(s["slot"] for s in slots)
    assert c == {"new": 5, "recent": 2, "older": 3}
    with db.tx() as conn:
        seen = {r["id"]: r["last_seen"] for r in conn.execute("SELECT id, last_seen FROM topics")}
    for s in slots:
        if s["slot"] == "recent":
            assert (day - timedelta(days=7)).isoformat() <= seen[s["topic_id"]] < day.isoformat()
            assert s["parent_question_id"] is not None
        if s["slot"] == "older":
            assert seen[s["topic_id"]] < (day - timedelta(days=7)).isoformat()


def test_tick_schedule_and_idempotency(sent):
    db.set_setting("email_from", "me@example.com")
    iso = D0.isoformat()
    scheduler.tick(datetime(2026, 12, 16, 6, 59))
    assert not generator.has_set(D0) and sent == []
    scheduler.tick(datetime(2026, 12, 16, 7, 0))
    assert generator.has_set(D0) and len(sent) == 1 and "ready" in sent[0]
    scheduler.tick(datetime(2026, 12, 16, 9, 0))
    assert len(sent) == 1
    # Mac asleep at noon, wakes at 15:00 -> one reminder (14:00 slot), not two
    scheduler.tick(datetime(2026, 12, 16, 15, 0))
    scheduler.tick(datetime(2026, 12, 16, 15, 1))
    assert len(sent) == 2 and "Reminder" in sent[1]
    # Next day: yesterday expires with score 0, new set generated
    scheduler.tick(datetime(2026, 12, 17, 7, 30))
    with db.tx() as conn:
        assert conn.execute("SELECT status FROM daily_sets WHERE date=?", (iso,)).fetchone()[0] == "expired"
        scores = [r[0] for r in conn.execute(
            "SELECT g.score FROM grades g JOIN questions q ON q.id=g.question_id WHERE q.date=?", (iso,))]
        assert scores == [0.0] * 10
    assert generator.has_set(date(2026, 12, 17))


def test_reminders_every_two_hours_until_8pm(sent):
    db.set_setting("email_from", "me@example.com")
    for h, m in [(7, 0), (11, 59), (12, 0), (12, 30), (13, 59), (14, 0), (15, 0), (16, 1),
                 (18, 0), (19, 59), (20, 0), (20, 10), (21, 0), (22, 0)]:
        scheduler.tick(datetime(2026, 12, 16, h, m))
    reminders = [s for s in sent if s.startswith("Reminder")]
    assert len(reminders) == 5  # 12, 14, 16, 18, 20


def test_partial_answers_still_remind_and_submit_stops_them(sent):
    db.set_setting("email_from", "me@example.com")
    scheduler.tick(datetime(2026, 12, 16, 7, 0))
    with db.tx() as conn:
        qid = conn.execute("SELECT id FROM questions LIMIT 1").fetchone()[0]
        conn.execute("INSERT INTO answers(question_id, draft_z) VALUES (?,?)", (qid, z("half done")))
    scheduler.tick(datetime(2026, 12, 16, 12, 0))
    assert sent[-1] == "Reminder: 9 interview questions left, not submitted yet"
    answer_all(D0.isoformat(), lambda p: "w " * 9)
    n = len(sent)
    scheduler.tick(datetime(2026, 12, 16, 14, 0))
    assert not any(s.startswith("Reminder") for s in sent[n:])


def test_wake_after_8pm_grace_sends_nothing(sent):
    db.set_setting("email_from", "me@example.com")
    scheduler.tick(datetime(2026, 12, 16, 7, 0))
    n = len(sent)
    scheduler.tick(datetime(2026, 12, 16, 21, 0))
    assert len(sent) == n


def test_no_email_until_configured(sent):
    scheduler.tick(datetime(2026, 12, 16, 13, 0))
    assert generator.has_set(D0) and sent == []
    db.set_setting("email_from", "me@example.com")
    scheduler.tick(datetime(2026, 12, 16, 13, 1))
    scheduler.tick(datetime(2026, 12, 16, 13, 2))
    assert len(sent) == 1  # ready email doubles as the reminder


def test_late_generation_does_not_double_email(sent):
    db.set_setting("email_from", "me@example.com")
    scheduler.tick(datetime(2026, 12, 16, 14, 0))  # Mac was asleep all morning
    scheduler.tick(datetime(2026, 12, 16, 14, 1))
    assert len(sent) == 1


def test_submit_grade_materials(sent):
    db.set_setting("email_from", "me@example.com")
    iso = D0.isoformat()
    scheduler.tick(datetime(2026, 12, 16, 7, 0))
    # fake grader: score = word count, so odd positions pass, even ones fail
    answer_all(iso, lambda p: "w " * 9 if p % 2 else "too short")
    scheduler.process_pipeline(iso)
    rows = slots_of(iso)
    with db.tx() as conn:
        assert conn.execute("SELECT status FROM daily_sets WHERE date=?", (iso,)).fetchone()[0] == "done"
        mats = conn.execute("""SELECT q.position, m.url, m.verified FROM materials m
                               JOIN questions q ON q.id=m.question_id""").fetchall()
        tstats = conn.execute("SELECT miss_summary, ewma_score FROM topics WHERE times_asked>0").fetchall()
    assert {m[0] for m in mats} == {p for p in range(1, 11) if p % 2 == 0}
    assert any(m[1] and m[2] for m in mats)
    assert all(t[1] is not None for t in tstats)
    assert any("Report card" in s for s in sent)
    assert len(rows) == 10
    # re-running is a no-op
    n = len(sent)
    scheduler.process_pipeline(iso)
    assert len(sent) == n


def test_blank_answers_score_zero():
    iso = D0.isoformat()
    generator.generate_day(D0)
    answer_all(iso, lambda p: "")
    grader.grade_day(D0)
    with db.tx() as conn:
        assert [r[0] for r in conn.execute("SELECT score FROM grades")] == [0.0] * 10


def test_regenerate_resets_bookkeeping():
    generator.generate_day(D0)
    before = {r["topic_id"] for r in slots_of(D0.isoformat())}
    generator.regenerate_day(D0)
    after = {r["topic_id"] for r in slots_of(D0.isoformat())}
    assert len(after) == 10 and before != after
    with db.tx() as conn:
        assert conn.execute("SELECT SUM(times_asked) FROM topics").fetchone()[0] == 10


def test_web_flow():
    from fastapi.testclient import TestClient
    from app.main import app
    with TestClient(app) as c:
        assert "Generate now" in c.get("/").text
        generator.generate_day(date.today())
        page = c.get("/").text
        assert "Submit all" in page
        with db.tx() as conn:
            qids = [r[0] for r in conn.execute("SELECT id FROM questions WHERE date=?", (date.today().isoformat(),))]
        assert c.post("/api/draft", json={"question_id": qids[0], "text": "draft"}).status_code == 200
        r = c.post(f"/submit/{date.today().isoformat()}",
                   data={f"answer_{q}": "one two three" for q in qids}, follow_redirects=False)
        assert r.status_code == 303
        for path in ("/history", "/topics", "/settings", f"/q/{qids[0]}", f"/report/{date.today().isoformat()}"):
            assert c.get(path).status_code == 200, path
        # 3-word answers fail and every topic is already easy, so fake one level-up to check how it renders.
        # Grading runs in a background thread: wait for it before editing its rows.
        import time
        for _ in range(100):
            if c.get(f"/api/day/{date.today().isoformat()}/status").json()["status"] == "done":
                break
            time.sleep(0.05)
        with db.tx() as conn:
            conn.execute("UPDATE grades SET level_before='easy', level_after='medium' WHERE question_id=?", (qids[0],))
        assert "easy → medium" in c.get(f"/report/{date.today().isoformat()}").text
        assert "Passes in a row" in c.get("/settings").text


# --- difficulty levels -------------------------------------------------------

def topic_state(tid):
    with db.tx() as conn:
        r = conn.execute("SELECT level, streak FROM topics WHERE id=?", (tid,)).fetchone()
    return r["level"], r["streak"]


def apply(tid, *scores):
    """Run scores through the level rule for one topic; return the last (before, after, streak)."""
    out = None
    with db.tx() as conn:
        for s in scores:
            out = grader._update_topic_score(conn, tid, s, grader._rules())
    return out


def test_new_topics_start_easy():
    with db.tx() as conn:
        slots = selector.select_slots(conn, D0)
    assert all(s["difficulty"] == "easy" for s in slots)


def test_streak_levels_up_and_fail_levels_down():
    assert apply(1, 8) == ("easy", "easy", 1)
    assert apply(1, 9) == ("easy", "medium", 0)
    assert topic_state(1) == (1, 0)
    apply(1, 8)
    assert apply(1, 3) == ("medium", "easy", 0)
    assert topic_state(1) == (0, 0)


def test_level_bounds():
    assert apply(1, 0) == ("easy", "easy", 0)
    apply(1, *[10] * 20)
    assert topic_state(1)[0] == 3
    assert apply(1, 10)[:2] == ("expert", "expert")


def test_streak_setting():
    db.set_setting("level_up_streak", "1")
    assert apply(1, 7) == ("easy", "medium", 0)
    db.set_setting("level_up_streak", "3")
    apply(1, 7, 7)
    assert apply(1, 7) == ("medium", "hard", 0)


def test_blank_and_expired_drop_level():
    iso = D0.isoformat()
    generator.generate_day(D0)
    tids = [r["topic_id"] for r in slots_of(iso)]
    with db.tx() as conn:
        conn.execute(f"UPDATE topics SET level=2, streak=1 WHERE id IN ({','.join('?' * len(tids))})", tids)
    answer_all(iso, lambda p: "")
    grader.grade_day(D0)
    assert all(topic_state(t) == (1, 0) for t in tids)

    d1 = D0 + timedelta(days=1)
    generator.generate_day(d1)
    tids1 = [r["topic_id"] for r in slots_of(d1.isoformat())]
    with db.tx() as conn:
        conn.execute(f"UPDATE topics SET level=1 WHERE id IN ({','.join('?' * len(tids1))})", tids1)
    grader.expire_day(d1)
    assert all(topic_state(t)[0] == 0 for t in tids1)
    with db.tx() as conn:
        changes = {(r[0], r[1]) for r in conn.execute(
            "SELECT g.level_before, g.level_after FROM grades g JOIN questions q ON q.id=g.question_id WHERE q.date=?",
            (d1.isoformat(),))}
    assert changes == {("medium", "easy")}


def test_review_slots_use_earned_level():
    db.set_setting("level_up_streak", "1")
    iso = D0.isoformat()
    generator.generate_day(D0)
    answer_all(iso, lambda p: "w " * 9)  # all pass
    scheduler.process_pipeline(iso)
    passed = {r["topic_id"] for r in slots_of(iso)}
    with db.tx() as conn:
        slots = selector.select_slots(conn, D0 + timedelta(days=1))
    reviews = [s for s in slots if s["slot"] != "new"]
    assert reviews and all(s["topic_id"] in passed and s["difficulty"] == "medium" for s in reviews)
    assert all(s["difficulty"] == "easy" for s in slots if s["slot"] == "new")
