# Applied LLMs for Recruitment: Vietnamese Resume Screening

This repository holds the code for the technical report:

> **CS397: Applied Large Language Models for Recruitment Systems** (*Ứng dụng mô hình ngôn ngữ lớn cho hệ thống tuyển
> dụng*). Technical Report, Independent Study in Computer Science, Fulbright University Vietnam, Fall 2026.
> Mã Thẩm Hằng, Đặng Thái Hoà, Nguyễn Trọng Đạt. Instructor: Dr. Dang Huynh.

Recruiters receive more resumes than they can read carefully. Existing AI screening tools have four problems: they
handle Vietnamese poorly, they match keywords instead of reading experience, they give scores without reasons, and
they send personal data to third-party APIs. This system takes one job description (JD) and a set of Vietnamese and/or
English resumes. It gives HR a score and a band for every candidate, the evidence behind every judgement, and written
feedback. It runs entirely on a self-hosted open model (SEA-LION v4.5, 27B, served with vLLM), so no resume leaves the
organisation. HR uses it through a Vietnamese web page, and the same steps run as SLURM batch jobs over a whole folder,
which is how the report's experiments were run.

Section numbers below (§) refer to the report.

---

## How the system works (§3)

| Step | Report | What happens |
| --- | --- | --- |
| Reading the resume | §3.3 | PyMuPDF4LLM extracts each page's text, and a vision-language model also sees a picture of each page so it can follow the layout. The model may only **copy** from the text into a fixed nine-field record (`schemas/qwen_schema.json`). A fidelity check searches the page text for every value and warns HR about any it can't find. A scanned resume (no text layer) is rejected; there is no OCR. |
| Requirements from the JD | §3.4 | The JD text is checked for unstated assumptions, then split into small requirements across five requirement groups. HR reviews them and marks each one Must-have, Standard or Nice-to-have. The result is stored as the **HR RAG** (`rag/`). |
| Judging a candidate | §3.5 | Each requirement group is judged five times at temperature 0. For each requirement the model gives a verdict (Strong / Partial / No evidence) and quotes the evidence. |
| From verdicts to a score | §3.6 | The code (not the model) takes the majority verdict, computes group scores, the overall score and the band, and rejects a candidate who clearly lacks a Must-have. |
| Review panel | §3.7 | Three panelists and a coordinator write feedback for the candidate. They never change the score. |
| What HR receives | §3.8 | A ranked list of candidates on the website, each with a full report. |

The project's vocabulary is defined in [`GLOSSARY.md`](GLOSSARY.md), and its design decisions are recorded in
[`docs/adr/`](docs/adr/). The code calls the BridgeEngineer resume set **Tech** (`--tech`).

---

## What you need

The resumes, JDs and HR rankings are real personal data, so **they are not in this repository**. They are available
from the authors on request, but cannot be redistributed. You can also bring your own resumes and JD, laid out the same
way. Every file outside git:

| Path (from the repo root) | Contents | Used by |
| --- | --- | --- |
| `Vietnamese-dataset/CnB/*.pdf` | The 38 CnB resumes (§3.2.2) | Every experiment |
| `Vietnamese-dataset/Tech/*.pdf` | The 53 BridgeEngineer resumes (§3.2.3) | Every BridgeEngineer run; Exp 2, 3, 4 |
| `hr-requirement.txt` | The CnB job's requirement text (see format below) | Setting the HR RAG; Exp 4 |
| `hr-requirement-tech.txt` | The BridgeEngineer job's requirement text | Setting the HR RAG; Exp 4 |
| `evaluation_order.txt` | HR's CnB ranking (see format below) | The website's tier view only; never the scores |
| `evaluation_order_tech.txt` | HR's BridgeEngineer ranking (top 10 in rank order) | Same |
| `data/extraction_ground_truth/*.json` | Exp 2's 10 ground truths, checked by hand | Exp 2 |
| `rag/` | The stored HR RAG | Built on the website (below), never by hand |

Exp 1 uses one fixed CnB resume, `Vietnamese-dataset/CnB/CnB - Nguyen Ho Mi Sa.pdf`. Each ground-truth file must have
a PDF with the same name in `Vietnamese-dataset/CnB/` or `Vietnamese-dataset/Tech/`. The structured resume record,
`schemas/qwen_schema.json`, is in git.

**`hr-requirement.txt` format.** The job's requirements as free text. An optional line of only dashes separates the
standard requirements (skills, experience, education) from HR's culture-fit requirements:

```text
Có kiến thức vững về Luật Lao động, BHXH và thuế TNCN. Tốt nghiệp Luật, Quản trị nhân lực hoặc tương đương. ...
---
Chủ động, cẩn thận, gắn bó lâu dài.
```

**`evaluation_order.txt` format.** One candidate email per line in rank order (`Name <email>` also works). Lines
starting with `#` are ignored. A line of dashes (or `tier 2`) starts the second tier:

```text
nguyen.van.a@example.com
Tran Thi B <tran.thi.b@example.com>
---
le.van.c@example.com
```

---

## Setup

The system needs one GPU with about 80 GB of memory or more, enough for a 27B vision-language model in vLLM (we used one 96 GB NVIDIA RTX PRO 6000
Blackwell on Fulbright's SLURM cluster). On any SLURM cluster:

```bash
conda create -n resume_env python=3.11 -y
source activate resume_env
pip install -r requirements.txt      # pins vllm and the CUDA packages
mkdir -p logging                     # SLURM writes each job's .out / .err here
```

Before you submit anything, change the `#SBATCH --partition` and `--gres` lines at the top of each job script under
`scripts/` to match your cluster. Every job activates `resume_env`, starts its own vLLM server on a free port, and
stops it at the end. Submit jobs from the repository root. The model profiles are in `scripts/lib/model_profiles.sh`;
the default and only profile in use is `sea-lion-v4.5-27b` (`aisingapore/Qwen-SEA-LION-v4.5-27B-IT`).

---

## Setting the HR RAG (§3.4)

Every evaluation reads the stored HR RAG and stops if there is none. `rag/` holds **one job at a time**, so set it
again whenever you switch between CnB and BridgeEngineer.

1. On a GPU node, start vLLM and the website for the resume set:
   `./scripts/server.sh --cnb` (or `--tech` for BridgeEngineer). The website is on port 8005.
2. On the *Bước 2: Đánh giá ứng viên* page (`/evaluator`), paste the part of `hr-requirement.txt`
   (`hr-requirement-tech.txt` for BridgeEngineer) above the dashes
   into *Yêu cầu công việc tiêu chuẩn* and the part below into *Yêu cầu ẩn của HR*, then press *Tạo tiêu chí chấm
   điểm*. Answer any clarification questions.
3. Review the requirements on the *Kho tri thức RAG* page (`/rag`). To match the report (§3.2): **CnB** has 9 requirements and none is a
   Must-have; **BridgeEngineer** has 17, and only *Japanese at JLPT N2 or above* is a Must-have. Leave every other
   requirement Standard.
4. Stop the server with `./scripts/server.sh --stop` before submitting batch jobs.

---

## Running the system (§3)

**On the website.** With the HR RAG set (`./scripts/server.sh --cnb` or `--tech`), upload a folder of resumes on the
website; they are read and judged in parallel. With `evaluation_order*.txt` present, the candidate list also shows HR's
own tiers next to the system's ranking.

**As a batch job** over a whole resume set:

```bash
sbatch scripts/pipeline/extract_evaluate.sh --cnb     # or --tech
```

This reads every PDF in the set, judges every candidate (five runs per requirement group, then the review panel), and
writes one report per candidate to `runs/batch-cnb/evaluation_json/` (`runs/batch-tech/` for `--tech`). For
BridgeEngineer it treats 31 December 2015 as "today" (§3.2.3).

---

## Experiment 1: Which open model is appropriate? (§4.1, Appendix A)

Order bias: does a model's score change when only the order of the prompt content changes? One CnB resume, four
requirement groups, six models.

**Reproducing the report's numbers (Table 3).** These were produced on 3–5 October 2026 with the bias check as it was
then, at commit **`06e3800`**:

```bash
git checkout 06e3800
mkdir -p pdfs && cp "Vietnamese-dataset/CnB/CnB - Nguyen Ho Mi Sa.pdf" pdfs/
# set the CnB HR RAG with this checkout's ./scripts/server.sh (an HR RAG built by newer code may not load), then once per model in Table 3:
sbatch scripts/check_evaluator_bias.sh --model sea-lion-v4.5-27b --all
#   ... gemma4-31b, qwen3.8-27b, muse-glimmer-30b, qwen3.5-35b-a3b, qwen3.6-35b-a3b
```

Results go to `bias-result/<model>/`.

**The current check.** The bias check has since been changed to follow production. Each run is now exactly the
production prompt of the group, and each order's five runs are combined as production combines them (§4.1.1). It runs
on the default model only:

```bash
sbatch scripts/checks/evaluator_bias.sh               # all four groups; needs the CnB HR RAG
sbatch scripts/checks/evaluator_bias.sh --technical_skills
```

Report: `runs/bias-cnb/report.html`.

---

## Experiment 2: Does the model read a resume correctly? (§4.2, Appendix B)

10 resumes (5 per set), each read 20 times and compared value by value with a ground truth checked by hand.

```bash
sbatch scripts/checks/extractor_accuracy.sh
```

Needs the 10 ground truths in `data/extraction_ground_truth/` and their PDFs, but no HR RAG. Report:
`runs/extractor-accuracy/accuracy_report.md` (plus `.json`), with accuracy per field and the four outcomes (correct,
wrong, missed, invented).

**Building a ground truth (§4.2.1).** To make ground truths for other resumes:
1. Put the PDFs in `pdfs/` (`mkdir -p pdfs`; it is not in git) and extract them with
   `sbatch scripts/pipeline/extract.sh pdfs --cnb`. The tool reads the records from `runs/batch-cnb/`, and this job
   wipes that folder first, so earlier batch results there are lost.
2. Run `python3 src/ground_truth.py` and open http://localhost:8000 to check and correct each record against its PDF,
   value by value.
3. Approved records are written to `approved_jsons/`. Copy them into `data/extraction_ground_truth/`.

---

## Experiment 3: Does the model give the same judgement twice? (§4.3, Appendix C)

Every readable resume of a set is read once, then evaluated five times with exactly the same input. The report records
which verdicts, scores, bands and rejections change.

```bash
sbatch scripts/checks/evaluator_consistency.sh --cnb    # needs the CnB HR RAG
sbatch scripts/checks/evaluator_consistency.sh --tech   # set the BridgeEngineer HR RAG first
```

Report: `runs/evaluator-consistency-cnb/evaluator_consistency_report.md` (`-tech` for BridgeEngineer).

---

## Experiment 4: How long does the system take, and what does it use? (Appendix D)

Both resume sets, CnB then BridgeEngineer, go through the whole system at production settings on one vLLM server. The
check measures only time per resume and per step, memory, and failures; it never looks at the scores.

```bash
sbatch scripts/checks/pipeline_performance.sh
```

Needs `hr-requirement.txt` and `hr-requirement-tech.txt`, but not the HR RAG: it builds its own throwaway HR RAGs from
them (untimed, without HR review) under `runs/perf/` and never touches `rag/`. Report: `runs/perf/report.md`.

---

## Other tools

These aren't part of the report.

| Command | What it does |
| --- | --- |
| `sbatch scripts/pipeline/extract.sh --cnb\|--tech` | Reading only, no judging |
| `sbatch scripts/pipeline/evaluate.sh --cnb\|--tech` | Re-judges the records already read in `runs/batch-*` |
| `sbatch scripts/pipeline/feedback.sh` | Fills in missing review-panel feedback in existing reports without re-scoring |
| `python3 scripts/checks/token_stats.py` | Token usage per step for a run folder (`RUN_DIR=batch-tech` for another folder) |

Every job writes what it produces (logs, prompts, records and reports) to its own folder under `runs/`. SLURM's own
`.out` / `.err` files go to `logging/`.

---

## Repository layout

```
src/
  pipelines/     reading (extractor), judging (evaluator), scoring, review panel, ground-truth tool
  prompts/       every LLM prompt
  providers/     vLLM client, HR RAG store
  api/, templates/, static/, server.py   the web app
  core/          configuration, run folders, logging, reference date
  bias/          the order-bias check (Exp 1)
scripts/
  pipeline/      batch jobs for the system
  checks/        Exp 1–4
  lib/           shared shell helpers and model profiles
  server.sh      starts and stops vLLM and the website
schemas/         the structured resume record
docs/adr/        design decisions
GLOSSARY.md      project vocabulary
```
