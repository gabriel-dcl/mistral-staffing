"""Canonical skills, languages, and regions taxonomy — single source of truth across backend and evals.

Compact (~56 canonical skills ≈ 380 tokens) so it fits directly inside mistral-small
system prompts for Structured Agentic Search (Query Expansion over 3NF SQL + FTS5).
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class CanonicalSkill:
    slug: str
    display_name: str
    category: str


@dataclass(frozen=True)
class CanonicalJob:
    slug: str
    display_name: str
    aliases: str
    skills: tuple[tuple[str, float], ...]  # (canonical_skill_slug, weight in 0..1]


CANONICAL_SKILLS: tuple[CanonicalSkill, ...] = (
    # Applied AI & ML
    CanonicalSkill("time_series", "Time Series Analysis", "Applied AI"),
    CanonicalSkill("demand_forecasting", "Demand Forecasting", "Applied AI"),
    CanonicalSkill("statistical_modeling", "Statistical Modeling", "Applied AI"),
    CanonicalSkill("econometrics", "Econometrics", "Applied AI"),
    CanonicalSkill("prophet", "Prophet", "Applied AI"),
    CanonicalSkill("pytorch", "PyTorch", "Applied AI"),
    CanonicalSkill("scikit_learn", "Scikit-learn", "Applied AI"),
    CanonicalSkill("computer_vision", "Computer Vision", "Applied AI"),
    CanonicalSkill("ocr_document_ai", "OCR & Document AI", "Applied AI"),
    CanonicalSkill("nlp", "Natural Language Processing", "Applied AI"),
    CanonicalSkill("recommendation_systems", "Recommendation Systems", "Applied AI"),
    CanonicalSkill("anomaly_detection", "Anomaly Detection", "Applied AI"),
    CanonicalSkill("causal_inference", "Causal Inference", "Applied AI"),
    CanonicalSkill("optimization_operations_research", "Optimization & Operations Research", "Applied AI"),
    CanonicalSkill("speech_audio_ai", "Speech & Audio AI", "Applied AI"),
    # LLM & Agents
    CanonicalSkill("rag", "RAG (Retrieval-Augmented Generation)", "LLM & Agents"),
    CanonicalSkill("llm_evaluation", "LLM Evaluation & Benchmarks", "LLM & Agents"),
    CanonicalSkill("prompt_engineering", "Prompt Engineering & Structured Outputs", "LLM & Agents"),
    CanonicalSkill("agentic_workflows", "Agentic Workflows & Function Calling", "LLM & Agents"),
    CanonicalSkill("fine_tuning", "LLM Fine-Tuning (SFT / LoRA)", "LLM & Agents"),
    CanonicalSkill("rlhf_post_training", "RLHF & Post-Training", "LLM & Agents"),
    CanonicalSkill("multimodal_llm", "Multimodal LLMs", "LLM & Agents"),
    CanonicalSkill("ai_safety_guardrails", "AI Safety & Guardrails", "LLM & Agents"),
    CanonicalSkill("code_generation_ai", "Code Generation & Dev AI", "LLM & Agents"),
    CanonicalSkill("mcp_integrations", "MCP & Tool Integrations", "LLM & Agents"),
    # MLOps & Inference
    CanonicalSkill("mlops", "MLOps", "MLOps & Inference"),
    CanonicalSkill("inference_optimization", "Inference Optimization & Quantization", "MLOps & Inference"),
    CanonicalSkill("vllm_serving", "vLLM & Model Serving", "MLOps & Inference"),
    CanonicalSkill("kubernetes_gpu", "Kubernetes & GPU Infrastructure", "MLOps & Inference"),
    CanonicalSkill("distributed_training", "Distributed Training", "MLOps & Inference"),
    CanonicalSkill("cloud_aws", "AWS Cloud Architecture", "MLOps & Inference"),
    CanonicalSkill("cloud_gcp", "GCP Cloud Architecture", "MLOps & Inference"),
    CanonicalSkill("cloud_azure", "Azure Cloud Architecture", "MLOps & Inference"),
    CanonicalSkill("on_prem_airgapped", "On-Premise & Air-Gapped Deployment", "MLOps & Inference"),
    CanonicalSkill("security_compliance_ai", "AI Security & Enterprise Compliance", "MLOps & Inference"),
    CanonicalSkill("observability_monitoring", "LLM & ML Observability", "MLOps & Inference"),
    # Data Engineering & Software
    CanonicalSkill("python", "Python", "Data & Software"),
    CanonicalSkill("sql_analytics", "SQL & Analytical Modeling", "Data & Software"),
    CanonicalSkill("data_pipelines", "Data Pipelines & ETL", "Data & Software"),
    CanonicalSkill("feature_engineering", "Feature Engineering", "Data & Software"),
    CanonicalSkill("spark_distributed_data", "Apache Spark", "Data & Software"),
    CanonicalSkill("streaming_kafka", "Streaming & Kafka", "Data & Software"),
    CanonicalSkill("vector_search", "Search & Vector Databases", "Data & Software"),
    CanonicalSkill("backend_api", "Backend APIs (FastAPI / Node)", "Data & Software"),
    CanonicalSkill("frontend_react", "Frontend (React / TypeScript)", "Data & Software"),
    # Industry & Domain
    CanonicalSkill("finance_banking", "Finance & Banking", "Domain"),
    CanonicalSkill("retail_supply_chain", "Retail & Supply Chain", "Domain"),
    CanonicalSkill("healthcare_life_sciences", "Healthcare & Life Sciences", "Domain"),
    CanonicalSkill("energy_utilities", "Energy & Utilities", "Domain"),
    CanonicalSkill("manufacturing_iot", "Manufacturing & Industrial IoT", "Domain"),
    CanonicalSkill("public_sector_defense", "Public Sector & Defense", "Domain"),
    CanonicalSkill("telecom_media", "Telecom & Media", "Domain"),
    CanonicalSkill("legal_compliance", "Legal & Regulatory Compliance", "Domain"),
    CanonicalSkill("customer_support_cx", "Customer Support & CX Automation", "Domain"),
    CanonicalSkill("presales_architecture", "Pre-Sales & Solution Architecture", "Domain"),
    CanonicalSkill("executive_workshops", "Executive Workshops & Scoping", "Domain"),
)

CANONICAL_SKILL_SLUGS: frozenset[str] = frozenset(s.slug for s in CANONICAL_SKILLS)

CANONICAL_JOBS: tuple[CanonicalJob, ...] = (
    CanonicalJob(
        slug="fde",
        display_name="Forward Deployed Engineer (FDE)",
        aliases="fde forward deployed engineer field delivery engineer embedded customer engineering client facing delivery",
        skills=(
            ("python", 1.0),
            ("backend_api", 0.9),
            ("rag", 0.8),
            ("agentic_workflows", 0.8),
            ("presales_architecture", 0.8),
        ),
    ),
    CanonicalJob(
        slug="solutions_architect",
        display_name="AI Solutions Architect (SA)",
        aliases="sa solutions architect solution architect presales architect solution engineer avant-vente technique customer architect",
        skills=(
            ("presales_architecture", 1.0),
            ("executive_workshops", 1.0),
            ("rag", 0.8),
            ("agentic_workflows", 0.7),
            ("cloud_aws", 0.6),
        ),
    ),
    CanonicalJob(
        slug="applied_ai_engineer",
        display_name="Applied AI Engineer",
        aliases="applied ai engineer ai engineer llm engineer genai engineer rag engineer agent engineer",
        skills=(
            ("rag", 1.0),
            ("agentic_workflows", 0.9),
            ("python", 0.9),
            ("prompt_engineering", 0.8),
            ("llm_evaluation", 0.8),
            ("vector_search", 0.7),
        ),
    ),
    CanonicalJob(
        slug="research_scientist",
        display_name="Post-Training & Research Scientist",
        aliases="research scientist applied scientist post-training scientist fine-tuning scientist ml researcher rs",
        skills=(
            ("fine_tuning", 1.0),
            ("rlhf_post_training", 0.9),
            ("pytorch", 0.9),
            ("llm_evaluation", 0.8),
            ("distributed_training", 0.7),
        ),
    ),
    CanonicalJob(
        slug="mlops_engineer",
        display_name="MLOps & Inference Platform Engineer",
        aliases="mlops engineer inference engineer platform engineer gpu infra engineer ml platform",
        skills=(
            ("mlops", 1.0),
            ("kubernetes_gpu", 1.0),
            ("vllm_serving", 0.9),
            ("inference_optimization", 0.8),
            ("observability_monitoring", 0.7),
        ),
    ),
    CanonicalJob(
        slug="data_scientist",
        display_name="Applied Data Scientist",
        aliases="data scientist forecasting scientist quantitative analyst econometrician statistician",
        skills=(
            ("time_series", 1.0),
            ("statistical_modeling", 0.9),
            ("demand_forecasting", 0.8),
            ("econometrics", 0.8),
            ("scikit_learn", 0.7),
            ("python", 0.7),
        ),
    ),
    CanonicalJob(
        slug="data_engineer",
        display_name="Data & Analytics Engineer",
        aliases="data engineer analytics engineer bi engineer etl engineer spark engineer streaming engineer",
        skills=(
            ("data_pipelines", 1.0),
            ("sql_analytics", 1.0),
            ("spark_distributed_data", 0.9),
            ("streaming_kafka", 0.7),
            ("feature_engineering", 0.7),
            ("python", 0.7),
        ),
    ),
    CanonicalJob(
        slug="ai_security_architect",
        display_name="Enterprise AI Security & Sovereign Architect",
        aliases="ai security architect security architect ai safety lead safety architect sovereign cloud architect air-gapped architect compliance architect",
        skills=(
            ("on_prem_airgapped", 1.0),
            ("security_compliance_ai", 1.0),
            ("ai_safety_guardrails", 0.9),
            ("kubernetes_gpu", 0.7),
            ("legal_compliance", 0.7),
        ),
    ),
    CanonicalJob(
        slug="cv_multimodal_engineer",
        display_name="Computer Vision & Multimodal AI Engineer",
        aliases="computer vision engineer cv engineer document ai engineer ocr engineer multimodal engineer",
        skills=(
            ("computer_vision", 1.0),
            ("ocr_document_ai", 0.9),
            ("multimodal_llm", 0.9),
            ("pytorch", 0.8),
            ("python", 0.7),
        ),
    ),
)

CANONICAL_JOB_SLUGS: frozenset[str] = frozenset(j.slug for j in CANONICAL_JOBS)
CANONICAL_JOBS_BY_SLUG: dict[str, CanonicalJob] = {j.slug: j for j in CANONICAL_JOBS}

CANONICAL_LANGUAGES: dict[str, str] = {
    "en": "English",
    "fr": "French",
    "de": "German",
    "es": "Spanish",
    "it": "Italian",
    "ja": "Japanese",
    "zh": "Chinese",
    "pt": "Portuguese",
    "nl": "Dutch",
    "ko": "Korean",
}

CANONICAL_REGIONS: tuple[str, ...] = ("EMEA", "NA", "APAC", "LATAM")


def format_taxonomy_for_prompt() -> str:
    """Compact grouped listing of canonical skill slugs (~380 tokens)."""
    by_cat: dict[str, list[str]] = {}
    for skill in CANONICAL_SKILLS:
        by_cat.setdefault(skill.category, []).append(skill.slug)
    return "\n".join(f"- {cat}: {', '.join(slugs)}" for cat, slugs in by_cat.items())
