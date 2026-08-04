"""
Deploy all SRE agents to the Azure SRE Agent platform.
Reads system_prompt from each YAML config file, maps to platform tool names,
and sends deployment YAML via PUT /api/v1/extendedAgent/apply.
"""
import yaml
import os
import subprocess
import sys
import time

ENDPOINT = os.environ.get("SRE_PLATFORM_URL", "https://<AGENT_ENDPOINT_HOST>").rstrip("/")

# Platform tool/skill mappings for each agent
AGENT_CONFIGS = [
    {
        "yaml_file": "agent-0-sre-orchestrator.yaml",
        "name": "sre-orchestrator",
        "agent_type": "Orchestrator",
        "tools": [
            "AskUserQuestion",
        ],
        "allowed_skills": [
            "memory_search",
        ],
        "handoffs": [
            "alert-listing-triage",
            "alert-listing-prod",
            "alert-listing-stage",
            "alert-listing-devtest",
            "investigation-rca",
            "report-sending",
            "alert-creation",
            "diagram-visualisation",
            "investigate-app-api",
            "investigate-db-others",
            "o365-tenant-alerts",
            "azure-service-health",
            "azure-service-health-platform",
            "azure-service-health-prod",
            "azure-service-health-stage",
            "azure-service-health-devtest",
        ],
        "handoff_description": (
            "Central SRE orchestrator. Coordinates sub-agents for alert listing, "
            "investigation, reporting, alert management, diagrams, and "
            "developer-tier app/db investigations plus Microsoft 365 and Azure "
            "service health retrieval."
        ),
    },
    {
        "yaml_file": "agent-1-alert-creation.yaml",
        "name": "alert-creation",
        "agent_type": "Autonomous",
        "tools": [
            "RunAzCliReadCommands",
            "RunAzCliWriteCommands",
            "SearchMemory",
            "AskUserQuestion",
            "ReadFile",
            "GrepSearch",
        ],
        "allowed_skills": [
            "azure_cli_command_executor",
            "memory_search",
        ],
        "handoffs": [],
        "handoff_description": (
            "Human-gated alert creation agent. Creates, modifies, and deletes "
            "Azure Monitor alert rules with mandatory human approval. "
            "Must be invoked directly by an authorised operator."
        ),
    },
    {
        "yaml_file": "agent-2-alert-listing.yaml",
        "name": "alert-listing-triage",
        "agent_type": "Autonomous",
        "tools": [
            "RunAzCliReadCommands",
            "SearchMemory",
            "QueryLogAnalyticsByWorkspaceId",
            "AskUserQuestion",
            "PlotBarChart",
            "ExecutePythonCode",  # Added: enables REST API fallback for alert queries
        ],
        "allowed_skills": [
            "azure_cli_command_executor",
            "memory_search",
            "metrics_and_chart_visualization",
        ],
        "handoffs": [],
        "handoff_description": (
            "Alert listing and triage agent. Queries all active Azure Monitor alerts, "
            "deduplicates by fingerprint, groups by resource, and returns prioritised "
            "alert groups ranked by severity and blast radius."
        ),
    },
    {
        "yaml_file": "agent-3-investigation.yaml",
        "name": "investigation-rca",
        "agent_type": "Autonomous",
        "tools": [
            "RunAzCliReadCommands",
            "SearchMemory",
            "QueryLogAnalyticsByWorkspaceId",
            "QueryAppInsightsByResourceId",
            "QueryLogAnalyticsByResourceId",
            "ExecutePythonCode",
            "AskUserQuestion",
            "PlotBarChart",
            "PlotAreaChartWithCorrelation",
        ],
        "allowed_skills": [
            "azure_cli_command_executor",
            "memory_search",
            "metrics_and_chart_visualization",
            "azure_activity_logs",
            "logs_resource_discovery",
            "azure_application_insights",
        ],
        "handoffs": [],
        "handoff_description": (
            "Investigation and root cause analysis agent. Performs deep analysis using "
            "KQL queries, metrics correlation, dependency mapping, and activity log "
            "review. Returns structured RCA with confidence level."
        ),
    },
    {
        "yaml_file": "agent-4-report-sending.yaml",
        "name": "report-sending",
        "agent_type": "Autonomous",
        "tools": [
            "PostTeamsMessage",
            "SendOutlookEmail",
            "SearchMemory",
            "AskUserQuestion",
            "ExecutePythonCode",
        ],
        "allowed_skills": [
            "memory_search",
        ],
        "handoffs": [],
        "handoff_description": (
            "Report sending agent. Compiles investigation findings into structured "
            "incident reports and distributes via Teams and email to the appropriate "
            "distribution lists based on severity."
        ),
    },
    {
        "yaml_file": "agent-6-diagram.yaml",
        "name": "diagram-visualisation",
        "agent_type": "Autonomous",
        "tools": [
            "ExecutePythonCode",
            "PlotBarChart",
            "PlotPieChart",
            "PlotScatter",
            "PlotAreaChartWithCorrelation",
            "PlotHeatmap",
            "CreateFile",
            "SearchMemory",
        ],
        "allowed_skills": [
            "metrics_and_chart_visualization",
            "memory_search",
        ],
        "handoffs": [],
        "handoff_description": (
            "Diagram and visualisation agent. Generates impact diagrams, "
            "architecture diagrams, and incident timelines using Mermaid, "
            "matplotlib, and platform charting tools."
        ),
    },
    {
        "yaml_file": "agent-7-o365-tenant-alerts.yaml",
        "name": "o365-tenant-alerts",
        "agent_type": "Autonomous",
        "tools": [
            "RunAzCliReadCommands",
            "SearchMemory",
            "AskUserQuestion",
            "ExecutePythonCode",
            "PlotBarChart",
        ],
        "allowed_skills": [
            "azure_cli_command_executor",
            "memory_search",
            "metrics_and_chart_visualization",
        ],
        "handoffs": [],
        "handoff_description": (
            "Microsoft 365 tenant alerts agent. Queries Microsoft Graph service "
            "announcement endpoints for active tenant issues and advisories and "
            "returns a compact operator summary."
        ),
    },
    {
        "yaml_file": "agent-10-azure-service-health.yaml",
        "name": "azure-service-health",
        "agent_type": "Autonomous",
        "tools": [
            "RunAzCliReadCommands",
            "SearchMemory",
            "AskUserQuestion",
            "ExecutePythonCode",
            "PlotBarChart",
        ],
        "allowed_skills": [
            "azure_cli_command_executor",
            "memory_search",
            "metrics_and_chart_visualization",
        ],
        "handoffs": [],
        "handoff_description": (
            "Azure Service Health agent. Queries Azure Resource Health event "
            "endpoints across AUT subscriptions and returns grouped service "
            "issues, planned maintenance, announcements, and billing updates."
        ),
    },
    {
        "yaml_file": "agent-8-investigate-app-api.yaml",
        "name": "investigate-app-api",
        "agent_type": "Autonomous",
        "tools": [
            "RunAzCliReadCommands",
            "SearchMemory",
            "QueryLogAnalyticsByWorkspaceId",
            "QueryAppInsightsByResourceId",
            "QueryLogAnalyticsByResourceId",
            "ExecutePythonCode",
            "AskUserQuestion",
            "PlotBarChart",
        ],
        "allowed_skills": [
            "azure_cli_command_executor",
            "memory_search",
            "metrics_and_chart_visualization",
            "azure_application_insights",
            "azure_activity_logs",
            "logs_resource_discovery",
            "web_app_down",
            "web_app_restart",
            "diagnostic_cpu",
            "diagnostic_memory",
            "function_app",
            "linux_webapp_skill",
            "api_management",
        ],
        "handoffs": [],
        "handoff_description": (
            "Developer-tier App/API investigation agent. Read-only diagnostics for "
            "Azure App Service, Function Apps, Azure API Management, and "
            "Application Insights. Refuses non-app resource types."
        ),
    },
    {
        "yaml_file": "agent-9-investigate-db-others.yaml",
        "name": "investigate-db-others",
        "agent_type": "Autonomous",
        "tools": [
            "RunAzCliReadCommands",
            "SearchMemory",
            "QueryLogAnalyticsByWorkspaceId",
            "QueryLogAnalyticsByResourceId",
            "ExecutePythonCode",
            "AskUserQuestion",
            "PlotBarChart",
        ],
        "allowed_skills": [
            "azure_cli_command_executor",
            "memory_search",
            "metrics_and_chart_visualization",
            "azure_activity_logs",
            "logs_resource_discovery",
            "postgresql",
            "cdb_general",
            "redis",
        ],
        "handoffs": [],
        "handoff_description": (
            "Developer-tier DB / data-services investigation agent. Read-only "
            "diagnostics for Azure SQL DB, Cosmos DB, PostgreSQL, MySQL, Redis Cache, "
            "Storage Accounts, and Service Bus. Refuses non-data resource types."
        ),
    },
    {
        "yaml_file": "agent-2a-alert-listing-prod.yaml",
        "name": "alert-listing-prod",
        "agent_type": "Autonomous",
        "tools": [
            "RunAzCliReadCommands",
            "SearchMemory",
        ],
        "allowed_skills": [
            "azure_cli_command_executor",
            "memory_search",
        ],
        "handoffs": [],
        "handoff_description": (
            "Production alert scanner. Queries fired+new alerts from Platform and "
            "Production subscriptions (13 subs). Returns PROD-prefixed alert table. "
            "Part of multi-agent concurrent alert scan."
        ),
    },
    {
        "yaml_file": "agent-2b-alert-listing-stage.yaml",
        "name": "alert-listing-stage",
        "agent_type": "Autonomous",
        "tools": [
            "RunAzCliReadCommands",
            "SearchMemory",
        ],
        "allowed_skills": [
            "azure_cli_command_executor",
            "memory_search",
        ],
        "handoffs": [],
        "handoff_description": (
            "Staging alert scanner. Queries fired+new alerts from Staging "
            "subscriptions (5 subs). Returns STG-prefixed alert table. "
            "Part of multi-agent concurrent alert scan."
        ),
    },
    {
        "yaml_file": "agent-2c-alert-listing-devtest.yaml",
        "name": "alert-listing-devtest",
        "agent_type": "Autonomous",
        "tools": [
            "RunAzCliReadCommands",
            "SearchMemory",
        ],
        "allowed_skills": [
            "azure_cli_command_executor",
            "memory_search",
        ],
        "handoffs": [],
        "handoff_description": (
            "Dev/Test alert scanner. Queries fired+new alerts from Test, Dev, and "
            "Ungrouped subscriptions (10 subs). Returns DEV-prefixed alert table. "
            "Part of multi-agent concurrent alert scan."
        ),
    },
    {
        "yaml_file": "agent-10a-azure-service-health-platform.yaml",
        "name": "azure-service-health-platform",
        "agent_type": "Autonomous",
        "tools": [
            "RunAzCliReadCommands",
            "SearchMemory",
        ],
        "allowed_skills": [
            "azure_cli_command_executor",
            "memory_search",
        ],
        "handoffs": [],
        "handoff_description": (
            "Platform Service Health scanner. Queries Azure Service Health events "
            "from Platform subscriptions (4 subs). Part of multi-agent concurrent "
            "service health scan."
        ),
    },
    {
        "yaml_file": "agent-10b-azure-service-health-prod.yaml",
        "name": "azure-service-health-prod",
        "agent_type": "Autonomous",
        "tools": [
            "RunAzCliReadCommands",
            "SearchMemory",
        ],
        "allowed_skills": [
            "azure_cli_command_executor",
            "memory_search",
        ],
        "handoffs": [],
        "handoff_description": (
            "Production Service Health scanner. Queries Azure Service Health events "
            "from Production subscriptions (9 subs). Part of multi-agent concurrent "
            "service health scan."
        ),
    },
    {
        "yaml_file": "agent-10c-azure-service-health-stage.yaml",
        "name": "azure-service-health-stage",
        "agent_type": "Autonomous",
        "tools": [
            "RunAzCliReadCommands",
            "SearchMemory",
        ],
        "allowed_skills": [
            "azure_cli_command_executor",
            "memory_search",
        ],
        "handoffs": [],
        "handoff_description": (
            "Staging Service Health scanner. Queries Azure Service Health events "
            "from Staging subscriptions (5 subs). Part of multi-agent concurrent "
            "service health scan."
        ),
    },
    {
        "yaml_file": "agent-10d-azure-service-health-devtest.yaml",
        "name": "azure-service-health-devtest",
        "agent_type": "Autonomous",
        "tools": [
            "RunAzCliReadCommands",
            "SearchMemory",
        ],
        "allowed_skills": [
            "azure_cli_command_executor",
            "memory_search",
        ],
        "handoffs": [],
        "handoff_description": (
            "Dev/Test Service Health scanner. Queries Azure Service Health events "
            "from Dev/Test + Ungrouped subscriptions (10 subs). Part of multi-agent "
            "concurrent service health scan."
        ),
    },
]


def get_token():
    if "<" in ENDPOINT or ">" in ENDPOINT:
        print("FATAL: Set SRE_PLATFORM_URL before deploying agents.")
        sys.exit(1)

    result = subprocess.run(
        "az account get-access-token --resource 59f0a04a-b322-4310-adc9-39ac41e9631e --query accessToken -o tsv",
        capture_output=True, text=True, shell=True
    )
    token = result.stdout.strip()
    if not token.startswith("eyJ"):
        print(f"FATAL: Failed to get token: {result.stderr}")
        sys.exit(1)
    return token


def load_yaml_spec(yaml_file):
    with open(yaml_file, 'r', encoding='utf-8') as f:
        doc = yaml.safe_load(f)
    spec = doc['spec']
    return spec['system_prompt'], spec.get('connectors', [])


def build_deployment_yaml(config, system_prompt, connectors=None):
    """Build the YAML string the platform API expects."""
    lines = [
        "kind: AgentConfiguration",
        "spec:",
        f"  name: {config['name']}",
        f"  agent_type: {config['agent_type']}",
        f"  enable_skills: true",
        f"  allow_parallel_tool_calls: true",
    ]

    if config.get('handoff_description'):
        # Escape quotes in handoff_description
        hd = config['handoff_description'].replace('"', '\\"')
        lines.append(f'  handoff_description: "{hd}"')

    lines.append("  tools:")
    for tool in config['tools']:
        lines.append(f"    - {tool}")

    lines.append("  allowed_skills:")
    for skill in config['allowed_skills']:
        lines.append(f"    - {skill}")

    if config.get('handoffs'):
        lines.append("  handoffs:")
        for h in config['handoffs']:
            lines.append(f"    - {h}")

    if connectors:
        lines.append("  connectors:")
        for c in connectors:
            lines.append(f"    - {c}")

    # system_prompt as block scalar
    lines.append("  system_prompt: |")
    for line in system_prompt.split('\n'):
        lines.append(f"    {line}")

    return '\n'.join(lines)


def deploy_agent(yaml_content, token):
    """PUT the deployment YAML to the apply endpoint."""
    import urllib.request
    import urllib.error

    data = yaml_content.encode('utf-8')
    req = urllib.request.Request(
        f"{ENDPOINT}/api/v1/extendedAgent/apply",
        data=data,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "text/plain",
        },
        method="PUT"
    )

    try:
        with urllib.request.urlopen(req) as response:
            body = response.read().decode('utf-8')
            return response.status, body
    except urllib.error.HTTPError as e:
        body = e.read().decode('utf-8')
        return e.code, body


def main():
    import argparse
    parser = argparse.ArgumentParser(description="Deploy SRE agents.")
    parser.add_argument("--indices", type=int, nargs='+', help="A list of agent indices to deploy.")
    parser.add_argument("--yaml-dir", default=os.path.join("agents", "definitions"), help="Directory containing agent definition YAML files.")
    parser.add_argument("--output-dir", default=os.path.join("agents", "deploy"), help="Directory for generated deployment YAML files.")
    parser.add_argument("--list", action="store_true", help="List configured agents and source YAML paths, then exit.")
    parser.add_argument("--dry-run", action="store_true", help="Print the YAML and command instead of executing.")
    args = parser.parse_args()

    repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
    yaml_dir = args.yaml_dir if os.path.isabs(args.yaml_dir) else os.path.join(repo_root, args.yaml_dir)
    output_dir = args.output_dir if os.path.isabs(args.output_dir) else os.path.join(repo_root, args.output_dir)

    if args.list:
        for idx, config in enumerate(AGENT_CONFIGS):
            print(f"{idx}: {config['name']} -> {os.path.join(yaml_dir, config['yaml_file'])}")
        return

    if args.indices:
        indices_to_deploy = args.indices
    else:
        indices_to_deploy = range(len(AGENT_CONFIGS))

    token = None
    if not args.dry_run:
        print("Getting auth token...")
        token = get_token()
        print(f"Token obtained (length={len(token)})\n")

    results = []
    for idx, config in enumerate(AGENT_CONFIGS):
        if idx not in indices_to_deploy:
            continue
        name = config['name']
        yaml_file = os.path.join(yaml_dir, config['yaml_file'])
        print(f"{'='*60}")
        print(f"Agent: {name} ({yaml_file})")

        print(f"  Loading from {yaml_file}...")
        system_prompt, connectors = load_yaml_spec(yaml_file)
        print(f"  System prompt: {len(system_prompt)} chars, connectors: {connectors}")

        print(f"  Building deployment YAML...")
        deployment_yaml = build_deployment_yaml(config, system_prompt, connectors)

        # Save deployment YAML for reference
        os.makedirs(output_dir, exist_ok=True)
        out_file = os.path.join(output_dir, f"deploy-{name}.yaml")
        with open(out_file, 'w', encoding='utf-8') as f:
            f.write(deployment_yaml)
        print(f"  Saved to {out_file}")

        if args.dry_run:
            print(f"  [DRY RUN] Skipping deployment")
            results.append((name, "DRY_RUN", ""))
            continue

        print(f"  Deploying...")
        status, body = deploy_agent(deployment_yaml, token)
        print(f"  Status: {status}")
        print(f"  Response: {body[:300]}")
        results.append((name, status, body[:100]))

        if status == 202:
            print(f"  ACCEPTED")
        else:
            print(f"  FAILED")

        # Small delay between deployments
        time.sleep(1)

    print(f"\n{'='*60}")
    print("DEPLOYMENT SUMMARY")
    print(f"{'='*60}")
    for name, status, body in results:
        marker = "OK" if status == 202 else ("DRY" if status == "DRY_RUN" else "FAIL")
        print(f"  [{marker}] {name}: {status}")


if __name__ == "__main__":
    main()
