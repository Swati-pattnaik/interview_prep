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


# --- config.yaml daily mix ----------------------------------------------------

def test_daily_mix_file(tmp_path):
    import pytest
    from app import config
    f = tmp_path / "config.yaml"
    assert config.load_daily_mix(tmp_path / "missing.yaml") == config.MIX_DEFAULTS
    f.write_text("daily_mix:\n  new: 3\n  older: 4\n")
    mix = config.load_daily_mix(f)
    assert (mix["new"], mix["recent"], mix["older"], mix["min_llm"]) == (3, 2, 4, 2)
    for bad, msg in [("daily_mix:\n  nwe: 3\n", "unknown"), ("daily_mix:\n  new: two\n", "whole number"),
                     ("daily_mix:\n  new: -1\n", "whole number"),
                     ("daily_mix:\n  new: 0\n  recent: 0\n  older: 0\n", "at least 1"),
                     ("daily_mix:\n  new: 2\n  recent: 0\n  older: 0\n  min_coding: 2\n", "min_coding")]:
        f.write_text(bad)
        with pytest.raises(ValueError, match=msg):
            config.load_daily_mix(f)


def test_repo_config_yaml_is_valid():
    from app import config
    assert config.load_daily_mix(config.ROOT / "config.yaml")["new"] >= 0


def test_selector_follows_daily_mix(monkeypatch):
    from app import config
    for k, v in {"N_NEW": 6, "N_RECENT": 3, "N_OLDER": 4, "SET_SIZE": 13, "MIN_CODING": 3, "MIN_LLM": 3}.items():
        monkeypatch.setattr(config, k, v)
    with db.tx() as conn:
        slots = selector.select_slots(conn, D0)
    types = Counter(s["qtype"] for s in slots)
    assert len(slots) == 13 and types["coding"] >= 3 and types["llm"] >= 3


# --- resume, taxonomy additions and project questions -------------------------

RESUME = ("Jane Doe, ML engineer.\n" + "Built ranking and retrieval systems at scale. " * 10 +
          "\nProject: Fraud scoring service\nProject: RAG support assistant\n")


def save_and_read(text=RESUME):
    from app import profile
    profile.save_resume(profile.clean_text(text), "resume.txt")
    profile.parse_resume()


def test_resume_text_checks():
    import pytest
    from app import profile
    with pytest.raises(profile.ResumeError, match="almost no text"):
        profile.clean_text("too short")
    with pytest.raises(profile.ResumeError, match="PDF or a plain-text"):
        profile.extract_text("cv.doc", b"\xff\xfe\x00bad")
    assert "ranking" in profile.extract_text("cv.txt", RESUME.encode())


def test_resume_pdf_text():
    from app import profile
    body = "BT /F1 12 Tf 72 720 Td (" + "Built ranking and retrieval models at scale. " * 6 + ") Tj ET"
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
            "/Resources << /Font << /F1 5 0 R >> >> >>",
            f"<< /Length {len(body)} >>\nstream\n{body}\nendstream",
            "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offsets = "%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out)); out += f"{i} 0 obj\n{o}\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n" + "".join(f"{o:010d} 00000 n \n" for o in offsets)
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n"
    assert "ranking and retrieval" in profile.extract_text("cv.pdf", out.encode())


def test_resume_read_adds_topics_and_projects():
    import yaml
    from app import config, profile
    shared_before = config.TAXONOMY_PATH.read_text()
    save_and_read()
    # New topics go to the git-ignored local file; the shared taxonomy.yaml is untouched.
    assert config.TAXONOMY_PATH.read_text() == shared_before
    data = yaml.safe_load(shared_before)
    local = config.TAXONOMY_LOCAL_PATH.read_text()
    assert yaml.safe_load(local) == {"llm_engineer": ["Fake topic: LLM evals"]}
    assert local.startswith("# Your own topics") and "# from resume" in local
    p = profile.load_profile()
    assert p["resume"]["status"] == "done"
    assert {t["name"] for t in p["topics"]} == {data["research_engineer"][0], "Fake topic: LLM evals"}
    assert [x["name"] for x in p["projects"]] == ["Fraud scoring service", "RAG support assistant"]
    assert all(x["angles"] == 6 and len(x["bank"]) == 6 for x in p["projects"])
    # Reading again doesn't duplicate anything
    profile.parse_resume()
    assert config.TAXONOMY_LOCAL_PATH.read_text().count("Fake topic: LLM evals") == 1
    with db.tx() as conn:
        assert conn.execute("SELECT COUNT(*) FROM project_angles").fetchone()[0] == 12


def test_resume_topics_first_and_one_project_question():
    save_and_read()
    generator.generate_day(D0)
    rows = slots_of(D0.isoformat())
    with db.tx() as conn:
        resume_ids = {r[0] for r in conn.execute("SELECT id FROM topics WHERE on_resume=1")}
        used = conn.execute("SELECT COUNT(*) FROM project_angles WHERE question_id IS NOT NULL").fetchone()[0]
    assert len(rows) == 10
    assert resume_ids <= {r["topic_id"] for r in rows}
    project = [r for r in rows if r["slot"] == "project"]
    assert len(project) == 1 and project[0]["qtype"] == "project" and project[0]["track"] == "projects"
    assert used == 1
    generator.regenerate_day(D0)  # a discarded set gives its angle back
    with db.tx() as conn:
        assert conn.execute("SELECT COUNT(*) FROM project_angles WHERE question_id IS NOT NULL").fetchone()[0] == 1


def test_mix_with_resume_and_after_removing_it():
    from app import profile
    save_and_read()
    day = D0
    for _ in range(12):
        scheduler.tick(datetime.combine(day, datetime.min.time()).replace(hour=7, minute=5))
        answer_all(day.isoformat(), lambda p: "word " * (p % 11))
        scheduler.process_pipeline(day.isoformat())
        day += timedelta(days=1)
    with db.tx() as conn:
        slots = selector.select_slots(conn, day)
    assert Counter(s["slot"] for s in slots) == {"new": 5, "recent": 2, "older": 2, "project": 1}
    proj = next(s for s in slots if s["slot"] == "project")
    assert proj["project_summary"] and proj["previous_questions"]
    profile.remove_resume()
    with db.tx() as conn:
        slots = selector.select_slots(conn, day)
    assert Counter(s["slot"] for s in slots) == {"new": 5, "recent": 2, "older": 3}


def test_project_cannot_exceed_older(tmp_path):
    import pytest
    from app import config
    f = tmp_path / "c.yaml"
    f.write_text("daily_mix:\n  older: 1\n  project: 2\n")
    with pytest.raises(ValueError, match="project"):
        config.load_daily_mix(f)


def test_profile_pages():
    import time
    from fastapi.testclient import TestClient
    from app.main import app
    with TestClient(app) as c:
        assert "Add your resume" in c.get("/profile").text
        r = c.post("/profile/resume", data={"text": "short"}, follow_redirects=False)
        assert "almost%20no%20text" in r.headers["location"]
        assert c.post("/profile/resume", data={"text": RESUME}, follow_redirects=False).status_code == 303
        for _ in range(100):
            if c.get("/api/profile/status").json()["status"] == "done":
                break
            time.sleep(0.05)
        page = c.get("/profile").text
        assert "Fraud scoring service" in page and "Fake topic: LLM evals" in page
        assert "On your resume" in c.get("/topics").text
        assert c.post("/profile/remove", follow_redirects=False).status_code == 303
        assert "Add your resume" in c.get("/profile").text


# --- quick-revision MCQs --------------------------------------------------------

def mcqs_of(iso):
    with db.tx() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT m.*, t.track FROM mcqs m JOIN topics t ON t.id=m.topic_id WHERE date=? ORDER BY position", (iso,))]


def test_mcqs_are_written_with_the_set():
    import json
    generator.generate_day(D0)
    ms, written = mcqs_of(D0.isoformat()), {s["topic_id"] for s in slots_of(D0.isoformat())}
    assert [m["position"] for m in ms] == [1, 2, 3, 4, 5]
    assert not {m["topic_id"] for m in ms} & written          # different topics from the written questions
    assert max(Counter(m["track"] for m in ms).values()) <= 2
    for m in ms:
        opts = json.loads(m["options"])
        assert len(opts) == 4 and opts[m["answer"]].startswith("Right:") and m["chosen"] is None
    assert len({m["answer"] for m in ms}) > 1                  # options are shuffled, not always A
    generator.regenerate_day(D0)
    assert len(mcqs_of(D0.isoformat())) == 5


def test_mcq_count_from_config(monkeypatch, tmp_path):
    import pytest
    from app import config
    monkeypatch.setattr(config, "N_MCQ", 0)
    generator.generate_day(D0)
    assert mcqs_of(D0.isoformat()) == []
    f = tmp_path / "config.yaml"
    f.write_text("daily_mix:\n  mcq: 21\n")
    with pytest.raises(ValueError, match="mcq"):
        config.load_daily_mix(f)
    assert config.load_daily_mix(config.ROOT / "config.yaml")["mcq"] == 5


def test_bad_mcq_output_fails_generation(monkeypatch):
    import pytest
    from app import claude_client, fakes
    real = fakes.respond

    def three_options(task, prompt):
        out = real(task, prompt)
        if task == "mcq":
            out["mcqs"][0]["options"] = out["mcqs"][0]["options"][:3]
        return out
    monkeypatch.setattr(fakes, "respond", three_options)
    with pytest.raises(claude_client.ClaudeError, match="4 distinct options"):
        generator.generate_day(D0)
    assert not generator.has_set(D0)


def test_mcq_topics_skip_rested_and_favor_wrong():
    generator.generate_day(D0)
    iso = D0.isoformat()
    first = mcqs_of(iso)
    with db.tx() as conn:   # answer every MCQ right, then check the next day avoids them
        conn.execute("UPDATE mcqs SET chosen=answer WHERE date=?", (iso,))
        nxt = selector.select_mcq_topics(conn, D0 + timedelta(days=1), set())
    assert len(nxt) == 5
    assert len({m["topic_id"] for m in first} & {s["topic_id"] for s in nxt}) <= 1


def test_mcq_web_flow(sent):
    import time
    from fastapi.testclient import TestClient
    from app.main import app
    today = date.today().isoformat()
    with TestClient(app) as c:
        generator.generate_day(date.today())
        page = c.get("/").text
        assert "Quick revision" in page and page.count('type="radio"') == 20
        ms = mcqs_of(today)
        # first two right (one saved as you click, one sent with the form), third wrong, rest blank
        assert c.post("/api/mcq", json={"mcq_id": ms[0]["id"], "choice": ms[0]["answer"]}).status_code == 200
        assert c.post("/api/mcq", json={"mcq_id": ms[0]["id"], "choice": 7}).status_code == 422
        form = {f"mcq_{ms[1]['id']}": str(ms[1]["answer"]), f"mcq_{ms[2]['id']}": str((ms[2]["answer"] + 1) % 4)}
        assert c.post(f"/submit/{today}", data=form, follow_redirects=False).status_code == 303
        assert c.post("/api/mcq", json={"mcq_id": ms[3]["id"], "choice": 0}).status_code == 409
        for _ in range(100):
            if c.get(f"/api/day/{today}/status").json()["status"] == "done":
                break
            time.sleep(0.05)
        report = c.get(f"/report/{today}").text
        assert "2 of 5 right" in report and "your pick" in report and "Not answered." in report


# --- tracks to practise and the DSA track ---------------------------------------

def test_dsa_track_is_seeded_and_asked_as_coding():
    import json
    db.set_setting(selector.TRACKS_OFF_KEY, json.dumps([t for t in selector.TRACKS if t != "dsa"]))
    with db.tx() as conn:
        assert conn.execute("SELECT COUNT(*) FROM topics WHERE track='dsa'").fetchone()[0] >= 20
        slots = selector.select_slots(conn, D0)
    assert len(slots) == 10 and all(s["track"] == "dsa" and s["qtype"] == "coding" for s in slots)


def test_switched_off_tracks_are_never_picked():
    import json
    db.set_setting(selector.TRACKS_OFF_KEY, json.dumps(["system_design", "llm_engineer"]))
    day = D0
    for _ in range(3):
        generator.generate_day(day)
        tracks = {s["track"] for s in slots_of(day.isoformat())} | {m["track"] for m in mcqs_of(day.isoformat())}
        assert tracks and not tracks & {"system_design", "llm_engineer"}
        day += timedelta(days=1)


def test_profile_track_form():
    import json
    from fastapi.testclient import TestClient
    from app.main import app
    with TestClient(app) as c:
        page = c.get("/profile").text
        assert "Tracks to practise" in page and page.count('name="track"') == len(selector.TRACKS)
        assert page.count("checked") >= len(selector.TRACKS)          # all on by default
        r = c.post("/profile/tracks", data={"track": ["data_science", "dsa"]}, follow_redirects=False)
        assert "Tracks%20saved" in r.headers["location"]
        off = json.loads(db.get_setting(selector.TRACKS_OFF_KEY))
        assert set(off) == set(selector.TRACKS) - {"data_science", "dsa"}
        r = c.post("/profile/tracks", data={}, follow_redirects=False)
        assert "at%20least%20one" in r.headers["location"]
        assert json.loads(db.get_setting(selector.TRACKS_OFF_KEY)) == off   # unchanged


def test_local_taxonomy_is_seeded_and_git_ignored():
    import subprocess
    from app import config
    config.TAXONOMY_LOCAL_PATH.write_text("dsa:\n  - My own topic  # from resume, 2026-12-17\n")
    db.init_db()
    with db.tx() as conn:
        assert conn.execute("SELECT 1 FROM topics WHERE track='dsa' AND name='My own topic'").fetchone()
    ignored = subprocess.run(["git", "check-ignore", "-q", "data/taxonomy.local.yaml"], cwd=config.ROOT)
    assert ignored.returncode == 0
