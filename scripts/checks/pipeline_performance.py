#!/usr/bin/env python3
"""
Pipeline Performance Check — the helpers scripts/checks/pipeline_performance.sh runs around the production pipeline:

  decompose  builds one resume set's throwaway HR RAG from HR's requirement text, untimed (exception in ADR 0005)
  sample     samples GPU memory and utilisation, process memory and the vLLM KV cache once a second until killed
  report     writes runs/perf/report.md from both sets' step timings, outputs, token usage and memory samples

The pipeline itself runs through the production CLIs with PERF_SPANS=1, which writes each set's
logs/perf_spans.jsonl (src/core/perf_spans.py).
"""
import os
import re
import sys
import json
import time
import argparse
import platform
import subprocess
import urllib.request
from collections import defaultdict
from datetime import datetime

# Ensure repository root is in sys.path for 'src' package imports and set CWD
_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)
os.chdir(_PROJECT_ROOT)

PERF_DIR = os.path.join(_PROJECT_ROOT, "runs", "perf")
REPORT_PATH = os.path.join(PERF_DIR, "report.md")
MEMORY_SAMPLES_PATH = os.path.join(PERF_DIR, "memory_samples.jsonl")
RESUMES_PATH = os.path.join(PERF_DIR, "resumes.jsonl")
DATASET_DIR = os.path.join(_PROJECT_ROOT, "Vietnamese-dataset")
# Each resume set: its folder under runs/perf and in Vietnamese-dataset, in run order
RESUME_SETS = (("CnB", "cnb"), ("Tech", "tech"))

# Fewer resumes than this in a page-count group merges it into the next shorter group (spec: Time by PDF length)
MIN_GROUP_SIZE = 3
PAGE_GROUPS = ((1, 1), (2, 2), (3, 3), (4, None))
PERCENTILES = (50, 90, 95, 99)
TOP_LEVEL_STEPS = ("extraction", "evaluation", "review_panel")
GIB = 1024 ** 3


def parse_args():
    parser = argparse.ArgumentParser(description="Pipeline Performance Check helpers")
    sub = parser.add_subparsers(dest="command", required=True)

    decompose = sub.add_parser("decompose", help="Build the active run folder's throwaway HR RAG from a requirement file")
    decompose.add_argument("--requirements", required=True, help="HR requirement file: Standard, then '---', then Hidden")
    decompose.add_argument("--model-name", required=True)
    decompose.add_argument("--vllm-url", required=True)

    sample = sub.add_parser("sample", help="Sample memory once a second into runs/perf/memory_samples.jsonl until killed")
    sample.add_argument("--vllm-pid", type=int, required=True)
    sample.add_argument("--vllm-url", required=True)
    sample.add_argument("--interval", type=float, default=1.0)

    sub.add_parser("report", help="Write runs/perf/report.md")
    return parser.parse_args()


# ---------------------------------------------------------------------------------------------------------------------
# decompose
# ---------------------------------------------------------------------------------------------------------------------

def read_requirements(path: str) -> tuple[str, str]:
    """Standard and Hidden Requirements from an HR requirement file, split on its first line of only dashes."""
    with open(path, "r", encoding="utf-8") as f:
        text = f.read()
    parts = re.split(r"^\s*-{3,}\s*$", text, maxsplit=1, flags=re.MULTILINE)
    return parts[0].strip(), (parts[1].strip() if len(parts) > 1 else "")


def decompose(args) -> int:
    from src.core.config import RAG_DIR
    from src.pipelines.evaluator import ResumeEvaluator

    standard_req, hidden_req = read_requirements(args.requirements)
    if not standard_req and not hidden_req:
        print(f"[Perf] '{args.requirements}' holds no requirement text.", file=sys.stderr)
        return 1
    print(f"[Perf] Decomposing '{args.requirements}' into the throwaway HR RAG at {RAG_DIR} (untimed, no HR review)", file=sys.stderr)
    evaluator = ResumeEvaluator(model_name=args.model_name, vllm_url=args.vllm_url)
    evaluator.decompose_requirements(standard_req, hidden_req)
    # An unscorable decomposition (e.g. one Criterion text twice in a Category) would fail every evaluation
    try:
        evaluator.rag.require_stored_rag()
    except RuntimeError as e:
        print(f"[Perf] The decomposed HR RAG cannot be evaluated against: {e}", file=sys.stderr)
        return 1
    summary = evaluator.rag.get_stored_rag_summary()
    counts = ", ".join(f"{cat}: {len(items)}" for cat, items in summary["categories"].items())
    print(f"[Perf] HR RAG ready ({counts})", file=sys.stderr)
    return 0


# ---------------------------------------------------------------------------------------------------------------------
# sample
# ---------------------------------------------------------------------------------------------------------------------

PIPELINE_SCRIPTS = ("step_1_extractor.py", "step_2_evaluate.py")
# Older vLLM versions name the KV cache gauge after the GPU cache
KV_CACHE_METRICS = ("vllm:kv_cache_usage_perc", "vllm:gpu_cache_usage_perc")


def _gpu_sample() -> dict:
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used,memory.total,utilization.gpu", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=5
        ).stdout.strip().splitlines()
        used, total, util = (float(x) for x in out[0].split(","))
        return {"gpu_mem_used_mib": used, "gpu_mem_total_mib": total, "gpu_util_pct": util}
    except Exception:
        return {}


def _tree_rss(proc) -> int:
    import psutil
    total = 0
    for p in [proc] + proc.children(recursive=True):
        try:
            total += p.memory_info().rss
        except psutil.Error:
            pass
    return total


def _pipeline_rss() -> int:
    """Resident memory of this job's running pipeline CLI (extraction or evaluation), 0 between them."""
    import psutil
    total = 0
    # Only this user's processes: a shared node may run someone else's pipeline
    me = psutil.Process().username()
    for p in psutil.process_iter(["cmdline", "username"]):
        cmdline = " ".join(p.info.get("cmdline") or [])
        if p.info.get("username") == me and any(script in cmdline for script in PIPELINE_SCRIPTS):
            total += _tree_rss(p)
    return total


def _kv_cache_pct(metrics_url: str):
    try:
        with urllib.request.urlopen(metrics_url, timeout=2) as resp:
            for line in resp.read().decode("utf-8", "replace").splitlines():
                if line.startswith(KV_CACHE_METRICS):
                    return round(float(line.rsplit(" ", 1)[1]) * 100, 2)
    except Exception:
        pass
    return None


def sample(args) -> int:
    import psutil
    os.makedirs(PERF_DIR, exist_ok=True)
    metrics_url = args.vllm_url.rstrip("/").removesuffix("/v1") + "/metrics"
    try:
        vllm_proc = psutil.Process(args.vllm_pid)
    except psutil.Error:
        vllm_proc = None
    with open(MEMORY_SAMPLES_PATH, "a", encoding="utf-8") as f:
        while True:
            record = {"t": time.time(), **_gpu_sample()}
            record["pipeline_rss_bytes"] = _pipeline_rss()
            record["vllm_rss_bytes"] = _tree_rss(vllm_proc) if vllm_proc is not None else None
            record["kv_cache_pct"] = _kv_cache_pct(metrics_url)
            f.write(json.dumps(record) + "\n")
            f.flush()
            time.sleep(args.interval)


# ---------------------------------------------------------------------------------------------------------------------
# report: collecting each resume
# ---------------------------------------------------------------------------------------------------------------------

def _read_jsonl(path: str) -> list:
    if not os.path.exists(path):
        return []
    with open(path, "r", encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def _read_json(path: str):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _page_count(pdf_path: str):
    import pymupdf
    try:
        with pymupdf.open(pdf_path) as doc:
            return doc.page_count
    except Exception:
        return None


def collect_set(set_name: str, folder: str) -> list[dict]:
    """
    One record per resume PDF in the set that is not a Scanned Resume: its page count, text length, time per step,
    tokens and outcome. `.docx` files and Scanned Resumes are left out entirely (spec: Which resumes count).
    """
    from src.core.config import EXTRACTION_JSON_SUBDIR, EVALUATION_JSON_SUBDIR, EXTRACTION_MARKDOWN_SUBDIR, LOGS_SUBDIR, \
        PERF_SPANS_FILENAME, TOKEN_USAGE_FILENAME
    from src.pipelines.evaluator_backend import evaluation_report_filename
    from src.pipelines.evaluator_utils import SCANNED_RESUME_KEY
    from src.pipelines.extractor import FIDELITY_WARNING_PREFIX, REPAIRED_EXTRACTION_WARNING

    run_dir = os.path.join(PERF_DIR, folder)
    pdf_dir = os.path.join(DATASET_DIR, set_name)

    spans = defaultdict(list)
    for s in _read_jsonl(os.path.join(run_dir, LOGS_SUBDIR, PERF_SPANS_FILENAME)):
        spans[s["resume"]].append(s)
    tokens = defaultdict(list)
    for t in _read_jsonl(os.path.join(run_dir, LOGS_SUBDIR, TOKEN_USAGE_FILENAME)):
        tokens[t.get("resume_name")].append(t)

    records = []
    for filename in sorted(f for f in os.listdir(pdf_dir) if f.lower().endswith(".pdf")):
        name = os.path.splitext(filename)[0]
        extraction = _read_json(os.path.join(run_dir, EXTRACTION_JSON_SUBDIR, f"{name}.json"))
        if isinstance(extraction, dict) and extraction.get(SCANNED_RESUME_KEY):
            continue

        steps = defaultdict(float)
        span_errors = {}
        for s in spans.get(name, []):
            steps[s["step"]] += s["seconds"]
            if s.get("error"):
                span_errors.setdefault(s["step"], s["error"])
        markdown_path = os.path.join(run_dir, EXTRACTION_MARKDOWN_SUBDIR, f"{name}.md")
        try:
            with open(markdown_path, "r", encoding="utf-8") as f:
                text_chars = len(f.read())
        except OSError:
            text_chars = None

        record = {
            "set": set_name,
            "resume": name,
            "pages": _page_count(os.path.join(pdf_dir, filename)),
            "text_chars": text_chars,
            "steps": dict(steps),
            "total_seconds": round(sum(steps.get(step, 0.0) for step in TOP_LEVEL_STEPS), 3),
            "tokens": tokens.get(name, []),
        }
        evaluation = _read_json(os.path.join(run_dir, EVALUATION_JSON_SUBDIR, evaluation_report_filename(name)))
        record["criteria"] = {
            cat_key: len(dim.get("retrieved_criteria") or [])
            for cat_key, dim in ((evaluation or {}).get("dimension_scores") or {}).items()
        }
        record["outcome"], record["reason"] = _outcome(extraction, evaluation, span_errors)
        # A failed extraction is still evaluated, as in production; its time until failure ends with the extraction
        if record["outcome"] == "extraction_error":
            record["total_seconds"] = round(steps.get("extraction", 0.0), 3)
        if record["outcome"] == "ok":
            warnings = extraction.get("warning") or []
            record["repaired"] = REPAIRED_EXTRACTION_WARNING in warnings
            record["fidelity_warnings"] = sum(1 for w in warnings if isinstance(w, str) and w.startswith(FIDELITY_WARNING_PREFIX))
        records.append(record)
    return records


def _outcome(extraction, evaluation, span_errors: dict) -> tuple[str, str]:
    """The resume's failure kind (spec: Failures) and why, or ("ok", "") for a fully processed resume."""
    if "extraction" in span_errors:
        return "extraction_error", span_errors["extraction"]
    if extraction is None:
        return "extraction_error", "No extraction output (the model's answer was not valid JSON even after repair, or the run stopped)"
    if not isinstance(extraction, dict) or extraction.get("error"):
        return "extraction_error", str(extraction.get("error") if isinstance(extraction, dict) else "Extraction output is not a JSON object")

    if evaluation is None:
        return "failed_evaluation", span_errors.get("evaluation") or "No evaluation report (see logs/eval.log)"
    failed = evaluation.get("failed_categories") or []
    if evaluation.get("status") == "error" or failed:
        reasons = []
        for cat_key in failed:
            dim = (evaluation.get("dimension_scores") or {}).get(cat_key) or {}
            reasons.append(f"{cat_key}: {dim.get('error') or 'a run gave no valid Verdicts within its retries'}")
        return "failed_evaluation", "; ".join(reasons) or "Evaluation status is error"

    feedback = evaluation.get("candidate_feedback") or {}
    if feedback.get("status") != "ok":
        return "review_panel_error", feedback.get("error") or f"No Candidate Feedback (status: {feedback.get('status', 'missing')})"
    return "ok", ""


# ---------------------------------------------------------------------------------------------------------------------
# report: statistics and tables
# ---------------------------------------------------------------------------------------------------------------------

def _pct(values: list, p: float) -> float:
    import numpy
    return float(numpy.percentile(values, p))


def _f(x, digits: int = 1) -> str:
    return "-" if x is None else f"{x:.{digits}f}"


def _table(headers: list, rows: list) -> str:
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join(" --- " for _ in headers) + "|"]
    lines += ["| " + " | ".join(str(c) for c in row) + " |" for row in rows]
    return "\n".join(lines)


def _step_stats_row(label: str, values: list) -> list:
    if not values:
        return [label, 0] + ["-"] * (3 + len(PERCENTILES))
    return [label, len(values), _f(min(values)), _f(sum(values) / len(values))] + \
        [_f(_pct(values, p)) for p in PERCENTILES] + [_f(max(values))]


def step_names() -> list[tuple[str, str]]:
    from src.core.config import CATEGORY_LABELS
    return [
        ("extraction", "**Extraction**"),
        ("extraction.parse", "  PDF parsing (text + page images)"),
        ("extraction.llm", "  Extraction LLM call (incl. retries)"),
        ("extraction.fidelity", "  Fidelity check"),
        ("evaluation", "**Evaluation**"),
        *[(f"evaluation.category.{key}", f"  Category: {key}") for key in CATEGORY_LABELS],
        ("evaluation.scoring", "  Scoring"),
        ("review_panel", "**Review Panel**"),
        ("review_panel.views", "  Independent views"),
        ("review_panel.rebuttal", "  Rebuttal Round"),
        ("review_panel.coordinator", "  Coordinator"),
    ]


def step_table(ok: list[dict]) -> str:
    headers = ["Step", "n", "min", "mean"] + [f"p{p}" for p in PERCENTILES] + ["max"]
    rows = [_step_stats_row(label, [r["steps"][step] for r in ok if step in r["steps"]]) for step, label in step_names()]
    rows.append(_step_stats_row("**Resume Processing Time**", [r["total_seconds"] for r in ok]))
    return _table(headers, rows)


def page_groups(ok: list[dict]) -> list[tuple[str, list[dict]]]:
    """Page-count groups 1 / 2 / 3 / 4+, each too-small group merged into the next shorter one (the shortest into the next longer)."""
    groups = [[lo, hi, [r for r in ok if r["pages"] and r["pages"] >= lo and (hi is None or r["pages"] <= hi)]] for lo, hi in PAGE_GROUPS]
    groups = [g for g in groups if g[2]]
    i = len(groups) - 1
    while i >= 0 and len(groups) > 1:
        if len(groups[i][2]) < MIN_GROUP_SIZE:
            j = i - 1 if i > 0 else i + 1
            lo, hi = min(groups[i][0], groups[j][0]), None if None in (groups[i][1], groups[j][1]) else max(groups[i][1], groups[j][1])
            groups[min(i, j)] = [lo, hi, groups[i][2] + groups[j][2]]
            del groups[max(i, j)]
            i = min(i, len(groups) - 1)
        else:
            i -= 1

    def label(lo, hi):
        if hi is None:
            return f"{lo}+ pages"
        return f"{lo} page{'s' if lo > 1 else ''}" if lo == hi else f"{lo}–{hi} pages"
    return [(label(lo, hi), rs) for lo, hi, rs in groups]


def length_table(ok: list[dict]) -> str:
    headers = ["PDF length", "Resumes", "mean (s)", "p50 (s)", "p90 (s)", "Extraction mean", "Evaluation mean", "Review Panel mean"]
    rows = []
    for label, rs in page_groups(ok):
        totals = [r["total_seconds"] for r in rs]
        step_means = [_f(sum(r["steps"].get(s, 0.0) for r in rs) / len(rs)) for s in TOP_LEVEL_STEPS]
        rows.append([label, len(rs), _f(sum(totals) / len(totals)), _f(_pct(totals, 50)), _f(_pct(totals, 90)), *step_means])
    return _table(headers, rows)


def text_length_section(ok: list[dict]) -> str:
    """Quartiles of extracted text length against Resume Processing Time, the correlation, and every point."""
    import numpy
    points = sorted((r for r in ok if r["text_chars"]), key=lambda r: r["text_chars"])
    if len(points) < 4:
        return "_Too few resumes with extracted text to compare._"
    chars = numpy.array([r["text_chars"] for r in points], dtype=float)
    totals = numpy.array([r["total_seconds"] for r in points], dtype=float)
    r_value = float(numpy.corrcoef(chars, totals)[0, 1])

    rows = []
    for part in numpy.array_split(numpy.arange(len(points)), 4):
        rs = [points[i] for i in part]
        ts = [r["total_seconds"] for r in rs]
        rows.append([f"{rs[0]['text_chars']:,}–{rs[-1]['text_chars']:,}", len(rs), _f(sum(ts) / len(ts)), _f(_pct(ts, 50)), _f(_pct(ts, 90))])
    quartiles = _table(["Text length (characters)", "Resumes", "mean (s)", "p50 (s)", "p90 (s)"], rows)
    point_rows = [[r["set"], r["resume"], r["pages"], f"{r['text_chars']:,}", _f(r["total_seconds"])] for r in points]
    return "\n\n".join([
        f"Pearson correlation between text length and Resume Processing Time: **r = {r_value:.2f}** (n = {len(points)}).",
        quartiles,
        "<details><summary>Every resume, by text length</summary>\n\n"
        + _table(["Set", "Resume", "Pages", "Characters", "Resume Processing Time (s)"], point_rows)
        + "\n\n</details>",
    ])


def set_criteria(records: list[dict]) -> dict[str, int]:
    """
    Each Category's Criteria count in the set's HR RAG. Every resume is judged on the same Criteria, but a crashed
    Category's report lists none, hence the largest count any report gives.
    """
    from src.core.config import CATEGORY_LABELS
    return {cat: max((r["criteria"].get(cat, 0) for r in records), default=0) for cat in CATEGORY_LABELS}


def criteria_section(by_set: dict, windows: dict) -> str:
    """
    How the Criteria count drives the time: each Category judges all its Criteria in one call per run, so more
    Criteria means longer calls, not more of them.
    """
    import numpy
    from src.core.config import CATEGORY_LABELS, DEFAULT_NUM_EVALUATIONS

    counts = {set_name: set_criteria(records) for set_name, records in by_set.items()}
    count_rows = [[cat, *[counts[s][cat] for s in by_set]] for cat in CATEGORY_LABELS]
    count_rows.append(["**Total**", *[sum(counts[s].values()) for s in by_set]])
    parts = [_table(["Category", *by_set], count_rows)]

    points, rows = [], []
    for set_name, records in by_set.items():
        ok = [r for r in records if r["outcome"] == "ok"]
        slowest = defaultdict(int)
        for r in ok:
            cat_times = {cat: r["steps"].get(f"evaluation.category.{cat}", 0.0) for cat in CATEGORY_LABELS}
            if any(cat_times.values()):
                slowest[max(cat_times, key=cat_times.get)] += 1
        for cat in CATEGORY_LABELS:
            n = counts[set_name][cat]
            calls = [t for r in ok for t in r["tokens"] if t["step"] == cat and t.get("completion_tokens") is not None]
            times = [r["steps"][f"evaluation.category.{cat}"] for r in ok if f"evaluation.category.{cat}" in r["steps"]]
            if not n or not calls or not times:
                continue
            prompt = sum(t.get("prompt_tokens") or 0 for t in calls) / len(calls)
            completion = sum(t["completion_tokens"] for t in calls) / len(calls)
            seconds = sum(times) / len(times)
            points.append((n, completion, seconds))
            rows.append([
                set_name, cat, n, len(calls), _f(prompt, 0), _f(completion, 0), _f(completion / n, 0),
                _f(seconds), _f(seconds / n), f"{slowest[cat]} of {len(ok)}"
            ])
    parts.append(_table(
        ["Set", "Category", "Criteria", "Calls", "Prompt mean", "Completion mean", "Completion per Criterion",
         "Category time mean (s)", "Seconds per Criterion", "Slowest Category for"],
        rows
    ))

    xs = numpy.array([p[0] for p in points], dtype=float)
    if len(points) < 3 or len(set(xs)) < 2:
        parts.append("_Too few Categories with different Criteria counts to fit how the time grows with them._")
        return "\n\n".join(parts)
    completions = numpy.array([p[1] for p in points], dtype=float)
    seconds = numpy.array([p[2] for p in points], dtype=float)
    tokens_slope, tokens_intercept = numpy.polyfit(xs, completions, 1)
    time_slope, _ = numpy.polyfit(xs, seconds, 1)
    parts.append(
        f"Across the {len(points)} rows above, a straight-line fit gives **{tokens_slope:.0f} more output tokens per "
        f"call for each extra Criterion** (r = {numpy.corrcoef(xs, completions)[0, 1]:.2f}; a call writes "
        f"{tokens_intercept:.0f} tokens regardless) and **{time_slope:.0f} s more Category time per Criterion** "
        f"(r = {numpy.corrcoef(xs, seconds)[0, 1]:.2f}). The Categories also differ in their prompts and the resume "
        "fields they read, so both slopes mix the Criteria count with those differences."
    )

    extra_tokens = tokens_slope * DEFAULT_NUM_EVALUATIONS
    estimate_rows = []
    for set_name, records in by_set.items():
        ok = [r for r in records if r["outcome"] == "ok"]
        if not ok:
            continue
        per_resume = sum(sum(t.get("completion_tokens") or 0 for t in r["tokens"]) for r in ok) / len(ok)
        share = extra_tokens / per_resume
        processing = sum(r["total_seconds"] for r in ok) / len(ok)
        clock = sum(end - start for start, end in windows[set_name])
        estimate_rows.append([
            set_name, _f(per_resume, 0), f"{_f(100 * share)}%", _f(processing * share), _f(clock * share / 60)
        ])
    parts.append(
        f"**One more Criterion in any Category, end to end.** It adds about {extra_tokens:.0f} output tokens per "
        f"resume ({tokens_slope:.0f} × {DEFAULT_NUM_EVALUATIONS} runs). Under a full batch the server is limited by "
        "the tokens it writes, so a resume's time and the set's clock time are taken to grow in proportion to its "
        "output tokens. The estimate leaves out the longer prompts (the Category's and the Review Panel's) and any "
        "extra retries."
    )
    parts.append(_table(
        ["Set", "Output tokens per resume", "Added output", "Added Resume Processing Time (s)", "Added clock time (min)"],
        estimate_rows
    ))
    return "\n\n".join(parts)


def phase_windows(set_name: str, folder: str) -> list[tuple[float, float]]:
    """
    The set's timed windows: first extraction start to last extraction end, then first evaluation start to last
    Review Panel end. The gap between them (starting the evaluation process, loading the embedding model) is setup.
    """
    from src.core.config import LOGS_SUBDIR, PERF_SPANS_FILENAME
    spans = _read_jsonl(os.path.join(PERF_DIR, folder, LOGS_SUBDIR, PERF_SPANS_FILENAME))
    windows = []
    for steps in (("extraction",), ("evaluation", "review_panel")):
        phase = [s for s in spans if s["step"] in steps]
        if phase:
            windows.append((min(s["start"] for s in phase), max(s["end"] for s in phase)))
    return windows


def throughput_rows(by_set: dict, windows: dict) -> list:
    rows = []
    all_seconds, all_counted, all_ok = 0.0, 0, 0
    for set_name, records in list(by_set.items()) + [("All", None)]:
        if records is None:
            seconds, counted, ok = all_seconds, all_counted, all_ok
        else:
            seconds = sum(end - start for start, end in windows[set_name])
            counted, ok = len(records), sum(1 for r in records if r["outcome"] == "ok")
            all_seconds, all_counted, all_ok = all_seconds + seconds, all_counted + counted, all_ok + ok
        minutes = seconds / 60
        rows.append([
            set_name, counted, ok, _f(minutes),
            _f(counted / minutes, 2) if minutes else "-", _f(ok / minutes, 2) if minutes else "-"
        ])
    return rows


def token_table(records: list[dict]) -> str:
    by_step = defaultdict(list)
    for r in records:
        for t in r["tokens"]:
            by_step[t["step"]].append(t)
    rows = []
    for step in sorted(by_step):
        calls = by_step[step]
        prompt = [t["prompt_tokens"] for t in calls if t.get("prompt_tokens") is not None]
        completion = [t["completion_tokens"] for t in calls if t.get("completion_tokens") is not None]
        rows.append([
            step, len(calls),
            _f(sum(prompt) / len(prompt), 0) if prompt else "-", _f(_pct(prompt, 95), 0) if prompt else "-",
            _f(sum(completion) / len(completion), 0) if completion else "-", _f(_pct(completion, 95), 0) if completion else "-",
            f"{sum(prompt) + sum(completion):,}",
            sum(1 for t in calls if t.get("finish_reason") == "length")
        ])
    per_resume = [
        sum((t.get("prompt_tokens") or 0) + (t.get("completion_tokens") or 0) for t in r["tokens"])
        for r in records if r["outcome"] == "ok"
    ]
    footer = f"\n\nTokens per fully processed resume (prompt + completion): mean {_f(sum(per_resume) / len(per_resume), 0)}, p95 {_f(_pct(per_resume, 95), 0)}." if per_resume else ""
    return _table(["Step", "Calls", "Prompt mean", "Prompt p95", "Completion mean", "Completion p95", "Total tokens", "Hit max_tokens"], rows) + footer


def memory_rows(samples: list[dict], windows: dict) -> list:
    def stats(values):
        values = [v for v in values if v is not None]
        return (_f(max(values), 2), _f(sum(values) / len(values), 2)) if values else ("-", "-")

    rows = []
    groups = [(set_name, ws) for set_name, ws in windows.items()] + [("All", [w for ws in windows.values() for w in ws])]
    for label, ws in groups:
        inside = [s for s in samples if any(start <= s["t"] <= end for start, end in ws)]
        gpu_mem = stats([s.get("gpu_mem_used_mib") / 1024 if s.get("gpu_mem_used_mib") is not None else None for s in inside])
        gpu_util = stats([s.get("gpu_util_pct") for s in inside])
        pipeline = stats([s["pipeline_rss_bytes"] / GIB if s.get("pipeline_rss_bytes") else None for s in inside])
        vllm = stats([s["vllm_rss_bytes"] / GIB if s.get("vllm_rss_bytes") else None for s in inside])
        kv = stats([s.get("kv_cache_pct") for s in inside])
        rows.append([label, len(inside), *gpu_mem, *gpu_util, *pipeline, *vllm, *kv])
    return rows


def failure_section(by_set: dict) -> str:
    kinds = (("extraction_error", "Extraction error"), ("failed_evaluation", "Failed Evaluation"), ("review_panel_error", "Review Panel error"))
    every = [r for rs in by_set.values() for r in rs]
    rows = []
    for set_name, records in list(by_set.items()) + [("All", every)]:
        n = len(records)
        cells = []
        for kind, _ in kinds:
            count = sum(1 for r in records if r["outcome"] == kind)
            cells.append(f"{count} ({_f(100 * count / n)}%)" if n else "0")
        failed = sum(1 for r in records if r["outcome"] != "ok")
        rows.append([set_name, n, *cells, f"{failed} ({_f(100 * failed / n)}%)" if n else "0"])
    parts = [_table(["Set", "Resumes counted", *[label for _, label in kinds], "All failures"], rows)]

    failed = [r for r in every if r["outcome"] != "ok"]
    if failed:
        labels = dict(kinds)
        parts.append(_table(
            ["Set", "Resume", "Kind", "Time until failure (s)", "Reason"],
            [[r["set"], r["resume"], labels[r["outcome"]], _f(r["total_seconds"]), r["reason"].replace("|", "\\|").replace("\n", " ")] for r in failed]
        ))
    else:
        parts.append("No resume failed.")

    ok = [r for r in every if r["outcome"] == "ok"]
    repaired = [r for r in ok if r.get("repaired")]
    with_fidelity = sum(1 for r in ok if r.get("fidelity_warnings"))
    parts.append("**Completed with problems** (not failures):")
    parts.append(
        f"- Repaired Extractions: {len(repaired)}" + (": " + ", ".join(f"{r['set']} / {r['resume']}" for r in repaired) if repaired else "")
        + f"\n- Resumes with Fidelity Warnings: {with_fidelity} of {len(ok)}"
    )
    return "\n\n".join(parts)


# ---------------------------------------------------------------------------------------------------------------------
# report: hardware and configuration, read on the node at run time
# ---------------------------------------------------------------------------------------------------------------------

def _run(cmd: list) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=15).stdout.strip()
    except Exception:
        return ""


def hardware_rows() -> list:
    import psutil
    gpu = _run(["nvidia-smi", "--query-gpu=name,memory.total,driver_version", "--format=csv,noheader"]).splitlines()
    cuda = next((line.split("CUDA Version:")[1].strip(" |") for line in _run(["nvidia-smi"]).splitlines() if "CUDA Version:" in line), "")
    cpu_model = ""
    try:
        with open("/proc/cpuinfo", "r", encoding="utf-8") as f:
            cpu_model = next((line.split(":", 1)[1].strip() for line in f if line.startswith("model name")), "")
    except OSError:
        cpu_model = platform.processor()
    slurm_mem = os.environ.get("SLURM_MEM_PER_NODE")
    try:
        cores = len(os.sched_getaffinity(0))
    except AttributeError:
        cores = os.cpu_count()
    return [
        ["GPU (SLURM gres)", os.environ.get("PERF_GPU_LABEL", "-")],
        ["GPU (nvidia-smi: name, memory, driver)", gpu[0] if gpu else "-"],
        ["CUDA version (driver)", cuda or "-"],
        ["CPU model", cpu_model or "-"],
        ["CPU cores allocated", f"{os.environ.get('SLURM_CPUS_PER_TASK', '-')} (SLURM), {cores} usable by this process"],
        ["Memory allocated (SLURM --mem)", f"{int(slurm_mem) / 1024:.0f} GiB" if slurm_mem and slurm_mem.isdigit() else (slurm_mem or "-")],
        ["Node total RAM", f"{psutil.virtual_memory().total / GIB:.0f} GiB"],
        ["OS / Python", f"{platform.platform()} / Python {platform.python_version()}"],
    ]


def config_rows() -> list:
    import inspect
    from importlib.metadata import version, PackageNotFoundError
    from src.core import config
    from src.core.reference_date import TECH_REFERENCE_DATE
    from src.providers import vllm_client

    try:
        vllm_version = version("vllm")
    except PackageNotFoundError:
        vllm_version = "-"
    commit = _run(["git", "rev-parse", "HEAD"]) or "-"
    dirty = _run(["git", "status", "--porcelain", "--untracked-files=no"])
    slurm_job = os.environ.get("SLURM_JOB_ID")
    time_limit = _run(["squeue", "-h", "-j", slurm_job, "-o", "%l"]) if slurm_job else ""
    env = os.environ.get
    return [
        ["Model", f"{env('MODEL', '-')} (profile `{env('MODEL_KEY', '-')}`)"],
        ["vLLM version", vllm_version],
        ["vLLM serve flags", f"--max-model-len {config.VLLM_MAX_MODEL_LEN} --max-num-seqs 256 --enable-prefix-caching "
                             f"--gpu-memory-utilization {env('PERF_GPU_MEMORY_UTILIZATION', '-')}"
                             f"{' --enforce-eager' if env('PERF_ENFORCE_EAGER') == '1' else ''} {env('PERF_VLLM_EXTRA_ARGS', '')}".strip()],
        ["Combined Extraction", f"vision on, at most {config.COMBINED_MAX_PAGES} page images per resume at {config.COMBINED_IMAGE_DPI} DPI"],
        ["Thinking", "on" if config.VLLM_ENABLE_THINKING else "off"],
        ["Request concurrency (requests in flight to vLLM)", config.VLLM_MAX_CONCURRENT_REQUESTS],
        ["Extraction workers (resumes extracted at once)", env("PERF_EXTRACT_WORKERS", "-")],
        ["Evaluation workers (resumes evaluated at once)", env("PERF_EVAL_WORKERS", "-")],
        ["Evaluation runs per Category", config.DEFAULT_NUM_EVALUATIONS],
        ["Temperatures", f"extraction {inspect.signature(vllm_client.chat).parameters['temperature'].default}, "
                         f"Category runs 0.0 (retries {config.CATEGORY_EVAL_RETRY_TEMPERATURE}), "
                         f"Review Panel {config.REVIEW_PANEL_TEMPERATURE}"],
        ["Reference Date", f"CnB today ({datetime.now().date()}), Tech {TECH_REFERENCE_DATE}"],
        ["Embedding model", config.DEFAULT_EMBEDDING_MODEL],
        ["HR RAG", "decomposed per set from hr-requirement.txt (CnB) / hr-requirement-tech.txt (Tech), no HR review: every Criterion Standard"],
        ["Git commit", f"`{commit}`" + (" (with uncommitted changes)" if dirty else "")],
        ["SLURM job", f"{slurm_job or '-'} on node {env('SLURMD_NODENAME', '-')}, partition {env('SLURM_JOB_PARTITION', '-')}, "
                      f"time limit {time_limit or '-'}"],
    ]


# ---------------------------------------------------------------------------------------------------------------------
# report
# ---------------------------------------------------------------------------------------------------------------------

def report(_args) -> int:
    by_set = {set_name: collect_set(set_name, folder) for set_name, folder in RESUME_SETS}
    windows = {set_name: phase_windows(set_name, folder) for set_name, folder in RESUME_SETS}
    every = [r for rs in by_set.values() for r in rs]
    ok = [r for r in every if r["outcome"] == "ok"]
    samples = _read_jsonl(MEMORY_SAMPLES_PATH)

    with open(RESUMES_PATH, "w", encoding="utf-8") as f:
        for r in every:
            f.write(json.dumps({k: v for k, v in r.items() if k != "tokens"}, ensure_ascii=False) + "\n")

    step_sections = []
    for set_name, records in list(by_set.items()) + [("Both sets", every)]:
        set_ok = [r for r in records if r["outcome"] == "ok"]
        step_sections.append(f"### {set_name} ({len(set_ok)} fully processed resumes)\n\n{step_table(set_ok)}")

    memory_headers = ["Window", "Samples", "GPU mem peak (GiB)", "GPU mem mean (GiB)", "GPU util peak (%)", "GPU util mean (%)",
                      "Pipeline RSS peak (GiB)", "Pipeline RSS mean (GiB)", "vLLM RSS peak (GiB)", "vLLM RSS mean (GiB)",
                      "KV cache peak (%)", "KV cache mean (%)"]
    kv_available = any(s.get("kv_cache_pct") is not None for s in samples)

    sections = [
        "# Pipeline Performance Check",
        f"Generated {datetime.now().strftime('%Y-%m-%d %H:%M')} on the compute node.",
        "Both resume sets ran through the whole production pipeline (extraction, every Category's evaluation runs, "
        "scoring, Review Panel) on one vLLM server, CnB then Tech. **Resume Processing Time** is one resume's "
        "extraction + evaluation + Review Panel time, in seconds. Starting the model, building each set's HR RAG and "
        "switching between the sets are never timed.",
        "## 1. Hardware\n\n" + _table(["", "Value"], hardware_rows()),
        "## 2. Configuration\n\n" + _table(["Setting", "Value"], config_rows()),
        f"## 3. Time by PDF length\n\nBoth sets pooled, {len(ok)} fully processed resumes, grouped by page count "
        f"(a group with fewer than {MIN_GROUP_SIZE} resumes is merged into the next shorter one). Times in seconds.\n\n"
        + length_table(ok)
        + "\n\n### By extracted text length\n\n" + text_length_section(ok),
        "## 4. Time per step\n\nSeconds per resume, fully processed resumes only. Category rows run in parallel "
        "with each other, so they don't add up to Evaluation. Percentiles are linearly interpolated; with under 100 "
        "resumes p99 sits close to max.\n\n" + "\n\n".join(step_sections),
        "## 5. Criteria\n\nEach set's Criteria per Category, as its evaluation reports retrieved them; every resume "
        "in a set is judged on the same ones. A Category judges all its Criteria in one call per run, writing a "
        "reasoning and a Verdict for each, so the count changes how much each call writes, not how many calls there "
        "are. The rows below count every call of the fully processed resumes, retries included. Categories run in "
        "parallel, so *Slowest Category for* counts the resumes whose Evaluation waited on that Category.\n\n"
        + criteria_section(by_set, windows),
        "## 6. Throughput\n\nClock time is each set's extraction phase plus its evaluation phase (Category runs and "
        "Review Panel), without the setup between them.\n\n"
        + _table(["Set", "Resumes counted", "Fully processed", "Clock time (min)", "Resumes/min (counted)", "Resumes/min (fully processed)"],
                 throughput_rows(by_set, windows)),
        "## 7. Tokens\n\nEvery vLLM request made for the counted resumes (the untimed HR RAG decomposition is left out).\n\n"
        + token_table(every),
        "## 8. Memory\n\nSampled once a second during the timed windows only. vLLM reserves most GPU memory when it "
        "starts (`--gpu-memory-utilization`), so GPU memory barely moves; the KV cache shows how much of that "
        "reservation the work used. Pipeline RSS is the extraction or evaluation process."
        + ("" if kv_available else " The vLLM metrics endpoint gave no KV cache usage, so those columns are empty.")
        + "\n\n" + _table(memory_headers, memory_rows(samples, windows)),
        "## 9. Failures\n\nRates are shares of the resumes counted: every resume PDF except Scanned Resumes "
        "(`.docx` files and Scanned Resumes are not counted). Time until failure is left out of every other "
        "statistic.\n\n" + failure_section(by_set),
        "## 10. Notes\n\n"
        "- Production concurrency: each resume's times include waiting behind the other resumes in flight, so they "
        "measure the system under a full batch, not one resume alone.\n"
        "- No warm-up: the first resumes include the cold start (CUDA graphs, empty prefix cache), which shows in the "
        "upper percentiles and max.\n"
        "- Scores are not results: each HR RAG was decomposed without HR review, so no Criterion is a Must-have.\n"
        f"- Raw data: `runs/perf/resumes.jsonl` (one line per resume), `runs/perf/memory_samples.jsonl`, and each "
        "set's `logs/perf_spans.jsonl` and `logs/token_usage.jsonl`.",
    ]
    with open(REPORT_PATH, "w", encoding="utf-8") as f:
        f.write("\n\n".join(sections) + "\n")
    print(f"[Perf] Report: {REPORT_PATH}", file=sys.stderr)
    return 0


def main():
    args = parse_args()
    commands = {"decompose": decompose, "sample": sample, "report": report}
    sys.exit(commands[args.command](args))


if __name__ == "__main__":
    main()
