# Pipeline Performance Check

Status: ready-for-human

A developer check that runs both resume sets through the whole pipeline at production settings and measures only Resume Processing Time, memory use and failures. Scores are never results. The main question it answers: on average, for each PDF length, how long the system needs to process one resume from start to end.

## Run

- One SLURM job, `sbatch scripts/checks/pipeline_performance.sh [model]`, on the same partition and GPU as `scripts/pipeline/extract_evaluate.sh` (`nvidia_rtx_pro_6000_blackwell_server_edition_4g.96gb`). Both resume sets run on one vLLM server: CnB, then Tech.
- Production settings throughout, the same as `extract_evaluate.sh`: the default profile (sea-lion-v4.5-27b, request concurrency 40), Combined Extraction with vision on, 6 extraction workers, every Category run `DEFAULT_NUM_EVALUATIONS` times, and the Review Panel writing Candidate Feedback. Each set extracts all its resumes, then evaluates them.
- Each set's Reference Date is set before its resumes (Tech: 2015-12-31, CnB: today).
- No warm-up pass. The report notes that the first resumes include the cold start (CUDA graphs, empty prefix cache).

## HR RAGs (exception to ADR 0005)

- Before each set, untimed, the job decomposes that set's requirement text into the check's own throwaway RAG folder inside the run folder: `hr-requirement.txt` for CnB, `hr-requirement-tech.txt` for Tech. These files exist only on the compute machine, so a missing one stops the job before the vLLM server starts.
- No HR review: every Criterion is Standard, so there are no Must-have Rejections and every scored resume gets Candidate Feedback.
- The job never reads, changes or clears `rag/`.

## What is timed

- **Resume Processing Time**: one resume's extraction time plus its evaluation time plus its Review Panel time. Extraction and evaluation happen in separate phases, so this is a sum, not the clock span from first to last. At production concurrency it includes waiting behind other resumes, and the report says so.
- Never timed: vLLM startup and model loading, embedding model loading, decomposing the HR RAGs, and switching between the two sets (HR RAG, Reference Date).
- Per-step breakdown, each in seconds:
  - **Extraction**: PDF parsing (text and page images), the extraction LLM call including retries, the fidelity check
  - **Evaluation**: each of the five Categories (all its runs), then scoring
  - **Review Panel**: independent views, Rebuttal Round, Coordinator
  - **Total** (Resume Processing Time)
- Tokens per step, as `scripts/checks/token_stats.py` reports them.
- For the whole job: each set's clock time from its first extraction to its last Candidate Feedback (setup excluded), and throughput in resumes per minute.
- Timing points are added inside `src/pipelines/` (extractor, evaluator, review panel). They stay off unless the perf job turns them on, and write per-resume spans to the run folder. Working timings out from log timestamps was rejected: it can't separate steps once work runs concurrently.

## Which resumes count

- Only valid resume PDFs count. `.docx` files and Scanned Resumes are left out completely: no counts, no rates, and not in any denominator.
- Success statistics use only fully processed resumes: extracted, scored in every Category, and given Candidate Feedback.

## Memory

- Sampled once a second over the timed part of each set (not during setup):
  - GPU memory used (out of 96 GB) and GPU utilisation, from `nvidia-smi`
  - host resident memory of the pipeline's Python process and of the vLLM server process
  - vLLM KV-cache usage, if its metrics endpoint gives it (if not, the report says it was unavailable)
- The report gives peak and mean for each, per set and for the whole job. Nothing is measured per resume. The report notes that vLLM reserves most GPU memory at startup, so GPU memory barely changes.

## Failures

- A count, and a rate as a share of the counted resumes, for each kind, per set and overall:
  1. **Extraction error**: an exception or no output, with the exception message
  2. **Failed Evaluation**: which Category or Categories couldn't be scored, and each one's error
  3. **Review Panel error**: scores exist but there is no Candidate Feedback, with the error
- **Completed with problems**, shown separately and not counted as failures: Repaired Extractions (listed), and resumes with Fidelity Warnings (count only).
- Each failed resume is listed with its kind, reason and time until failure. That time stays out of every success statistic and the length table.

## Report

`runs/perf/report.md`, sections in this order:

1. **Hardware**, read on the node at run time: the GPU named above, plus GPU name, memory, driver and CUDA version from `nvidia-smi`; CPU model and allocated cores; SLURM memory allocation and the node's total RAM.
2. **Configuration**, read from the code and environment at run time, never typed in by hand: model ID and profile key, vLLM version, max model length, GPU memory utilisation, Combined Extraction max pages and vision on, thinking on or off; request concurrency and extraction workers; runs per Category and their temperatures; each set's Reference Date and the embedding model; the git commit, noting uncommitted changes; SLURM job ID, node, partition, CPUs, memory and time limit.
3. **Time by PDF length** (the main result): both sets pooled, grouped by page count **1 / 2 / 3 / 4+**. A group with fewer than 3 resumes merges into the next shorter one. Each group shows its resume count, mean, p50 and p90 Resume Processing Time, and mean time per step. A second view plots extracted text length (characters) against Resume Processing Time (a Markdown table of points or an embedded image, whichever the implementer finds simplest to make readable).
4. **Time per step**: min, mean, p50, p90, p95, p99 and max for every step and the total, one table per set and one combined.
5. **Throughput**: each set's clock time and resumes per minute.
6. **Tokens** per step.
7. **Memory**: peak and mean, per set and overall.
8. **Failures**, as above.
9. **Notes**: per-resume times include waiting at production concurrency; no warm-up; scores are not results (unreviewed HR RAG).

## Output

- Run folder `runs/perf`, wiped when the job starts, holding one pass only. Add it to the run-folder whitelist (`RUN_FOLDER_NAMES` in `src/core/config.py`, `_require_pipeline_run_dir` in `scripts/lib/config.sh`) and the README's run-folder table.
- It holds `report.md`, the per-resume timings (JSONL), the memory samples, each set's throwaway RAG folder, and each set's usual pipeline outputs (logs, prompt logs, extraction and evaluation JSON) in `cnb/` and `tech/` subfolders.

## Out of scope

- Any judgement of score quality, rankings or Evaluation Order agreement.
- Running one resume at a time (rejected: production concurrency is what matters).
