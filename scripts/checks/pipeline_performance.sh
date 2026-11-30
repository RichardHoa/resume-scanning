#!/bin/bash
#SBATCH --job-name=pipeline_perf
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=64
#SBATCH --mem=64G
#SBATCH --partition=student9696
#SBATCH --gres=gpu:nvidia_rtx_pro_6000_blackwell_server_edition_4g.96gb:1
#SBATCH --time=10:00:00
#SBATCH --output=logging/slurm_pipeline_perf_%j.out
#SBATCH --error=logging/slurm_pipeline_perf_%j.err

# -----------------------------------------------------------------------------
# SLURM Batch Job Script for the Pipeline Performance Check
#
# Usage: sbatch scripts/checks/pipeline_performance.sh [model]
#
# Runs both resume sets, CnB then Tech, through the whole production pipeline on one vLLM server (extraction with
# 6 workers, evaluation at the profile's request concurrency, every Category run DEFAULT_NUM_EVALUATIONS times, the
# Review Panel) and measures only time, memory and failures (.scratch/pipeline-performance/spec.md). Scores are never
# results. Wipes runs/perf first; the report is runs/perf/report.md.
#
# Each set's HR RAG is decomposed, untimed and without HR review, from hr-requirement.txt (CnB) or
# hr-requirement-tech.txt (Tech) at the repository root, into runs/perf/<set>/rag: the check never touches the
# website's rag/ (the exception in docs/adr/0005-evaluation-never-builds-the-hr-rag.md). Both files exist only on
# the compute machine.
#
# Every resume is extracted with Combined Extraction, so it needs a profile that can see images (VLLM_VISION=1).
# -----------------------------------------------------------------------------

RAW_MODEL="$1"
EXTRACT_WORKERS=6

# -----------------------------------------------------------------------------
# Location of the shared helpers (scripts/lib). SLURM runs a copy of this script, so under sbatch they are found
# from the submitting directory, the repository root; run with bash, from the script's own folder
# -----------------------------------------------------------------------------
LIB_DIR="${SLURM_SUBMIT_DIR:-$(pwd)}/scripts/lib"
[ -f "$LIB_DIR/config.sh" ] || LIB_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../lib" 2>/dev/null && pwd)"
if [ ! -f "$LIB_DIR/config.sh" ]; then
  echo "[CRITICAL ERROR] Cannot locate 'scripts/lib/config.sh'. Submit from the repository root. Submitting directory: ${SLURM_SUBMIT_DIR:-$(pwd)}" >&2
  exit 1
fi

# -----------------------------------------------------------------------------
# STEP 1: Load Cluster Modules & Activate Conda Environment FIRST (config.sh reads src/core/config.py with python3)
# -----------------------------------------------------------------------------
echo "[$(date +'%H:%M:%S')] STEP 1: Loading system environment modules and activating Conda environment 'resume_env'..."
module load miniconda3 2>/dev/null || true
module load cuda 2>/dev/null || module load cuda13.0 2>/dev/null || true

# Check conda binary path
if ! command -v conda &>/dev/null; then
  for c_path in /compute_home/$USER/miniconda3/bin/conda /compute_home/$USER/anaconda3/bin/conda /opt/miniconda3/bin/conda /opt/anaconda3/bin/conda; do
    if [ -x "$c_path" ]; then
      export PATH="$(dirname "$c_path"):$PATH"
      break
    fi
  done
fi

eval "$(conda shell.bash hook 2>/dev/null)" || true
source activate resume_env 2>/dev/null || conda activate resume_env 2>/dev/null || true
echo "[$(date +'%H:%M:%S')] Active Python: $(which python3 2>/dev/null || echo 'python3 not found')"

# -----------------------------------------------------------------------------
# STEP 2: Source Configuration & vLLM Helpers (Python environment is active)
# -----------------------------------------------------------------------------
source "$LIB_DIR/config.sh"
source "$LIB_DIR/vllm_utils.sh"
source "$LIB_DIR/model_profiles.sh"

if [ -z "$PROJECT_ROOT" ]; then
  echo "[CRITICAL ERROR] PROJECT_ROOT is not set after sourcing config.sh!" >&2
  exit 1
fi

# Force execution strictly from project repository root directory
cd "$PROJECT_ROOT" || exit 1

# Setup optimization & threading environment variables
setup_vllm_env

# -----------------------------------------------------------------------------
# STEP 3: Resolve the Model & Validate the Inputs
# -----------------------------------------------------------------------------
# Target model: a profile key or HuggingFace model ID (default: the DEFAULT_MODEL_KEY profile)
resolve_model_arg "$RAW_MODEL" || exit 1

# Combined Extraction: refuse a model that cannot see images before anything is wiped, then serve vision on
require_vision_profile || exit 1
serve_vision_on "$COMBINED_MAX_PAGES"

# Each set: dataset folder name, HR requirement file, Reference Date
SETS=("CnB" "Tech")
declare -A REQUIREMENTS=( ["CnB"]="$PROJECT_ROOT/hr-requirement.txt" ["Tech"]="$PROJECT_ROOT/hr-requirement-tech.txt" )
declare -A REFERENCE_DATES=( ["CnB"]="" ["Tech"]="2015-12-31" )

for SET in "${SETS[@]}"; do
  if [ ! -f "${REQUIREMENTS[$SET]}" ]; then
    echo "[ERROR] HR requirement file '${REQUIREMENTS[$SET]}' for the $SET set does not exist (it lives only on the compute machine)." >&2
    exit 1
  fi
  if [ ! -d "$PROJECT_ROOT/Vietnamese-dataset/$SET" ]; then
    echo "[ERROR] Resume folder '$PROJECT_ROOT/Vietnamese-dataset/$SET' does not exist." >&2
    exit 1
  fi
done

# -----------------------------------------------------------------------------
# STEP 4: Wipe runs/perf
# -----------------------------------------------------------------------------
echo "====================================================================="
echo "[$(date +'%Y-%m-%d %H:%M:%S')] STEP 4: Wiping runs/perf..."
echo "====================================================================="

mkdir -p "$PROJECT_ROOT/logging"
reset_perf_run_dir || exit 1
JOB_LOG="$PROJECT_ROOT/runs/perf/job.log"
VLLM_LOG="$PROJECT_ROOT/runs/perf/vllm.log"

# -----------------------------------------------------------------------------
# STEP 5: Server Startup (untimed) & Memory Sampler
# -----------------------------------------------------------------------------
echo "=====================================================================" | tee -a "$JOB_LOG"
echo "[$(date +'%Y-%m-%d %H:%M:%S')] STEP 5: Inspecting GPU hardware allocation..." | tee -a "$JOB_LOG"
nvidia-smi 2>/dev/null | tee -a "$JOB_LOG" || echo "nvidia-smi not available" | tee -a "$JOB_LOG"
echo "=====================================================================" | tee -a "$JOB_LOG"

PORT=$(find_free_port)
VLLM_URL="http://127.0.0.1:$PORT/v1"

echo "[$(date +'%H:%M:%S')] Project Root: $PROJECT_ROOT" | tee -a "$JOB_LOG"
echo "[$(date +'%H:%M:%S')] Target Model: $MODEL" | tee -a "$JOB_LOG"
echo "[$(date +'%H:%M:%S')] Allocated Server Port: $PORT" | tee -a "$JOB_LOG"
echo "[$(date +'%H:%M:%S')] Server Log File: $VLLM_LOG" | tee -a "$JOB_LOG"
echo "[$(date +'%H:%M:%S')] HF Cache Path: ${HF_HOME:-default}" | tee -a "$JOB_LOG"

start_vllm_server "$MODEL" "$PORT" "$VLLM_LOG" || exit 1

# Read by the report, which records the configuration actually served
export PERF_GPU_LABEL="nvidia_rtx_pro_6000_blackwell_server_edition_4g.96gb"
export PERF_GPU_MEMORY_UTILIZATION="${VLLM_GPU_MEMORY_UTILIZATION:-0.85}"
export PERF_ENFORCE_EAGER="${VLLM_ENFORCE_EAGER:-1}"
export PERF_VLLM_EXTRA_ARGS="${VLLM_EXTRA_ARGS[*]}"
export PERF_EXTRACT_WORKERS="$EXTRACT_WORKERS"
export PERF_EVAL_WORKERS="$CONCURRENCY"

python3 -u "$PROJECT_ROOT/scripts/checks/pipeline_performance.py" sample --vllm-pid "$VLLM_PID" --vllm-url "$VLLM_URL" \
  >> "$JOB_LOG" 2>&1 &
SAMPLER_PID=$!

stop_sampler() {
  if [ -n "$SAMPLER_PID" ]; then
    kill "$SAMPLER_PID" 2>/dev/null || true
    SAMPLER_PID=""
  fi
}
# Replaces start_vllm_server's trap, so the sampler dies with the server
trap "stop_sampler; stop_vllm_server" EXIT INT TERM

# -----------------------------------------------------------------------------
# STEP 6: Each Resume Set — HR RAG (untimed), Extraction, Evaluation
# -----------------------------------------------------------------------------
STATUS=0
for SET in "${SETS[@]}"; do
  use_perf_run_dir "$SET"
  mkdir -p "$RUN_LOGS_DIR" "$PROMPT_LOGS_DIR" "$EXTRACTION_JSON_DIR" "$EVALUATION_JSON_DIR"
  PDF_DIR="$PROJECT_ROOT/Vietnamese-dataset/$SET"
  REFERENCE_DATE="${REFERENCE_DATES[$SET]}"

  echo "=====================================================================" | tee -a "$JOB_LOG"
  echo "[$(date +'%Y-%m-%d %H:%M:%S')] === $SET: building the throwaway HR RAG (untimed) ===" | tee -a "$JOB_LOG"
  echo "Run Folder: $RUN_DIR | Reference Date: ${REFERENCE_DATE:-today}" | tee -a "$JOB_LOG"
  echo "=====================================================================" | tee -a "$JOB_LOG"

  python3 -u "$PROJECT_ROOT/scripts/checks/pipeline_performance.py" decompose \
    --requirements "${REQUIREMENTS[$SET]}" \
    --model-name "$MODEL" \
    --vllm-url "$VLLM_URL" 2>&1 | tee -a "$JOB_LOG"
  if [ "${PIPESTATUS[0]}" -ne 0 ]; then
    echo "[CRITICAL ERROR] Could not build the $SET HR RAG; stopping." | tee -a "$JOB_LOG" >&2
    exit 1
  fi

  echo "[$(date +'%Y-%m-%d %H:%M:%S')] === $SET: extraction (timed) ===" | tee -a "$JOB_LOG"
  PERF_SPANS=1 python3 -u "$PROJECT_ROOT/src/step_1_extractor.py" \
    --dir "$PDF_DIR" \
    --output "$EXTRACTION_JSON_DIR" \
    --model-name "$MODEL" \
    --vllm-url "$VLLM_URL" \
    --workers "$EXTRACT_WORKERS" \
    --reference-date "$REFERENCE_DATE" 2>&1 | tee "$RUN_LOGS_DIR/extract.log" >> "$JOB_LOG"
  if [ "${PIPESTATUS[0]}" -ne 0 ]; then
    echo "[ERROR] $SET extraction exited with an error; the report counts what it produced." | tee -a "$JOB_LOG" >&2
    STATUS=1
  fi

  echo "[$(date +'%Y-%m-%d %H:%M:%S')] === $SET: evaluation and Review Panel (timed) ===" | tee -a "$JOB_LOG"
  PERF_SPANS=1 python3 -u "$PROJECT_ROOT/src/step_2_evaluate.py" \
    --model-name "$MODEL" \
    --vllm-url "$VLLM_URL" \
    --dir "$EXTRACTION_JSON_DIR" \
    --output "$EVALUATION_JSON_DIR" \
    --reference-date "$REFERENCE_DATE" 2>&1 | tee "$RUN_LOGS_DIR/eval.log" >> "$JOB_LOG"
  if [ "${PIPESTATUS[0]}" -ne 0 ]; then
    echo "[ERROR] $SET evaluation exited with an error; the report counts what it produced." | tee -a "$JOB_LOG" >&2
    STATUS=1
  fi
done

# -----------------------------------------------------------------------------
# STEP 7: Report (on the node, so it reads this node's hardware)
# -----------------------------------------------------------------------------
stop_sampler
stop_vllm_server

python3 "$PROJECT_ROOT/scripts/checks/pipeline_performance.py" report 2>&1 | tee -a "$JOB_LOG"
if [ "${PIPESTATUS[0]}" -ne 0 ]; then
  echo "[ERROR] Writing the report failed." | tee -a "$JOB_LOG" >&2
  STATUS=1
fi

echo "====================================================================="
echo "Report: $PROJECT_ROOT/runs/perf/report.md"
if [ "$STATUS" -ne 0 ]; then
  echo "=== [$(date +'%Y-%m-%d %H:%M:%S')] Pipeline Performance Job Finished with errors ===" >&2
  exit 1
fi
echo "=== [$(date +'%Y-%m-%d %H:%M:%S')] Pipeline Performance Job Finished Successfully ==="
