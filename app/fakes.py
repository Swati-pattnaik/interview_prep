"""Deterministic stand-ins for Claude, used when FAKE_CLAUDE=1 (tests and offline dev)."""
import json
import re


def _json_tail(prompt: str):
    return json.loads(prompt[prompt.index("\n\n") + 2:])


def respond(task: str, prompt: str) -> dict:
    data = _json_tail(prompt)
    if task == "generate":
        return {"questions": [
            {"position": s["position"], "title": f"[{s['qtype']}] {s['topic']}",
             "prompt": f"Explain **{s['topic']}** ({s['difficulty']}).",
             "rubric": "- key idea (5)\n- tradeoffs (5)", "model_answer": f"Model answer for {s['topic']}."}
            for s in data
        ]}
    if task == "grade":
        grades, updates = [], []
        for it in data["items"]:
            # score = number of words capped at 10, so tests can control scores
            score = min(10, len(re.findall(r"\w+", it["answer"])))
            grades.append({"position": it["position"], "score": score, "feedback": "- fake feedback",
                           "missed_concepts": [] if score >= 7 else ["core idea"]})
            updates.append({"topic_id": it["topic_id"], "miss_summary": "solid" if score >= 7 else "misses core idea"})
        return {"grades": grades, "topic_updates": updates}
    if task == "materials":
        return {"items": [
            {"position": it["position"], "note": f"Review {it['topic']}.",
             "resources": [{"title": "Example", "url": "https://example.com/"}]}
            for it in data
        ]}
    raise ValueError(task)
