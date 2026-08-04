# Azure SRE Agent Orchestrator with Teams

This repository contains an Azure SRE Agent orchestration solution with a Microsoft Teams entry point. It includes agent definitions, deployment YAML generation, a Teams proxy Container App, Teams app resources, and Bicep infrastructure.

## Agent Flow

```mermaid
flowchart TD
    User[Teams user] --> Bot[Azure Bot Service]
    Bot --> Proxy[Teams proxy]
    Proxy --> ThreadApi[Azure SRE Agent Thread API]
    ThreadApi --> Orchestrator[sre-orchestrator]

    Orchestrator --> Triage[alert-listing-triage]
    Orchestrator --> Prod[alert-listing-prod]
    Orchestrator --> Stage[alert-listing-stage]
    Orchestrator --> DevTest[alert-listing-devtest]
    Orchestrator --> Rca[investigation-rca]
    Orchestrator --> Report[report-sending]
    Orchestrator --> AlertCreate[alert-creation]
    Orchestrator --> Diagram[diagram-visualisation]
    Orchestrator --> AppApi[investigate-app-api]
    Orchestrator --> DbOther[investigate-db-others]
    Orchestrator --> M365[o365-tenant-alerts]
    Orchestrator --> Health[azure-service-health]
    Health --> HealthPlatform[azure-service-health-platform]
    Health --> HealthProd[azure-service-health-prod]
    Health --> HealthStage[azure-service-health-stage]
    Health --> HealthDevTest[azure-service-health-devtest]
```

## Infrastructure

![Azure SRE Agent Orchestrator Infrastructure](docs/azure-infrastructure-diagram.svg)

## Repository Layout

| Path | Purpose |
|---|---|
| `agents/definitions/` | Source agent configuration YAML files (`agent-*.yaml`). |
| `agents/deploy/` | Generated or deployment-ready agent YAML files (`deploy-*.yaml`). |
| `proxy/` | Teams proxy Container App that validates Bot Framework traffic and calls the SRE Agent Thread API. |
| `teams/` | Teams app manifest, icons, and packaging script. |
| `infra/` | Bicep templates and deployment parameter schema for connector, proxy, and bot resources. |
| `scripts/` | Python deployment and utility scripts. |
| `docs/` | Historical system overview and implementation notes. |

## Configuration

Real tenant, subscription, resource, and app IDs are intentionally not committed. Copy `values.example.env` and replace placeholders locally:

```powershell
Copy-Item values.example.env .env
```

For component-specific scripts, either load `.env` into the shell or set the same variables through your deployment environment.

Important placeholders include:

| Placeholder | Meaning |
|---|---|
| `<SUBSCRIPTION_ID>` | Target Azure subscription. |
| `<TENANT_ID>` | Microsoft Entra tenant ID. |
| `<RESOURCE_GROUP>` | Resource group for the SRE Agent / proxy resources. |
| `<AGENT_NAME>` | Azure SRE Agent resource name. |
| `<AGENT_ENDPOINT_HOST>` | Azure SRE Agent endpoint host, without protocol unless the variable says URL. |
| `<BOT_MSI_CLIENT_ID>` | User-assigned managed identity client ID used by Bot Service / proxy. |
| `<ACR_NAME>` | Azure Container Registry name for the proxy image. |
| `<USER_ASSIGNED_IDENTITY_NAME>` | Managed identity resource name. |

## Common Commands

Run local validation for the full deployment package without changing Azure:

```powershell
.\deploy.ps1 -Check
```

Import values from an existing deployment into a local, git-ignored `.env` file:

```powershell
.\deploy.ps1 -ImportExisting -Subscription <SUBSCRIPTION_ID> -ResourceGroup <RESOURCE_GROUP>
```

Deploy or update the full solution from `.env`:

```powershell
.\deploy.ps1
```

Preview the commands without applying changes:

```powershell
.\deploy.ps1 -DryRun
```

Deploy infra only when no Azure SRE Agent (`Microsoft.App/agents`) exists yet — skips the Teams connector and bot endpoint update, and auto-creates the user-assigned managed identity:

```powershell
.\deploy.ps1 -SkipConnector -SkipAgents -EnvFile .env
```

List configured agents without contacting Azure:

```powershell
python scripts\deploy_agents.py --list
```

Generate deployment YAML locally without deploying:

```powershell
python scripts\deploy_agents.py --dry-run
```

Deploy selected agents after Azure CLI login:

```powershell
python scripts\deploy_agents.py --indices 0 2 3
```

Deploy the Teams proxy image and Container App:

```powershell
python scripts\deploy_proxy.py
```

Build the Teams app package from `teams/`:

```bash
cd teams
cp ../values.example.env .env
# edit .env first
./build.sh
```

## Safety Notes

- Do not commit `.env`, Azure CLI token output, app registration exports, support tickets, generated deployment parameter files, or tenant inventory dumps.
- Keep real values in environment variables, Key Vault, deployment pipeline variables, or local untracked files.

## Validation

```powershell
python -m py_compile scripts\deploy_agents.py scripts\deploy_proxy.py scripts\create_connector.py
python scripts\deploy_agents.py --list
```

Before publishing, scan for accidental identifiers or secrets:

```powershell
Select-String -Path **\*.py,**\*.yaml,**\*.yml,**\*.bicep,**\*.json,**\*.md,**\*.sh -Pattern 'password|client_secret|BEGIN|accessToken'
```

## Contributing

See `CONTRIBUTING.md` and `CODE_OF_CONDUCT.md`.
