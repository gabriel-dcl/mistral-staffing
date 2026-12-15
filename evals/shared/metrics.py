"""Evaluation result schemas, deterministic assertions, and slice-level aggregation."""

from __future__ import annotations

import statistics
from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class AssertionResult:
    name: str
    passed: bool
    details: str = ""
    severity: str = "hard"  # "hard" blocks case pass; "soft" is tracked diagnostically


@dataclass
class CaseEvalResult:
    case_id: str
    task: str
    model: str
    prompt_version: str
    dimensions: dict[str, str]
    passed: bool
    schema_valid: bool
    latency_ms: float
    prompt_tokens: int
    completion_tokens: int
    cost_usd: float
    assertions: list[AssertionResult] = field(default_factory=list)
    judge_verdict: dict[str, Any] | None = None
    input_prompt: str = ""
    raw_output: str = ""
    output_preview: str = ""
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class RunMatrixRow:
    task: str
    model: str
    prompt_version: str
    total_cases: int
    passed_cases: int
    pass_rate: float
    schema_pass_rate: float
    p50_latency_ms: float
    p95_latency_ms: float
    total_cost_usd: float
    failed_assertions_top: dict[str, int]
    failure_by_dimension: dict[str, int]


def percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, round((pct / 100.0) * (len(ordered) - 1))))
    return ordered[idx]


def summarize_results(
    task: str, model: str, prompt_version: str, results: list[CaseEvalResult]
) -> RunMatrixRow:
    total = len(results)
    passed = sum(1 for r in results if r.passed)
    schema_ok = sum(1 for r in results if r.schema_valid)
    latencies = [r.latency_ms for r in results if r.latency_ms > 0]
    failed_assertions: dict[str, int] = {}
    failure_by_dim: dict[str, int] = {}

    for r in results:
        for a in r.assertions:
            if not a.passed and a.severity == "hard":
                failed_assertions[a.name] = failed_assertions.get(a.name, 0) + 1
        if not r.passed:
            for dim_k, dim_v in r.dimensions.items():
                key = f"{dim_k}={dim_v}"
                failure_by_dim[key] = failure_by_dim.get(key, 0) + 1

    return RunMatrixRow(
        task=task,
        model=model,
        prompt_version=prompt_version,
        total_cases=total,
        passed_cases=passed,
        pass_rate=(passed / total * 100.0) if total else 0.0,
        schema_pass_rate=(schema_ok / total * 100.0) if total else 0.0,
        p50_latency_ms=statistics.median(latencies) if latencies else 0.0,
        p95_latency_ms=percentile(latencies, 95.0),
        total_cost_usd=sum(r.cost_usd for r in results),
        failed_assertions_top=dict(
            sorted(failed_assertions.items(), key=lambda kv: kv[1], reverse=True)
        ),
        failure_by_dimension=dict(
            sorted(failure_by_dim.items(), key=lambda kv: kv[1], reverse=True)
        ),
    )
