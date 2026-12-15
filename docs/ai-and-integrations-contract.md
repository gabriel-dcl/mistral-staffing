# Contrat Mistral AI vs Code Déterministe & Mapping Outils Externes

> **Question centrale du brief :** *"Build a working AI-native staffing tool using Mistral tools. Use fictional data and decide where AI adds value."*
> **Notre thèse :** L'IA ne doit **jamais** deviner une disponibilité, un jour ouvré ou un KPI financier. **Le code déterministe et SQL garantissent 100% de la vérité mathématique** ; **Mistral AI élimine 100% de la friction humaine** (langage libre, synonymes de compétences, synthèse d'arbitrages complexes, rédaction de briefs cloisonnés, Q&A analytique).

---

## 1. La frontière exacte : Mistral AI vs Code Déterministe

| Étape du workflow | Rôle de **Mistral AI** | Rôle du **Code Déterministe / SQL** | Modèle & Mécanisme Mistral |
|---|---|---|---|
| **1. Intake AL** *(message libre → demandes typées)* | Parse le message libre (même composite *Scoping + Delivery*) en `Project + Request(s)` structurés ; extrait skills, dates, lieu, volume ; rédige les questions de clarification groupées. | Valide le JSON Schema strict ; applique le contrôle de complétude **`R3`** (`missing_blocking_fields` par `kind`) ; applique les défauts éditables 1-clic. **Zéro bypass possible.** | `mistral-small-latest` · **Structured Outputs (JSON Schema)** (~400–800 ms) |
| **2. Taxonomie & Matching 400+ (Structured Agentic Search)** | Reçoit la taxonomie canonique (~60 `skills`, ~400 tokens) et génère un **plan de recherche structuré** (`primary_skills`, `adjacent_skills` ex. `"Econometrics"` ↔ `"Time Series"`, `bio_keywords` domaine). **Zéro SQL écrit par le LLM.** En cas de 0 candidat, 1 seul tour contrôlé de relaxation. | Exécute la requête SQL blindée sur `person_skills` (`exact` + `adjacent` × `proficiency 1..5`) + **`SQLite FTS5`** sur `people.bio_experience` + filtres durs (`city`, `languages`, `timezone_offset >= 3h`, `exclusive_focus`, `open_to_adhoc`, `FreeBusy`) + capacité `1.0 - PTO - SUM(CONFIRMED)`. **Score 100% explicable.** | `mistral-small-latest` · **Structured Outputs** (mutualisé dans l'appel d'intake → **0 ms extra**) |
| **3. Plans B (couverture partielle)** | Reçoit **uniquement** les combinaisons déjà prouvées mathématiquement valides ; synthétise les trade-offs clairs pour le SM (délai vs continuité vs coût d'overlap handover). | Énumère de manière déterministe les 5 stratégies **`R6`** (Relais max 2 pers. / ≥ 2 sem. / overlap 1–2j+, Senior Advisor 20–30%, Binôme complémentaire, Shift ±1–3 sem., Cross-Region) sans jamais surbooker > 1.0 FTE. | `mistral-large-latest` (~1.5–2.2 s) |
| **4. Collisions, Cutover & Upgrade** | Sur un *Change of Plan* en texte libre, extrait le **patch structuré** (nouvelles dates, indispo staffé, annulation, ajout headcount). | Détecte les collisions `PROPOSED` (`R5`), calcule `cutover_date = max(today, effective_date)`, fige le passé (`completed`), libère le futur (`released`), exécute le re-scan d'upgrade avant kickoff (`R7`). | `mistral-small-latest` · **Structured Outputs** (~400–700 ms) |
| **5. Briefs prêts à l'emploi** | Rédige `client_external` (pour l'AL), `staff_mission` (DM Staffé), `staff_handover` (passation relais/cutover). | **Cloisonnement structurel (`R9`)** : le builder de contexte pour `client_external` applique une **whitelist stricte** — aucune donnée interne (collisions, taux d'occupation, refus Plan B) n'entre dans le prompt ! | `mistral-large-latest` (~1.5–2.5 s) |
| **6. Leadership KPIs & Q&A** | Traduit une question naturelle (*"Quelles régions manquent de Time Series le mois prochain ?"*) en appels d'outils, puis rédige la synthèse executive avec chiffres sourcés. | Exécute 100% des calculs **`R8`** en SQL pur (`get_contract_staffing_kpis`, `get_unfilled_demand_by_region`, `get_latency_and_closing_stats`) + déclenche les alertes proactives sur seuils fixes (`R9`). **Zéro chiffre inventé.** | `mistral-large-latest` · **Function Calling** (~1.5–2.5 s) |

---

## 2. Garde-fous d'ingénierie & Observabilité (code review)

1. **Zero-Hallucination Capacity Invariant** : Mistral ne lit ni ne modifie jamais directement la base de données ; il opère uniquement en entrée (parsing structuré validé par schéma) ou en sortie (synthèse / rédaction sur des résultats déjà validés par le moteur déterministe).
2. **Data Minimization structurelle sur `client_external` (`R9`)** : un serializer dédié (`build_external_safe_context`) filtre les champs avant l'appel Mistral. Impossible pour le LLM de fuiter une collision *Customer Y* ou un refus AL qu'il n'a jamais vus.
3. **Pourquoi Structured Agentic Search (SQL 3NF + FTS5) plutôt que `mistral-embed` OU raw Text-to-SQL** :
   - **Vs embeddings naïfs (anti cargo-cult)** : sur 420 profils structurés, toute la taxonomie (~60 skills) tient dans ~400 tokens. Le Query Expansion donne un matching **100% explicable** (*"skill exact `time_series` 5/5"* ou *"skill adjacent `econometrics` + bio `inventory`"*) au lieu d'un score cosine opaque `0.78`, sans aucun BLOB vectoriel à pré-calculer ni rafraîchir. On n'introduirait `mistral-embed + pgvector` qu'au-delà de **5 000+ profils** avec CVs non structurés.
   - **Vs Text-to-SQL libre** : le LLM n'écrit **jamais** de SQL brut (aucun risque d'oublier `time_off`, `hard_onsite`, `exclusive_focus` ou de boucler 4 fois en démo). Il produit un plan de recherche typé exécuté par notre moteur déterministe (max 1 relaxation contrôlée).
4. **Budget latence optimisé pour la démo live (30 min)** :
   - Le Query Expansion (`primary_skills`, `adjacent_skills`, `bio_keywords`) est mutualisé dans l'appel `mistral-small-latest` d'intake → **0 appel API extra**, démarrage DB en `< 200 ms`.
   - Routing par tâche : `mistral-small-latest` sur les boucles rapides interactives (intake, clarif, query expansion, diff), `mistral-large-latest` uniquement quand le raisonnement ou la qualité rédactionnelle compte (Plans B, Briefs, Leadership Q&A).
5. **Traçabilité & Testabilité** :
   - Chaque appel IA est enregistré dans `activity_log` (`actor_role = 'mistral_ai'`, modèle, latence ms, payload).
   - Tous les tests d'intégration des 9 variantes (`1A–1F`, `2A–2C`) tournent 100% hors-ligne en CI grâce à une interface `MistralClient` injectable.

---

## 3. Mapping complet des outils externes (MVP Réel vs SI Entreprise)

| Catégorie | Outil | Statut dans notre repo | Rôle exact & justification conduite du changement |
|---|---|---|---|
| **Réel (MVP)** | **Mistral API** (`small`, `large`) | **100% réel** | Cœur AI-native : intake & Structured Agentic Search (`mistral-small` Structured Outputs), Plans B, Briefs & Leadership Q&A (`mistral-large` Function Calling). |
| **Réel (MVP, optionnel)** | **Slack (Socket Mode)** | **100% réel derrière `ChannelAdapter`** | Démo split-screen live à Paris (`#staffing-requests`, DMs Staffé, `#leadership-staffing`, Block Kit). Fallback automatique sur **`WebThreadSimulator`** si aucun token `.env` → 0 friction pour le reviewer. |
| **Adapter mocké propre** | **CRM** *(Salesforce / HubSpot)* | **`CRMAdapter` (mock sur seed)** | Ancre `projects.external_crm_id` (nullable). En prod, synchronise `contract_value_usd` et `commercial_stage` (`closed_won`/`closed_lost`) sans ressaisie AL. |
| **Adapter mocké propre** | **HRIS** *(Workday / HiBob)* | **`HRISAdapter` (mock sur seed)** | Ancre `people.external_hris_id`. En prod, synchronise le vivier 400+, la région et les congés fractionnés `time_off`. |
| **Adapter mocké + export réel** | **Google Calendar** | **`CalendarAdapter` (`MockFreeBusy`) + vrai `.ics` / lien GCal** | **Jamais** source de capacité FTE (agenda ≠ charge). Utilisé uniquement pour `FreeBusy` sur les **Workshops 1h (`2A–2C`)** + vrai bouton *"Add to Google Calendar"* / `.ics` (0 OAuth) à la confirmation d'un workshop ou handover. |
| **Migration one-shot** | **Notion** *(As-Is)* | **Script d'import / décommissionnement** | **Pas** d'intégration cible bidirectionnelle : le formulaire Notion est le symptôme de la double saisie As-Is. En conduite du changement, Notion est remplacé par l'intake AI-native après un script de migration one-shot de l'historique. |
| **Volontairement exclu** | **Email client auto** | **Aucun envoi auto** | Sécurité commerciale : le *Client Brief* est livré prêt à copier-coller à l'AL dans Slack/Web pour qu'un humain valide toujours avant tout envoi externe. |
