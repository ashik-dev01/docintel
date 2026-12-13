# Disclosure of AI-Assisted Development

The assignment asks candidates to disclose AI assistance where applicable. This is a
complete and honest account.

## Tools used

| Tool | Used for |
|---|---|
| **Claude (Anthropic)**, used as an AI coding agent | Writing most of the source code, tests, synthetic dataset generator, evaluation script, diagrams and documentation from my specifications; running the tests and the evaluation; fixing the defects they revealed |

## Division of work

**My work (the candidate)**
- Read the brief and decided the scope and the priorities.
- Chose to go **beyond the brief** in these ways:
  - the *Field picker / Extraction Profiles* feature (users pick or type the fields they need)
  - cross-document verification (PDF↔PDF, PDF↔Excel), which the scenario mentions
  - a professional, reviewer-focused UI
  - well-structured, commented code that follows common international practice
- Set the technology direction and reviewed the architecture: Python processing pipeline, Next.js/TypeScript UI, PostgreSQL + pgvector, Redis queue.
- Supplied domain knowledge from my ERP / accounts-payable work: what reviewers need, tolerance for rounding, audit trail, ERP export.
- Reviewed the code, ran the application, checked the results and recorded the walkthrough.

**AI-assisted**
- Implementation of the backend, frontend, tests, dataset generator and evaluation runner.
- First drafts of the README, the evaluation report and the diagrams.

## How I made sure the AI-assisted work is correct

- **Nothing is claimed without measurement.** All accuracy, speed and failure numbers come
  from `eval/run_eval.py`, which runs the real system end to end. Raw output is in
  `backend/eval/results/metrics_rules.json`.
- **Tests:** 79 automated tests, run on both SQLite and PostgreSQL 16 (logs in `docs/test-results/`).
- **A held-out invoice layout** was added after the parser was frozen, so the evaluation is
  not only measuring layouts the code was developed against. Its first-run failure is
  reported openly in the evaluation report.
- **What was not verified**, and is stated as such in the README:
  - LLM-mode accuracy (no API key in the build environment)
  - running the Docker Compose stack and the pgvector index (no Docker daemon in the build environment)

## AI inside the product

The product itself can call an LLM (Claude or OpenAI) for extraction. The exact system
prompt, output schema and safety measures (grounding, fallback) are documented in
[AI_PROMPTS.md](AI_PROMPTS.md).
