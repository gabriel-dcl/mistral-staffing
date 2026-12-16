# Guide d'activation Slack — Mistral Staffing (Socket Mode, 0 ngrok)

L'intégration Slack fonctionne **sans exposer aucun port public** (Socket Mode WebSocket sortant) et bascule automatiquement en **Dry-Run Simulator** dès que les tokens ne sont pas renseignés dans `.env`.

---

## 1. Tester dès maintenant sans workspace Slack (Mode Dry-Run)

Aucune configuration n'est requise. Le backend expose directement les endpoints de simulation branchés sur les **mêmes handlers Block Kit & EventBus** que le mode live :

| Endpoint | Rôle |
|---|---|
| `GET /api/slack/status` | Vérifier le mode actif (`dry_run_simulator` vs `live_socket_mode`) |
| `POST /api/slack/simulate/message` | Envoyer un message AL en channel/thread/DM (T1 → T1b → T2) ou question `#leadership-staffing` (T5) |
| `POST /api/slack/simulate/action` | Cliquer sur un bouton Block Kit (`staff_checkin_accept`, `staff_checkin_decline`, `al_plan_approve`, `al_plan_reject`, `leadership_alert_ack`) |
| `POST /api/slack/simulate/view` | Soumettre une modale de motif de refus |
| `POST /api/slack/simulate/command` | Exécuter `/staffing` ou `/staffing-qa` |
| `GET /api/slack/outbox` | Inspecter toutes les cartes Block Kit émises (y compris en temps réel quand le Staffing Manager propose un plan dans l'UI Web !) |

---

## 2. Brancher un vrai workspace Slack en 60 secondes

1. Ouvrir **[api.slack.com/apps](https://api.slack.com/apps)** → **Create New App** → **From a manifest**.
2. Choisir ton workspace de test et coller intégralement [`docs/slack-app-manifest.yaml`](./slack-app-manifest.yaml).
3. **App-Level Token (`xapp-...`)** : dans *Basic Information → App-Level Tokens → Generate Token and Scopes*, ajouter le scope `connections:write` → copier `SLACK_APP_TOKEN`.
4. **Bot Token (`xoxb-...`)** : dans *Install App → Install to Workspace* → copier `SLACK_BOT_TOKEN`.
5. Créer (ou réutiliser) 4 channels dans ton workspace et inviter `@Mistral Staffing AI` dedans (`/invite @Mistral Staffing AI`) :
   - `#staffing-requests` (demandes Account Lead + validations AL + briefs clients)
   - `#staffing-ops` (tri Staffing Manager : nouvelles demandes prêtes, bouton 1-clic **Proposer Top #1**, deep-links cockpit Web, alertes déclins / cutovers)
   - `#leadership-staffing` (alertes proactives + Q&A KPI T5)
   - `#demo-specialist-dms` *(recommandé en démo solo)* : permet de recevoir tous les DMs Check-in Spécialistes (boutons **Confirmer / Décliner**) dans un seul channel sans créer 5 comptes Slack fictifs !
6. Ajouter ces variables dans `.env` (ne jamais commiter `.env`) :

```env
SLACK_BOT_TOKEN=xoxb-...
SLACK_APP_TOKEN=xapp-...
SLACK_REQUESTS_CHANNEL=C0123456789
SLACK_SM_CHANNEL=C0223344556
SLACK_LEADERSHIP_CHANNEL=C0987654321
SLACK_DEMO_MIRROR_CHANNEL=C0112233445
APP_PUBLIC_URL=http://127.0.0.1:5173
```

7. Installer l'extra optionnel `slack-bolt` et relancer le backend :

```powershell
uv sync --extra slack
uv run uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

8. Vérifier `GET http://127.0.0.1:8000/api/slack/status` → `"mode": "live_socket_mode"` et `"socket_connected": true`.

---

## 3. Scénario de démo Split-Screen (Slack à gauche, Cockpit Web à droite)

1. **Slack `#staffing-requests`** : poster *"Salut, besoin d'un Applied AI Engineer RAG pour BNP en avril-mai à Paris en hybride"*.
   → Le bot répond dans le thread en Block Kit et la fiche apparaît **en direct** dans l'UI Web (SSE).
2. **UI Web (Staffing Manager)** : cliquer **Matcher & Proposer**.
   → Le pont `EventBus` envoie instantanément la carte **Check-in Spécialiste** (boutons *✅ Confirmer / ❌ Décliner*) dans Slack.
3. **Slack (Spécialiste)** : cliquer **✅ Confirmer ma dispo**.
   → La carte se met à jour en place et poste automatiquement la carte **Validation AL (R9-safe)** dans le thread `#staffing-requests`.
4. **Slack (Account Lead)** : cliquer **✅ Approuver & Confirmer**.
   → Auto-confirmation du staffing + récap + génération et livraison automatique du **Client Brief (R9 external-safe)** dans le thread AL et du **Mission Brief** côté Spécialiste.
5. **Slack `#staffing-requests` (même thread)** : *"Finalement changement de plan, on pivote vers un workshop FDE de 3h vendredi !"*
   → Routage automatique **T2 Change of Plan**, cutover R7 et mise à jour live dans le cockpit Web.
6. **Slack `#leadership-staffing` ou `/staffing-qa`** : *"Quel est notre taux de staffing EMEA et notre demande non couverte ce mois-ci ?"*
   → Synthèse KPI sourcée par SQL déterministe (T5).
