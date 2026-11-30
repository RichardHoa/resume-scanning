"""
Step timings for the Pipeline Performance Check (.scratch/pipeline-performance/spec.md).

Off unless PERF_SPANS=1, so production runs write nothing. Each span is one JSON line in the run folder's
logs/perf_spans.jsonl, with wall-clock start and end, so the report can sum a resume's steps and find a resume set's
clock time; a step that raises is recorded with its error and the exception still propagates.
"""
import json
import os
import sys
import threading
import time
from contextlib import contextmanager
from typing import Optional

from src.core.config import PERF_SPANS_FILE

ENABLED = os.environ.get("PERF_SPANS", "0") == "1"

_lock = threading.Lock()


def record_span(resume: str, step: str, start: float, end: float, error: Optional[str] = None) -> None:
    if not ENABLED:
        return
    record = {"resume": resume, "step": step, "start": start, "end": end, "seconds": round(end - start, 4)}
    if error:
        record["error"] = error[:500]
    try:
        with _lock, open(PERF_SPANS_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    except Exception as e:
        print(f"[Perf Spans] Failed to record '{step}' for '{resume}' to {PERF_SPANS_FILE}: {e}", file=sys.stderr)


@contextmanager
def span(resume: str, step: str):
    start = time.time()
    try:
        yield
    except BaseException as e:
        record_span(resume, step, start, time.time(), f"{type(e).__name__}: {e}")
        raise
    record_span(resume, step, start, time.time())
