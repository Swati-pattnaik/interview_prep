"""Pick today's question slots: new topics, recent and older reviews, and (with a resume) project questions.

The counts come from config.yaml.

Pure Python and seeded by date, so it is deterministic and testable.
"""
import json
import math
import random
import sqlite3
from datetime import date, timedelta

from . import config
from .store import unz

TRACKS = ["research_engineer", "data_science", "llm_engineer", "system_design", "dsa"]
TRACKS_OFF_KEY = "tracks_off"  # setting: JSON list of tracks switched off on the Profile page
PROJECT_TRACK = "projects"  # one topic per project on the saved resume; see profile.py
CODING_HINTS = ("implement", "sql", "pandas", "in code", "pytorch", "numpy")


def _weighted_sample(rng: random.Random, items: list, weights: list[float], k: int) -> list:
    """Weighted sampling without replacement."""
    items, weights = list(items), [max(w, 1e-6) for w in weights]
    out = []
    while items and len(out) < k:
        i = rng.choices(range(len(items)), weights=weights, k=1)[0]
        out.append(items.pop(i))
        weights.pop(i)
    return out


def active_tracks(conn: sqlite3.Connection) -> list[str]:
    """The tracks to ask about: all of TRACKS except those switched off on the Profile page.
    Stored as the switched-off list, so a track added to the taxonomy later starts switched on."""
    row = conn.execute("SELECT value FROM settings WHERE key=?", (TRACKS_OFF_KEY,)).fetchone()
    try:
        off = set(json.loads(row["value"])) if row and row["value"] else set()
    except ValueError:
        off = set()
    return [tr for tr in TRACKS if tr not in off] or TRACKS[:]


def design_allowed(day: date) -> int:
    """One system-design question every other day."""
    return 1 if day.toordinal() % 2 == 0 else 0


def select_slots(conn: sqlite3.Connection, day: date, salt: int = 0) -> list[dict]:
    rng = random.Random(day.toordinal() * 100_003 + salt)
    # Project topics are never picked as regular topics, only for project slots.
    tracks = active_tracks(conn)
    topics = [dict(r) for r in conn.execute("SELECT * FROM topics") if r["track"] in tracks]
    projects = [dict(r) for r in conn.execute(
        "SELECT t.* FROM projects p JOIN topics t ON t.id = p.topic_id WHERE p.active = 1")]
    n_project = min(config.N_PROJECT, len(projects))
    recent_start = (day - timedelta(days=config.RECENT_DAYS)).isoformat()
    today = day.isoformat()

    max_design = design_allowed(day)
    design_used = 0

    def ok_design(t) -> bool:
        return t["track"] != "system_design" or design_used < max_design

    picked: list[tuple[str, dict]] = []
    picked_ids: set[int] = set()

    def take(slot: str, chosen: list[dict]):
        nonlocal design_used
        for t in chosen:
            picked.append((slot, t))
            picked_ids.add(t["id"])
            if t["track"] == "system_design":
                design_used += 1

    # --- recent: seen in the previous 7 days, weakest first-ish
    recent_pool = [
        t for t in topics
        if t["last_seen"] and recent_start <= t["last_seen"] < today and ok_design(t)
    ]
    chosen = _pick_respecting_design(
        rng, recent_pool,
        [(10 - (t["last_score"] if t["last_score"] is not None else 0)) + 1 for t in recent_pool],
        config.N_RECENT, max_design - design_used,
    )
    take("recent", chosen)

    # --- older: seen before the 7-day window, weak and stale first
    older_pool = [
        t for t in topics
        if t["last_seen"] and t["last_seen"] < recent_start and t["id"] not in picked_ids
    ]
    weights = []
    for t in older_pool:
        days_since = (day - date.fromisoformat(t["last_seen"])).days
        ewma = t["ewma_score"] if t["ewma_score"] is not None else 0
        weights.append((10 - ewma + 0.5) * math.log1p(days_since))
    chosen = _pick_respecting_design(
        rng, older_pool, weights, config.N_OLDER - n_project, max_design - design_used)
    take("older", chosen)

    # --- project: with a resume, one of the older slots asks about your own projects.
    #     Never-asked projects first, then weak and stale ones.
    weights = []
    for t in projects:
        if not t["last_seen"]:
            weights.append(100.0)
        else:
            days_since = (day - date.fromisoformat(t["last_seen"])).days
            weights.append((10 - (t["ewma_score"] or 0) + 0.5) * math.log1p(max(days_since, 0)))
    take("project", _weighted_sample(rng, projects, weights, n_project))

    # --- new: uncovered topics, round-robin across tracks; also fills any review shortfall
    n_new = config.SET_SIZE - len(picked)
    llm_have = sum(1 for _, t in picked if t["track"] == "llm_engineer")
    new_pool = {tr: [t for t in topics if t["times_asked"] == 0 and t["track"] == tr] for tr in tracks}
    for tr in tracks:
        rng.shuffle(new_pool[tr])
        new_pool[tr].sort(key=lambda t: t["on_resume"])  # stable; pop() takes from the end, so resume topics go first

    new_chosen: list[dict] = []
    # guarantee LLM quota first
    while llm_have < config.MIN_LLM and new_pool.get("llm_engineer") and len(new_chosen) < n_new:
        new_chosen.append(new_pool["llm_engineer"].pop())
        llm_have += 1
    order = tracks[:]
    rng.shuffle(order)
    while len(new_chosen) < n_new and any(new_pool[tr] for tr in tracks):
        progressed = False
        for tr in order:
            if len(new_chosen) >= n_new:
                break
            if not new_pool[tr]:
                continue
            if tr == "system_design":
                if design_used + sum(t["track"] == "system_design" for t in new_chosen) >= max_design:
                    continue
            new_chosen.append(new_pool[tr].pop())
            progressed = True
        if not progressed:
            break
    take("new", new_chosen)

    # --- everything covered already: fill remaining slots from weakest covered topics
    if len(picked) < config.SET_SIZE:
        rest = [t for t in topics if t["id"] not in picked_ids and t["track"] != "system_design"]
        chosen = _weighted_sample(
            rng, rest, [10 - (t["ewma_score"] or 0) + 0.5 for t in rest], config.SET_SIZE - len(picked)
        )
        take("older", chosen)

    return _assign_types(rng, picked, day, conn)


def _pick_respecting_design(rng, pool, weights, k, design_budget) -> list[dict]:
    out = []
    for t in _weighted_sample(rng, pool, weights, len(pool)):
        if len(out) >= k:
            break
        if t["track"] == "system_design":
            if design_budget <= 0:
                continue
            design_budget -= 1
        out.append(t)
    return out


def _assign_types(rng, picked, day: date, conn) -> list[dict]:
    slots = []
    for slot, t in picked:
        if t["track"] == PROJECT_TRACK:
            qtype = "project"
        elif t["track"] == "system_design":
            qtype = "design"
        elif t["track"] == "llm_engineer":
            qtype = "llm"
        elif t["track"] == "dsa":
            qtype = "coding"
        else:
            qtype = "concept"
        slots.append({"slot": slot, "topic": t, "qtype": qtype})

    # Coding quota: prefer topics that are naturally coding, then any non-design topic.
    def is_hint(s):
        return any(h in s["topic"]["name"].lower() for h in CODING_HINTS)

    coding = [s for s in slots if s["qtype"] == "coding" or (is_hint(s) and s["qtype"] not in ("design", "project"))]
    for s in coding:
        s["qtype"] = "coding"
    if len(coding) < config.MIN_CODING:
        # keep at least config.MIN_LLM llm-typed questions when converting
        candidates = [s for s in slots if s["qtype"] == "concept"]
        llm_slots = [s for s in slots if s["qtype"] == "llm"]
        if len(llm_slots) > config.MIN_LLM:
            candidates += llm_slots[config.MIN_LLM:]
        rng.shuffle(candidates)
        for s in candidates[: config.MIN_CODING - len(coding)]:
            s["qtype"] = "coding"

    order = {"new": 0, "recent": 1, "older": 2, "project": 3}
    slots.sort(key=lambda s: order[s["slot"]])
    out = []
    for i, s in enumerate(slots):
        t = s["topic"]
        difficulty = config.LEVELS[min(t["level"], len(config.LEVELS) - 1)]
        parent = None
        if s["slot"] != "new":
            parent = conn.execute(
                "SELECT id, title FROM questions WHERE topic_id=? AND date<? ORDER BY date DESC, id DESC LIMIT 1",
                (t["id"], day.isoformat()),
            ).fetchone()
        slot = {
            "position": i + 1,
            "slot": s["slot"],
            "topic_id": t["id"],
            "track": t["track"],
            "topic": t["name"],
            "qtype": s["qtype"],
            "difficulty": difficulty,
            "parent_question_id": parent["id"] if parent else None,
            "previous_question": parent["title"] if parent else None,
            "miss_summary": t["miss_summary"],
            "ewma_score": t["ewma_score"],
        }
        if s["slot"] == "project":
            slot.update(_project_details(conn, t["id"]))
        out.append(slot)
    return out


MCQ_RECENT_DAYS = 30   # a wrong MCQ in this window makes its topic come back sooner
MCQ_REST_DAYS = 3      # a topic answered right in this window rests


def select_mcq_topics(conn: sqlite3.Connection, day: date, exclude: set[int], salt: int = 0) -> list[dict]:
    """Topics for the quick-revision MCQs: mostly ones already studied (weak ones and wrong MCQs first),
    some new ones, at most 2 per track and 1 from system design. Skips the day's written-question topics."""
    rng = random.Random(day.toordinal() * 7_919 + salt)
    since = (day - timedelta(days=MCQ_RECENT_DAYS)).isoformat()
    rest = (day - timedelta(days=MCQ_REST_DAYS)).isoformat()
    wrong, rested = {}, set()
    for r in conn.execute("SELECT topic_id, date, answer, chosen FROM mcqs WHERE date>=? AND date<?",
                          (since, day.isoformat())):
        if r["chosen"] is None or r["chosen"] != r["answer"]:
            wrong[r["topic_id"]] = wrong.get(r["topic_id"], 0) + 1
        elif r["date"] >= rest:
            rested.add(r["topic_id"])
    tracks = active_tracks(conn)
    pool, weights = [], []
    for r in conn.execute("SELECT * FROM topics"):
        t = dict(r)
        if t["track"] not in tracks or t["id"] in exclude:
            continue
        w = 1.0 if not t["times_asked"] else 3 + (10 - (t["ewma_score"] or 0)) / 2
        w += 4 * wrong.get(t["id"], 0)
        if t["id"] in rested and t["id"] not in wrong:
            w *= 0.1
        pool.append(t)
        weights.append(w)
    cap = {tr: 2 for tr in TRACKS} | {"system_design": 1}
    out = []
    for t in _weighted_sample(rng, pool, weights, len(pool)):
        if len(out) >= config.N_MCQ:
            break
        if cap[t["track"]] > 0:
            cap[t["track"]] -= 1
            out.append(t)
    return [{"position": i + 1, "topic_id": t["id"], "track": t["track"], "topic": t["name"]}
            for i, t in enumerate(out)]


def recent_mcq_questions(conn: sqlite3.Connection, day: date, limit: int = 60) -> list[str]:
    """Recent MCQ stems, so Claude doesn't ask the same fact again."""
    return [r["question"] for r in conn.execute(
        "SELECT question FROM mcqs WHERE date<? ORDER BY date DESC, position LIMIT ?", (day.isoformat(), limit))]


def _project_details(conn, topic_id: int) -> dict:
    """The project summary, the next unused angle from its bank, and what was asked before."""
    pr = conn.execute("SELECT id, summary_z FROM projects WHERE topic_id=?", (topic_id,)).fetchone()
    angle = conn.execute(
        "SELECT id, angle FROM project_angles WHERE project_id=? AND question_id IS NULL ORDER BY id LIMIT 1",
        (pr["id"],)).fetchone()
    previous = [r["title"] for r in conn.execute(
        "SELECT title FROM questions WHERE topic_id=? ORDER BY date DESC, id DESC LIMIT 10", (topic_id,))]
    return {
        "project_summary": unz(pr["summary_z"]),
        "angle": angle["angle"] if angle else None,
        "angle_id": angle["id"] if angle else None,
        "previous_questions": previous,
    }
