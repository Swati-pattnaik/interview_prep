"""JSON schemas passed to `claude -p --json-schema`."""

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
