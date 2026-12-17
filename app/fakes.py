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
    if task == "mcq":
        return {"mcqs": [
            {"position": s["position"], "kind": "definition", "question": f"What is {s['topic']}?",
             "options": [f"Right: {s['topic']}", "Wrong one", "Wrong two", "Wrong three"], "answer": 0,
             "explanation": f"Because {s['topic']}."}
            for s in data["slots"]
        ]}
    if task == "resume":
        # Matches the first taxonomy topic, adds one new topic (with a colon, to exercise YAML quoting)
        # and makes a project from every line that starts with "Project:".
        tax = data["taxonomy"]
        names = [line.split(":", 1)[1].strip() for line in data["resume"].splitlines()
                 if line.lower().startswith("project:")]
        return {
            "summary": "Fake summary of the candidate.",
            "topics": [{"track": "research_engineer", "name": tax["research_engineer"][0]},
                       {"track": "llm_engineer", "name": "Fake topic: LLM evals"}],
            "projects": [{"name": n, "summary": f"Summary of {n}.", "angles": [f"{n}: angle {i}" for i in range(1, 7)]}
                         for n in names],
        }
    raise ValueError(task)
