#!/bin/bash
# ---------------------------------------------------------------------------
# Shared Shell Configuration, sourced by every job script and scripts/server.sh
#
# Moves to the repository root and exports PROJECT_ROOT, SCRIPT_DIR and PYTHONPATH; reads VLLM_MAX_MODEL_LEN from
# src/core/config.py; gives require_hr_rag and the run-folder helpers (use_*_run_dir, reset_run_dir,
# reset_run_dir_evaluations, reset_perf_run_dir). Source it after activating resume_env: it runs python3.
# ---------------------------------------------------------------------------

# Resolve repository root directory (this file is scripts/lib/config.sh)
_CONFIG_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
_ROOT_DIR="$(cd "$_CONFIG_DIR/../.." && pwd)"

# Ensure commands execute from project root directory
cd "$_ROOT_DIR" || exit 1

# Export project root, scripts directory, and PYTHONPATH for all child processes
export PROJECT_ROOT="$_ROOT_DIR"
export SCRIPT_DIR="$_ROOT_DIR/scripts"
if [ -n "$PYTHONPATH" ]; then
  export PYTHONPATH="$_ROOT_DIR:$PYTHONPATH"
else
  export PYTHONPATH="$_ROOT_DIR"
fi

# VLLM_MAX_MODEL_LEN comes from src/core/config.py (its one source). If that import fails (e.g. resume_env is not
# active yet), it falls back to 32768 with a warning
if ! VLLM_MAX_MODEL_LEN=$(python3 -c "import sys; sys.path.insert(0, '$_ROOT_DIR'); from src.core.config import VLLM_MAX_MODEL_LEN; print(VLLM_MAX_MODEL_LEN)" 2>/dev/null); then
  VLLM_MAX_MODEL_LEN=32768
  echo "[WARNING] Could not read VLLM_MAX_MODEL_LEN from src/core/config.py with $(command -v python3 || echo 'no python3'); using 32768. Activate resume_env before sourcing config.sh." >&2
fi
# Note: Do not export VLLM_MAX_MODEL_LEN as vLLM 0.27+ warns about unrecognized VLLM_* env vars

# Evaluation never builds or changes the HR RAG: HR sets it on the website's RAG page before a run. Call this
# before starting the vLLM server, so a run with no HR RAG stops before spending GPU time
require_hr_rag() {
  if python3 -c "import sys; from src.providers.rag_engine import stored_criteria_count; sys.exit(0 if stored_criteria_count() > 0 else 1)"; then
    return 0
  fi
  echo "[ERROR] No HR RAG is stored in '$PROJECT_ROOT/rag'. Set the HR requirements on the website's RAG page (decompose them and review the Criteria) before running an evaluation." >&2
  return 1
}

# Run folders (docs/adr/0004-run-folders.md): every output of one pipeline job lives in runs/batch-cnb, or
# runs/batch-tech for the Tech resume set. Exports RUN_DIR (which src/core/config.py builds every path from) and
# the folder's subfolders. Call with the dataset, "CnB" or "Tech"
use_pipeline_run_dir() {
  _use_run_dir batch "$1"
}

# A consistency check's run folder: runs/<check>-consistency-cnb, or -tech for the Tech resume set. Exports the same
# variables as use_pipeline_run_dir. Call with the check, "evaluator", and the dataset
use_consistency_run_dir() {
  _use_run_dir "$1-consistency" "$2"
}

# The Extractor Accuracy Check's run folder, runs/extractor-accuracy, for both resume sets. Exports the same
# variables as use_pipeline_run_dir
use_accuracy_run_dir() {
  _export_run_dir "$PROJECT_ROOT/runs/extractor-accuracy"
}

# The Bias Check's run folder, runs/bias-cnb: it only ever tests one CnB resume
use_bias_run_dir() {
  _use_run_dir bias CnB
}

# The Pipeline Performance Check's folder for one resume set, runs/perf/cnb or runs/perf/tech, with its own throwaway
# HR RAG in rag/ inside it (HR_RAG_DIR), so the check never touches the website's rag/ (ADR 0005). Call with the dataset, "CnB" or "Tech"
use_perf_run_dir() {
  if [ "$1" = "Tech" ]; then
    _export_run_dir "$PROJECT_ROOT/runs/perf/tech"
  else
    _export_run_dir "$PROJECT_ROOT/runs/perf/cnb"
  fi
  export HR_RAG_DIR="$RUN_DIR/rag"
}

# Empties runs/perf, both resume sets' folders and the report, so it holds exactly one pass of the check
reset_perf_run_dir() {
  rm -rf "${PROJECT_ROOT:?}/runs/perf"
  mkdir -p "$PROJECT_ROOT/runs/perf"
}

# Exports RUN_DIR as runs/<prefix>-cnb or runs/<prefix>-tech, and its subfolders
_use_run_dir() {
  if [ "$2" = "Tech" ]; then
    _export_run_dir "$PROJECT_ROOT/runs/$1-tech"
  else
    _export_run_dir "$PROJECT_ROOT/runs/$1-cnb"
  fi
}

# Exports RUN_DIR as the given folder, and its subfolders
_export_run_dir() {
  export RUN_DIR="$1"
  RUN_LOGS_DIR="$RUN_DIR/logs"
  PROMPT_LOGS_DIR="$RUN_DIR/prompt_logs"
  EXTRACTION_JSON_DIR="$RUN_DIR/extraction_json"
  EVALUATION_JSON_DIR="$RUN_DIR/evaluation_json"
}

# Refuses any folder but the pipeline, consistency, accuracy and Bias Check run folders, so a wrong or empty RUN_DIR
# never reaches rm -rf
_require_pipeline_run_dir() {
  case "$RUN_DIR" in
    "$PROJECT_ROOT/runs/batch-cnb"|"$PROJECT_ROOT/runs/batch-tech") return 0 ;;
    "$PROJECT_ROOT/runs/extractor-accuracy") return 0 ;;
    "$PROJECT_ROOT/runs/evaluator-consistency-cnb"|"$PROJECT_ROOT/runs/evaluator-consistency-tech") return 0 ;;
    "$PROJECT_ROOT/runs/bias-cnb") return 0 ;;
  esac
  echo "[CRITICAL ERROR] Refusing to wipe '$RUN_DIR': not a runs/batch-*, runs/*-consistency-*, runs/extractor-accuracy or runs/bias-cnb folder under $PROJECT_ROOT." >&2
  return 1
}

# Empties the whole run folder, so it holds exactly one pass
reset_run_dir() {
  _require_pipeline_run_dir || return 1
  rm -rf "${RUN_DIR:?}"
  mkdir -p "$RUN_LOGS_DIR" "$PROMPT_LOGS_DIR" "$EXTRACTION_JSON_DIR" "$EVALUATION_JSON_DIR"
}

# Empties only the run folder's evaluations (their JSONs, prompt logs, token usage and the eval logs), keeping the
# extractions they are made from
reset_run_dir_evaluations() {
  _require_pipeline_run_dir || return 1
  mkdir -p "$RUN_LOGS_DIR" "$PROMPT_LOGS_DIR" "$EXTRACTION_JSON_DIR" "$EVALUATION_JSON_DIR"
  python3 -m src.core.run_files --clear-evaluations || return 1
  rm -f "$RUN_LOGS_DIR/eval.log" "$RUN_LOGS_DIR/eval_job.log" "$RUN_LOGS_DIR/vllm_eval.log"
}
