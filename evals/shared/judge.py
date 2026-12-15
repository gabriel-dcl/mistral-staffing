"""Calibrated binary LLM-as-a-Judge for editorial tasks (T3 Plans B & T4 Briefs).

Follows applied LLM-evals best practices:
- Strict binary PASS / FAIL per explicit rubric criterion (never vague 1-10 scores).
- Concrete rationale required per criterion for human error analysis.
- Only used where deterministic assertions cannot evaluate tone/clarity/structure.
"""

from __future__ import annotations

import os

from pydantic import BaseModel, Field

from evals.shared.mistral_runner import MistralEvalClient


class CriterionVerdict(BaseModel):
    criterion_id: str
    passed: bool
    reason: str = Field(description="One concise sentence citing concrete evidence from the output.")


class JudgeVerdict(BaseModel):
    criteria: list[CriterionVerdict]
    overall_pass: bool = Field(
        description="True ONLY if every single mandatory criterion in criteria has passed=True."
    )


JUDGE_SYSTEM_PROMPT = """You are a strict, calibrated evaluation judge for an enterprise AI staffing tool.
You evaluate a candidate model output against a fixed list of binary PASS/FAIL criteria.

Rules:
1. Be strict and literal. If a criterion is partially met or ambiguous, mark passed=False.
2. Never reward verbosity. Concise, scannable executive prose is better than walls of text.
3. Ground every reason in exact facts present (or missing) in the candidate output.
4. Set overall_pass=True ONLY when ALL criteria pass."""


def run_binary_judge(
    client: MistralEvalClient,
    *,
    task_context: str,
    candidate_output: str,
    rubric_criteria: list[dict[str, str]],
    judge_model: str | None = None,
) -> JudgeVerdict | None:
    model = judge_model or os.getenv("EVAL_JUDGE_MODEL", "mistral-large-latest")
    rubric_lines = "\n".join(
        f"- [{c['id']}] {c['description']}" for c in rubric_criteria
    )
    user_prompt = (
        f"## Ground-Truth Task Context\n{task_context}\n\n"
        f"## Candidate Model Output\n{candidate_output}\n\n"
        f"## Binary Evaluation Criteria\n{rubric_lines}\n\n"
        "Evaluate every criterion strictly and return the structured verdict."
    )
    res = client.call_structured(
        model=model,
        system_prompt=JUDGE_SYSTEM_PROMPT,
        user_message=user_prompt,
        response_model=JudgeVerdict,
        temperature=0.0,
    )
    if res.schema_valid and isinstance(res.parsed, JudgeVerdict):
        # Enforce strict AND rule deterministically even if judge drifted
        all_ok = all(c.passed for c in res.parsed.criteria)
        res.parsed.overall_pass = all_ok
        return res.parsed
    return None
