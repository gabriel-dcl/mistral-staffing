-- Mistral Staffing — 19-Table 3NF SQLite / FTS5 Schema (Postgres-ready ANSI SQL)
-- Source of truth: docs/data-schema.md

PRAGMA foreign_keys = ON;

-- Cluster 1: Shared Taxonomies (Skills, Jobs & Languages)
CREATE TABLE IF NOT EXISTS skills (
    id              TEXT PRIMARY KEY,
    slug            TEXT NOT NULL UNIQUE,
    display_name    TEXT NOT NULL,
    category        TEXT NOT NULL,
    is_canonical    INTEGER NOT NULL DEFAULT 1,
    created_at      TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_skills_category ON skills(category, is_canonical);

CREATE TABLE IF NOT EXISTS jobs (
    id              TEXT PRIMARY KEY,
    slug            TEXT NOT NULL UNIQUE,
    display_name    TEXT NOT NULL,
    aliases         TEXT NOT NULL DEFAULT '',
    created_at      TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS job_skills (
    job_id          TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    skill_id        TEXT NOT NULL REFERENCES skills(id) ON DELETE CASCADE,
    weight          REAL NOT NULL DEFAULT 1.0 CHECK (weight > 0),
    PRIMARY KEY (job_id, skill_id)
);
CREATE INDEX IF NOT EXISTS idx_job_skills_skill ON job_skills(skill_id, weight);

CREATE TABLE IF NOT EXISTS languages (
    code            TEXT PRIMARY KEY,
    display_name    TEXT NOT NULL
);

-- Cluster 2: Talent Pool & Availability
CREATE TABLE IF NOT EXISTS people (
    id                          TEXT PRIMARY KEY,
    external_hris_id            TEXT UNIQUE,
    full_name                   TEXT NOT NULL,
    email                       TEXT NOT NULL UNIQUE,
    slack_user_id               TEXT,
    role_title                  TEXT NOT NULL,
    seniority                   TEXT NOT NULL CHECK (seniority IN ('mid', 'senior', 'staff', 'principal')),
    region                      TEXT NOT NULL CHECK (region IN ('EMEA', 'NA', 'APAC', 'LATAM')),
    city                        TEXT NOT NULL,
    timezone_offset_utc         REAL NOT NULL,
    bio_experience              TEXT NOT NULL,
    open_to_adhoc               INTEGER NOT NULL DEFAULT 1,
    max_adhoc_hours_per_week    REAL NOT NULL DEFAULT 4.0,
    max_concurrent_projects     INTEGER NOT NULL DEFAULT 3,
    is_active                   INTEGER NOT NULL DEFAULT 1,
    created_at                  TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_people_region_city ON people(region, city, is_active);

CREATE VIRTUAL TABLE IF NOT EXISTS people_fts USING fts5(
    person_id UNINDEXED,
    role_title,
    bio_experience
);

CREATE TABLE IF NOT EXISTS person_skills (
    person_id       TEXT NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    skill_id        TEXT NOT NULL REFERENCES skills(id),
    proficiency     INTEGER NOT NULL CHECK (proficiency BETWEEN 1 AND 5),
    PRIMARY KEY (person_id, skill_id)
);
CREATE INDEX IF NOT EXISTS idx_person_skills_skill ON person_skills(skill_id, proficiency);

CREATE TABLE IF NOT EXISTS person_languages (
    person_id       TEXT NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    language_code   TEXT NOT NULL REFERENCES languages(code),
    level           TEXT NOT NULL CHECK (level IN ('conversational', 'fluent', 'native')),
    PRIMARY KEY (person_id, language_code)
);
CREATE INDEX IF NOT EXISTS idx_person_languages_code ON person_languages(language_code, level);

CREATE TABLE IF NOT EXISTS time_off (
    id                  TEXT PRIMARY KEY,
    person_id           TEXT NOT NULL REFERENCES people(id),
    start_date          TEXT NOT NULL,
    end_date            TEXT NOT NULL,
    fte_unavailable     REAL NOT NULL DEFAULT 1.0 CHECK (fte_unavailable > 0 AND fte_unavailable <= 1.0),
    reason              TEXT NOT NULL CHECK (reason IN ('pto', 'sick', 'training', 'unavailable')),
    created_at          TEXT NOT NULL DEFAULT (datetime('now')),
    CHECK (end_date >= start_date)
);
CREATE INDEX IF NOT EXISTS idx_time_off_person_dates ON time_off(person_id, start_date, end_date);

-- Cluster 3: Commercial Demand & Staffing Requests
CREATE TABLE IF NOT EXISTS projects (
    id                      TEXT PRIMARY KEY,
    external_crm_id         TEXT UNIQUE,
    customer_name           TEXT NOT NULL,
    title                   TEXT NOT NULL,
    account_lead_name       TEXT NOT NULL,
    account_lead_slack_id   TEXT,
    commercial_stage        TEXT NOT NULL DEFAULT 'pipeline'
                            CHECK (commercial_stage IN ('pipeline', 'signed', 'active', 'closed_won', 'closed_lost', 'cancelled')),
    contract_value_usd      REAL,
    contract_start_date     TEXT,
    contract_end_date       TEXT,
    exclusive_focus         INTEGER NOT NULL DEFAULT 0,
    priority_override       INTEGER,
    created_at              TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at              TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS staffing_requests (
    id                           TEXT PRIMARY KEY,
    project_id                   TEXT NOT NULL REFERENCES projects(id),
    preceded_by_request_id       TEXT REFERENCES staffing_requests(id),
    kind                         TEXT NOT NULL CHECK (kind IN ('workshop', 'scoping', 'delivery')),
    commercial_scope             TEXT NOT NULL CHECK (commercial_scope IN ('customer_contract', 'pre_sales', 'internal')),
    status                       TEXT NOT NULL DEFAULT 'needs_info'
                                 CHECK (status IN ('needs_info', 'ready', 'proposed', 'partial', 'confirmed', 'unfilled', 'cancelled')),
    headcount_needed             INTEGER NOT NULL DEFAULT 1 CHECK (headcount_needed >= 1),
    fte_per_slot                 REAL NOT NULL DEFAULT 1.0 CHECK (fte_per_slot >= 0 AND fte_per_slot <= 1.0),
    adhoc_hours                  REAL DEFAULT 0.0,
    start_date                   TEXT,
    end_date                     TEXT,
    workshop_datetime_utc        TEXT,
    region                       TEXT CHECK (region IN ('EMEA', 'NA', 'APAC', 'LATAM', 'GLOBAL')),
    city                         TEXT,
    work_mode                    TEXT CHECK (work_mode IN ('remote_ok', 'hybrid', 'hard_onsite')),
    min_seniority                TEXT CHECK (min_seniority IN ('mid', 'senior', 'staff', 'principal')),
    skills_summary               TEXT NOT NULL DEFAULT '',
    search_expansion_json        TEXT NOT NULL DEFAULT '{}',
    missing_blocking_fields_json TEXT NOT NULL DEFAULT '[]',
    assumed_defaults_json        TEXT NOT NULL DEFAULT '{}',
    non_blocking_warnings_json   TEXT NOT NULL DEFAULT '[]',
    exclusive_focus              INTEGER NOT NULL DEFAULT 0,
    created_at                   TEXT NOT NULL DEFAULT (datetime('now')),
    ready_at                     TEXT,
    first_proposed_at            TEXT,
    confirmed_at                 TEXT,
    unfilled_since               TEXT,
    updated_at                   TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_requests_status_region ON staffing_requests(status, region, start_date, end_date);
CREATE INDEX IF NOT EXISTS idx_requests_project ON staffing_requests(project_id);

CREATE TABLE IF NOT EXISTS request_skills (
    request_id          TEXT NOT NULL REFERENCES staffing_requests(id) ON DELETE CASCADE,
    skill_id            TEXT NOT NULL REFERENCES skills(id),
    requirement_type    TEXT NOT NULL DEFAULT 'must_have' CHECK (requirement_type IN ('must_have', 'nice_to_have')),
    weight              REAL NOT NULL DEFAULT 1.0 CHECK (weight > 0),
    PRIMARY KEY (request_id, skill_id)
);
CREATE INDEX IF NOT EXISTS idx_request_skills_skill ON request_skills(skill_id, requirement_type);

CREATE TABLE IF NOT EXISTS request_languages (
    request_id          TEXT NOT NULL REFERENCES staffing_requests(id) ON DELETE CASCADE,
    language_code       TEXT NOT NULL REFERENCES languages(code),
    min_level           TEXT NOT NULL DEFAULT 'fluent' CHECK (min_level IN ('conversational', 'fluent', 'native')),
    PRIMARY KEY (request_id, language_code)
);

-- Cluster 4: Plans B, Allocations & Approvals
CREATE TABLE IF NOT EXISTS staffing_plans (
    id                      TEXT PRIMARY KEY,
    request_id              TEXT NOT NULL REFERENCES staffing_requests(id),
    strategy                TEXT NOT NULL CHECK (strategy IN (
                                'nominal', 'relay', 'senior_advisor', 'complementary_pair',
                                'date_shift', 'cross_region', 'upgrade_rescan'
                            )),
    title                   TEXT NOT NULL,
    rationale_md            TEXT NOT NULL,
    requested_start_date    TEXT,
    requested_end_date      TEXT,
    proposed_start_date     TEXT,
    proposed_end_date       TEXT,
    fit_score               REAL NOT NULL DEFAULT 0.0,
    client_brief_draft      TEXT,
    al_approval_status      TEXT NOT NULL DEFAULT 'draft'
                            CHECK (al_approval_status IN ('draft', 'sent_to_al', 'approved', 'bypassed_by_sm', 'rejected', 'superseded')),
    al_rejection_reason     TEXT,
    created_at              TEXT NOT NULL DEFAULT (datetime('now')),
    decided_at              TEXT
);

CREATE TABLE IF NOT EXISTS allocations (
    id                          TEXT PRIMARY KEY,
    request_id                  TEXT NOT NULL REFERENCES staffing_requests(id),
    plan_id                     TEXT REFERENCES staffing_plans(id),
    slot_index                  INTEGER NOT NULL DEFAULT 1 CHECK (slot_index >= 1),
    person_id                   TEXT NOT NULL REFERENCES people(id),
    start_date                  TEXT NOT NULL,
    end_date                    TEXT NOT NULL,
    allocated_fte               REAL NOT NULL CHECK (allocated_fte >= 0 AND allocated_fte <= 1.0),
    adhoc_hours                 REAL NOT NULL DEFAULT 0.0,
    role_in_slot                TEXT NOT NULL DEFAULT 'primary'
                                CHECK (role_in_slot IN ('primary', 'relay_outgoing', 'relay_incoming', 'senior_advisor', 'support')),
    is_handover_overlap         INTEGER NOT NULL DEFAULT 0,
    status                      TEXT NOT NULL DEFAULT 'draft'
                                CHECK (status IN ('draft', 'proposed', 'confirmed', 'completed', 'released', 'cancelled')),
    staff_approval_status       TEXT NOT NULL DEFAULT 'pending'
                                CHECK (staff_approval_status IN ('pending', 'approved', 'declined_with_constraint')),
    staff_feedback              TEXT,
    cutover_from_allocation_id  TEXT REFERENCES allocations(id),
    completed_commercial_scope  TEXT CHECK (completed_commercial_scope IN ('customer_contract', 'pre_sales', 'internal')),
    completed_contract_start    TEXT,
    completed_contract_end      TEXT,
    created_at                  TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at                  TEXT NOT NULL DEFAULT (datetime('now')),
    CHECK (end_date >= start_date)
);
CREATE INDEX IF NOT EXISTS idx_allocations_person_active ON allocations(person_id, status, start_date, end_date);
CREATE INDEX IF NOT EXISTS idx_allocations_request_slot ON allocations(request_id, slot_index, status);

-- Cluster 5: Briefs, ChannelAdapter Threads, Audit & Leadership Alerts
CREATE TABLE IF NOT EXISTS briefs (
    id                  TEXT PRIMARY KEY,
    project_id          TEXT NOT NULL REFERENCES projects(id),
    request_id          TEXT REFERENCES staffing_requests(id),
    recipient_person_id TEXT REFERENCES people(id),
    recipient_role      TEXT NOT NULL CHECK (recipient_role IN ('client_external', 'staff_mission', 'staff_handover')),
    audience_visibility TEXT NOT NULL CHECK (audience_visibility IN ('external_safe', 'internal_only')),
    content_md          TEXT NOT NULL,
    version             INTEGER NOT NULL DEFAULT 1,
    created_at          TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS leadership_alerts (
    id                      TEXT PRIMARY KEY,
    alert_type              TEXT NOT NULL CHECK (alert_type IN ('unfilled_threshold', 'regional_tension', 'staffing_latency_spike', 'weekly_digest')),
    region                  TEXT,
    severity                TEXT NOT NULL CHECK (severity IN ('warning', 'critical')),
    summary_md              TEXT NOT NULL,
    metrics_snapshot_json   TEXT NOT NULL DEFAULT '{}',
    status                  TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'acknowledged', 'actioned')),
    directive_note          TEXT,
    delivered_via           TEXT NOT NULL DEFAULT 'web' CHECK (delivered_via IN ('slack', 'web', 'both')),
    created_at              TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS conversation_threads (
    id                  TEXT PRIMARY KEY,
    thread_purpose      TEXT NOT NULL CHECK (thread_purpose IN ('al_intake', 'staff_checkin', 'leadership_alert')),
    project_id          TEXT REFERENCES projects(id),
    allocation_id       TEXT REFERENCES allocations(id),
    person_id           TEXT REFERENCES people(id),
    alert_id            TEXT REFERENCES leadership_alerts(id),
    channel_type        TEXT NOT NULL CHECK (channel_type IN ('slack', 'web_simulator')),
    external_channel_id TEXT,
    external_thread_ts  TEXT,
    created_at          TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS thread_messages (
    id                  TEXT PRIMARY KEY,
    thread_id           TEXT NOT NULL REFERENCES conversation_threads(id),
    sender_role         TEXT NOT NULL CHECK (sender_role IN ('account_lead', 'staffing_manager', 'staff', 'leadership', 'assistant')),
    sender_name         TEXT NOT NULL,
    content             TEXT NOT NULL,
    structured_payload  TEXT,
    external_message_ts TEXT,
    created_at          TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS activity_log (
    id                  TEXT PRIMARY KEY,
    entity_type         TEXT NOT NULL CHECK (entity_type IN ('project', 'request', 'allocation', 'plan', 'alert')),
    entity_id           TEXT NOT NULL,
    event_type          TEXT NOT NULL,
    actor_role          TEXT NOT NULL,
    payload_json        TEXT NOT NULL DEFAULT '{}',
    created_at          TEXT NOT NULL DEFAULT (datetime('now'))
);
