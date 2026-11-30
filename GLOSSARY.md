# Resume Scanning

Domain vocabulary for the HR requirement intake, decomposition, and candidate evaluation pipeline.

## Language

**Standard Requirements**:
The hard/objective hiring criteria HR provides as free text (e.g. seniority, skills, experience, education). Source field: `standard_requirements`.
_Avoid_: job description, requirements (alone)

**Hidden Requirements**:
HR's own explicitly-stated soft or culture-fit criteria (e.g. "collaborative", "fast-paced"), written by HR themselves — distinct from an Implicit Assumption, which HR never wrote down. Source field: `hidden_requirements`.
_Avoid_: soft requirements, culture fit (alone)

**Implicit Assumption**:
An unstated premise the LLM infers behind a vague phrase in HR's Standard or Hidden Requirements (e.g. assuming "senior" means "5+ years" without HR saying so), or behind something HR left out entirely. Seniority and education are always probed in the Standard Requirements: if HR wrote nothing about them, the unstated expectation itself is the Implicit Assumption. Surfaced to HR as a Clarification Question before decomposition; HR sees only the question, never the inferred premise.
_Avoid_: hidden assumption (collides with Hidden Requirements)

**Clarification Question**:
A question shown to HR naming an Implicit Assumption and asking HR to confirm or correct it. Between 1 and 5 are generated for each non-empty field (Standard, Hidden), none for an empty one, without padding. Each names one specific requirement and asks what it means in practice: the expected level or scope, and what may substitute for it (e.g. experience in place of a degree). It never asks whether a requirement is a must-have or a nice-to-have: that is the Criterion's Importance, which HR sets when reviewing the HR RAG. Non-blocking: HR may ignore them entirely and edit the free-text request directly instead of answering. Asked once per pass through requirement intake: after they are shown, HR's next action is decomposition, with no second check. The check runs again only if HR returns from Category review and changes the requirement text.
_Avoid_: assumption question

**Combined Requirement**:
One line in HR's Standard or Hidden Requirements that joins two or more requirements a candidate must each meet (e.g. "JLPT N2 trở lên + kinh nghiệm thực chiến giao tiếp kỹ thuật"). Because a Criterion is copied verbatim and gets one Verdict, a candidate meeting only one part could get Partial instead of No Evidence. The same check that asks the Clarification Questions flags each one, quotes it exactly, and suggests the separate lines HR could write instead, up to 8 per field, beside the questions and not counted against them. A list of examples or alternatives, where any one item is enough (e.g. "DB (MySQL, MS SQL, MongoDB...)"), is not a Combined Requirement. Non-blocking, like the questions: HR rewrites the text or ignores the suggestion.
_Avoid_: compound criterion, multi-requirement

**Category** (also **Dimension**):
One of five fixed buckets — `seniority_title`, `technical_skills`, `work_experience`, `education_certifications`, `hidden_culture` — that Standard/Hidden Requirements are decomposed into, after HR has reviewed any Clarification Questions.
_Avoid_: criteria type, bucket

**Not Applicable Category**:
A Category that HR's requirements gave no Criterion. It carries no weight and is not judged, so it is never shown to HR. Distinct from a Category that could not be scored, which makes a Failed Evaluation.
_Avoid_: missing category, empty category

**HR Check Item**:
A requirement HR wrote, in the Standard or Hidden Requirements, that no ordinary resume would show (e.g. willingness to work overtime, can start immediately, expected salary). It is set aside during decomposition, belongs to no Category, carries no weight, never gets a Verdict, and is handed to HR as a note to check manually. Anything a typical resume could plausibly show stays a Criterion. HR may move items between a Category and the HR Check Items before evaluating; a run with no HR review keeps the decomposer's split as is.
_Avoid_: unverifiable criterion, manual check, note (alone)

**Reference Date**:
The date treated as "today" when reading and judging a resume set, e.g. for turning "2013 – present" into years of experience. It is the real current date unless the resume set is old: the Tech resume set uses December 2015.
_Avoid_: current date (alone), now

**Criterion**:
A single verbatim requirement string assigned to one Category during decomposition, stored in the RAG store with its Importance, which is kept apart from the text and never changes it.
_Avoid_: requirement item

**Importance**:
How much one Criterion counts inside its Category: Must-have (weight 2), Standard (2) or Nice-to-have (1). The Must-have and Standard Criteria make up the Category's full score, weighted by Importance, so a Category of only Standard Criteria scores as a plain mean. A Nice-to-have only adds: meeting it raises the score, up to the Category's maximum of 100, and lacking it never lowers the score. A Must-have weighs the same as a Standard; what sets it apart is that lacking it makes a Must-have Rejection. Only HR sets it, per Criterion, when reviewing the HR RAG: the decomposer proposes none, so every Criterion starts as Standard. The evaluator LLM never sees it. HR Check Items have none. A Criterion stored without one reads as Standard.
_Avoid_: priority, weight (alone)

**Criterion Points**:
How much of its Category's 100 points one Criterion is worth, and how much a candidate earned on it, shown to HR so they can see where a Category Score comes from. The Must-have and Standard Criteria share the Category's 100 by Importance. A Nice-to-have is worth bonus points on top, and the Category never goes above 100. A candidate earns the Criterion's points times its Criterion Score, so a Partial in every run earns half. Shares of the candidate's Overall Score are not Criterion Points: those are a Category's weight.
_Avoid_: weight (alone)

**Criterion Score**:
A Criterion's 0–1 value for one candidate: the mean Verdict score (Strong 1, Partial ½, No Evidence 0) of the evaluation runs that judged it, e.g. 0.8 for 3 Strong and 2 Partial. With one run it is that run's Verdict score. The Category Score and Criterion Points come from it; the voted Verdict HR is shown, and the Must-have Rejection, do not.
_Avoid_: criterion points (for the 0–1 value), verdict score

**Category Score**:
A candidate's 0–100 result in one Category. In each run, the Must-have and Standard Verdicts (Strong 1, Partial ½, No Evidence 0), weighted by Importance, make up the 100, and met Nice-to-haves add on top, capped at 100. Across the runs, each Criterion is scored by its Criterion Score, and the Category Score and the Criterion Points HR is shown are computed from those. HR is shown each Criterion's voted Verdict: the Verdict more than half of the runs gave, or Partial Evidence when none has a majority. A Not Applicable Category has none.
_Avoid_: dimension score

**Overall Score**:
The candidate's 0–100 result: each Category Score times its Category's weight (22% each, 12% for `hidden_culture`), with a Not Applicable Category's weight split equally among the others. A Failed Evaluation still has one, but it is never ranked or shown.
_Avoid_: total score, final score

**Match Recommendation**:
The band the Overall Score falls in: `STRONG_MATCH` (≥ 85), `POTENTIAL_MATCH` (≥ 70), `LOW_MATCH` (≥ 55) or `REJECT`. For a Must-have Rejection it is replaced by `MUST_HAVE_REJECTED`, whatever the score.
_Avoid_: match level, tier (tier is the Evaluation Order's)

**Must-have Rejection**:
An evaluation in which at least one Must-have Criterion got No Evidence in most of its Category's runs; it names which ones, and its Match Recommendation is `MUST_HAVE_REJECTED`. The candidate is out: still scored in every Category so HR can see the scores, but never ranked and given no Candidate Feedback, and listed apart from the ranked candidates. A Must-have with Partial evidence never rejects. HR un-rejects a candidate only by changing that Criterion's Importance and re-evaluating. A Failed Evaluation is never a Must-have Rejection: it needs a rerun first.
_Avoid_: Missing Must-Have, dealbreaker

**HR RAG**:
The stored set of Criteria (each with its Importance) and HR Check Items for one job, with HR's original requirement text. HR sets it on the website's RAG page (decompose, then review the Criteria and their Importance) before any evaluation. Evaluation only reads it: no run builds, changes or deletes it, and a run with no HR RAG stops with an error. The one exception is a one-time reset: an HR RAG saved while the decomposer still proposed Importance has every Criterion set back to Standard the first time it is loaded.
_Avoid_: RAG store (alone), vector DB

**Verdict**:
The judgement the LLM gives one Criterion for one candidate: Strong, Partial or No Evidence. Two cases are always No Evidence, never Partial: a stated minimum not reached (JLPT N3 against "N2 trở lên", 2 years against 3), even when other parts of the Criterion are met; and context without the activity the Criterion asks for (Japanese project names without any described client communication). The rubric also fixes the Verdict at the other boundaries (ADR 0012): evidence only implied by a language, tool or title is Partial; a Criterion with several required parts is Strong with all parts, Partial with some, No Evidence with none; a related match needs a described activity of the same kind, so a tool alone is No Evidence; and years are counted by fixed rules, with internships counted only when the Criterion says so. The LLM writes its reasoning before it writes the Verdict. The LLM never produces a score; the Category Score is derived from each Criterion's Criterion Score across the runs.
_Avoid_: score (for the LLM's output), category (collides with Category)

**Review Panel**:
The group of three Panelists that discuss one candidate's evaluation and produce feedback for the HR user. It reads the scores but never changes them.
_Avoid_: summarizer sub-agents, crew

**Panelist**:
One reviewing perspective on the Review Panel: **Leadership** (leadership potential), **Domain Expertise** (the role-specific skills the job needs, technical or not), or **People & Culture** (soft skills and culture fit). These replace the paper's CEO, CTO and HR agents.
_Avoid_: CEO/CTO/HR agent ("HR" here always means the human HR user)

**Rebuttal Round**:
The single round, after each Panelist gives an independent view, in which every Panelist reads the other two views and responds. There is exactly one per Review Panel.
_Avoid_: debate loop, discussion turns

**Coordinator**:
The agent that merges the Panelists' final views into the Candidate Feedback. It is not a Panelist and adds no perspective of its own.
_Avoid_: summarizer (alone), moderator

**Candidate Feedback**:
The Review Panel's output for one evaluated candidate: a short factual summary, exactly three strengths, exactly three weaknesses or missing skills, and each Panelist's final view (kept for developers, collapsed for HR). Written for the HR user and never sent to the candidate. It is produced only for a fully scored evaluation that is not a Must-have Rejection.
_Avoid_: resume feedback, summary (alone), report

**Failed Evaluation**:
An evaluation in which at least one Category could not be scored. The whole candidate is marked as an error that needs a full rerun: its partial score is not ranked or shown as a result, and no Candidate Feedback is produced.
_Avoid_: partial evaluation, partial failure

**Resume Set**:
The resumes of everyone who applied for one job, together with that job's requirement text and HR's Evaluation Order. There are two: **CnB** (a C&B officer in human resources) and **Tech** (a bridge engineer between a Vietnamese team and Japanese clients, called **BridgeEngineer** in the technical report).
_Avoid_: dataset (alone), BridgeEngineer in code and commands

**Scanned Resume**:
A resume PDF in which no page has text the system can read, only pictures of text. It is rejected before extraction: never extracted, evaluated or ranked, because resumes can be in any language and the system does not read text from images. It still appears in the results list, unranked and marked as scanned, so HR can ask the candidate for a PDF with selectable text. Distinct from a Failed Evaluation, which a rerun can fix; a Scanned Resume needs a new file from the candidate. A resume where only some pages lack text (e.g. a scanned certificate attached) is not a Scanned Resume: its text pages are read and HR is warned to check the others by hand.
_Avoid_: OCR resume, image PDF, unreadable resume

**Combined Extraction**:
How every resume is extracted: the model sees each page's image as well as the PyMuPDF text. There is no text-only extraction. The images show only the layout (columns, table rows, which entry a date or company belongs to); every value is still copied from the PDF's text, and the fidelity check rejects anything read only from an image. It needs a model that can see images, and never applies to a Scanned Resume.
_Avoid_: vision extraction, OCR extraction

**Fidelity Warning**:
A note attached to an extracted resume saying that one value the extractor produced cannot be found in the resume's text, so the model changed or invented it instead of copying it. It is an extraction error for HR or a developer to look at; nothing fixes it automatically, and evaluation does not read it. Distinct from a PDF Note, which describes the file itself (pages without text, broken characters) and is the same however often the resume is extracted.
_Avoid_: warning (alone), validation error

**PDF Note**:
A note attached to an extracted resume about the PDF itself rather than the model's output: pages without text that were not read, pages left out of Combined Extraction, or corrupted or unmappable characters. It is not an extraction error.
_Avoid_: warning (alone)

**Repaired Extraction**:
An extraction in which the model never gave a complete answer, even after every retry, so its last, cut-off answer was patched into shape. It is kept and marked, so HR is warned on the website that fields may be missing. The Extractor Accuracy Check counts it as a failed run.
_Avoid_: partial extraction, auto-repair (alone)

**Ground Truth Extraction**:
A hand-checked extraction of one resume, used as the correct answer the extractor's output is compared against. Its warnings (Fidelity Warnings and PDF Notes) are never compared, since they vary between extractions.
_Avoid_: gold label, expected output, answer key (collides with Evaluation Order)

**Extractor Accuracy Check**:
A developer check that extracts each resume that has a Ground Truth Extraction 5 times and measures how often each value matches it. It replaces the extractor consistency check, which compared the runs only with each other: only accuracy matters, not run-to-run stability.
_Avoid_: extractor consistency check, extraction benchmark

**Pipeline Performance Check**:
A developer check that runs both resume sets through the whole pipeline, as in production, and measures only how long each resume takes, how much memory the system uses and how often a resume fails. Its scores are never results: each set's HR RAG is decomposed from HR's requirement text without HR review, so no Criterion is a Must-have.
_Avoid_: benchmark, load test, perf test

**Resume Processing Time**:
How long one resume takes from the start of its extraction to the end of its Candidate Feedback, at production concurrency, so it includes waiting behind other resumes. Setting up the system (starting the model, building or switching the HR RAG) is never part of it.
_Avoid_: latency (alone), runtime

**Repeat Evaluation**:
One of the 5 full evaluations of the same extraction in the evaluator consistency check, each judged exactly as HR's evaluations are, with its own Category runs. Comparing them shows whether re-evaluating a candidate changes what HR sees.
_Avoid_: run (a run is one of a Category's evaluation runs), round, iteration

**Missing Position**:
A flag on a resume that states no position the candidate is applying for. The resume is still evaluated, ranked and given Candidate Feedback like any other, as if applying for the job the HR requirement describes (every resume in a run is assumed to be for that one job); the flag only tells HR, on the website, that the position was missing. Having no stated position is not evidence against the candidate.
_Avoid_: no position, error, unevaluated

**Batch**:
A set of resumes that one extraction or evaluation job processes together, in parallel, on the website. A failed resume never stops the rest of its Batch. Only one Batch runs at a time. The website calls extracting one "Trích xuất hàng loạt".
_Avoid_: bulk, job (alone), run (a run is one of a Category's evaluation runs, or a run folder)

**Evaluation Order**:
A secret, ranked list of candidates (by email) that HR supplies per resume set, used on the website to group and order candidates into tiers. The Tech resume set lists only its top 10 in rank order, shown with their rank (#1–#10); every other candidate falls into one "rest" section. Each resume set is ranked only by its own list.
_Avoid_: answer key, tier file

**Shuffle Kind**:
One way of reordering the same prompt content in the Bias Check (e.g. Macro Permutation, Criteria Permutation, Atomic Interleave), used to check whether evaluation scores depend on ordering. The Baseline is not a Shuffle Kind.
_Avoid_: experiment type, permutation group

**Baseline**:
The unshuffled ordering in the Bias Check, run once in each Bias Repetition. Its runs combined make the Combined Baseline, which every Shuffle Kind ordering is compared against.
_Avoid_: control, reference run

**Combined Baseline**:
The Baseline's runs, one per Bias Repetition, combined into one Category Score as production combines a Category's runs. Every Shuffle Kind ordering's combined score is compared against it.
_Avoid_: average baseline, mean baseline

**Bias Check**:
A test of whether a Category's score depends on the order its prompt content is given in: one fixed CnB resume is judged on every ordering, the Baseline and every Shuffle Kind, by its production Category Score: one greedy run per Bias Repetition, combined as production combines a Category's runs. Each ordering's score is compared against the Combined Baseline. It needs the CnB HR RAG to be stored.
_Avoid_: bias test, bias suite, positional test

**Bias Repetition**:
One full pass of the Bias Check for a Category: one greedy run of its Baseline and of every Shuffle Kind ordering. The Bias Check makes `DEFAULT_NUM_EVALUATIONS` (5), one per production evaluation run, and combines each ordering's runs into its Category Score. The differences between the single-run Baselines show how much one run moves with no reordering at all.
_Avoid_: iteration, Repeat Evaluation (that is the evaluator consistency check's)
