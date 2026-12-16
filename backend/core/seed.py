"""Deterministic 420-profile Applied AI workforce seed for Mistral Staffing.

Seeds:
- All 56 canonical skills + ISO-639-1 languages
- 5 Golden Trace personas (Alice Martin, Bruno Rossi, Claire Chen, David Kim, Elena Vance)
- 415 realistic Applied AI specialists across EMEA, NA, APAC, and LATAM (420 total) + FTS5 index
- Realistic ongoing customer contracts (~42 active projects), PTO blocks, and demo scenario presets:
  - `golden_1b` (default): Alice booked on Client Alpha until Mar 13 (0.75 FTE in Feb -> 0.25 free for scoping),
    Bruno free Mar 1-31 (PTO Apr 1-10, Client Beta Apr 13+), Claire booked until Mar 13 (free from Mar 16 for 1D upgrade),
    David Kim free Mar-Apr (NA NYC, 4h EMEA overlap), Elena Vance free Mar-Apr (EMEA Paris).
  - `golden_1a`: Nominal happy path — Alice & Claire both 100% free Mar 1 - Apr 30.
  - `golden_2b`: Same as `golden_1b` with Client Alpha marked `exclusive_focus=1` (war-room blocks Alice for 1h workshops).
"""

from __future__ import annotations

import calendar
import datetime as dt
import json
import math
import random
import re
import sqlite3
from typing import Any

from backend.core.db import connect, init_schema
from backend.core.taxonomy import CANONICAL_JOBS, CANONICAL_LANGUAGES, CANONICAL_SKILLS

_FIRST_NAMES = [
    "Lucas", "Emma", "Hugo", "Chloé", "Noah", "Liam", "Sofia", "Mateo", "Hannah", "Felix",
    "Maya", "Ethan", "Zoe", "Aria", "Leo", "Nadia", "Kenji", "Yuki", "Priya", "Arjun",
    "Camille", "Antoine", "Lina", "Oliver", "Amelia", "Jonas", "Clara", "Diego", "Isabela", "Rafael",
    "Sora", "Haruto", "Aisha", "Omar", "freya", "Sven", "Marco", "Giulia", "Paula", "Victor",
    "Nora", "Daniel", "Sarah", "Adam", "Tessa", "Samir", "Ines", "Gabriel", "Mila", "Julian",
]

_LAST_NAMES = [
    "Bernard", "Dubois", "Laurent", "Lefevre", "Morel", "Fournier", "Mercier", "Blanc", "Garnier", "Chevalier",
    "Smith", "Johnson", "Williams", "Brown", "Miller", "Wilson", "Taylor", "Anderson", "Thomas", "Moore",
    "Schmidt", "Weber", "Meyer", "Wagner", "Becker", "Hoffmann", "Bianchi", "Romano", "Conti", "Ferrari",
    "Garcia", "Rodriguez", "Martinez", "Lopez", "Gonzalez", "Silva", "Santos", "Oliveira", "Pereira", "Costa",
    "Tanaka", "Sato", "Suzuki", "Takahashi", "Watanabe", "Patel", "Sharma", "Nair", "Kapoor", "Benali",
]

_REGION_CITIES: dict[str, list[tuple[str, float, list[tuple[str, str]]]]] = {
    "EMEA": [
        ("Paris", 1.0, [("en", "fluent"), ("fr", "native")]),
        ("London", 0.0, [("en", "native")]),
        ("Berlin", 1.0, [("en", "fluent"), ("de", "native")]),
        ("Munich", 1.0, [("en", "fluent"), ("de", "native")]),
        ("Milan", 1.0, [("en", "fluent"), ("it", "native")]),
        ("Amsterdam", 1.0, [("en", "fluent")]),
        ("Madrid", 1.0, [("en", "fluent"), ("es", "native")]),
        ("Zurich", 1.0, [("en", "fluent"), ("de", "fluent"), ("fr", "conversational")]),
    ],
    "NA": [
        ("New York", -5.0, [("en", "native")]),
        ("San Francisco", -8.0, [("en", "native")]),
        ("Boston", -5.0, [("en", "native")]),
        ("Toronto", -5.0, [("en", "native"), ("fr", "conversational")]),
        ("Austin", -6.0, [("en", "native")]),
    ],
    "APAC": [
        ("Tokyo", 9.0, [("ja", "native"), ("en", "fluent")]),
        ("Singapore", 8.0, [("en", "fluent"), ("zh", "conversational")]),
        ("Sydney", 11.0, [("en", "native")]),
        ("Bengaluru", 5.5, [("en", "fluent")]),
    ],
    "LATAM": [
        ("São Paulo", -3.0, [("pt", "native"), ("en", "fluent")]),
        ("Mexico City", -6.0, [("es", "native"), ("en", "fluent")]),
        ("Buenos Aires", -3.0, [("es", "native"), ("en", "fluent")]),
    ],
}

_ARCHETYPES: list[dict[str, Any]] = [
    {
        "title": "Applied AI Engineer — LLM & RAG",
        "skills": ["rag", "prompt_engineering", "llm_evaluation", "python", "vector_search", "agentic_workflows"],
        "bio": "Builds production Retrieval-Augmented Generation pipelines, agentic tool-use workflows, and rigorous LLM evaluation harnesses.",
    },
    {
        "title": "Post-Training & Fine-Tuning Scientist",
        "skills": ["fine_tuning", "rlhf_post_training", "pytorch", "llm_evaluation", "distributed_training", "python"],
        "bio": "Specializes in SFT, LoRA, DPO, RLHF post-training, preference optimization, and synthetic data curation on GPU clusters.",
    },
    {
        "title": "MLOps & Inference Platform Engineer",
        "skills": ["mlops", "vllm_serving", "inference_optimization", "kubernetes_gpu", "cloud_aws", "observability_monitoring"],
        "bio": "Productionizes low-latency LLM serving with vLLM, quantization, Kubernetes GPU autoscaling, and observability.",
    },
    {
        "title": "Applied Data Scientist — Forecasting & Risk",
        "skills": ["time_series", "demand_forecasting", "statistical_modeling", "econometrics", "prophet", "python"],
        "bio": "Delivers large-scale time series demand forecasting, inventory optimization, econometrics, and anomaly detection systems.",
    },
    {
        "title": "Computer Vision & Document AI Engineer",
        "skills": ["computer_vision", "ocr_document_ai", "multimodal_llm", "pytorch", "python", "data_pipelines"],
        "bio": "Builds multimodal OCR, invoice/contract extraction pipelines, visual inspection models, and edge CV deployments.",
    },
    {
        "title": "Enterprise AI Security & Air-Gapped Architect",
        "skills": ["on_prem_airgapped", "security_compliance_ai", "ai_safety_guardrails", "kubernetes_gpu", "cloud_azure", "legal_compliance"],
        "bio": "Designs sovereign, air-gapped on-premise AI deployments with strict enterprise guardrails, red-teaming, and regulatory compliance.",
    },
    {
        "title": "Forward Deployed Engineer (FDE) — Data & Analytics",
        "skills": ["data_pipelines", "sql_analytics", "spark_distributed_data", "feature_engineering", "python", "backend_api", "presales_architecture"],
        "bio": "Forward Deployed Engineer (FDE) embedded with enterprise clients to build SQL analytics, Spark distributed ETL, Kafka streaming, and real-time feature pipelines.",
    },
    {
        "title": "Forward Deployed Engineer (FDE) & AI Solutions Architect",
        "skills": ["presales_architecture", "executive_workshops", "rag", "agentic_workflows", "backend_api", "frontend_react", "python"],
        "bio": "Forward Deployed Engineer (FDE) and Solutions Architect (SA) leading C-level AI workshops, presales technical scoping, MCP integrations, and rapid client-site AI deployments.",
    },
]

_DOMAINS = [
    "finance_banking",
    "retail_supply_chain",
    "healthcare_life_sciences",
    "energy_utilities",
    "manufacturing_iot",
    "public_sector_defense",
    "telecom_media",
    "customer_support_cx",
]

_EXISTING_CLIENTS = [
    ("GlobalBank", "EMEA", 640000),
    ("AeroLogistics", "EMEA", 520000),
    ("MedTech Europe", "EMEA", 480000),
    ("SolarGrid", "EMEA", 390000),
    ("RetailPeak", "EMEA", 450000),
    ("NordicInsure", "EMEA", 410000),
    ("EuroTelco", "EMEA", 580000),
    ("AutoDrive GmbH", "EMEA", 720000),
    ("SwissRe Labs", "EMEA", 510000),
    ("BioCore Pharma", "EMEA", 460000),
    ("Apex Financial", "NA", 850000),
    ("CloudScale Inc", "NA", 690000),
    ("OmniHealth US", "NA", 610000),
    ("NorthStar Retail", "NA", 540000),
    ("Vanguard Energy", "NA", 490000),
    ("MetroTransit NA", "NA", 420000),
    ("PacificBank", "APAC", 580000),
    ("Sakura Logistics", "APAC", 470000),
    ("SG FinCloud", "APAC", 510000),
    ("AussieGrid", "APAC", 380000),
    ("AndesPay", "LATAM", 340000),
    ("BrasilRetail", "LATAM", 390000),
]


def _seed_taxonomies(conn: sqlite3.Connection) -> None:
    conn.executemany(
        "INSERT OR IGNORE INTO skills (id, slug, display_name, category, is_canonical) VALUES (?, ?, ?, ?, 1)",
        [(f"sk_{s.slug}", s.slug, s.display_name, s.category) for s in CANONICAL_SKILLS],
    )
    conn.executemany(
        "INSERT OR IGNORE INTO jobs (id, slug, display_name, aliases) VALUES (?, ?, ?, ?)",
        [(f"job_{j.slug}", j.slug, j.display_name, j.aliases) for j in CANONICAL_JOBS],
    )
    job_skill_rows = [
        (f"job_{j.slug}", f"sk_{sk_slug}", weight)
        for j in CANONICAL_JOBS
        for sk_slug, weight in j.skills
    ]
    conn.executemany(
        "INSERT OR IGNORE INTO job_skills (job_id, skill_id, weight) VALUES (?, ?, ?)",
        job_skill_rows,
    )
    conn.executemany(
        "INSERT OR IGNORE INTO languages (code, display_name) VALUES (?, ?)",
        list(CANONICAL_LANGUAGES.items()),
    )


def _insert_person(
    conn: sqlite3.Connection,
    *,
    person_id: str,
    full_name: str,
    email: str,
    role_title: str,
    seniority: str,
    region: str,
    city: str,
    tz_offset: float,
    bio: str,
    open_to_adhoc: int,
    skills: dict[str, int],
    languages: list[tuple[str, str]],
) -> None:
    conn.execute(
        """
        INSERT INTO people (
            id, external_hris_id, full_name, email, role_title, seniority,
            region, city, timezone_offset_utc, bio_experience, open_to_adhoc
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            person_id,
            f"HRIS-{person_id}",
            full_name,
            email,
            role_title,
            seniority,
            region,
            city,
            tz_offset,
            bio,
            open_to_adhoc,
        ),
    )
    conn.execute(
        "INSERT INTO people_fts (person_id, role_title, bio_experience) VALUES (?, ?, ?)",
        (person_id, role_title, bio),
    )
    for slug, prof in skills.items():
        conn.execute(
            "INSERT OR IGNORE INTO person_skills (person_id, skill_id, proficiency) VALUES (?, ?, ?)",
            (person_id, f"sk_{slug}", prof),
        )
    for code, level in languages:
        conn.execute(
            "INSERT OR IGNORE INTO person_languages (person_id, language_code, level) VALUES (?, ?, ?)",
            (person_id, code, level),
        )


def _seed_golden_personas(conn: sqlite3.Connection, scenario: str) -> None:
    # 5 Golden Trace Personas from docs/fake-cases.md
    _insert_person(
        conn,
        person_id="P-ALICE",
        full_name="Alice Martin",
        email="alice.martin@mistral-staffing.ai",
        role_title="Senior Applied AI Engineer",
        seniority="senior",
        region="EMEA",
        city="Paris",
        tz_offset=1.0,
        bio="Lead Applied AI specialist in Time Series forecasting, Prophet, Temporal Fusion Transformer, RAG architectures, and C-level executive workshops in retail and banking.",
        open_to_adhoc=1,
        skills={
            "time_series": 5,
            "demand_forecasting": 5,
            "prophet": 5,
            "statistical_modeling": 4,
            "rag": 5,
            "executive_workshops": 5,
            "presales_architecture": 5,
            "python": 5,
            "finance_banking": 4,
            "retail_supply_chain": 5,
        },
        languages=[("en", "fluent"), ("fr", "native")],
    )
    _insert_person(
        conn,
        person_id="P-BRUNO",
        full_name="Bruno Rossi",
        email="bruno.rossi@mistral-staffing.ai",
        role_title="Staff ML Engineer",
        seniority="staff",
        region="EMEA",
        city="Milan",
        tz_offset=1.0,
        bio="Staff ML Engineer focused on Demand Forecasting, ARIMA, Time Series pipelines, Python production systems, MLOps, and supply chain forecasting.",
        open_to_adhoc=1,
        skills={
            "time_series": 5,
            "demand_forecasting": 5,
            "statistical_modeling": 4,
            "mlops": 4,
            "python": 5,
            "data_pipelines": 4,
            "retail_supply_chain": 4,
            "executive_workshops": 4,
        },
        languages=[("en", "fluent"), ("it", "native")],
    )
    _insert_person(
        conn,
        person_id="P-CLAIRE",
        full_name="Claire Chen",
        email="claire.chen@mistral-staffing.ai",
        role_title="Senior Data Scientist",
        seniority="senior",
        region="EMEA",
        city="London",
        tz_offset=0.0,
        bio="Senior Data Scientist specializing in Statistical Modeling, Econometrics, Forecasting, PyTorch deep time series, and banking risk modeling.",
        open_to_adhoc=0,
        skills={
            "statistical_modeling": 5,
            "econometrics": 5,
            "demand_forecasting": 5,
            "time_series": 4,
            "pytorch": 4,
            "python": 5,
            "finance_banking": 5,
        },
        languages=[("en", "native"), ("fr", "conversational")],
    )
    _insert_person(
        conn,
        person_id="P-DAVID",
        full_name="David Kim",
        email="david.kim@mistral-staffing.ai",
        role_title="Principal Time Series Architect",
        seniority="principal",
        region="NA",
        city="New York",
        tz_offset=-5.0,
        bio="Principal Applied Scientist for large-scale Time Series forecasting, DeepAR, multi-horizon demand planning, and cross-regional EMEA/NA remote engagements.",
        open_to_adhoc=1,
        skills={
            "time_series": 5,
            "demand_forecasting": 5,
            "statistical_modeling": 5,
            "pytorch": 5,
            "python": 5,
            "mlops": 4,
            "retail_supply_chain": 5,
        },
        languages=[("en", "native")],
    )
    _insert_person(
        conn,
        person_id="P-ELENA",
        full_name="Elena Vance",
        email="elena.vance@mistral-staffing.ai",
        role_title="Mid ML Engineer",
        seniority="mid",
        region="EMEA",
        city="Paris",
        tz_offset=1.0,
        bio="ML Engineer delivering production Python Data Pipelines, Feature Engineering, MLOps, anomaly detection, and time series feature stores.",
        open_to_adhoc=1,
        skills={
            "python": 5,
            "data_pipelines": 5,
            "feature_engineering": 5,
            "mlops": 5,
            "anomaly_detection": 4,
            "time_series": 3,
            "demand_forecasting": 3,
            "finance_banking": 4,
        },
        languages=[("en", "fluent"), ("fr", "native")],
    )

    # Golden baseline projects & commitments for Alice, Bruno, Claire
    alpha_exclusive = 1 if scenario == "golden_2b" else 0
    conn.execute(
        """
        INSERT INTO projects (
            id, external_crm_id, customer_name, title, account_lead_name,
            commercial_stage, contract_value_usd, contract_start_date, contract_end_date, exclusive_focus
        ) VALUES
        ('PRJ-ALPHA', 'CRM-ALPHA', 'Client Alpha', 'Enterprise Forecasting Core', 'Sophie Laurent',
         'active', 420000, '2026-02-01', '2026-03-13', ?),
        ('PRJ-BETA', 'CRM-BETA', 'Client Beta', 'Supply Chain MLOps', 'Marc Moreau',
         'signed', 380000, '2026-04-13', '2026-06-30', 0),
        ('PRJ-GAMMA', 'CRM-GAMMA', 'Client Gamma', 'Econometrics Risk Engine', 'Julie Perrin',
         'active', 310000, '2026-02-01', '2026-03-13', 0)
        """,
        (alpha_exclusive,),
    )
    conn.execute(
        """
        INSERT INTO staffing_requests (
            id, project_id, kind, commercial_scope, status, headcount_needed, fte_per_slot,
            start_date, end_date, region, work_mode, skills_summary, exclusive_focus,
            created_at, ready_at, first_proposed_at, confirmed_at
        ) VALUES
        ('REQ-ALPHA-FEB', 'PRJ-ALPHA', 'delivery', 'customer_contract', 'confirmed', 1, 0.75,
         '2026-02-01', '2026-02-28', 'EMEA', 'remote_ok', 'time_series, demand_forecasting', ?,
         '2026-01-15 09:00:00', '2026-01-15 12:00:00', '2026-01-16 10:00:00', '2026-01-17 14:00:00'),
        ('REQ-ALPHA-MAR', 'PRJ-ALPHA', 'delivery', 'customer_contract', 'confirmed', 1, 1.0,
         '2026-03-01', '2026-03-13', 'EMEA', 'remote_ok', 'time_series, demand_forecasting', ?,
         '2026-01-15 09:00:00', '2026-01-15 12:00:00', '2026-01-16 10:00:00', '2026-01-17 14:00:00'),
        ('REQ-BETA', 'PRJ-BETA', 'delivery', 'customer_contract', 'confirmed', 1, 1.0,
         '2026-04-13', '2026-06-30', 'EMEA', 'remote_ok', 'time_series, mlops', 0,
         '2026-02-01 09:00:00', '2026-02-01 11:00:00', '2026-02-02 10:00:00', '2026-02-03 16:00:00'),
        ('REQ-GAMMA', 'PRJ-GAMMA', 'delivery', 'customer_contract', 'confirmed', 1, 1.0,
         '2026-02-01', '2026-03-13', 'EMEA', 'remote_ok', 'econometrics, statistical_modeling', 0,
         '2026-01-20 09:00:00', '2026-01-20 11:00:00', '2026-01-21 10:00:00', '2026-01-22 15:00:00')
        """,
        (alpha_exclusive, alpha_exclusive),
    )

    # Alice Feb 0.75 FTE (leaves 0.25 FTE free for Customer X scoping!)
    conn.execute(
        """
        INSERT INTO allocations (
            id, request_id, slot_index, person_id, start_date, end_date,
            allocated_fte, role_in_slot, status, staff_approval_status
        ) VALUES ('ALLOC-ALICE-FEB', 'REQ-ALPHA-FEB', 1, 'P-ALICE', '2026-02-01', '2026-02-28', 0.75, 'primary', 'confirmed', 'approved')
        """
    )

    # In golden_1b & golden_2b: Alice booked on Client Alpha Mar 1-13, Claire booked on Client Gamma Mar 1-13
    if scenario != "golden_1a":
        conn.execute(
            """
            INSERT INTO allocations (
                id, request_id, slot_index, person_id, start_date, end_date,
                allocated_fte, role_in_slot, status, staff_approval_status
            ) VALUES
            ('ALLOC-ALICE-MAR', 'REQ-ALPHA-MAR', 1, 'P-ALICE', '2026-03-01', '2026-03-13', 1.0, 'primary', 'confirmed', 'approved'),
            ('ALLOC-CLAIRE-GAMMA', 'REQ-GAMMA', 1, 'P-CLAIRE', '2026-02-01', '2026-03-13', 1.0, 'primary', 'confirmed', 'approved')
            """
        )

    # Bruno: PTO Apr 1-10, booked on Client Beta starting Apr 13 (100% free Mar 1-31!)
    conn.execute(
        """
        INSERT INTO time_off (id, person_id, start_date, end_date, fte_unavailable, reason)
        VALUES ('PTO-BRUNO-APR', 'P-BRUNO', '2026-04-01', '2026-04-10', 1.0, 'pto')
        """
    )
    conn.execute(
        """
        INSERT INTO allocations (
            id, request_id, slot_index, person_id, start_date, end_date,
            allocated_fte, role_in_slot, status, staff_approval_status
        ) VALUES ('ALLOC-BRUNO-BETA', 'REQ-BETA', 1, 'P-BRUNO', '2026-04-13', '2026-06-30', 1.0, 'primary', 'confirmed', 'approved')
        """
    )


def _seed_415_workforce(conn: sqlite3.Connection, scenario: str) -> None:
    rng = random.Random(42)
    region_counts = [("EMEA", 185), ("NA", 125), ("APAC", 65), ("LATAM", 40)]
    seniorities = ["mid", "senior", "staff", "principal"]
    seniority_weights = [0.32, 0.42, 0.18, 0.08]

    person_ids_by_region: dict[str, list[tuple[str, str, set[str]]]] = {r: [] for r, _ in region_counts}
    seq = 6
    used_emails: set[str] = {
        "alice.martin@mistral-staffing.ai",
        "bruno.rossi@mistral-staffing.ai",
        "claire.chen@mistral-staffing.ai",
        "david.kim@mistral-staffing.ai",
        "elena.vance@mistral-staffing.ai",
    }

    for region, count in region_counts:
        cities = _REGION_CITIES[region]
        for i in range(count):
            pid = f"P-{seq:04d}"
            seq += 1
            fn = _FIRST_NAMES[rng.randrange(len(_FIRST_NAMES))].capitalize()
            ln = _LAST_NAMES[rng.randrange(len(_LAST_NAMES))]
            full_name = f"{fn} {ln}"
            base_email = f"{fn.lower()}.{ln.lower()}.{seq}@mistral-staffing.ai"
            while base_email in used_emails:
                seq += 1
                base_email = f"{fn.lower()}.{ln.lower()}.{seq}@mistral-staffing.ai"
            used_emails.add(base_email)

            # Break city x archetype modular lockstep (gcd(8,8)=8 in EMEA, gcd(6,8)=2 in NA)
            # so every EMEA/NA hub (Paris, London, Berlin, NYC...) gets all 8 Mistral archetypes evenly,
            # while preserving APAC Tokyo Time Series booking counts (308 / 286.41 FTE) bit-for-bit!
            city_idx = (
                (i + (i // len(_ARCHETYPES))) % len(cities)
                if region in ("EMEA", "NA") and math.gcd(len(cities), len(_ARCHETYPES)) > 1
                else i % len(cities)
            )
            city, tz, langs = cities[city_idx]
            sen = rng.choices(seniorities, weights=seniority_weights, k=1)[0]
            arch = _ARCHETYPES[i % len(_ARCHETYPES)]
            domain_skill = _DOMAINS[(i + seq) % len(_DOMAINS)]

            skills: dict[str, int] = {}
            base_prof = {"mid": 3, "senior": 4, "staff": 4, "principal": 5}[sen]
            for idx_s, sk in enumerate(arch["skills"]):
                prof = max(2, min(5, base_prof + (1 if idx_s == 0 and sen != "mid" else 0) - (1 if idx_s >= 4 else 0)))
                skills[sk] = prof
            skills[domain_skill] = max(3, base_prof - 1)

            bio = f"{sen.title()} {arch['title']} based in {city} ({region}). {arch['bio']} Domain experience: {domain_skill.replace('_', ' ')}."
            open_to_adhoc = 1 if rng.random() < 0.78 else 0

            _insert_person(
                conn,
                person_id=pid,
                full_name=full_name,
                email=base_email,
                role_title=f"{sen.title()} {arch['title'].split(' — ')[0]}",
                seniority=sen,
                region=region,
                city=city,
                tz_offset=tz,
                bio=bio,
                open_to_adhoc=open_to_adhoc,
                skills=skills,
                languages=langs,
            )
            person_ids_by_region[region].append((pid, city, set(skills.keys())))

    # Seed realistic ongoing customer engagements across all 4 regions (~78% utilization)
    # Importantly: book ALL non-persona EMEA Time Series specialists & Tokyo Japanese TS specialists
    # across Mar 1 - Apr 30 so Golden Traces 1A/1B/1C/1D/1E/1F-Pénurie behave deterministically!
    proj_seq = 1
    alloc_seq = 1
    for client_name, reg, val in _EXISTING_CLIENTS:
        prj_id = f"PRJ-SEED-{proj_seq:02d}"
        req_id = f"REQ-SEED-{proj_seq:02d}"
        proj_seq += 1
        conn.execute(
            """
            INSERT INTO projects (
                id, external_crm_id, customer_name, title, account_lead_name,
                commercial_stage, contract_value_usd, contract_start_date, contract_end_date, exclusive_focus
            ) VALUES (?, ?, ?, ?, ?, 'active', ?, '2026-02-01', '2026-05-31', 0)
            """,
            (prj_id, f"CRM-S{proj_seq:03d}", client_name, f"{client_name} Applied AI Program", "Account Team", val),
        )
        conn.execute(
            """
            INSERT INTO staffing_requests (
                id, project_id, kind, commercial_scope, status, headcount_needed, fte_per_slot,
                start_date, end_date, region, work_mode, skills_summary,
                created_at, ready_at, first_proposed_at, confirmed_at
            ) VALUES (?, ?, 'delivery', 'customer_contract', 'confirmed', 6, 1.0,
                      '2026-02-01', '2026-05-31', ?, 'remote_ok', 'rag, mlops, time_series',
                      '2026-01-10 09:00:00', '2026-01-10 11:00:00', '2026-01-11 09:00:00', '2026-01-12 14:00:00')
            """,
            (req_id, prj_id, reg),
        )

    # Assign bookings deterministically
    req_ids_by_region: dict[str, list[str]] = {"EMEA": [], "NA": [], "APAC": [], "LATAM": []}
    for idx_c, (_, reg, _) in enumerate(_EXISTING_CLIENTS, start=1):
        req_ids_by_region[reg].append(f"REQ-SEED-{idx_c:02d}")

    for region, members in person_ids_by_region.items():
        rlist = req_ids_by_region[region]
        for idx_m, (pid, city, skill_set) in enumerate(members):
            must_book_ts = (
                ("time_series" in skill_set or "demand_forecasting" in skill_set or "econometrics" in skill_set)
                and (region == "EMEA" or (region == "APAC" and city == "Tokyo"))
            )
            # In golden_1b/1a/2b, keep ~78% of general pool booked, and 100% of synthetic EMEA TS & Tokyo TS booked
            # so Alice/Bruno/Claire/David/Elena are the crisp showcase Time Series profiles!
            if must_book_ts or rng.random() < 0.76:
                target_req = rlist[idx_m % len(rlist)]
                fte = 1.0 if (must_book_ts or rng.random() < 0.85) else 0.5
                conn.execute(
                    """
                    INSERT INTO allocations (
                        id, request_id, slot_index, person_id, start_date, end_date,
                        allocated_fte, role_in_slot, status, staff_approval_status
                    ) VALUES (?, ?, ?, ?, '2026-02-01', '2026-05-31', ?, 'primary', 'confirmed', 'approved')
                    """,
                    (f"ALLOC-S-{alloc_seq:04d}", target_req, (idx_m % 12) + 1, pid, fte),
                )
                alloc_seq += 1
            elif rng.random() < 0.15:
                # Sprinkle realistic PTO blocks
                conn.execute(
                    """
                    INSERT INTO time_off (id, person_id, start_date, end_date, fte_unavailable, reason)
                    VALUES (?, ?, '2026-03-16', '2026-03-20', 1.0, 'pto')
                    """,
                    (f"PTO-S-{alloc_seq:04d}", pid),
                )
                alloc_seq += 1


def _seed_showcase_queue(conn: sqlite3.Connection) -> None:
    """Seed 3 realistic showcase requests so all 4 UI tabs are immediately rich & interactive."""
    # 1. Customer Y (Ready EMEA Time Series $120k, Mar 5-27 -> ready to demonstrate 1F Collision on Bruno!)
    conn.execute(
        """
        INSERT INTO projects (
            id, external_crm_id, customer_name, title, account_lead_name,
            commercial_stage, contract_value_usd, contract_start_date, contract_end_date
        ) VALUES
        ('PRJ-CUST-Y', 'CRM-CUST-Y', 'Customer Y', 'Retail Demand Forecasting Sprint', 'Marc Moreau',
         'pipeline', 120000, '2026-03-05', '2026-03-27'),
        ('PRJ-NIPPON', 'CRM-NIPPON', 'NipponRetail', 'Tokyo Supply Chain Forecasting', 'Kenji Sato',
         'pipeline', 480000, '2026-03-01', '2026-04-30'),
        ('PRJ-BANQUE', 'CRM-BANQUE', 'Banque Lumière', 'Workshop Exécutif RAG', 'Camille Laurent',
         'pipeline', NULL, '2026-02-24', '2026-02-24')
        """
    )
    conn.execute(
        """
        INSERT INTO staffing_requests (
            id, project_id, kind, commercial_scope, status, headcount_needed, fte_per_slot, adhoc_hours,
            start_date, end_date, workshop_datetime_utc, region, city, work_mode, skills_summary,
            search_expansion_json, created_at, ready_at, unfilled_since
        ) VALUES
        ('REQ-CUST-Y', 'PRJ-CUST-Y', 'delivery', 'customer_contract', 'ready', 1, 1.0, 0.0,
         '2026-03-05', '2026-03-27', NULL, 'EMEA', NULL, 'remote_ok', 'time_series, demand_forecasting',
         ?, '2026-02-15 10:00:00', '2026-02-15 10:30:00', NULL),
        ('REQ-NIPPON', 'PRJ-NIPPON', 'delivery', 'customer_contract', 'unfilled', 2, 1.0, 0.0,
         '2026-03-01', '2026-04-30', NULL, 'APAC', 'Tokyo', 'hard_onsite', 'time_series, demand_forecasting',
         ?, '2026-02-10 08:00:00', '2026-02-10 09:00:00', '2026-02-11 10:00:00'),
        ('REQ-BANQUE-WS', 'PRJ-BANQUE', 'workshop', 'pre_sales', 'ready', 1, 0.5, 2.0,
         '2026-02-24', '2026-02-24', '2026-02-24T10:00:00+01:00', 'EMEA', 'Paris', 'hard_onsite', 'rag, executive_workshops',
         ?, '2026-02-16 09:00:00', '2026-02-16 09:05:00', NULL)
        """,
        (
            json.dumps({"adjacent_skill_slugs": ["statistical_modeling", "econometrics"], "bio_keywords": ["forecasting", "arima", "prophet"]}),
            json.dumps({"adjacent_skill_slugs": ["statistical_modeling"], "bio_keywords": ["supply chain", "forecasting"]}),
            json.dumps({"adjacent_skill_slugs": ["presales_architecture"], "bio_keywords": ["rag", "workshop", "banking"]}),
        ),
    )
    conn.executemany(
        "INSERT OR IGNORE INTO request_skills (request_id, skill_id, requirement_type) VALUES (?, ?, ?)",
        [
            ("REQ-CUST-Y", "sk_time_series", "must_have"),
            ("REQ-CUST-Y", "sk_demand_forecasting", "nice_to_have"),
            ("REQ-NIPPON", "sk_time_series", "must_have"),
            ("REQ-BANQUE-WS", "sk_rag", "must_have"),
            ("REQ-BANQUE-WS", "sk_executive_workshops", "nice_to_have"),
        ],
    )
    conn.execute(
        "INSERT OR IGNORE INTO request_languages (request_id, language_code, min_level) VALUES ('REQ-NIPPON', 'ja', 'native')"
    )
    conn.execute(
        """
        INSERT INTO leadership_alerts (
            id, alert_type, region, severity, summary_md, metrics_snapshot_json, status, delivered_via
        ) VALUES (
            'ALERT-APAC-TS', 'unfilled_threshold', 'APAC', 'critical',
            'APAC Tokyo hard on-site Time Series shortage: NipponRetail (2.0 FTE, $480k, native Japanese) has 0% viable internal coverage for Mar-Apr.',
            '{"unfilled_fte": 2.0, "revenue_at_risk_usd": 480000, "skill": "time_series", "city": "Tokyo"}',
            'open', 'web'
        )
        """
    )


_ISO_DATE_PREFIX_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})(.*)$")


def _shift_iso_str_by_months(raw: str | None, month_shift: int) -> str | None:
    if not raw or month_shift == 0:
        return raw
    m = _ISO_DATE_PREFIX_RE.match(raw)
    if not m:
        return raw
    y, mo, d, suffix = int(m.group(1)), int(m.group(2)), int(m.group(3)), m.group(4)
    total_m = y * 12 + (mo - 1) + month_shift
    ny, nmo = divmod(total_m, 12)
    nmo += 1
    last_day = calendar.monthrange(ny, nmo)[1]
    nd = min(d, last_day)
    return f"{ny:04d}-{nmo:02d}-{nd:02d}{suffix}"


def _rebase_seeded_dates(conn: sqlite3.Connection, anchor_date: dt.date) -> None:
    """Shift all seeded baseline dates from the Feb 2026 fixture onto `anchor_date`'s real calendar month."""
    month_shift = (anchor_date.year - 2026) * 12 + (anchor_date.month - 2)
    if month_shift == 0:
        return
    table_cols: list[tuple[str, tuple[str, ...]]] = [
        ("projects", ("contract_start_date", "contract_end_date")),
        (
            "staffing_requests",
            ("start_date", "end_date", "workshop_datetime_utc", "created_at", "ready_at", "first_proposed_at", "confirmed_at", "unfilled_since"),
        ),
        ("allocations", ("start_date", "end_date")),
        ("time_off", ("start_date", "end_date")),
    ]
    for table, cols in table_cols:
        col_sql = ", ".join(cols)
        rows = conn.execute(f"SELECT id, {col_sql} FROM {table}").fetchall()
        set_sql = ", ".join(f"{c} = ?" for c in cols)
        for r in rows:
            shifted = tuple(_shift_iso_str_by_months(r[c], month_shift) for c in cols)
            conn.execute(f"UPDATE {table} SET {set_sql} WHERE id = ?", (*shifted, r["id"]))

    # Keep the seeded APAC leadership alert window wording aligned with the shifted REQ-NIPPON dates
    nippon = conn.execute(
        "SELECT start_date, end_date FROM staffing_requests WHERE id = 'REQ-NIPPON'"
    ).fetchone()
    if nippon and nippon["start_date"] and nippon["end_date"]:
        try:
            s_mo = dt.date.fromisoformat(str(nippon["start_date"])[:10]).strftime("%b")
            e_mo = dt.date.fromisoformat(str(nippon["end_date"])[:10]).strftime("%b")
            conn.execute(
                """
                UPDATE leadership_alerts
                SET summary_md = REPLACE(summary_md, 'for Mar-Apr.', ?)
                WHERE id = 'ALERT-APAC-TS'
                """,
                (f"for {s_mo}-{e_mo}.",),
            )
        except ValueError:
            pass


def get_db_stats(conn: sqlite3.Connection) -> dict[str, int]:
    """Read-only table count snapshot for health checks and demo resets."""
    return {
        "people": int(conn.execute("SELECT COUNT(*) FROM people").fetchone()[0]),
        "skills": int(conn.execute("SELECT COUNT(*) FROM skills").fetchone()[0]),
        "projects": int(conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0]),
        "allocations": int(conn.execute("SELECT COUNT(*) FROM allocations").fetchone()[0]),
    }


def seed_database(
    conn: sqlite3.Connection,
    *,
    scenario: str = "golden_1b",
    include_showcase_queue: bool = True,
    anchor_date: dt.date | None = None,
) -> dict[str, int]:
    """Reset schema and populate the full 420-profile database deterministically.

    Pass `anchor_date=dt.date.today()` in the live app so all 420 specialists' utilization,
    PTO, and showcase requests align with today's real calendar; leave `None` for the
    deterministic Feb-May 2026 Golden Trace fixture used by unit/eval tests.
    """
    # Drop & recreate tables cleanly for deterministic reset
    tables = [
        "activity_log", "thread_messages", "conversation_threads", "leadership_alerts", "briefs",
        "allocations", "staffing_plans", "request_languages", "request_skills", "staffing_requests",
        "projects", "time_off", "person_languages", "person_skills", "people_fts", "people",
        "job_skills", "jobs", "languages", "skills",
    ]
    conn.execute("PRAGMA foreign_keys = OFF;")
    for t in tables:
        conn.execute(f"DROP TABLE IF EXISTS {t};")
    conn.execute("PRAGMA foreign_keys = ON;")

    init_schema(conn)
    _seed_taxonomies(conn)
    _seed_golden_personas(conn, scenario=scenario)
    _seed_415_workforce(conn, scenario=scenario)
    if include_showcase_queue:
        _seed_showcase_queue(conn)
    if anchor_date is not None:
        _rebase_seeded_dates(conn, anchor_date)
    conn.commit()
    return get_db_stats(conn)


def ensure_db_seeded(
    db_path: str | None = None,
    *,
    scenario: str = "golden_1b",
    anchor_date: dt.date | None = None,
) -> dict[str, int]:
    conn = connect(db_path)
    try:
        init_schema(conn)
        cnt = int(conn.execute("SELECT COUNT(*) FROM people").fetchone()[0])
        if cnt == 0:
            return seed_database(conn, scenario=scenario, anchor_date=anchor_date or dt.date.today())
        return get_db_stats(conn)
    finally:
        conn.close()
