"""Shared test setup: puts the backend root on sys.path and builds a fresh DB.

Import this first in a test file (or do the same two lines inline) so that
`import quiz_app` resolves whether run as `python3 test/test_x.py` or pytest.
"""

from __future__ import annotations

import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))


MIGRATIONS = BACKEND / "migrations"


def fresh_db(conn=None):
    """A migrated, empty ``SqliteD1`` over ``:memory:``, or over ``conn`` (an open,
    empty ``sqlite3.Connection``) when a test needs its own connection class."""
    from quiz_app.d1.sqlite_binding import SqliteD1

    db = SqliteD1(":memory:" if conn is None else conn)
    for path in sorted(MIGRATIONS.glob("*.sql")):
        db.executescript(path.read_text())
    return db


def sample_import(**overrides) -> dict:
    """A valid import payload (spec section 4): RAG > Embeddings and vector space, 3 questions.

    Keyword overrides replace top-level keys, e.g. ``sample_import(difficulty="easy")``.
    """
    payload = {
        "topic": {"slug": "rag", "name": "RAG"},
        "subtopic": {"slug": "embeddings", "name": "Embeddings and vector space"},
        "difficulty": None,
        "style": "standard",
        "time_limit_minutes": 15,
        "scoring_policy": "all_or_nothing",
        "questions": [
            {
                "prompt": "Which of these change when you swap the embedding model?",
                "explanation": "Vectors from different models are not comparable.",
                "options": [
                    {"body": "Every stored vector must be re-embedded", "correct": True},
                    {"body": "The vector dimension may change", "correct": True},
                    {"body": "The chunking boundaries", "correct": False},
                    {"body": "Similarity thresholds need re-tuning", "correct": True},
                ],
            },
            {
                "prompt": "Which similarity measures are common for text embeddings?",
                "explanation": "Cosine and dot product are the usual choices.",
                "points": 2,
                "options": [
                    {"body": "Cosine similarity", "correct": True},
                    {"body": "Dot product", "correct": True},
                    {"body": "Levenshtein distance", "correct": False},
                ],
            },
            {
                "prompt": "What does normalising embeddings to unit length change?",
                "explanation": None,
                "options": [
                    {"body": "Dot product equals cosine similarity", "correct": True},
                    {"body": "The dimension drops by one", "correct": False},
                ],
            },
        ],
    }
    payload.update(overrides)
    return payload


async def authored_key(db, attempt_id: str) -> list:
    """An attempt's answer key in the set's authored order, not the order it was served.

    Every attempt shuffles its questions, so a test that means "the set's first
    question" looks it up here. The ids are still the attempt's paper ids.
    """
    from quiz_app.d1.attempts import D1AttemptRepository

    served = {k.question_id: k for k in await D1AttemptRepository(db).answer_key(attempt_id)}
    rows = (await db.prepare(
        "SELECT id FROM attempt_questions WHERE attempt_id = ? ORDER BY source_question_id"
    ).bind(attempt_id).all()).results
    return [served[r["id"]] for r in rows if r["id"] in served]
