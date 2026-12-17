# Schéma de Données — Mistral Staffing

**19 tables relationnelles 3NF** regroupées en 5 clusters + **1 table virtuelle SQLite `FTS5`** (`people_fts`).

- **Vue visuelle interactive (navigateur) :** [`docs/data-schema.html`](data-schema.html) *(ERD zoom/pan/drag style dbdiagram.io, colonnes PK/FK, recherche et contraintes `CHECK`)*
- **Source de vérité DDL exécutable :** [`backend/core/schema.sql`](../backend/core/schema.sql)
- **Moteur :** SQLite WAL + `FTS5` (zéro Docker en local) · schéma ANSI SQL conçu pour migrer proprement vers PostgreSQL (`SELECT ... FOR UPDATE`).

---

## 1. Diagramme Entité-Relation (ER)

```mermaid
erDiagram
    %% Cluster 1: Shared Taxonomies
    skills {
        TEXT id PK
        TEXT slug UK
        TEXT category
        INT is_canonical
    }
    jobs {
        TEXT id PK
        TEXT slug UK
        TEXT aliases
    }
    job_skills {
        TEXT job_id PK,FK
        TEXT skill_id PK,FK
        REAL weight
    }
    languages {
        TEXT code PK
        TEXT display_name
    }

    %% Cluster 2: Talent Pool & Availability
    people {
        TEXT id PK
        TEXT external_hris_id UK
        TEXT email UK
        TEXT seniority
        TEXT region
        TEXT city
        REAL timezone_offset_utc
        INT open_to_adhoc
        INT is_active
    }
    people_fts {
        TEXT person_id "FTS5 unindexed"
        TEXT role_title
        TEXT bio_experience
    }
    person_skills {
        TEXT person_id PK,FK
        TEXT skill_id PK,FK
        INT proficiency "1..5"
    }
    person_languages {
        TEXT person_id PK,FK
        TEXT language_code PK,FK
        TEXT level
    }
    time_off {
        TEXT id PK
        TEXT person_id FK
        TEXT start_date
        TEXT end_date
        REAL fte_unavailable
        TEXT reason
    }

    %% Cluster 3: Commercial Demand & Requests
    projects {
        TEXT id PK
        TEXT external_crm_id UK
        TEXT customer_name
        TEXT commercial_stage
        REAL contract_value_usd
        TEXT contract_start_date
        TEXT contract_end_date
        INT exclusive_focus
    }
    staffing_requests {
        TEXT id PK
        TEXT project_id FK
        TEXT preceded_by_request_id FK
        TEXT kind "workshop | scoping | delivery"
        TEXT commercial_scope "customer_contract | pre_sales | internal"
        TEXT status
        INT headcount_needed
        REAL fte_per_slot
        TEXT region
        TEXT work_mode
    }
    request_skills {
        TEXT request_id PK,FK
        TEXT skill_id PK,FK
        TEXT requirement_type
        REAL weight
    }
    request_languages {
        TEXT request_id PK,FK
        TEXT language_code PK,FK
        TEXT min_level
    }

    %% Cluster 4: Plans B & Allocations
    staffing_plans {
        TEXT id PK
        TEXT request_id FK
        TEXT strategy
        TEXT requested_start_date
        TEXT proposed_start_date
        REAL fit_score
        TEXT al_approval_status
    }
    allocations {
        TEXT id PK
        TEXT request_id FK
        TEXT plan_id FK
        TEXT person_id FK
        TEXT cutover_from_allocation_id FK
        INT slot_index
        TEXT start_date
        TEXT end_date
        REAL allocated_fte
        TEXT role_in_slot
        TEXT status
        TEXT staff_approval_status
        TEXT completed_commercial_scope
    }

    %% Cluster 5: Briefs, Threads, Alerts & Audit
    briefs {
        TEXT id PK
        TEXT project_id FK
        TEXT request_id FK
        TEXT recipient_person_id FK
        TEXT recipient_role
        TEXT audience_visibility
        INT version
    }
    leadership_alerts {
        TEXT id PK
        TEXT alert_type
        TEXT region
        TEXT severity
        TEXT status
        TEXT directive_note
    }
    conversation_threads {
        TEXT id PK
        TEXT thread_purpose
        TEXT project_id FK
        TEXT allocation_id FK
        TEXT person_id FK
        TEXT alert_id FK
        TEXT channel_type
    }
    thread_messages {
        TEXT id PK
        TEXT thread_id FK
        TEXT sender_role
        TEXT content
    }
    activity_log {
        TEXT id PK
        TEXT entity_type
        TEXT entity_id
        TEXT event_type
        TEXT actor_role
    }

    %% Relationships
    jobs ||--o{ job_skills : "weighted bundle"
    skills ||--o{ job_skills : "referenced by"
    skills ||--o{ person_skills : "held by"
    skills ||--o{ request_skills : "required by"
    languages ||--o{ person_languages : "spoken by"
    languages ||--o{ request_languages : "required by"

    people ||--o| people_fts : "FTS5 bio index"
    people ||--o{ person_skills : "has"
    people ||--o{ person_languages : "speaks"
    people ||--o{ time_off : "takes"
    people ||--o{ allocations : "assigned to"
    people ||--o{ briefs : "receives"

    projects ||--o{ staffing_requests : "contains phases"
    staffing_requests ||--o{ staffing_requests : "preceded_by"
    staffing_requests ||--o{ request_skills : "needs"
    staffing_requests ||--o{ request_languages : "needs"
    staffing_requests ||--o{ staffing_plans : "evaluated via"
    staffing_requests ||--o{ allocations : "covered by"
    staffing_plans ||--o{ allocations : "proposes"
    allocations ||--o{ allocations : "cutover_from"

    projects ||--o{ briefs : "generates"
    staffing_requests ||--o{ briefs : "scoped to"
    projects ||--o{ conversation_threads : "discussed in"
    allocations ||--o{ conversation_threads : "check-in thread"
    people ||--o{ conversation_threads : "participant"
    leadership_alerts ||--o{ conversation_threads : "alert thread"
    conversation_threads ||--o{ thread_messages : "contains"
```

---

## 2. Machines à États en Base

```mermaid
flowchart LR
    subgraph Req["staffing_requests.status"]
        R1["needs_info"] --> R2["ready"]
        R2 --> R3["proposed"]
        R2 --> R6["unfilled"]
        R3 --> R4["confirmed"]
        R4 --> R5["partial (cutover / 1E)"]
        R5 --> R4
        R3 -.-> R2
        R4 -.-> R7["cancelled"]
    end

    subgraph Plan["staffing_plans.al_approval_status"]
        P1["draft (check-in équipe)"] --> P2["sent_to_al"]
        P2 --> P3["approved"]
        P1 -.-> P4["bypassed_by_sm"]
        P2 -.-> P5["rejected / superseded"]
    end

    subgraph Alloc["allocations.status"]
        A1["proposed (soft-hold)"] --> A2["confirmed"]
        A2 --> A3["completed (passé figé R7)"]
        A2 --> A4["released (futur libéré R7)"]
        A1 -.-> A5["cancelled"]
    end
```

---

## 3. Référence par Cluster (19 tables + `people_fts`)

### Cluster 1 · Référentiels Partagés (4 tables)
| Table | Rôle | Colonnes / Contraintes clés |
|---|---|---|
| `skills` | Taxonomie canonique (~56 skills) + skills émergents | `slug UNIQUE`, `category`, `is_canonical` (`1` canonique, `0` émergent ex. `grpo`) |
| `jobs` | Catalogue des 9 rôles métiers (couche d'abstraction intake) | `slug UNIQUE`, `display_name`, `aliases` |
| `job_skills` | Traduction d'un job en vecteur pondéré de skills | PK `(job_id, skill_id)`, `weight > 0` |
| `languages` | Référentiel ISO-639-1 fermé (`fr`, `en`, `de`, `ja`, …) | `code PK`, `display_name` |

### Cluster 2 · Vivier Talents & Disponibilités (4 tables + 1 FTS5)
| Table | Rôle | Colonnes / Contraintes clés |
|---|---|---|
| `people` | Annuaire des 420 spécialistes + règles d'affectation | `external_hris_id UNIQUE`, `seniority` (`mid\|senior\|staff\|principal`), `region` (`EMEA\|NA\|APAC\|LATAM`), `city`, `timezone_offset_utc`, `open_to_adhoc`, `max_adhoc_hours_per_week`, `is_active` |
| `people_fts` | Index plein-texte SQLite `FTS5` sur les bios | `person_id UNINDEXED`, `role_title`, `bio_experience` |
| `person_skills` | Matrice compétences × maîtrise | PK `(person_id, skill_id)`, `proficiency` `1..5` |
| `person_languages` | Langues parlées par spécialiste | PK `(person_id, language_code)`, `level` (`conversational\|fluent\|native`) |
| `time_off` | Congés, maladie et indisponibilités (fractionnables) | `person_id FK`, `start_date`, `end_date >= start_date`, `fte_unavailable` (`0 < x <= 1`), `reason` (`pto\|sick\|training\|unavailable`) |

### Cluster 3 · Demande Commerciale & Requêtes (4 tables)
| Table | Rôle | Colonnes / Contraintes clés |
|---|---|---|
| `projects` | Deal / opportunité client (porte la valeur contrat) | `external_crm_id UNIQUE`, `customer_name`, `commercial_stage` (`pipeline\|signed\|active\|closed_won\|closed_lost\|cancelled`), `contract_value_usd`, `contract_start_date`, `contract_end_date`, `exclusive_focus` |
| `staffing_requests` | Besoin unitaire ou phase séquentielle d'un projet (`R1–R3`) | `project_id FK`, `preceded_by_request_id FK`, `kind` (`workshop\|scoping\|delivery`), `commercial_scope` (`customer_contract\|pre_sales\|internal`), `status`, `headcount_needed`, `fte_per_slot`, `adhoc_hours`, `region` (`+GLOBAL`), `work_mode`, `ready_at`/`first_proposed_at`/`confirmed_at`/`unfilled_since` |
| `request_skills` | Compétences demandées avec poids de scoring | PK `(request_id, skill_id)`, `requirement_type` (`must_have\|nice_to_have`), `weight > 0` |
| `request_languages` | Langues exigées sur la demande | PK `(request_id, language_code)`, `min_level` |

### Cluster 4 · Plans B, Allocations & Validations (2 tables)
| Table | Rôle | Colonnes / Contraintes clés |
|---|---|---|
| `staffing_plans` | Proposition nommée (Plan A ou Plan B `R6`) + statut AL | `request_id FK`, `strategy` (`nominal\|relay\|senior_advisor\|complementary_pair\|date_shift\|cross_region\|upgrade_rescan`), `requested_*_date` vs `proposed_*_date` (Plan B3), `fit_score`, `al_approval_status` (`draft\|sent_to_al\|approved\|bypassed_by_sm\|rejected\|superseded`) |
| `allocations` | Affectation d'un spécialiste sur un slot + historique R7 | `request_id FK`, `plan_id FK`, `person_id FK`, `slot_index >= 1`, `allocated_fte` (`0..1`), `role_in_slot` (`primary\|relay_outgoing\|relay_incoming\|senior_advisor\|support`), `is_handover_overlap`, `status`, `staff_approval_status` (`pending\|approved\|declined_with_constraint`), `cutover_from_allocation_id FK`, `completed_commercial_scope` & `completed_contract_*` |

### Cluster 5 · Briefs, Canaux, Audit & Alertes (5 tables)
| Table | Rôle | Colonnes / Contraintes clés |
|---|---|---|
| `briefs` | Brouillons générés par `T4` cloisonnés `R9` | `project_id FK`, `request_id FK`, `recipient_person_id FK`, `recipient_role` (`client_external\|staff_mission\|staff_handover`), `audience_visibility` (`external_safe\|internal_only`), `version` |
| `leadership_alerts` | Alertes de pénurie / tension régionale / latence | `alert_type` (`unfilled_threshold\|regional_tension\|staffing_latency_spike\|weekly_digest`), `severity` (`warning\|critical`), `status` (`open\|acknowledged\|actioned`), `directive_note`, `delivered_via` (`slack\|web\|both`) |
| `conversation_threads` | Fils Web ou Slack reliés aux entités métier | `thread_purpose` (`al_intake\|staff_checkin\|leadership_alert`), FK optionnelles `project_id`/`allocation_id`/`person_id`/`alert_id`, `channel_type` (`slack\|web_simulator`), `external_channel_id`, `external_thread_ts` |
| `thread_messages` | Messages persistés d'un thread + payload IA structuré | `thread_id FK`, `sender_role` (`account_lead\|staffing_manager\|staff\|leadership\|assistant`), `structured_payload` |
| `activity_log` | Journal d'audit append-only de chaque transition et appel IA | `entity_type` (`project\|request\|allocation\|plan\|alert`), `entity_id`, `event_type`, `actor_role`, `payload_json` |

---

## 4. Choix de Modélisation Clés (Code Review)

1. **Matching en skills pondérés (`jobs` → `job_skills` → `request_skills.weight`)** : un intitulé métier n'enferme jamais le matching ; à l'intake il est étendu en vecteur pondéré de skills canoniques (`1.5` pour un skill explicite, `0.6 × weight` pour un skill issu d'un job), tandis que tout skill inédit est inséré avec `is_canonical = 0` + recherche `FTS5` sur `people_fts`.
2. **Hiérarchie simple `projects` → `staffing_requests` → `allocations`** : pas de tables intermédiaires `phases` ou `slots` superflues. `preceded_by_request_id` chaîne les phases (`scoping → delivery`), et `slot_index` gère nativement les relais (`1B`), les remplacements partiels (`1E`) et les multi-headcounts.
3. **Isolation financière `R8` + gel historique** : `contract_value_usd` vit au niveau `projects` (aucun double-comptage multi-slots), tandis que `commercial_scope` vit au niveau `staffing_requests` (`scoping`/`workshop` = `pre_sales`, exclus des KPIs contrats). Lors d'un cutover ou d'une conversion en cours de mission, `allocations.completed_commercial_scope` et `completed_contract_*` figent la nature commerciale du passé déjà réalisé.
4. **Immutabilité du passé sur Cutover (`R7`)** : les allocations confirmées ne sont jamais supprimées en cours de route — la portion passée passe en `completed`, la portion future en `released`, et le remplacement pointe vers l'ancienne via `cutover_from_allocation_id`.
5. **Traçabilité honnête des approbations (`P1.5`)** : si le Staffing Manager force une confirmation sans validation AL préalable, `al_approval_status` enregistre explicitement `'bypassed_by_sm'` (et `staff_approval_status` reste `'pending'`) au lieu de fabriquer un faux `'approved'`.
6. **Cloisonnement `R9` dès la table `briefs`** : chaque brief porte `audience_visibility` (`external_safe` vs `internal_only`), ce qui permet de filtrer structurellement en SQL les vues Account Lead avant même la sérialisation API.
7. **Hooks SI prêts sans sur-ingénierie** : `people.external_hris_id`, `projects.external_crm_id` et `conversation_threads.external_channel_id` / `external_thread_ts` préparent l'intégration HRIS/CRM et supportent déjà Slack Socket Mode en production.
