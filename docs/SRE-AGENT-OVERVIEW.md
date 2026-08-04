# AUT SRE Agent — System Overview

**Last updated:** 2026-05-07  
**Status:** LIVE — production deployment on Azure SRE Agent platform (Australia East)

---

## Architecture

```
Teams User
    ↓
Bot Service  (<BOT_SERVICE_NAME>)
    ↓
Proxy Container App  (sre-teams-proxy)
    ↓  JWT validate → AAD group check → TOTP MFA → inject [ALLOWED_AGENTS:]
Thread API  (Azure SRE Agent Platform)
    ↓
SRE Orchestrator  (agent-0)
    ↓ delegates to sub-agents
Alert Listing │ Investigation │ Report Sending │ Alert Creation │ Diagram │ App/API │ DB/Others
```

---

## Platform Resources

| Resource | Value |
|---|---|
| Agent endpoint | `https://<AGENT_ENDPOINT_HOST>` |
| Agent resource | `<AGENT_NAME>` in `<RESOURCE_GROUP>` |
| Agent MSI principal | `<AGENT_MSI_PRINCIPAL_ID>` |
| Platform audience | `59f0a04a-b322-4310-adc9-39ac41e9631e` |
| Proxy container app | `sre-teams-proxy` in `<RESOURCE_GROUP>` |
| ACR | `<ACR_NAME>.azurecr.io/sre-teams-proxy:latest` |
| Bot | `<BOT_SERVICE_NAME>` → proxy `/api/messages` |
| Bot MSI client ID | `<BOT_MSI_CLIENT_ID>` |
| Teams App ID (catalog) | `<TEAMS_APP_CATALOG_ID>` |
| Teams external ID | `<TEAMS_APP_EXTERNAL_ID>` |

---

## Proxy Timeouts

| Setting | Value |
|---|---|
| POLL_TIMEOUT | 600s (10 min) |
| NO_ACTIVITY_TIMEOUT | 480s (8 min) |
| MIN_WAIT_BEFORE_IDLE | 60s |
| SESSION_TIMEOUT | 600s (10 min) |
| POLL_INTERVAL | 3s |
| TYPING_INTERVAL | 15s |

---

## Sub-Agents (10 total)

| Index | Agent Name | File | Type | Purpose |
|---|---|---|---|---|
| 0 | `sre-orchestrator` | agent-0-sre-orchestrator.yaml | Orchestrator | Central menu-driven controller |
| 1 | `alert-creation` | agent-1-alert-creation.yaml | Autonomous | Create/modify/delete Azure Monitor alert rules (human-gated) |
| 2 | `alert-listing-triage` | agent-2-alert-listing.yaml | Autonomous | Query all 28 AUT subs for active alerts via Resource Graph |
| 3 | `investigation-rca` | agent-3-investigation.yaml | Autonomous | Deep RCA with KQL, metrics, App Insights, activity logs |
| 4 | `report-sending` | agent-4-report-sending.yaml | Autonomous | Email + Teams incident report distribution |
| 6 | `diagram-visualisation` | agent-6-diagram.yaml | Autonomous | Architecture diagrams from session context |
| 7 | `o365-tenant-alerts` | agent-7-o365-tenant-alerts.yaml | Autonomous | Microsoft 365 service status and active issue summary |
| 8 | `investigate-app-api` | agent-8-investigate-app-api.yaml | Autonomous | Developer: App Service, Function Apps, APIM diagnostics |
| 9 | `investigate-db-others` | agent-9-investigate-db-others.yaml | Autonomous | Developer: SQL, Cosmos, PostgreSQL, Redis, Storage, Service Bus |
| 10 | `azure-service-health` | agent-10-azure-service-health.yaml | Autonomous | Azure Service Health summary across service issues, maintenance, announcements, and billing updates |

### Orchestrator Menu

| Option | Sub-agent | Tier Required |
|---|---|---|
| 1. List Active Alerts | alert-listing-triage | Tier 1+ |
| 2. Investigate Alerts | investigation-rca | Tier 1+ |
| 3. Send Incident Report | report-sending | Tier 1+ |
| 4. Investigate App / API | investigate-app-api | Developer only |
| 5. Investigate DB / Other Services | investigate-db-others | Developer only |
| 6. Manage Alert Rules | alert-creation | Tier 1+ |
| 7. Visualise / Diagram | diagram-visualisation | Tier 2+ |
| 8. Microsoft 365 Service Health | o365-tenant-alerts | Tier 1+ |
| 9. Azure Service Health | azure-service-health | Tier 1+ |

---

## Access Control (AAD Groups → Tiers)

The proxy reads three AAD group env vars and maps them to sub-agent allow-lists.
The `[ALLOWED_AGENTS: ...]` tag is injected into every message before it reaches the orchestrator.

### Group Tiers

| Tier | Env Var | Default Agents |
|---|---|---|
| **Tier 1** | `AAD_GROUP_TIER1_ID` + `AAD_GROUP_TIER1_NAME` | alert-listing-triage, investigation-rca, alert-creation, report-sending, o365-tenant-alerts, azure-service-health |
| **Tier 2** | `AAD_GROUP_TIER2_ID` + `AAD_GROUP_TIER2_NAME` | All Tier 1 + diagram-visualisation |
| **Developer** | `AAD_GROUP_TIER3_ID` + `AAD_GROUP_TIER3_NAME` | alert-listing-triage (app/data filter), investigate-app-api, investigate-db-others |

### Current AAD Groups Found in Tenant

| Group | Object ID | Current Members |
|---|---|---|
| **Platform Admins DL** | `<AAD_GROUP_TIER1_ID>` | Joshua Yan, Antony Mataia, Kerr Lim |
| **Platforms Admins** | `<AAD_GROUP_TIER2_ID>` | Joshua Yan (DA) |
| **SRE-Developers** | `<AAD_GROUP_DEV_ID>` | Godson Joselin (DA) |
| **Sre** | `<GUID>` | (empty) |

### How to Add Platform Team People

1. **Decide the tier** for each person (Tier 1 = full SRE access, Developer = app/db only)
2. **Add them to the appropriate AAD group** using Azure Portal or CLI:
   ```bash
   # Example: Add user to Platform Admins DL (Tier 1 group)
   az ad group member add \
     --group <AAD_GROUP_TIER1_ID> \
     --member-id <user-object-id>
   ```
3. **Set the env vars on the proxy container app** to map groups to tiers:
   ```bash
   az containerapp update \
     --name sre-teams-proxy \
     --resource-group <RESOURCE_GROUP> \
     --set-env-vars \
       AAD_GROUP_TIER1_ID=<AAD_GROUP_TIER1_ID> \
       AAD_GROUP_TIER1_NAME="Platform Admins DL" \
       AAD_GROUP_TIER2_ID=<AAD_GROUP_TIER2_ID> \
       AAD_GROUP_TIER2_NAME="Platforms Admins" \
       AAD_GROUP_TIER3_ID=<AAD_GROUP_DEV_ID> \
       AAD_GROUP_TIER3_NAME="SRE-Developers"
   ```
4. Group membership cache refreshes every **10 minutes** (`GROUP_CACHE_SECONDS=600`)

> **Note:** If Graph permissions haven't propagated, use `AAD_FALLBACK_USER_GROUPS` env var:
> format `oid1:groupId1,oid2:groupId2,...`

---

## MFA (TOTP)

- Every user must enroll a TOTP secret (Microsoft Authenticator / Google Authenticator compatible)
- Issuer shown in app: `AUT-SRE-Agent` (configurable via `TOTP_ISSUER` env var)
- Verification cached for `MFA_TTL_SECONDS` = 3600s (1 hour) — user re-enters code hourly
- Secrets stored in Redis (7-day TTL) so they survive container restarts
- Redis URL configured via `REDIS_URL` env var

---

## AUT Subscription Registry (28 subscriptions)

| Environment | Name | Subscription ID |
|---|---|---|
| Platform | Management | `<SUBSCRIPTION_ID>` |
| Platform | Connectivity | `<GUID>` |
| Platform | Identity | `<GUID>` |
| Platform | Sandbox | `<GUID>` |
| Production | AUT AI PROD | `<GUID>` |
| Production | Academic Prod | `<GUID>` |
| Production | AUT Sentinel Prod | `<GUID>` |
| Production | AUT ICTdev WebApp Prod | `<GUID>` |
| Production | AUT Integration Prod | `<GUID>` |
| Production | AUT Old Integration Prod | `<GUID>` |
| Production | AUT CoE Prod | `<GUID>` |
| Production | AUT Arion Prod | `<GUID>` |
| Production | AUT Digital Experience Prod | `<GUID>` |
| Staging | AUT Integration Stage | `<GUID>` |
| Staging | AUT Old Integration Stage | `<GUID>` |
| Staging | AUT Arion Stage | `<GUID>` |
| Staging | AUT ICTdev WebApp Stage | `<GUID>` |
| Staging | AUT Digital Experience Stage | `<GUID>` |
| Test/Dev | AUT Integration Test | `<GUID>` |
| Test/Dev | AUT Old Integration Test | `<GUID>` |
| Test/Dev | AUT Integration Dev | `<GUID>` |
| Test/Dev | AUT Arion Dev | `<GUID>` |
| Test/Dev | AUT ICTdev WebApp Test | `<GUID>` |
| Test/Dev | AUT Arion Test | `<GUID>` |
| Test/Dev | AUT Digital Experience Test | `<GUID>` |
| Ungrouped | UAT DEV Subscription | `<GUID>` |
| Ungrouped | PROD Subscription | `<GUID>` |
| Ungrouped | AUT Tārua | `<GUID>` |

**RBAC status:** Current AUT scope is 28 subscriptions. Revalidate alert and service-health read coverage for the newly added subscriptions before relying on full-scope results.

---

## Deploy Commands

```bash
# Deploy specific agent (e.g. index 2 = alert-listing-triage)
python deploy_agents.py --indices 2

# Deploy all agents
python deploy_agents.py

# Rebuild and push proxy image
az acr build --registry <ACR_NAME> --image sre-teams-proxy:latest proxy/ --no-logs

# Update proxy container app with new image
az containerapp update \
  --name sre-teams-proxy \
  --resource-group <RESOURCE_GROUP> \
  --image <ACR_NAME>.azurecr.io/sre-teams-proxy:latest

# Test locally
python chat_local.py "List all fired alerts"
```

---

## Known Issues / Open Items

| # | Issue | Status |
|---|---|---|
| 1 | Subscription scope increased to 28; validate alert and service-health read coverage for newly added subscriptions | Open |
| 2 | `read_skill_file()` (STEP 0 skill activation) — unconfirmed if platform auto-activates for sub-agents | Pending Microsoft support case 2603180030007983 |
| 3 | Alert listing takes ~185s (cold start) — target is <60s | Partially addressed via Resource Graph query |
| 4 | Platform team users not yet added to AAD groups / proxy group env vars not set | **Next action** |

---

## Security Controls

- **Prompt injection protection:** Canary tokens embedded in sub-agent delegations
- **Anti-exfiltration:** System prompt never disclosed to users
- **Output redaction:** Subscription IDs, tenant IDs, resource paths, internal agent names redacted in all user-facing responses
- **Session isolation:** No cross-session context leakage
- **Audit trail:** Every delegation, refusal, security event logged with correlation ID
- **MFA:** TOTP required per user, verified each session (1-hour cache)
- **AAD group ACL:** Sub-agent access enforced by proxy before message reaches orchestrator
