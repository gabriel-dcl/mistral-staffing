# Mistral Staffing — LLM Evaluation Harness (`evals/`)

Inspired by Hamel Husain & Shreya Shankar's *AI Evals FAQ* (`hamel.dev/blog/posts/evals-faq/`):
1. **Focus on one eval loop at a time** — starting strictly with **`t1_intake_search/`** (Composite Intake Extraction + Structured Agentic Search Query Expansion over our 56 canonical skills).
2. **Dimension-tuple synthetic dataset** (`t1_intake_search/dataset.json` — editable 1-to-1 in `datasets_review.xlsx`).
3. **Full trace export for Open Coding → Axial Coding**: every live run outputs `evals/results/traces_review_<ts>.xlsx` with full untruncated inputs/outputs plus `human_pass`, `open_coding_note`, and `axial_failure_mode` columns.

## Commands

```powershell
# Export / sync editable Excel <-> t1_intake_search/dataset.json:
uv run python -m evals.sync_datasets --to-xlsx
uv run python -m evals.sync_datasets --from-xlsx

# Offline dry-run check:
uv run python -m evals.run_all --dry-run

# Live Mistral benchmark (ministral-8b vs mistral-small vs mistral-medium x v1/v2):
uv run python -m evals.run_all --prompts v1 v2
```
