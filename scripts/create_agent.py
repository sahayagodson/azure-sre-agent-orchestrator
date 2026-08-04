"""
Create the SRE Orchestrator agent on the Azure SRE Agent platform.
Reads agent-0-sre-orchestrator.yaml and maps it to the platform API schema.
"""
import os
import yaml
import json
import subprocess
import sys

ENDPOINT = "https://<AGENT_ENDPOINT_HOST>"

def get_token():
    # On Windows, az CLI is az.cmd — use shell=True to resolve via PATH
    result = subprocess.run(
        "az account get-access-token --resource https://azuresre.ai --query accessToken -o tsv",
        capture_output=True, text=True, shell=True
    )
    return result.stdout.strip()

def load_yaml_agent(filepath):
    with open(filepath, 'r', encoding='utf-8') as f:
        return yaml.safe_load(f)

def build_agent_payload(yaml_doc):
    spec = yaml_doc['spec']
    
    # Map YAML tools to platform tool names
    # The platform uses pre-built tool strings, not OpenAI function definitions
    tools = [
        "RunAzCliReadCommands",
        "SearchMemory",
        "QueryLogAnalyticsByWorkspaceId",
        "QueryAppInsightsByResourceId",
        "AskUserQuestion",
        "PlotBarChart",
        "PlotAreaChartWithCorrelation",
    ]
    
    # Map YAML skills to platform skill IDs
    allowed_skills = [
        "azure_cli_command_executor",
        "memory_search",
        "metrics_and_chart_visualization",
        "azure_activity_logs",
        "logs_resource_discovery",
    ]
    
    # Build the agent payload matching the platform schema
    payload = {
        "name": "sre-orchestrator",
        "instructions": spec['system_prompt'],
        "handoffDescription": spec.get('handoff_description', ''),
        "handoffs": [],
        "tools": tools,
        "mcpTools": [],
        "connectors": [],
        "allowParallelToolCalls": True,
        "agentsAsTools": [
            "alertbaker",
            "Alert-Investigator"
        ],
        "maxReflectionCount": 0,
        "criticPromptPath": "",
        "criticOnHandOff": False,
        "customReflectionNote": "",
        "commonPrompts": [],
        "commonTools": [],
        "disableDocumentRetrieval": False,
        "instructionsOverride": None,
        "enableHandoffPromptOverride": False,
        "handoffPromptOverride": None,
        "userPromptOverride": None,
        "temperature": None,
        "llmModelName": None,
        "llmScenarioType": None,
        "enableVanillaMode": False,
        "enableSkills": True,
        "addSystemSkills": False,
        "allowedSkills": allowed_skills,
        "agentType": "Orchestrator",
        "parameterExtractionAgent": None,
        "orchestrationStartAgents": [],
        "resultSummarizationPrompt": None,
        "nextAgentMappings": [],
        "outputType": None,
        "metadata": {
            "owner": os.environ.get("AGENT_OWNER", "<OWNER_EMAIL>"),
            "version": "1.0",
            "tags": ["sre", "orchestrator", "incident-pipeline"]
        },
        "hooks": None
    }
    
    return payload

def create_agent(payload, token):
    import urllib.request
    
    data = json.dumps(payload).encode('utf-8')
    req = urllib.request.Request(
        f"{ENDPOINT}/api/v1/extendedAgent/apply",
        data=data,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json"
        },
        method="POST"
    )
    
    try:
        with urllib.request.urlopen(req) as response:
            result = json.loads(response.read().decode('utf-8'))
            return response.status, result
    except urllib.error.HTTPError as e:
        error_body = e.read().decode('utf-8')
        return e.code, error_body

if __name__ == "__main__":
    print("1. Getting auth token...")
    token = get_token()
    if not token.startswith("eyJ"):
        print(f"Failed to get token: {token}")
        sys.exit(1)
    print(f"   Token obtained (length={len(token)})")
    
    print("2. Loading YAML config...")
    yaml_doc = load_yaml_agent("agent-0-sre-orchestrator.yaml")
    print(f"   Loaded: {yaml_doc['spec']['name']}")
    
    print("3. Building agent payload...")
    payload = build_agent_payload(yaml_doc)
    
    # Save payload for reference
    with open("agent-0-payload.json", "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
    print("   Payload saved to agent-0-payload.json")
    
    print("4. Creating agent via API...")
    status, result = create_agent(payload, token)
    print(f"   Status: {status}")
    print(f"   Response: {json.dumps(result, indent=2) if isinstance(result, dict) else result[:500]}")
