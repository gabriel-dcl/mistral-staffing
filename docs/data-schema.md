# Schéma de Données — Mistral Staffing Tool

> **Principe directeur :** Chaque table et chaque champ est directement dérivé des **9 variantes golden traces (`1A–1F`, `2A–2C`)** de [fake-cases.md](./fake-cases.md) et des **9 règles métier (`R1–R9`)**.
> **Règle d'hygiène relationnelle :** **19 tables 3NF distinctes**, dont **3 référentiels partagés (`skills`, `jobs` + `job_skills` pondérés, et `languages`)** dans lesquels puisent l'intake, `people` et `staffing_requests` via leurs tables de liaison N:M. `jobs` agit exclusivement comme couche de traduction métier (un job = un vecteur pondéré de skills canoniques) afin que tout le matching parle **100% en skills pondérés** (`request_skills.weight`) sans enfermer les profils hybrides dans un titre RH rigide. JSON réservé **exclusivement** aux payloads semi-structurés d'audit ou d'UI (`activity_log`, `thread_messages`, `assumed_defaults`, `missing_blocking_fields`).
> **Moteur :** SQLite embarqué + **`FTS5`** pour exécution 1-commande sans Docker en évaluation, schéma ANSI SQL conçu pour migrer proprement vers **PostgreSQL** (avec `pgvector` uniquement au-delà de 5 000+ CVs non structurés).

---

## 1. Décisions d'architecture clés (prêtes pour la code review)

1. **SQLite local + `FTS5` (zéro BLOB vectoriel sur 420 profils) → Postgres-ready** :
   - Zéro dépendance Docker / Postgres pour les évaluateurs Mistral qui lancent le repo localement, démarrage instantané, zéro pré-calcul d'embeddings au seed.
   - Recherche hybride **transparente et traçable** : **Structured Agentic Search** (Mistral expand la demande sur le référentiel 3NF `skills` + génère des `bio_keywords` exécutés en SQL déterministe sur `person_skills` + **`SQLite FTS5`** sur `people.bio_experience`).
   - Passage à l'échelle : même SQL ANSI porté sur PostgreSQL ; introduction de `mistral-embed` + `pgvector` (HNSW) uniquement au-delà de **5 000+ profils** avec CVs non structurés.
2. **Référentiels partagés `skills` & `languages` + résilience IA (`is_canonical`)** :
   - `languages (code PK, display_name)` : référentiel ISO-639-1 fermé, partagé par `person_languages` (`level`) et `request_languages` (`min_level`, ex. `ja native` sur `1F-D1`).
   - `skills (id, slug UNIQUE, display_name, category, is_canonical)` : taxonomie partagée (~60 skills canoniques tenant dans ~400 tokens de prompt) entre `person_skills` (`proficiency 1..5` → Advisor vs Delivery) et `request_skills` (`must_have | nice_to_have`), permettant d'agréger `Unfilled Demand` par **région, catégorie et skill** en SQL pur.
   - **Résilience en démo live (anti-crash FK)** : à l'intake, le routeur Step 1 (`mistral-small-latest`) interroge l'index FTS5 (`search_jobs` + `search_skills`) puis `mistral-large-latest (r=low)` mappe vers les skills canoniques retournés (`primary_skills` + `adjacent_skills` pour les synonymes *"Econometrics"* ↔ *"Time Series"*). Si une techno inédite apparaît (ex. `"GRPO"`), elle est `UPSERT`ée automatiquement avec `is_canonical = 0` + `adjacent_skills` (`rlhf`, `post_training`) + recherche `FTS5` sur `bio_experience`.
3. **Hiérarchie `Project → StaffingRequest → Allocation` (sans table `Phase` ni `RequestSlot`)** :
   - `R1` : les demandes hétérogènes ou séquentielles (ex. `REQ-1` Scoping + `REQ-2` Delivery) sont des `staffing_requests` liées via `preceded_by_request_id` sous le même `Project`.
   - `slot_index (1..headcount_needed)` sur `allocations` gère nativement les relais (`1B` : Bruno + Alice sur `slot_index = 1` avec 5j d'overlap), les remplacements ciblés sur un seul slot (`1E`), et les upgrades avant kickoff (`1D`).
4. **Séparation `projects.contract_value_usd` vs `staffing_requests.commercial_scope` (`R8`)** :
   - Dans un même `Project` (*Customer X*, `$360k`), `REQ-1` (`kind = scoping`, `commercial_scope = pre_sales`) est **exclu** des KPIs contrats clients, tandis que `REQ-2` (`kind = delivery`, `commercial_scope = customer_contract`) y est **inclus**.
   - Comme `contract_value_usd` vit sur `projects`, le ratio `Contract Value / Staffed FTE` ne double-compte jamais un contrat multi-slots ou multi-requêtes.
5. **Immutabilité du passé sur Cutover (`R7`, `1E`, `1F-D2`)** :
   - Aucun `DELETE` d'allocation confirmée. Sur un cutover en cours de mission (`cutover_date = max(today, effective_date)`), la ligne passée est clôturée à `cutover_date - 1j` avec `status = 'completed'`, et la portion future est créée/tracée avec `status = 'released'` (ou nouvelle allocation du remplaçant) liée par `cutover_from_allocation_id`.

---

## 2. DDL SQL (19 tables distinctes en 5 clusters)

### Cluster 1 · Référentiels Partagés (Taxonomie Skills, Jobs Pondérés & Langues)

```sql
CREATE TABLE skills (
    id              TEXT PRIMARY KEY,
    slug            TEXT NOT NULL UNIQUE,                       -- ex: 'time_series', 'rag', 'mlops', 'vllm_serving'
    display_name    TEXT NOT NULL,                              -- ex: 'Time Series Analysis'
    category        TEXT NOT NULL,                              -- ex: 'Applied AI', 'MLOps', 'Data & Software', 'Domain'
    is_canonical    INTEGER NOT NULL DEFAULT 1,                 -- 1 = catalogue seedé (56 skills purs), 0 = skill émergent auto-upserté
    created_at      TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX idx_skills_category ON skills(category, is_canonical);

CREATE TABLE jobs (
    id              TEXT PRIMARY KEY,
    slug            TEXT NOT NULL UNIQUE,                       -- ex: 'fde', 'solutions_architect', 'mlops_engineer'
    display_name    TEXT NOT NULL,                              -- ex: 'Forward Deployed Engineer (FDE)'
    aliases         TEXT NOT NULL DEFAULT '',                   -- synonymes & acronymes FTS5 ('fde forward deployed ...')
    created_at      TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE job_skills (
    job_id          TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    skill_id        TEXT NOT NULL REFERENCES skills(id) ON DELETE CASCADE,
    weight          REAL NOT NULL DEFAULT 1.0 CHECK (weight > 0),
    PRIMARY KEY (job_id, skill_id)
);
CREATE INDEX idx_job_skills_skill ON job_skills(skill_id, weight);

CREATE TABLE languages (
    code            TEXT PRIMARY KEY,                           -- ISO-639-1: 'en', 'fr', 'de', 'es', 'it', 'ja', 'zh'
    display_name    TEXT NOT NULL                               -- ex: 'English', 'French', 'Japanese'
);
```

### Cluster 2 · Vivier Talents & Disponibilités

```sql
CREATE TABLE people (
    id                          TEXT PRIMARY KEY,
    external_hris_id            TEXT UNIQUE,                    -- Ancre synchro SIRH (Workday/HiBob), nullable en MVP
    full_name                   TEXT NOT NULL,
    email                       TEXT NOT NULL UNIQUE,
    slack_user_id               TEXT,                           -- Optionnel (Slack Socket Mode)
    role_title                  TEXT NOT NULL,                  -- ex: Senior Applied AI Engineer
    seniority                   TEXT NOT NULL CHECK (seniority IN ('mid', 'senior', 'staff', 'principal')),
    region                      TEXT NOT NULL CHECK (region IN ('EMEA', 'NA', 'APAC', 'LATAM')),
    city                        TEXT NOT NULL,                  -- ex: Paris, London, Milan, New York, Tokyo
    timezone_offset_utc         REAL NOT NULL,                  -- ex: +1.0, -5.0, +9.0 (overlap >= 3h déterministe)
    bio_experience              TEXT NOT NULL,                  -- Bio narrative indexée en SQLite FTS5 & utilisée pour Client Brief
    open_to_adhoc               INTEGER NOT NULL DEFAULT 1,     -- R2/R4: ok pour workshop 1h remote si 1.0 FTE
    max_adhoc_hours_per_week    REAL NOT NULL DEFAULT 4.0,      -- R4: cap hebdo adhoc
    max_concurrent_projects     INTEGER NOT NULL DEFAULT 3,     -- R4: seuil alerte context-switching
    is_active                   INTEGER NOT NULL DEFAULT 1,
    created_at                  TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Index Full-Text SQLite FTS5 pour le Structured Agentic Search (bio_keywords)
CREATE VIRTUAL TABLE people_fts USING fts5(
    person_id UNINDEXED,
    role_title,
    bio_experience
);

CREATE TABLE person_skills (
    person_id       TEXT NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    skill_id        TEXT NOT NULL REFERENCES skills(id),
    proficiency     INTEGER NOT NULL CHECK (proficiency BETWEEN 1 AND 5), -- 4-5 = Advisor/Lead, 2-3 = Support/Delivery
    PRIMARY KEY (person_id, skill_id)
);
CREATE INDEX idx_person_skills_skill ON person_skills(skill_id, proficiency);

CREATE TABLE person_languages (
    person_id       TEXT NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    language_code   TEXT NOT NULL REFERENCES languages(code),
    level           TEXT NOT NULL CHECK (level IN ('conversational', 'fluent', 'native')),
    PRIMARY KEY (person_id, language_code)
);
CREATE INDEX idx_person_languages_code ON person_languages(language_code, level);

CREATE TABLE time_off (
    id                  TEXT PRIMARY KEY,
    person_id           TEXT NOT NULL REFERENCES people(id),
    start_date          TEXT NOT NULL,                          -- YYYY-MM-DD
    end_date            TEXT NOT NULL,                          -- YYYY-MM-DD
    fte_unavailable     REAL NOT NULL DEFAULT 1.0 CHECK (fte_unavailable > 0 AND fte_unavailable <= 1.0),
    reason              TEXT NOT NULL CHECK (reason IN ('pto', 'sick', 'training', 'unavailable')),
    created_at          TEXT NOT NULL DEFAULT (datetime('now')),
    CHECK (end_date >= start_date)
);
CREATE INDEX idx_time_off_person_dates ON time_off(person_id, start_date, end_date);
```

### Cluster 3 · Demande Commerciale & Requêtes de Staffing

```sql
CREATE TABLE projects (
    id                      TEXT PRIMARY KEY,
    external_crm_id         TEXT UNIQUE,                        -- Ancre synchro CRM (Salesforce/HubSpot), nullable à l'intake
    customer_name           TEXT NOT NULL,                      -- ex: Customer X, Prospect Z
    title                   TEXT NOT NULL,                      -- ex: Time Series Analysis
    account_lead_name       TEXT NOT NULL,
    account_lead_slack_id   TEXT,
    commercial_stage        TEXT NOT NULL DEFAULT 'pipeline'
                            CHECK (commercial_stage IN ('pipeline', 'signed', 'active', 'closed_won', 'closed_lost', 'cancelled')),
    contract_value_usd      REAL,                               -- Nullable tant que non renseigné (warning non bloquant R3)
    contract_start_date     TEXT,                               -- Pour normalisation mensuelle & ACV (R8)
    contract_end_date       TEXT,
    exclusive_focus         INTEGER NOT NULL DEFAULT 0,         -- R2/R4: bloque workshops 1h si 1 (ex: go-live war room)
    priority_override       INTEGER,                            -- Directive Leadership Parcours C (4c)
    created_at              TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at              TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE staffing_requests (
    id                           TEXT PRIMARY KEY,
    project_id                   TEXT NOT NULL REFERENCES projects(id),
    preceded_by_request_id       TEXT REFERENCES staffing_requests(id), -- R1: lien léger scoping -> delivery
    kind                         TEXT NOT NULL CHECK (kind IN ('workshop', 'scoping', 'delivery')),
    commercial_scope             TEXT NOT NULL CHECK (commercial_scope IN ('customer_contract', 'pre_sales', 'internal')),
    status                       TEXT NOT NULL DEFAULT 'needs_info'
                                 CHECK (status IN ('needs_info', 'ready', 'proposed', 'partial', 'confirmed', 'unfilled', 'cancelled')),
    headcount_needed             INTEGER NOT NULL DEFAULT 1 CHECK (headcount_needed >= 1),
    fte_per_slot                 REAL NOT NULL DEFAULT 1.0 CHECK (fte_per_slot >= 0 AND fte_per_slot <= 1.0),
    adhoc_hours                  REAL DEFAULT 0.0,              -- ex: 1.0 pour workshop 1h remote (R2)
    start_date                   TEXT,                          -- Nullable tant que needs_info
    end_date                     TEXT,
    workshop_datetime_utc        TEXT,                          -- Créneau précis pour workshop 1h
    region                       TEXT CHECK (region IN ('EMEA', 'NA', 'APAC', 'LATAM', 'GLOBAL')),
    city                         TEXT,                          -- Requis si work_mode = hard_onsite
    work_mode                    TEXT CHECK (work_mode IN ('remote_ok', 'hybrid', 'hard_onsite')),
    min_seniority                TEXT CHECK (min_seniority IN ('mid', 'senior', 'staff', 'principal')),
    skills_summary               TEXT NOT NULL DEFAULT '',
    -- JSON réservé aux métadonnées UI/intake & plan de recherche semi-structurés (R3)
    search_expansion_json        TEXT NOT NULL DEFAULT '{}',    -- adjacent_skills + bio_keywords issus du Query Expansion Mistral
    missing_blocking_fields_json TEXT NOT NULL DEFAULT '[]',
    assumed_defaults_json        TEXT NOT NULL DEFAULT '{}',
    non_blocking_warnings_json   TEXT NOT NULL DEFAULT '[]',
    exclusive_focus              INTEGER NOT NULL DEFAULT 0,
    -- Timestamps de latence systémique par étape & région (R9, jamais par SM)
    created_at                   TEXT NOT NULL DEFAULT (datetime('now')),
    ready_at                     TEXT,
    first_proposed_at            TEXT,
    confirmed_at                 TEXT,
    unfilled_since               TEXT,
    updated_at                   TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX idx_requests_status_region ON staffing_requests(status, region, start_date, end_date);
CREATE INDEX idx_requests_project ON staffing_requests(project_id);

CREATE TABLE request_skills (
    request_id          TEXT NOT NULL REFERENCES staffing_requests(id) ON DELETE CASCADE,
    skill_id            TEXT NOT NULL REFERENCES skills(id),
    requirement_type    TEXT NOT NULL DEFAULT 'must_have' CHECK (requirement_type IN ('must_have', 'nice_to_have')),
    weight              REAL NOT NULL DEFAULT 1.0 CHECK (weight > 0), -- Pondération pure-skill (explicit 1.5 vs job bundle)
    PRIMARY KEY (request_id, skill_id)
);
CREATE INDEX idx_request_skills_skill ON request_skills(skill_id, requirement_type);

CREATE TABLE request_languages (
    request_id          TEXT NOT NULL REFERENCES staffing_requests(id) ON DELETE CASCADE,
    language_code       TEXT NOT NULL REFERENCES languages(code),
    min_level           TEXT NOT NULL DEFAULT 'fluent' CHECK (min_level IN ('conversational', 'fluent', 'native')),
    PRIMARY KEY (request_id, language_code)
);
```

### Cluster 4 · Plans B, Allocations & Validations

```sql
CREATE TABLE staffing_plans (
    id                      TEXT PRIMARY KEY,
    request_id              TEXT NOT NULL REFERENCES staffing_requests(id),
    strategy                TEXT NOT NULL CHECK (strategy IN (
                                'nominal', 'relay', 'senior_advisor', 'complementary_pair',
                                'date_shift', 'cross_region', 'upgrade_rescan'
                            )),
    title                   TEXT NOT NULL,
    rationale_md            TEXT NOT NULL,                      -- Synthèse déterministe des trade-offs (`plan_b.py`)
    requested_start_date    TEXT,                               -- Fenêtre demandée initiale (préservée pour Plan B3)
    requested_end_date      TEXT,
    proposed_start_date     TEXT,                               -- Renseigné si strategy = date_shift
    proposed_end_date       TEXT,
    fit_score               REAL NOT NULL DEFAULT 0.0,
    client_brief_draft      TEXT,                               -- Brief Client préliminaire envoyé à l'AL avec Plan B (R6/R9)
    al_approval_status      TEXT NOT NULL DEFAULT 'draft'
                            CHECK (al_approval_status IN ('draft', 'sent_to_al', 'approved', 'bypassed_by_sm', 'rejected', 'superseded')),
    al_rejection_reason     TEXT,
    created_at              TEXT NOT NULL DEFAULT (datetime('now')),
    decided_at              TEXT
);

CREATE TABLE allocations (
    id                          TEXT PRIMARY KEY,
    request_id                  TEXT NOT NULL REFERENCES staffing_requests(id),
    plan_id                     TEXT REFERENCES staffing_plans(id),
    slot_index                  INTEGER NOT NULL DEFAULT 1 CHECK (slot_index >= 1),
    person_id                   TEXT NOT NULL REFERENCES people(id),
    start_date                  TEXT NOT NULL,                  -- YYYY-MM-DD
    end_date                    TEXT NOT NULL,                  -- YYYY-MM-DD
    allocated_fte               REAL NOT NULL CHECK (allocated_fte >= 0 AND allocated_fte <= 1.0),
    adhoc_hours                 REAL NOT NULL DEFAULT 0.0,
    role_in_slot                TEXT NOT NULL DEFAULT 'primary'
                                CHECK (role_in_slot IN ('primary', 'relay_outgoing', 'relay_incoming', 'senior_advisor', 'support')),
    is_handover_overlap         INTEGER NOT NULL DEFAULT 0,     -- Marque les jours d'overlap relais (ex: 5j en 1B)
    status                      TEXT NOT NULL DEFAULT 'draft'
                                CHECK (status IN ('draft', 'proposed', 'confirmed', 'completed', 'released', 'cancelled')),
    staff_approval_status       TEXT NOT NULL DEFAULT 'pending'
                                CHECK (staff_approval_status IN ('pending', 'approved', 'declined_with_constraint')),
    staff_feedback              TEXT,
    cutover_from_allocation_id  TEXT REFERENCES allocations(id),-- Lignage immuable sur cutover (1E, 1F-D2)
    completed_commercial_scope  TEXT CHECK (completed_commercial_scope IN ('customer_contract', 'pre_sales', 'internal')),
    completed_contract_start    TEXT,                          -- Bornes initiales figées lors d’une conversion de mission
    completed_contract_end      TEXT,                          -- Les KPI historiques restent calculés sur la période travaillée
    created_at                  TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at                  TEXT NOT NULL DEFAULT (datetime('now')),
    CHECK (end_date >= start_date)
);
CREATE INDEX idx_allocations_person_active ON allocations(person_id, status, start_date, end_date);
CREATE INDEX idx_allocations_request_slot ON allocations(request_id, slot_index, status);
```

### Cluster 5 · Briefs, Canaux (`ChannelAdapter`), Audit & Alertes Leadership

```sql
CREATE TABLE briefs (
    id                  TEXT PRIMARY KEY,
    project_id          TEXT NOT NULL REFERENCES projects(id),
    request_id          TEXT REFERENCES staffing_requests(id),
    recipient_person_id TEXT REFERENCES people(id),
    recipient_role      TEXT NOT NULL CHECK (recipient_role IN ('client_external', 'staff_mission', 'staff_handover')),
    audience_visibility TEXT NOT NULL CHECK (audience_visibility IN ('external_safe', 'internal_only')), -- Garde-fou R9
    content_md          TEXT NOT NULL,
    version             INTEGER NOT NULL DEFAULT 1,
    created_at          TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE leadership_alerts (
    id                      TEXT PRIMARY KEY,
    alert_type              TEXT NOT NULL CHECK (alert_type IN ('unfilled_threshold', 'regional_tension', 'staffing_latency_spike', 'weekly_digest')),
    region                  TEXT,
    severity                TEXT NOT NULL CHECK (severity IN ('warning', 'critical')),
    summary_md              TEXT NOT NULL,
    metrics_snapshot_json   TEXT NOT NULL DEFAULT '{}',         -- JSON semi-structuré snapshot
    status                  TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'acknowledged', 'actioned')),
    directive_note          TEXT,                               -- Décision Leadership (Parcours C · 4c)
    delivered_via           TEXT NOT NULL DEFAULT 'web' CHECK (delivered_via IN ('slack', 'web', 'both')),
    created_at              TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE conversation_threads (
    id                  TEXT PRIMARY KEY,
    thread_purpose      TEXT NOT NULL CHECK (thread_purpose IN ('al_intake', 'staff_checkin', 'leadership_alert')),
    -- FKs explicites nullables selon thread_purpose (intégrité SQL, 0 polymorphisme opaque)
    project_id          TEXT REFERENCES projects(id),           -- Renseigné pour al_intake (1 fil Slack = 1 projet multi-requests)
    allocation_id       TEXT REFERENCES allocations(id),        -- Renseigné pour staff_checkin (DM option / confirmation)
    person_id           TEXT REFERENCES people(id),             -- Destinataire DM Staffé
    alert_id            TEXT REFERENCES leadership_alerts(id),  -- Renseigné pour leadership_alert (fil de suivi Q&A)
    channel_type        TEXT NOT NULL CHECK (channel_type IN ('slack', 'web_simulator')),
    external_channel_id TEXT,                                   -- Slack channel ID (ex: C0123456)
    external_thread_ts  TEXT,                                   -- Slack thread_ts (unicité du fil)
    created_at          TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE thread_messages (
    id                  TEXT PRIMARY KEY,
    thread_id           TEXT NOT NULL REFERENCES conversation_threads(id),
    sender_role         TEXT NOT NULL CHECK (sender_role IN ('account_lead', 'staffing_manager', 'staff', 'leadership', 'assistant')),
    sender_name         TEXT NOT NULL,
    content             TEXT NOT NULL,
    structured_payload  TEXT,                                   -- JSON semi-structuré: boutons Block Kit, diff, defaults
    external_message_ts TEXT,
    created_at          TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE activity_log (
    id                  TEXT PRIMARY KEY,
    entity_type         TEXT NOT NULL CHECK (entity_type IN ('project', 'request', 'allocation', 'plan', 'alert')),
    entity_id           TEXT NOT NULL,
    event_type          TEXT NOT NULL,                          -- REQUEST_CREATED, CLARIFIED, COLLISION_DETECTED, CUTOVER_APPLIED...
    actor_role          TEXT NOT NULL,                          -- account_lead | staffing_manager | staff | leadership | mistral_ai | system
    payload_json        TEXT NOT NULL DEFAULT '{}',             -- JSON semi-structuré d'audit
    created_at          TEXT NOT NULL DEFAULT (datetime('now'))
);
```

---

## 3. Vérification de couverture (matrice Variantes × Schéma)

| Variante | Mécanisme schéma qui la porte |
|---|---|
| **1A** (Nominal composite) | 1 `project` (`$360k`) → 2 `staffing_requests` (`REQ-1 pre_sales`, `REQ-2 customer_contract`, `preceded_by_request_id`) → `request_skills` & `person_skills` reliés au référentiel `skills` (`time_series`, `proficiency 4-5`) → 2 `allocations confirmed` → `briefs`. |
| **1B** (Partielle + Relais + Refus AL) | `staffing_plans` (`Plan B3 date_shift` → `rejected` + motif ; `Plan B1 relay` → `approved` + `client_brief_draft`) → `allocations` (`slot_index=1` porte Bruno `relay_outgoing` + Alice `relay_incoming` avec `is_handover_overlap=1` → prorata mars = `2.23 FTE`). |
| **1C** (Clarif 2 tours + Onsite) | `missing_blocking_fields_json` non vide bloque le passage en `ready` ; `work_mode = 'hard_onsite'` + `city = 'Paris'` filtrent durement `people.city`. |
| **1D** (Change avant kickoff → Upgrade) | `staffing_plans (strategy = 'upgrade_rescan')` → anciennes `allocations` de Bruno passent `status = 'released'` (0 passé perdu), Alice passe en `confirmed` 100%. |
| **1E** (Indispo en cours + Cutover) | `time_off (reason = 'unavailable')` sur Claire → `allocation` Claire tronquée à `cutover - 1j` (`status = 'completed'`), nouvelle ligne remplaçant liée via `cutover_from_allocation_id` + `brief (staff_handover)`. |
| **1F-D1 / D2 / D3** (Pénurie / Cancel / Collision) | `D1` : `request_languages ('ja', 'native')` ↔ `languages` ↔ `person_languages` → `status = 'unfilled'` + `unfilled_since` → `leadership_alerts`. `D2` : `commercial_stage = 'cancelled'` + cutover `completed`/`released`. `D3` : `status = 'proposed'` détecté par `idx_allocations_person_active` → `activity_log (COLLISION_DETECTED)`. |
| **2A / 2B / 2C** (Workshop 1h + Modulateurs) | `kind = 'workshop'`, `adhoc_hours = 1.0`, `work_mode = 'remote_ok'` vs `'hard_onsite'` (`allocated_fte = 0.5`), croisé avec `projects.exclusive_focus` + `people.open_to_adhoc` + `max_adhoc_hours_per_week`. |
| **KPIs Leadership (`R8`) + Latence (`R9`)** | `commercial_scope = 'customer_contract'` + `allocations.status IN ('confirmed', 'completed')` + `projects.contract_value_usd` (distinct) + `request_skills` JOIN `skills` (pénurie par région, catégorie & skill en SQL pur) + timestamps de latence + `projects.commercial_stage`. |
