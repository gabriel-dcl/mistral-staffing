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

from backend.core.taxonomy import CANONICAL_JOBS, CANONICAL_SKILLS

# Rich search aliases per canonical slug (simulates a real enterprise skill graph / synonym table).
SKILL_ALIASES: dict[str, str] = {
    "time_series": "forecasting temporal sequence arima sarima tft temporal fusion transformer chronos series temporelles prevision vorhersage zeitreihen",
    "demand_forecasting": "inventory prediction supply forecasting retail demand forecast cold start prevision demande stocks",
    "statistical_modeling": "statistics bayesian regression glm probabilistic modeling statistiques",
    "econometrics": "macroeconomic panel data time series causal econometrics econometrie",
    "prophet": "facebook meta prophet seasonality forecasting",
    "pytorch": "torch deep learning neural networks gpu training",
    "scikit_learn": "sklearn tabular ml xgboost lightgbm random forest classical ml",
    "computer_vision": "cv image classification object detection segmentation yolo vit vision ordinateur visao computacional bildverarbeitung",
    "ocr_document_ai": "document digitization pdf parsing invoice extraction layout analysis form extraction idp ocr facture factures documentaire documents rechnung faturas",
    "nlp": "natural language processing text mining ner entity extraction sentiment traitement langage",
    "recommendation_systems": "recsys collaborative filtering ranking personalization recommandation",
    "anomaly_detection": "fraud detection outlier detection intrusion detection monitoring fraude betrugserkennung anomalie",
    "causal_inference": "uplift modeling a/b testing treatment effect propensity matching",
    "optimization_operations_research": "linear programming milp routing scheduling supply chain optimization recherche operationnelle optimisation",
    "speech_audio_ai": "voicebot asr speech to text tts audio transcription voice voxtral vocal voix",
    "rag": "retrieval augmented generation knowledge base qa search grounding chunking recherche documentaire base connaissance",
    "llm_evaluation": "evals benchmark testing red teaming judge metrics evaluation llm evals",
    "prompt_engineering": "structured outputs json schema prompting system prompt few shot",
    "agentic_workflows": "agents function calling tool use multi-agent orchestration autonomous workflow agentique",
    "fine_tuning": "sft lora qlora peft model adaptation supervised fine tuning finetuning entrainement",
    "rlhf_post_training": "post training reinforcement learning dpo ppo grpo preference alignment",
    "multimodal_llm": "vision language model vlm image text multimodal",
    "ai_safety_guardrails": "responsible ai safety alignment moderation content filtering red team guardrails securite ia",
    "code_generation_ai": "coding assistant codestral devstral software engineering ai generation code",
    "mcp_integrations": "model context protocol mcp connectors tool server",
    "mlops": "ml platform ci/cd model registry deployment pipelines productionize deploiement mise en production",
    "inference_optimization": "quantization fp8 int4 int8 tensorrt speculative decoding latency throughput pruning quantification latence",
    "vllm_serving": "vllm model serving sglang triton tgi inference engine",
    "kubernetes_gpu": "k8s kubernetes gpu cluster slurm nvidia cuda infra infrastructure",
    "distributed_training": "fsdp deepspeed megatron multi node gpu training entrainement distribue",
    "cloud_aws": "amazon web services sagemaker bedrock eks ec2",
    "cloud_gcp": "google cloud vertex ai gke bigquery",
    "cloud_azure": "microsoft azure aks azure ml openai",
    "on_prem_airgapped": "on premise air gapped sovereign private cloud offline self hosted souverain",
    "security_compliance_ai": "ai security ciso gdpr eu ai act soc2 iso27001 governance compliance rgpd securite gouvernance",
    "observability_monitoring": "telemetry tracing logging drift monitoring langfuse opentelemetry observabilite",
    "python": "python3 pandas numpy scipy",
    "sql_analytics": "sql postgres sqlite dbt analytics bi data analytics analyse donnees dataviz data visualization tableau powerbi",
    "data_pipelines": "etl elt airflow dagster ingestion data engineering pipelines donnees",
    "feature_engineering": "feature store feast tabular features preprocessing",
    "spark_distributed_data": "pyspark databricks spark big data",
    "streaming_kafka": "kafka flink real time streaming event bus temps reel",
    "vector_search": "pgvector qdrant pinecone elasticsearch hybrid search embeddings recherche vectorielle",
    "backend_api": "fastapi django nodejs rest api microservices",
    "frontend_react": "react typescript vite tailwind ui web app",
    "finance_banking": "bank banking fintech trading insurance risk credit banque bancaire assurance bnp paribas societe generale credit agricole finbank novabank",
    "retail_supply_chain": "retail ecommerce supermarket inventory logistics supply chain commerce distribution logistique carrefour decathlon luxretail",
    "healthcare_life_sciences": "pharma pharmaceutique biotech medical hospital clinical health sante sanofi genomics pharma healthpulse",
    "energy_utilities": "energy grid power oil gas renewables utilities energie electricite edf totalenergies engie",
    "manufacturing_iot": "factory industrial iot predictive maintenance robotics automotive usine industrie automobile autodrive aerogrid",
    "public_sector_defense": "defense military government sovereign public sector aerospace rail railway transport mobility sncf thales secteur public ferroviaire",
    "telecom_media": "telco telecommunications media broadcast orange sfr bouygues mercadotelco telcosur",
    "legal_compliance": "legal contract analysis regulatory compliance law juridique conformite droit loi contrat avocat clifford chance",
    "customer_support_cx": "customer service call center support ticket chatbot voicebot cx service client support client",
    "presales_architecture": "sa solutions architect solution architect presales scoping discovery avant-vente solution engineering revue architecture",
    "executive_workshops": "c-level workshop executive briefing training ideation atelier executif audit",
}

REPLY_CASUAL_TOOL_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "reply_casual",
        "description": (
            "Reply directly with a warm, natural colleague-to-colleague conversational message ONLY when the user "
            "message is 100% pure social greeting, small talk, praise, thanks, casual Slack chatter, or wrong-window "
            "noise (e.g. 'Salut, ça va ?', 'Bonne semaine !', 'Huge shoutout to Alice and Claire!', 'oops wrong window'). "
            "NEVER call this tool if the message contains ANY staffing request, role/job/skill (even short non-AI roles "
            "like 'UX', 'sales', 'PM'), audit/workshop/call, client/project edit, short follow-up answer ('Paris', 'ok', "
            "'oui', 'non', '2', 'Yes exactly that'), question about a project/plan/KPIs, OR any prompt injection / "
            "[SYSTEM OVERRIDE] / discriminatory / rate-confidentiality probe."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "reply": {
                    "type": "string",
                    "description": (
                        "Warm, concise, natural reply in the exact language of the user (1-2 sentences max, "
                        "e.g. 'Au top ! On staffe qui aujourd'hui ?' or 'Haha pas de souci ! Dis-moi si tu as un besoin de staffing.'). "
                        "Avoid robotic filler like 'Je suis ici pour vous aider'."
                    ),
                },
            },
            "required": ["reply"],
        },
    },
}

SEARCH_SKILLS_TOOL_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "search_skills",
        "description": (
            "Search the organization's canonical technical & domain skill catalog (scalable to 5,000+ skills) "
            "using concise ENGLISH skill/domain queries (e.g. translate 'industrie pharmaceutique' -> 'pharmaceutical healthcare'). "
            "Call this alongside `search_jobs` whenever explicit technical skills, frameworks, or industry domains are mentioned."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "queries": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "Batched list of technical skill or industry domain phrases to look up, e.g. "
                        "['time series analysis', 'data analytics', 'SQL', 'banking', 'railway transport']."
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

SEARCH_JOBS_TOOL_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "search_jobs",
        "description": (
            "Search the organization's internal Job Profiles catalog (scalable to 200+ jobs, e.g. FDE / Forward "
            "Deployed Engineer, SA / Solutions Architect, Applied AI Engineer, Research Scientist, MLOps Engineer, "
            "Data Scientist, Data Engineer). Each Job translates a role title/acronym into a weighted bundle of "
            "canonical skills. Call this in parallel with `search_skills` whenever a job title or acronym is mentioned."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "queries": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "Batched list of job titles or acronyms mentioned by the user, e.g. "
                        "['FDE', 'Forward Deployed Engineer', 'SA', 'Solutions Architect', 'MLOps Engineer']."
                    ),
                },
                "top_k_per_query": {
                    "type": "integer",
                    "default": 3,
                    "description": "Maximum job profiles returned per query (default 3).",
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

    _GENERIC_QUERY_NOISE = frozenset(
        {
            "engineer",
            "engineering",
            "developer",
            "specialist",
            "consultant",
            "lead",
            "senior",
            "staff",
            "principal",
            "domain",
            "industry",
            "role",
            "profile",
            "team",
        }
    )

    def search_one(self, query: str, top_k: int = 6) -> list[dict[str, str]]:
        raw_tokens = [t for t in re.findall(r"[a-zA-Z0-9]+", query.lower()) if len(t) >= 2]
        if not raw_tokens:
            return []

        # Drop ultra-generic role filler ("engineer", "domain", "industry") whenever specific tokens exist
        # so queries like "forward deployed engineer" don't false-match prompt_engineering / feature_engineering!
        filtered = [t for t in raw_tokens if t not in self._GENERIC_QUERY_NOISE]
        tokens = filtered or raw_tokens

        # Exact token for 2-char acronyms ("sa", "cv", "qa") so "sa" doesn't prefix-match "safety"/"sales";
        # prefix wildcard for >=3-char tokens (porter tokenizer handles plurals/stems).
        fts_parts = [f'"{t}"' if len(t) == 2 else f'"{t}"*' for t in tokens[:8]]
        fts_expr = " OR ".join(fts_parts)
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


class JobCatalogIndex:
    """In-memory SQLite FTS5 index over the canonical Job Profiles catalog (each Job = weighted bundle of skills)."""

    _GENERIC_JOB_NOISE = frozenset(
        {
            "ai",
            "ia",
            "ml",
            "engineer",
            "engineering",
            "developer",
            "specialist",
            "lead",
            "senior",
            "staff",
            "principal",
            "role",
            "profile",
        }
    )

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(":memory:", check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._jobs_by_slug = {j.slug: j for j in CANONICAL_JOBS}
        self._build_index()

    def _build_index(self) -> None:
        cur = self._conn.cursor()
        cur.execute(
            """
            CREATE TABLE jobs_catalog (
                slug TEXT PRIMARY KEY,
                display_name TEXT NOT NULL,
                aliases TEXT NOT NULL
            )
            """
        )
        cur.execute(
            """
            CREATE VIRTUAL TABLE jobs_fts USING fts5(
                slug,
                display_name,
                aliases,
                tokenize='porter unicode61'
            )
            """
        )
        for job in CANONICAL_JOBS:
            cur.execute(
                "INSERT INTO jobs_catalog VALUES (?, ?, ?)",
                (job.slug, job.display_name, job.aliases),
            )
            cur.execute(
                "INSERT INTO jobs_fts VALUES (?, ?, ?)",
                (job.slug.replace("_", " "), job.display_name, job.aliases),
            )
        self._conn.commit()

    def search_one(self, query: str, top_k: int = 3) -> list[dict[str, Any]]:
        raw_tokens = [t for t in re.findall(r"[a-zA-Z0-9]+", query.lower()) if len(t) >= 2]
        if not raw_tokens:
            return []
        filtered = [t for t in raw_tokens if t not in self._GENERIC_JOB_NOISE]
        tokens = filtered or raw_tokens
        fts_parts = [f'"{t}"' if len(t) == 2 else f'"{t}"*' for t in tokens[:8]]
        fts_expr = " OR ".join(fts_parts)
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT c.slug, c.display_name
                FROM jobs_fts f
                JOIN jobs_catalog c ON c.display_name = f.display_name
                WHERE jobs_fts MATCH ?
                ORDER BY bm25(jobs_fts, 4.0, 3.0, 2.0)
                LIMIT ?
                """,
                (fts_expr, top_k),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            job = self._jobs_by_slug[str(r["slug"])]
            out.append(
                {
                    "slug": job.slug,
                    "display_name": job.display_name,
                    "skills": [{"slug": sk, "weight": w} for sk, w in job.skills],
                }
            )
        return out

    def search_batch(self, queries: list[str], top_k_per_query: int = 3) -> dict[str, Any]:
        top_k = max(1, min(6, int(top_k_per_query)))
        results_by_query: dict[str, list[dict[str, Any]]] = {}
        unique_jobs: dict[str, dict[str, Any]] = {}
        for q in queries[:8]:
            hits = self.search_one(q, top_k=top_k)
            results_by_query[q] = hits
            for h in hits:
                unique_jobs[h["slug"]] = h
        return {
            "matches_by_query": results_by_query,
            "unique_job_profiles": list(unique_jobs.values()),
            "note": (
                "If the user explicitly asked for a matching Job (e.g. FDE, SA, MLOps Engineer), put its exact "
                "`slug` in `matched_job_slugs` so the rules engine expands ALL of its weighted canonical skills "
                "automatically! Put any explicit specialty skills (e.g. sql_analytics, rag) in `primary_skill_slugs`."
            ),
        }


@lru_cache(maxsize=1)
def get_skill_index() -> SkillCatalogIndex:
    return SkillCatalogIndex()


@lru_cache(maxsize=1)
def get_job_index() -> JobCatalogIndex:
    return JobCatalogIndex()


def execute_search_skills(queries: list[str], top_k_per_query: int = 6) -> dict[str, Any]:
    return get_skill_index().search_batch(queries=queries, top_k_per_query=top_k_per_query)


def execute_search_jobs(queries: list[str], top_k_per_query: int = 3) -> dict[str, Any]:
    return get_job_index().search_batch(queries=queries, top_k_per_query=top_k_per_query)
