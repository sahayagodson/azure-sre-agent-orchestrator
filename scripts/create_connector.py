import json
import os
import subprocess
import sys

import requests

API_VERSION = "2025-05-01-preview"

REQUIRED_ENV = [
    "AZURE_SUBSCRIPTION_ID",
    "RESOURCE_GROUP",
    "SRE_AGENT_NAME",
    "BOT_SERVICE_NAME",
    "CONNECTOR_IDENTITY_RESOURCE_ID",
    "BOT_ID",
    "TENANT_ID",
]


def require_env(name):
    value = os.environ.get(name)
    if not value:
        print(f"Missing required environment variable: {name}")
        sys.exit(1)
    return value


for env_name in REQUIRED_ENV:
    require_env(env_name)

subscription_id = os.environ["AZURE_SUBSCRIPTION_ID"]
resource_group = os.environ["RESOURCE_GROUP"]
agent_name = os.environ["SRE_AGENT_NAME"]
connector_name = os.environ.get("TEAMS_CONNECTOR_NAME", "sre-teams-connector")
location = os.environ.get("LOCATION", "eastus2")
bot_name = os.environ["BOT_SERVICE_NAME"]
bot_id = os.environ["BOT_ID"]
tenant_id = os.environ["TENANT_ID"]
mi_rid = os.environ["CONNECTOR_IDENTITY_RESOURCE_ID"]

result = subprocess.run("az account get-access-token --query accessToken -o tsv", capture_output=True, text=True, shell=True)
token = result.stdout.strip()
if not token:
    print(f"Failed to get Azure token: {result.stderr}")
    sys.exit(1)

arm_url = (
    f"https://management.azure.com/subscriptions/{subscription_id}"
    f"/resourceGroups/{resource_group}/providers/Microsoft.App/agents/{agent_name}"
    f"/connectors/{connector_name}?api-version={API_VERSION}"
)
headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

bot_rid = (
    f"/subscriptions/{subscription_id}/resourceGroups/{resource_group}"
    f"/providers/Microsoft.BotService/botServices/{bot_name}"
)

# THE FORMAT FROM THE DUMP: name at top AND inside properties, plus location
inner = {
    "name": connector_name,
    "location": location,
    "properties": {
        "name": connector_name,
        "dataConnectorType": "Teams",
        "dataSource": {
            "botServiceResourceId": bot_rid
        },
        "identity": mi_rid,
        "extendedProperties": {
            "botId": bot_id,
            "tenantId": tenant_id,
            "msaAppType": "UserAssignedMSI",
            "msaAppMSIResourceId": mi_rid,
            "botName": bot_name
        }
    }
}

inner_json = json.dumps(inner, separators=(',', ':'))
body = json.dumps({"dataConnectorEnvelope": inner_json})

print(f"Inner JSON: {inner_json[:200]}...")
print(f"\nBody: {body[:250]}...")

resp = requests.put(arm_url, headers=headers, data=body)
print(f"\nStatus: {resp.status_code}")
print(f"Response: {resp.text}")
