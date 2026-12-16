# Contrat Mistral AI vs Code Déterministe & Mapping Outils Externes

> **Question centrale du brief :** *"Build a working AI-native staffing tool using Mistral tools. Use fictional data and decide where AI adds value."*
> **Notre thèse :** L'IA ne doit **jamais** deviner une disponibilité, un jour ouvré, une collision de capacité ou un KPI financier. **Le code déterministe et SQL garantissent 100 % de la vérité mathématique** ; **Mistral AI élimine 100 % de la friction humaine** (langage libre multilingue, traduction métiers ↔ compétences, extraction de changements de plan complexes, rédaction de briefs cloisonnés R9 et Q&A analytique sourcé).

---

## 1. La frontière exacte : Mistral AI vs Code Déterministe (Architecture de production actuelle)

Flotte disciplinée à **2 modèles Mistral** (`mistral-small-latest` pour le routing temps réel et le UX sidecar ; `mistral-large-latest` avec `reasoning_effort="low"` pour toutes les extractions critiques, rédactions cloisonnées et Q&A analytique — voir [`docs/eval-decisions.md`](eval-decisions.md)).

| Étape du workflow | Rôle de **Mistral AI** | Rôle du **Code Déterministe / SQL** | Modèle & Mécanisme Mistral |
|---|---|---|---|
| **0. Step 1 — Routeur unifié (`T1 / T1b / T2`)** | Classe chaque message via `chat.parse(RouterDecision)` en 3 voies mutuellement exclusives : `pure_casual_chat` (réponse collègue 1-hop), `staffing_catalog_search` (requêtes EN pour FTS5), ou `staffing_pass_through`. | Exécute les requêtes FTS5 `search_jobs` + `search_skills` en mémoire (`backend/domains/intake/skill_search.py`). Zéro faux appel d'outil grâce à l'enum structuré. | `mistral-small-latest` · **`chat.parse(RouterDecision)`** (~0.55–0.8s sur casual) |
| **1. Intake initial (`T1`) & Recherche Agentique** | Extrait `Project + Request(s)` composites (`workshop` / `scoping` / `delivery`) à partir des seuls candidats canoniques renvoyés par FTS5 (`primary_skill_slugs`, `adjacent_skill_slugs`, `matched_job_slugs`, `emerging_skills`, `bio_keywords`). **Zéro dump de taxonomie dans le prompt, zéro SQL généré par le LLM.** | Applique la validation **`R1–R3`** (`backend/domains/intake/rules.py`), rejette tout slug non canonique, étend les bundles `jobs → job_skills` en compétences pondérées pures, applique `R8` (`workshop`/`scoping` → `pre_sales`), puis exécute le matching SQL 3NF + FTS5 + capacité (`1.0 - PTO - SUM(CONFIRMED)`). | `mistral-large-latest` (`r=low`) · **`chat.parse(LLMIntakeExtraction)`** |
| **2. Clarifications & Q&A d'offre (`T1b`)** | Émet un diff atomique indépendant de l'ordre (`operations: list[PatchOperation]`, résistant au bug FSM de tri des clés) ou une réponse lecture seule `question_about_request` ancrée sur `<authoritative_current_state>`. | Applique le patch sur l'état DB vivant (`apply_correction_patch()`), protège les demandes confirmées contre toute mutation de brouillon, vérifie `R3`. | `mistral-large-latest` (`r=low`) · **`chat.parse(LLMCorrectionPatch)`** (~6–7s) |
| **3. Plans B & Collisions (`T3` — 100 % Déterministe)** | **Aucun appel LLM.** *(Choix délibéré anti cargo-cult : le calcul de jours ouvrés, d'overlap handover et de non-surbooking appartient au code.)* | Énumère de manière déterministe les stratégies **`R6`** (Plan A direct, Plan B1 Relais max 2 pers. / ≥ 2 sem. / overlap ≥ 1–2j, Plan B2 Senior Advisor `0.25 FTE`, Plan B3 Date Shift +1/+2/+3 sem., Plan B4 Cross-Region ≥ 3h TZ) + détection de collisions `PROPOSED` (`R5`) + détection honnête `UNFILLED` (`backend/domains/staffing/plan_b.py`). | **0 LLM — 100 % Python/SQL** (< 30 ms) |
| **4. Change of Plan & Cutover (`T2`)** | Extrait une liste d'actions atomiques `ActionParam` (`[{key, value}]` sur 14 types d'actions : dates, FTE, headcount, remplacement, compétences, conversion `delivery ↔ workshop`, annulation) ou répond en lecture seule (`question_about_plan`). | Valide l'ancrage sur les personnes/requêtes actives, calcule `cutover_date = max(today, effective_date)`, fige le passé (`completed`), libère le futur (`released`), lance le re-scan d'upgrade pré-kickoff (`R7`, `backend/domains/staffing/cutover/`). | `mistral-large-latest` (`r=low`) · **`chat.parse(LLMChangeOfPlanExtraction)`** (~5.7s) |
| **5. Briefs cloisonnés R9 (`T4`)** | Rédige en parallèle (`ThreadPoolExecutor`) dans la langue détectée du thread (`fr`/`en`) les drafts `client_external`, `staff_mission` et `staff_handover` à partir du contexte blanchi + notes spotlightées. | **Défense en profondeur 3 couches (`R9`)** : (1) whitelist structurelle Python avant le prompt (`sanitizer.py`), (2) XML spotlighting (`<untrusted_free_text_notes>`), (3) **scanner DLP déterministe post-LLM** (`scan_external_brief_for_leaks`) bloquant tout TJM, terme médical, balise XML ou client concurrent avant persistance. | `mistral-large-latest` (`r=low`) · **`chat.parse(LLMBriefOutput)`** (asynchrone post-confirmation) |
| **6. Leadership KPIs & Q&A (`T5`)** | Étape 1 : routeur structuré `chat.parse(LeadershipToolPlan)` (`call_tools` vs `no_tools`) choisissant 1–3 outils SQL KPI en lecture seule (aucune connexion DB ouverte pendant les appels LLM). Étape 2 : synthèse exécutive sourcée + garde-fous R9 anti-flicage. | Exécute 100 % des calculs **`R8/R9`** en SQL pur (`get_contract_staffing_kpis`, `get_unfilled_demand`, `get_systemic_latency_and_closing_stats`, `get_open_leadership_alerts`) dans `backend/domains/analytics/kpis.py`. **Zéro SQL généré par le LLM, zéro chiffre inventé.** | `mistral-large-latest` (`r=low`) · **2-step `chat.parse`** (~5.7s) |
| **7. UX Sidecar — Réponse naturelle de thread** | Reformule le statut déterministe (champs manquants `R3`, mise à jour confirmée) en 1–2 phrases naturelles de collègue (FR/EN). | Garde-fou Python déterministe vérifiant que tous les `missing_blocking_fields` sont mentionnés et relançant poliment le nom du client si absent (`backend/domains/intake/responder.py`). | `mistral-small-latest` · **Chat Completion** (~0.45s) |

---

## 2. Garde-fous d'ingénierie & Observabilité

1. **Zero-Hallucination Capacity Invariant** : Mistral ne lit ni ne modifie jamais directement SQLite ; toute écriture passe par un schéma Pydantic strict et un moteur de règles Python déterministe (`R1–R9`).
2. **Cloisonnement R9 sur toutes les surfaces (API, Briefs, Slack)** :
   - Sur `/api/staffing/queue?include_internal_briefs=false` (vue Account Lead), les refus spécialistes (`declined_allocations`, `staff_feedback`), les plans internes (`draft`/`superseded`/`rejected`, `rationale_md`) et les notices de collision inter-clients sont systématiquement purgés (`backend/domains/staffing/read_models.py`).
   - Sur Slack (`backend/domains/slack/bridge.py`), les DMs spécialistes et briefs internes ne retombent **jamais** sur le thread AL ni sur `#staffing-requests`.
   - Sur `T4 Briefs`, la triple couche (whitelist Layer-1 + spotlighting Layer-2 + scanner DLP Layer-3) garantit `0 %` de fuite externe.
3. **Pourquoi Structured Agentic Search (SQLite 3NF + FTS5) plutôt que `mistral-embed` ou raw Text-to-SQL** :
   - **Vs embeddings naïfs** : le couple `search_jobs` + `search_skills` (SQLite FTS5) découple la taille du prompt de la taille du catalogue (scalable de 56 à 50 000 compétences à taille de prompt constante) tout en offrant un score 100 % explicable (*skill exact `time_series` 5/5 + bio FTS5*). L'ajout d'embeddings vectoriels (`mistral-embed` + `pgvector`) ne se justifie qu'au-delà de 5 000+ profils à CVs non structurés.
   - **Vs Text-to-SQL libre** : aucun risque d'oublier `time_off`, `hard_onsite`, `exclusive_focus` ou de contourner l'isolation R9.
4. **Exécution asynchrone & non-bloquante** :
   - Les briefs T4 sont générés en parallèle (`ThreadPoolExecutor`) en arrière-plan après réponse HTTP/Slack.
   - Le `SlackEventBridge` dispatch ses appels Web API sur un `ThreadPoolExecutor` dédié en `live_socket_mode` (tout en restant synchrone en `dry_run_simulator` pour des tests 100 % déterministes).
   - `T5 LeadershipQAAgent` n'ouvre une connexion SQLite lecture seule que pendant les millisecondes d'exécution des outils SQL, jamais pendant les appels API Mistral.
5. **Traçabilité & Testabilité** :
   - Chaque action métier et appel IA est journalisé dans `activity_log`.
   - 200+ tests CI hors-ligne (`pytest -q`) + 171 cas d'éval dev + 20 cas blind held-out garantissent la non-régression sans clé API requise en CI.

---

## 3. Mapping complet des outils externes (Implémenté dans le repo vs Hooks Entreprise)

| Catégorie | Outil | Statut exact dans ce repo | Rôle & trajectoire d'intégration SI |
|---|---|---|---|
| **Réel (MVP)** | **Mistral API** (`small-latest`, `large-latest`) | **100 % réel** (`backend/core/llm.py`) | Cœur AI-native : Step 1 Router & UX Responder (`Small 4`), `T1/T1b/T2/T4/T5` (`Large 4 r=low`). |
| **Réel (MVP)** | **Slack (Socket Mode + Block Kit)** | **100 % réel derrière `backend/adapters/channel.py` + `backend/domains/slack/`** | Démo split-screen 4 rôles en temps réel sans ngrok (`#staffing-requests`, `#staffing-ops`, `#demo-specialist-dms`, `#leadership-staffing`). Fallback automatique sur `dry_run_simulator` si aucun token `.env` n'est configuré. |
| **Export réel (0 OAuth)** | **Google Calendar / `.ics`** | **100 % réel** (`backend/domains/briefs/ics.py`) | Export `.ics` RFC 5545 téléchargeable + lien *"Add to Google Calendar"* sur chaque affectation/workshop/handover confirmé. *(Un connecteur `FreeBusy` OAuth en lecture seule pour workshops 1h est prévu en phase entreprise — jamais comme source de capacité FTE.)* |
| **Hook schéma (Phase Entreprise)** | **CRM** *(Salesforce / HubSpot)* | **Clé étrangère prête (`projects.external_crm_id`) — pas de connecteur externe actif dans ce MVP** | En production, un connecteur webhook/sync alimente `contract_value_usd` et `commercial_stage` (`closed_won`/`closed_lost`) sans double saisie AL. |
| **Hook schéma (Phase Entreprise)** | **HRIS** *(Workday / HiBob)* | **Clé étrangère prête (`people.external_hris_id`) + table `time_off` — pas de connecteur externe actif dans ce MVP** | En production, synchronise le vivier actif 400+, la région et les congés fractionnés `time_off` (données alimentées par `seed.py` dans ce MVP). |
| **Décommissionnement** | **Notion** *(As-Is)* | **Remplacé par l'intake AI-native** | Le formulaire Notion était le symptôme de la double saisie As-Is : remplacé par le couple chat + formulaire synchronisé en direct (Web & Slack). |
| **Volontairement exclu** | **Envoi automatique d'emails clients** | **Strictement bloqué (`is_draft_only=True`)** | Sécurité commerciale : tout `client_external` brief est livré en brouillon prêt à relire/copier par l'Account Lead — jamais envoyé automatiquement au client. |
