# Fake Cases & Variantes (Golden Traces de A à Z)

> **Objectif :** Dérouler 2 cas socles concrets avec leurs **variantes (sous-cas)** de bout en bout, avec de vrais profils fictifs, dates, `% FTE` et montants, pour :
> 1. Vérifier qu'aucun angle mort ne subsiste dans les parcours UX (`A, B, C, D`) ni dans les règles métier (`R1–R9`).
> 2. Dériver directement chaque table/champ du **schéma de données** (zéro champ inutile, zéro oubli).
> 3. Servir de **spécification directe pour les tests d'intégration automatisés**.

---

## Univers de test commun (extrait de 5 profils parmi les 420)

Date courante simulée pour l'exemple écrit : **Lundi 16 février** *(dans le code, toutes les dates du seed seront générées relativement à la vraie date du jour ; ici **Mars = 22 jours ouvrés**, **Avril = 21 jours ouvrés**)*.

| Profil | Région / Ville | Séniorité | Compétences clés | `open_to_adhoc` | Dispo de base (scénario par défaut) |
|---|---|---|---|---|---|
| **Alice Martin** | EMEA · Paris | Senior Applied AI | `Time Series`, `Prophet`, `Temporal Fusion Transformer`, `Forecasting` | `true` | Occupée 75% fév (25% libre), 100% *Client Alpha* jusqu'au **13 mars** (`exclusive_focus = false`), **100% libre dès le 16 mars** |
| **Bruno Rossi** | EMEA · Milan | Staff ML Engineer | `Demand Forecasting`, `ARIMA`, `Time Series`, `Python`, `MLOps` | `true` | **100% libre 1er–31 mars**, congé 1er–10 avril, staffé *Client Beta* dès le 13 avril |
| **Claire Chen** | EMEA · London | Senior Data Scientist | `Statistical Modeling`, `Econometrics`, `Forecasting`, `PyTorch` | `false` | **100% libre 1er mars – 30 avril** |
| **David Kim** | NA · New York (UTC-5) | Principal Time Series | `Time Series`, `DeepAR`, `Large-scale Forecasting` | `true` | **100% libre 1er mars – 30 avril** (overlap EMEA = 4h/jour ouvré) |
| **Elena Vance** | EMEA · Paris | Mid ML Engineer | `Python`, `Data Pipelines`, `Feature Engineering`, `MLOps` | `true` | **100% libre 1er mars – 30 avril** |

---

## CAS SOCLE 1 · Customer X — Time Series Analysis (Composite Scoping + Delivery)

**Message brut initial de l'Account Lead :**
> *"Can we staff two people for Customer X from March 1 to April 30 to work on time series analysis? Can we get part-time help to scope the work before delivery starts?"*

---

### Variante 1A · Nominal 100% dispo (Clarification → Matching direct → Confirmation)
*Variation du vivier :* Alice est libre dès le **1er mars** (pas de conflit *Client Alpha*), Claire est libre 1er mars–30 avril.

1. **Intake (AL → Système)** :
   - Crée 1 `Engagement` (`Customer X — Time Series`) + **2 `Requests` liées (`R1`)** :
     - **`REQ-1`** (`kind: scoping`, `engagement_type: pre_sales`, 1 slot @ défaut `0.25 FTE`, dates manquantes fin fév).
     - **`REQ-2`** (`kind: delivery`, `engagement_type: customer_contract`, 2 slots @ défaut `1.0 FTE`, 1er mars–30 avril, `preceded_by: REQ-1`).
2. **Contrôle complétude (`R3`)** :
   - Statut : **`NEEDS_INFO`** sur `REQ-1` et `REQ-2`.
   - Bloquants manquants : `Lieu (région + remote/onsite)` sur `REQ-1` & `REQ-2`, `Dates exactes` sur `REQ-1`.
   - Défauts présumés éditables en 1 clic : `1.0 FTE` (`REQ-2`), `0.25 FTE` (`REQ-1`).
   - Warning non bloquant : `contract_value` non renseignée.
3. **Clarification (AL)** :
   - AL répond : *"EMEA remote OK, scoping du 19 au 27 fév, contrat estimé $360k"*.
   - Re-check complétude → **`REQ-1` & `REQ-2` passent `READY`**.
   - **Impact KPI intermédiaire (en `READY`)** : `Unfilled Demand Mars (EMEA)` augmente de **`+2.0 FTE`**.
4. **Matching 400+ (Système → SM)** :
   - `REQ-1` (19–27 fév @ 0.25 FTE) → **Alice** (#1 : top skills + 0.25 FTE libre fin fév).
   - `REQ-2` (1er mars–30 avril @ 2 × 1.0 FTE) → **Alice** (#1 : top skills + bonus continuité `REQ-1`) + **Claire** (#2 : skills sémantiques *Forecasting/Econometrics* + 100% libre EMEA).
5. **Option & Validation (`PROPOSED` → `CONFIRMED`)** :
   - SM pose l'option (`PROPOSED`) → Alice & Claire valident → SM confirme (`CONFIRMED`).
6. **Sorties synchronisées** :
   - **AL** : Brief Client consolidé pour *Customer X* (Scoping fév par Alice → Delivery mars–avril par Alice & Claire, mini-bios orientées *Time Series*, zéro donnée interne).
   - **Staffés** : Brief Mission pour Alice & Claire.
   - **Leadership (KPIs live `R8`)** :
     - `Staffed on Customer Contracts` (sur mars) : **`+2 personnes`**, **`+2.0 FTE`** (`REQ-1` = `pre_sales` en fév → exclu des contrats clients).
     - `Contract Value / Staffed FTE` : contrat `$360k` sur 2 mois → valeur mensuelle `$180k/mois` (ACV annualisé `$2.16M/an`) ÷ `2.0 FTE` = **`$1.08M / FTE / an`** (`$90k / FTE / mois`).
     - `Unfilled Demand Mars (EMEA)` : retombe de `+2.0 FTE` à **`0.0 FTE`**.

---

### Variante 1B · Couverture partielle → Plans B → Refus AL #1 → Validation AL #2 (Relais)
*Variation du vivier :* Dispo de base du tableau (Alice occupée jusqu'au **13 mars**, Bruno libre **1er–31 mars**, **Claire déjà staffée ailleurs**).

1. **Qualification identique à 1A** → `REQ-1` & `REQ-2` passent `READY` (`EMEA remote OK`, `$360k`).
2. **Indépendance des Requests (`R1`)** :
   - `REQ-1` (Scoping 19–27 fév @ 0.25 FTE) → Alice est dispo à 25% → **`REQ-1` est `CONFIRMED` tout de suite** ! (Le scoping démarre sans attendre le delivery).
   - `REQ-2` (Delivery 1er mars–30 avril) → **Aucun duo EMEA 100% Time Series dispo sur 2 mois**.
3. **Génération des Plans B (`R6`)** :
   - **Plan B1 · Relais + Binôme complémentaire** :
     - Slot 1 = **Bruno** (1er–20 mars, 1.0 FTE) + **Alice** (16 mars–30 avril, 1.0 FTE) → **5j ouvrés d'overlap handover** (conforme `R6` : max 2 pers., segments ≥ 2 sem, overlap ≥ 1–2j) + continuité scoping d'Alice.
     - Slot 2 = **Elena** (1er mars–30 avril, 1.0 FTE, binôme complémentaire *MLOps / Data Pipelines*).
   - **Plan B2 · Senior Advisor + Delivery** : Alice en advisor `0.25 FTE` dès le 16 mars + 2 ML Engineers EMEA dispos à 100%.
   - **Plan B3 · Shift de dates (+2 sem)** : 16 mars – 15 mai → **Alice** à 100% sans relais + **Elena** (ou autre profil libre).
   - **Plan B4 · Cross-Region** : **David Kim** (NYC, overlap 4h EMEA ≥ 3h, remote OK) sur Slot 1 + Relais Bruno/Alice sur Slot 2.
4. **Boucle de négociation SM ↔ AL (corrigée après Red-Team !)** :
   - SM propose d'abord **Plan B3 (Shift)** avec Brief Client préliminaire → **AL refuse** (*« Deadline ferme du client au 30 avril »*).
   - SM bascule sur **Plan B1 (Relais Bruno→Alice + Elena)** → envoie offre + Brief Client → **AL valide** !
   - Check-in Staffés : Bruno, Alice & Elena valident → SM confirme (`CONFIRMED`).
5. **Sorties synchronisées** :
   - **AL** : Brief Client final valorisant le scoping Alice + relais maîtrisé Bruno→Alice + binôme MLOps Elena.
   - **Staffés** : Brief Mission + **Brief de Handover spécifique Bruno → Alice** (semaine du 16 mars).
   - **Leadership** :
     - `Headcount distinct` sur `REQ-2` (mars) = **3 personnes** (Bruno, Alice, Elena).
     - `Staffed FTE` proratisé sur mars (22j ouvrés) = Bruno (`15/22 = 0.68`) + Alice (`12/22 = 0.55`) + Elena (`22/22 = 1.0`) = **`2.23 FTE`** *(reflète honnêtement les 5 jours d'overlap de passation = `0.23 FTE` d'investissement handover !)*

---

### Variante 1C · Clarification incomplète + Contrainte `hard onsite Paris`
*Variation :* Customer X exige finalement du présentiel à Paris, et l'AL répond incomplètement au 1er tour.

1. Au tour 1 de clarification, l'AL écrit juste *"C'est en EMEA"*.
2. **Zéro bypass (`R3`)** : re-check complétude → toujours `NEEDS_INFO` (manque *remote vs onsite* et *dates exactes du scoping*).
3. Au tour 2, l'AL répond : *"On-site Paris obligatoire, scoping 19–27 fév"*.
4. **`READY`** → le filtrage dur exclut automatiquement :
   - **Plan B4 (David Kim NYC)** : exclu car `hard onsite Paris` (`R6`).
   - **Bruno (Milan)** : exclu ou signalé en contrainte déplacement selon règle ville/pays.
   - Seuls les profils **Paris** (Alice, Elena + autres profils Paris du vivier de 420) remontent !

---

### Variante 1D · Change of Plan AVANT kickoff → Opportunité d'Upgrade (`R7`)
*Point de départ :* Variante **1B confirmée** (Relais Bruno→Alice + Elena, kickoff 1er mars). Date du changement : **24 février** (avant le démarrage du delivery).

1. **Déclencheur (AL)** : *"Customer X repousse finalement le kickoff du delivery au 16 mars → 15 mai."*
2. **Analyse Système (`B`)** :
   - `cutover_date = 24 fév` (aucun passé delivery consommé).
   - Conflit : Bruno n'a pas de conflit sur 16–20 mars, **MAIS** le re-scan du vivier (`R7` — avant kickoff + Plan B existant) détecte une **opportunité d'upgrade** :
     - **Alice est désormais libre à 100% du 16 mars au 15 mai** → **suppression du relais Bruno→Alice !**
     - Et si Claire est libre sur 16 mars–15 mai, elle surclasse Elena en fit *Time Series*.
3. **Arbitrage SM (`C1`)** : SM choisit **Upgrader vers Alice + Claire** (au lieu de garder le relais) → AL valide (client ravi, plus de relais !) → Alice & Claire valident → SM confirme (`D`).
4. **Libération du sortant (`D` / `E2`)** :
   - Les allocations futures de **Bruno** (et Elena) sur `REQ-2` sont **annulées et libérées instantanément** + notification claire aux sortants.
5. **KPIs Leadership** : `Unfilled Demand` recalculé sur mars (`12/22` jours ouvrés) et avril (`21/21`), fin du surcoût FTE d'overlap.

---

### Variante 1E · Change of Plan PENDANT la mission → Indispo Staffé + Cutover du passé (`R7`)
*Point de départ :* Variante **1A confirmée** (Alice + Claire, 1er mars–30 avril). Date du changement : **20 mars** (mission en cours depuis 3 semaines !).

1. **Déclencheur (Staffé `A2`)** : Claire signale une indisponibilité imprévue du **30 mars au 30 avril**.
2. **Analyse Système (`B`)** :
   - `cutover_date = 30 mars`.
   - **Passé gelé (1er–29 mars)** : les 3 semaines réalisées par Alice & Claire sont **immuables** (restent dans les stats mars).
   - **Continuité prioritaire sur Alice (`R7`)** : la mission est en cours → on ne touche PAS à Alice.
   - Recalcul uniquement sur **Slot 2 (30 mars – 30 avril)** → propose **David Kim** (si remote OK) ou **Elena** (EMEA) + **Plan B Advisor** (Alice + Elena).
3. **Validation** : SM arbitre → AL valide le remplacement → remplaçant valide → SM confirme (`D`).
4. **Sorties** : Update Client prêt à envoyer + **Brief Handover Claire → Remplaçant** + KPIs avril mis à jour sans corrompre mars.

---

### Variante 1F · Collision `PROPOSED` + Pénurie `UNFILLED` + Annulation en cours (`Parcours D`)
1. **1F-Collision (`R5` / `D3`)** : Pendant que Bruno est `PROPOSED` sur *Customer X* ($360k, 1–20 mars), une demande *Customer Y* ($120k, kickoff 5 mars) cible Bruno → warning **`⚠ En option sur Customer X ($360k)`** → score d'arbitrage met *Customer X* devant → SM confirme *Customer X* et bascule *Customer Y* sur un Plan B (validé par AL #2). Zéro surbooking > 100%.
2. **1F-Pénurie (`D1`)** : Variante où *Customer X* exige *On-site Tokyo (APAC) + japonais natif + Time Series* et tous les profils APAC correspondants sont déjà `CONFIRMED` à 100% → `0% viable` → passe **`UNFILLED / ESCALATED`** → remonte immédiatement dans `Unfilled Demand Mars (APAC) = +2.0 FTE` + alerte seuil Leadership (`R9`).
3. **1F-Annulation en cours (`D2`)** : *Customer X* annule le contrat le **16 mars** (après 2 semaines de delivery) → **cutover au 16 mars** : 1er–15 mars reste figé en historique réalisé (`CONFIRMED` clôturé au 15 mars), **16 mars–30 avril est libéré instantanément** pour Alice & Claire, retiré d'Unfilled Demand, staffés notifiés.

---

## CAS SOCLE 2 · Prospect Z — Workshop Pre-Sales 1h (Fast-Track + Modulateurs `R2`/`R4`)

**Message brut de l'Account Lead :**
> *"Need a Time Series specialist for a 1-hour pre-sales workshop for Prospect Z next Thursday 2pm CET."*

### Variante 2A · Nominal Fast-Track (Remote, `open_to_adhoc = true`)
- Complétude (`R3` Workshop) : **tous les champs bloquants sont présents** (`Prospect Z`, `jeudi 14h CET`, `1h`, `Time Series`, `EMEA remote` présumé par défaut) → passe **`READY` dès le 1er tour** (zéro question inutile sur un budget contrat !).
- **Alice** est à `1.0 FTE` sur *Client Alpha* (`exclusive_focus = false`, `open_to_adhoc = true`, 0h de workshops cette semaine) → **Éligible en Fast-Track** (badge *« Staffée 100% · dispo call 1h »*).
- Assignation 1-clic → **+0** sur *Staffed on Customer Contracts*, **+0** sur *Contract Value/FTE*, pas de handover lourd.

### Variante 2B · Bloqué par `exclusive_focus` ou `open_to_adhoc = false`
- *Variation :* *Client Alpha* passe en `exclusive_focus = true` (go-live critique en salle de crise).
- **Alice** est **automatiquement bloquée/exclue** malgré son `open_to_adhoc = true`.
- **Claire** (`open_to_adhoc = false`) est **dépriorisée avec warning** (*« Préfère éviter le multi-tasking »*).
- **Bruno** (`open_to_adhoc = true`, non exclusif) remonte **#1** !

### Variante 2C · Workshop On-Site (Déplacement Paris)
- *Variation :* AL ajoute *"On-site chez le prospect à Paris"*.
- Selon `R2`, le workshop on-site bascule d'un `adhoc_hours` non bloquant à un **blocage demi-journée (`0.5j`)** → exclut les profils déjà à `1.0 FTE` plein ce jour-là, ne propose que ceux ayant de la vraie marge disponible (ou libérables).

---

## Nouveaux points d'architecture révélés par ces traces chiffrées

1. **Calcul de `Staffed FTE` pendant un overlap de handover (Variante 1B)** :
   - Pendant les 5 jours d'overlap Bruno + Alice, le slot porte 2 allocations `CONFIRMED` simultanées → le calcul `SUM(allocated_fte × jours_ouvrés_actifs / jours_ouvrés_fenêtre)` gère l'overlap **naturellement** sans cas spécial et rend visible le vrai coût FTE du handover sur le ratio `Contract Value / FTE` !
2. **Normalisation temporelle de `Contract Value / Staffed FTE` (Variante 1A)** :
   - Sur un contrat de `$360k` sur 2 mois, stocker `contract_value` + `start_date` + `end_date` sur `Engagement` permet de calculer de manière transparente la **valeur mensuelle proratisée (`$180k/mois`)** ET la **valeur annualisée ACV (`$2.16M/an`)**, et d'afficher les deux (ou la formule claire en tooltip) dans le dashboard Leadership.
3. **Un `Allocation` porte ses propres `start_date` / `end_date` et `slot_index` + `is_handover`** :
   - C'est ce qui rend possibles en une seule table : les **relais/splits** (1B), le **cutover** sans détruire le passé (1E, 1F-D2), et la **libération propre du sortant** lors d'un upgrade (1D).
4. **Deux champs booléens indispensables validés par 2A–2C** :
   - `Engagement.exclusive_focus` (ou au niveau `Allocation`) + `Person.open_to_adhoc` + `Request.is_onsite` + `Request.adhoc_hours`.
