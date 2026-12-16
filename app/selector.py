"""Pick today's 10 question slots: 5 new topics, 2 from the last 7 days, 3 older covered topics.

Pure Python and seeded by date, so it is deterministic and testable.
"""
import math
import random
import sqlite3
from datetime import date, timedelta

from . import config

TRACKS = ["research_engineer", "data_science", "llm_engineer", "system_design"]
CODING_HINTS = ("implement", "sql", "pandas", "in code", "pytorch", "numpy")
MIN_CODING = 2
MIN_LLM = 2


def _weighted_sample(rng: random.Random, items: list, weights: list[float], k: int) -> list:
    """Weighted sampling without replacement."""
    items, weights = list(items), [max(w, 1e-6) for w in weights]
    out = []
    while items and len(out) < k:
        i = rng.choices(range(len(items)), weights=weights, k=1)[0]
        out.append(items.pop(i))
        weights.pop(i)
    return out


def design_allowed(day: date) -> int:
    """One system-design question every other day."""
    return 1 if day.toordinal() % 2 == 0 else 0


def select_slots(conn: sqlite3.Connection, day: date, salt: int = 0) -> list[dict]:
    rng = random.Random(day.toordinal() * 100_003 + salt)
    topics = [dict(r) for r in conn.execute("SELECT * FROM topics")]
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
    chosen = _pick_respecting_design(rng, older_pool, weights, config.N_OLDER, max_design - design_used)
    take("older", chosen)

    # --- new: uncovered topics, round-robin across tracks; also fills any review shortfall
    n_new = 10 - len(picked)
    llm_have = sum(1 for _, t in picked if t["track"] == "llm_engineer")
    new_pool = {tr: [t for t in topics if t["times_asked"] == 0 and t["track"] == tr] for tr in TRACKS}
    for tr in TRACKS:
        rng.shuffle(new_pool[tr])

    new_chosen: list[dict] = []
    # guarantee LLM quota first
    while llm_have < MIN_LLM and new_pool["llm_engineer"] and len(new_chosen) < n_new:
        new_chosen.append(new_pool["llm_engineer"].pop())
        llm_have += 1
    order = TRACKS[:]
    rng.shuffle(order)
    while len(new_chosen) < n_new and any(new_pool[tr] for tr in TRACKS):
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
    if len(picked) < 10:
        rest = [t for t in topics if t["id"] not in picked_ids and t["track"] != "system_design"]
        chosen = _weighted_sample(
            rng, rest, [10 - (t["ewma_score"] or 0) + 0.5 for t in rest], 10 - len(picked)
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
        if t["track"] == "system_design":
            qtype = "design"
        elif t["track"] == "llm_engineer":
            qtype = "llm"
        else:
            qtype = "concept"
        slots.append({"slot": slot, "topic": t, "qtype": qtype})

    # Coding quota: prefer topics that are naturally coding, then any non-design topic.
    def is_hint(s):
        return any(h in s["topic"]["name"].lower() for h in CODING_HINTS)

    coding = [s for s in slots if is_hint(s) and s["qtype"] != "design"]
    for s in coding:
        s["qtype"] = "coding"
    if len(coding) < MIN_CODING:
        # keep at least MIN_LLM llm-typed questions when converting
        candidates = [s for s in slots if s["qtype"] == "concept"]
        llm_slots = [s for s in slots if s["qtype"] == "llm"]
        if len(llm_slots) > MIN_LLM:
            candidates += llm_slots[MIN_LLM:]
        rng.shuffle(candidates)
        for s in candidates[: MIN_CODING - len(coding)]:
            s["qtype"] = "coding"

    order = {"new": 0, "recent": 1, "older": 2}
    slots.sort(key=lambda s: order[s["slot"]])
    out = []
    for i, s in enumerate(slots):
        t = s["topic"]
        if s["slot"] == "new":
            difficulty = "hard" if i % 2 else "medium"
        else:
            difficulty = "medium" if (t["ewma_score"] or 0) < 5 else "hard"
        parent = None
        if s["slot"] != "new":
            parent = conn.execute(
                "SELECT id, title FROM questions WHERE topic_id=? AND date<? ORDER BY date DESC, id DESC LIMIT 1",
                (t["id"], day.isoformat()),
            ).fetchone()
        out.append({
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
        })
    return out
