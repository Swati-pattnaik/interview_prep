"""JSON schemas passed to `claude -p --json-schema`."""
from .selector import TRACKS

GENERATE = {
    "type": "object",
    "properties": {
        "questions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "position": {"type": "integer"},
                    "title": {"type": "string"},
                    "prompt": {"type": "string"},
                    "rubric": {"type": "string"},
                    "model_answer": {"type": "string"},
                },
                "required": ["position", "title", "prompt", "rubric", "model_answer"],
            },
        }
    },
    "required": ["questions"],
}

GRADE = {
    "type": "object",
    "properties": {
        "grades": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "position": {"type": "integer"},
                    "score": {"type": "number", "minimum": 0, "maximum": 10},
                    "feedback": {"type": "string"},
                    "missed_concepts": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["position", "score", "feedback", "missed_concepts"],
            },
        },
        "topic_updates": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "topic_id": {"type": "integer"},
                    "miss_summary": {"type": "string"},
                },
                "required": ["topic_id", "miss_summary"],
            },
        },
    },
    "required": ["grades", "topic_updates"],
}

MATERIALS = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "position": {"type": "integer"},
                    "note": {"type": "string"},
                    "resources": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {"title": {"type": "string"}, "url": {"type": "string"}},
                            "required": ["title", "url"],
                        },
                    },
                },
                "required": ["position", "note", "resources"],
            },
        }
    },
    "required": ["items"],
}

RESUME = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "topics": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "track": {"type": "string",
                              "enum": TRACKS},
                    "name": {"type": "string"},
                },
                "required": ["track", "name"],
            },
        },
        "projects": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "summary": {"type": "string"},
                    "angles": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["name", "summary", "angles"],
            },
        },
    },
    "required": ["summary", "topics", "projects"],
}

MCQ = {
    "type": "object",
    "properties": {
        "mcqs": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "position": {"type": "integer"},
                    "kind": {"type": "string", "enum": ["formula", "definition", "abbreviation", "fact"]},
                    "question": {"type": "string"},
                    "options": {"type": "array", "items": {"type": "string"}, "minItems": 4, "maxItems": 4},
                    "answer": {"type": "integer", "minimum": 0, "maximum": 3},
                    "explanation": {"type": "string"},
                },
                "required": ["position", "kind", "question", "options", "answer", "explanation"],
            },
        }
    },
    "required": ["mcqs"],
}
