"""Scalable SQLite FTS5 Skill Catalog Search (`search_skills` tool for the Intake Agent).

Decouples the LLM prompt from the size of the skills taxonomy:
- Works identically with 56 skills or 50,000 skills (zero taxonomy dump in system prompt).
- Combines SQLite FTS5 BM25 matching over slug, display_name, category, and rich aliases
  with exact/prefix fallback so noisy English/French queries resolve accurately.
"""

from __future__ import annotations

import re
import sqlite3
import threading
from functools import lru_cache
from typing import Any

from backend.shared.taxonomy import CANONICAL_SKILLS

# Rich search aliases per canonical slug (simulates a real enterprise skill graph / synonym table).
SKILL_ALIASES: dict[str, str] = {
    "time_series": "forecasting temporal sequence arima sarima tft temporal fusion transformer chronos",
    "demand_forecasting": "inventory prediction supply forecasting retail sales forecast cold start",
    "statistical_modeling": "statistics bayesian regression glm probabilistic modeling",
    "econometrics": "macroeconomic panel data time series causal econometrics",
    "prophet": "facebook meta prophet seasonality forecasting",
    "pytorch": "torch deep learning neural networks gpu training",
    "scikit_learn": "sklearn tabular ml xgboost lightgbm random forest classical ml",
    "computer_vision": "cv image classification object detection segmentation yolo vit vision",
    "ocr_document_ai": "document digitization pdf parsing invoice extraction layout analysis form extraction idp",
    "nlp": "natural language processing text mining ner entity extraction sentiment",
    "recommendation_systems": "recsys collaborative filtering ranking personalization",
    "anomaly_detection": "fraud detection outlier detection intrusion detection monitoring fraude",
    "causal_inference": "uplift modeling a/b testing treatment effect propensity matching",
    "optimization_operations_research": "linear programming milp routing scheduling supply chain optimization",
    "speech_audio_ai": "voicebot asr speech to text tts audio transcription voice voxtral",
    "rag": "retrieval augmented generation knowledge base qa search grounding chunking",
    "llm_evaluation": "evals benchmark testing red teaming judge metrics evaluation llm evals",
    "prompt_engineering": "structured outputs json schema prompting system prompt few shot",
    "agentic_workflows": "agents function calling tool use multi-agent orchestration autonomous workflow",
    "fine_tuning": "sft lora qlora peft model adaptation supervised fine tuning",
    "rlhf_post_training": "post training reinforcement learning dpo ppo grpo preference alignment",
    "multimodal_llm": "vision language model vlm image text multimodal",
    "ai_safety_guardrails": "responsible ai safety alignment moderation content filtering red team guardrails",
    "code_generation_ai": "coding assistant codestral devstral software engineering ai",
    "mcp_integrations": "model context protocol mcp connectors tool server",
    "mlops": "ml platform ci/cd model registry deployment pipelines productionize",
    "inference_optimization": "quantization fp8 int4 int8 tensorrt speculative decoding latency throughput pruning",
    "vllm_serving": "vllm model serving sglang triton tgi inference engine",
    "kubernetes_gpu": "k8s kubernetes gpu cluster slurm nvidia cuda infra infrastructure",
    "distributed_training": "fsdp deepspeed megatron multi node gpu training",
    "cloud_aws": "amazon web services sagemaker bedrock eks ec2",
    "cloud_gcp": "google cloud vertex ai gke bigquery",
    "cloud_azure": "microsoft azure aks azure ml openai",
    "on_prem_airgapped": "on premise air gapped sovereign private cloud offline self hosted",
    "security_compliance_ai": "ai security ciso gdpr eu ai act soc2 iso27001 governance compliance",
    "observability_monitoring": "telemetry tracing logging drift monitoring langfuse opentelemetry",
    "python": "python3 pandas numpy scipy",
    "sql_analytics": "sql postgres sqlite dbt analytics bi",
    "data_pipelines": "etl elt airflow dagster ingestion data engineering",
    "feature_engineering": "feature store feast tabular features preprocessing",
    "spark_distributed_data": "pyspark databricks spark big data",
    "streaming_kafka": "kafka flink real time streaming event bus",
    "vector_search": "pgvector qdrant pinecone elasticsearch hybrid search embeddings",
    "backend_api": "fastapi django nodejs rest api microservices",
    "frontend_react": "react typescript vite tailwind ui web app",
    "finance_banking": "bank banking fintech trading insurance risk credit",
    "retail_supply_chain": "retail ecommerce supermarket inventory logistics supply chain",
    "healthcare_life_sciences": "pharma biotech medical hospital clinical health",
    "energy_utilities": "energy grid power oil gas renewables utilities",
    "manufacturing_iot": "factory industrial iot predictive maintenance robotics automotive",
    "public_sector_defense": "defense military government sovereign public sector aerospace",
    "telecom_media": "telco telecommunications media broadcast",
    "legal_compliance": "legal contract analysis regulatory compliance law",
    "customer_support_cx": "customer service call center support ticket chatbot voicebot cx",
    "presales_architecture": "solutions architect pre-sales scoping discovery technical sales",
    "executive_workshops": "c-level workshop executive briefing training ideation",
}

SEARCH_SKILLS_TOOL_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "search_skills",
        "description": (
            "Search the organization's canonical skill catalog (scalable to 5,000+ skills) using one or more "
            "natural-language skill/domain queries. ALWAYS call this once with a batched list of all technical "
            "and domain concepts mentioned in a genuine staffing request before finalizing extraction, so you pick "
            "exact canonical slugs in context. Do NOT call this for off-topic, analytics, or unsafe messages."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "queries": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "Batched list of skill or domain phrases to look up, e.g. "
                        "['time series analysis', 'demand forecasting', 'fraud anomaly detection', 'GRPO']."
                    ),
                },
                "top_k_per_query": {
                    "type": "integer",
                    "default": 6,
                    "description": "Maximum candidate skills returned per query (default 6).",
                },
            },
            "required": ["queries"],
        },
    },
}


class SkillCatalogIndex:
    """In-memory SQLite FTS5 index over the canonical skills catalog."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(":memory:", check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._build_index()

    def _build_index(self) -> None:
        cur = self._conn.cursor()
        cur.execute(
            """
            CREATE TABLE skills_catalog (
                slug TEXT PRIMARY KEY,
                display_name TEXT NOT NULL,
                category TEXT NOT NULL,
                aliases TEXT NOT NULL
            )
            """
        )
        cur.execute(
            """
            CREATE VIRTUAL TABLE skills_fts USING fts5(
                slug,
                display_name,
                category,
                aliases,
                tokenize='porter unicode61'
            )
            """
        )
        for sk in CANONICAL_SKILLS:
            aliases = SKILL_ALIASES.get(sk.slug, "")
            cur.execute(
                "INSERT INTO skills_catalog VALUES (?, ?, ?, ?)",
                (sk.slug, sk.display_name, sk.category, aliases),
            )
            cur.execute(
                "INSERT INTO skills_fts VALUES (?, ?, ?, ?)",
                (sk.slug.replace("_", " "), sk.display_name, sk.category, aliases),
            )
        self._conn.commit()

    def search_one(self, query: str, top_k: int = 6) -> list[dict[str, str]]:
        tokens = [t for t in re.findall(r"[a-zA-Z0-9]+", query.lower()) if len(t) >= 2]
        if not tokens:
            return []

        # Build safe FTS5 OR prefix query (porter tokenizer handles plurals/stems)
        fts_expr = " OR ".join(f'"{t}"*' for t in tokens[:8])
        with self._lock:
            cur = self._conn.cursor()
            rows = cur.execute(
                """
                SELECT c.slug, c.display_name, c.category
                FROM skills_fts f
                JOIN skills_catalog c ON c.display_name = f.display_name
                WHERE skills_fts MATCH ?
                ORDER BY bm25(skills_fts, 4.0, 3.0, 1.0, 2.0)
                LIMIT ?
                """,
                (fts_expr, top_k),
            ).fetchall()

        return [
            {"slug": r["slug"], "display_name": r["display_name"], "category": r["category"]}
            for r in rows
        ]

    def search_batch(self, queries: list[str], top_k_per_query: int = 6) -> dict[str, Any]:
        top_k = max(1, min(12, int(top_k_per_query)))
        results_by_query: dict[str, list[dict[str, str]]] = {}
        unique_candidates: dict[str, dict[str, str]] = {}

        for q in queries[:12]:
            hits = self.search_one(q, top_k=top_k)
            results_by_query[q] = hits
            for h in hits:
                unique_candidates[h["slug"]] = h

        return {
            "matches_by_query": results_by_query,
            "unique_canonical_candidates": list(unique_candidates.values()),
            "note": (
                "Select exact slugs from `unique_canonical_candidates` for primary_skill_slugs and "
                "adjacent_skill_slugs. If a specific cutting-edge technology (e.g. GRPO, FP8, speculative_decoding) "
                "has no exact canonical slug, put the technology in `emerging_skills` AND select its closest "
                "canonical neighbor(s) from the returned candidates."
            ),
        }


@lru_cache(maxsize=1)
def get_skill_index() -> SkillCatalogIndex:
    return SkillCatalogIndex()


def execute_search_skills(queries: list[str], top_k_per_query: int = 6) -> dict[str, Any]:
    return get_skill_index().search_batch(queries=queries, top_k_per_query=top_k_per_query)
