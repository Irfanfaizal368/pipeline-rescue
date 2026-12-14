"""Measure field attribution vs. name-only and top BM25 results."""

import json
from datetime import datetime, timezone
import os
from pathlib import Path
import time

from retrieval import MODEL, answer, corpus, lookup, tokens


def names(question):
    words = set(tokens(question))
    candidates = [
        (len(words & set(tokens(d.metadata["field"]))), d.metadata["field"])
        for d in corpus("2025")
    ]
    score, field = max(candidates)
    return field if score else None


def score(rows):
    return {
        method: {
            "correct": sum(
                r[method] == r["expected"] for r in rows if r[method] != "unavailable"
            ),
            "unsupported_answers": sum(
                r["expected"] is None and r[method] not in (None, "unavailable")
                for r in rows
            ),
        }
        for method in ["names", "bm25", "rag"]
    }


def evaluate():
    if not os.getenv("GROQ_API_KEY"):
        raise RuntimeError("GROQ_API_KEY required for live evaluation")
    rows = []
    for question, expected in json.loads(Path("evidence/questions.json").read_text()):
        if rows:
            time.sleep(8)
        start = time.perf_counter()
        docs = lookup(question)
        result = answer(question, docs, live=True)
        mode = result["mode"]
        prediction = {"abstained": None, "fallback": "unavailable"}.get(mode)
        if mode == "groq":
            prediction = result["sources"][0]["field"]
        rows.append(
            dict(
                question=question,
                expected=expected,
                names=names(question),
                bm25=docs[0]["field"] if docs else None,
                rag=prediction,
                mode=mode,
                ms=round(1000 * (time.perf_counter() - start)),
                answer=result["text"],
                citations=[d["id"] for d in result["sources"]],
            )
        )
    return dict(
        model=MODEL,
        utc=datetime.now(timezone.utc).isoformat(),
        count=len(rows),
        unavailable=sum(r["rag"] == "unavailable" for r in rows),
        scores=score(rows),
        rows=rows,
    )


if __name__ == "__main__":
    print(json.dumps(evaluate(), indent=2))
