"""
Deploy the SRE Teams Proxy — end-to-end.

Steps:
  1. Create an Azure Container Registry (or reuse existing)
  2. Build & push the Docker image
  3. Find/create a Container Apps Environment
  4. Deploy the proxy Container App via Bicep
  5. Update the Bot Service messaging endpoint to the proxy
  6. Verify health endpoint

Usage:
    python deploy_proxy.py [--build-only] [--skip-bot-update]
"""

import json
import os
import subprocess
import sys
import tempfile
import time

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))


def env_value(name, default=""):
    value = os.environ.get(name, default)
    if value and "<" in value and ">" in value:
        print(f"FATAL: Replace placeholder for {name} before deploying the proxy.")
        sys.exit(1)
    return value

# ---------------------------------------------------------------------------
# Configuration — edit these or set as env vars
# ---------------------------------------------------------------------------
SUBSCRIPTION = env_value("AZURE_SUBSCRIPTION", os.environ.get("AZURE_SUBSCRIPTION_ID", "<SUBSCRIPTION_ID>"))
RESOURCE_GROUP = env_value("RESOURCE_GROUP", "<RESOURCE_GROUP>")
LOCATION = env_value("LOCATION", "eastus2")
PROXY_APP_NAME = env_value("PROXY_APP_NAME", "sre-teams-proxy")

# ACR
ACR_NAME = env_value("ACR_NAME", "<ACR_NAME>")
ACR_IMAGE = f"{ACR_NAME}.azurecr.io/sre-teams-proxy:latest"

# SRE Agent platform
SRE_PLATFORM_URL = os.environ.get(
    "SRE_PLATFORM_URL",
    "https://<AGENT_ENDPOINT_HOST>"
).rstrip("/")
SRE_PLATFORM_AUDIENCE = "59f0a04a-b322-4310-adc9-39ac41e9631e"

# Bot / Managed Identity
MSI_CLIENT_ID = env_value("MSI_CLIENT_ID", os.environ.get("AAD_APP_CLIENT_ID", os.environ.get("BOT_ID", "<BOT_MSI_CLIENT_ID>")))
USER_ASSIGNED_IDENTITY_NAME = env_value("USER_ASSIGNED_IDENTITY_NAME", "<USER_ASSIGNED_IDENTITY_NAME>")
MSI_RESOURCE_ID = env_value(
    "USER_ASSIGNED_IDENTITY_RESOURCE_ID",
    (
        f"/subscriptions/{SUBSCRIPTION}/resourceGroups/{RESOURCE_GROUP}"
        "/providers/Microsoft.ManagedIdentity/userAssignedIdentities"
        f"/{USER_ASSIGNED_IDENTITY_NAME}"
    ),
)
TENANT_ID = env_value("TENANT_ID", os.environ.get("MICROSOFT_APP_TENANT_ID", "<TENANT_ID>"))
BOT_NAME = env_value("BOT_SERVICE_NAME", "<BOT_SERVICE_NAME>")


def run(cmd, capture=True, check=True):
    """Run a command and return stdout."""
    print(f"\n  > {cmd}")
    result = subprocess.run(cmd, shell=True, capture_output=capture, text=True)
    if check and result.returncode != 0:
        print(f"  FAILED (exit {result.returncode})")
        if result.stderr:
            print(f"  stderr: {result.stderr[:1000]}")
        sys.exit(1)
    return result.stdout.strip() if capture else ""


def main():
    build_only = "--build-only" in sys.argv
    skip_bot = "--skip-bot-update" in sys.argv

    print("=" * 60)
    print("SRE Teams Proxy — Deployment")
    print("=" * 60)

    if "<" in SRE_PLATFORM_URL or ">" in SRE_PLATFORM_URL:
        print("FATAL: Set SRE_PLATFORM_URL before deploying the proxy.")
        sys.exit(1)

    # Ensure correct subscription
    run(f"az account set --subscription {SUBSCRIPTION}")

    # -----------------------------------------------------------------------
    # Step 1: Create ACR if needed
    # -----------------------------------------------------------------------
    print("\n[1] Container Registry...")
    existing = run(f"az acr show --name {ACR_NAME} --resource-group {RESOURCE_GROUP} -o tsv --query name 2>nul", check=False)
    if not existing or existing != ACR_NAME:
        print(f"    Creating ACR: {ACR_NAME}")
        run(f"az acr create --name {ACR_NAME} --resource-group {RESOURCE_GROUP} --location {LOCATION} --sku Basic --admin-enabled false")
    else:
        print(f"    ACR exists: {ACR_NAME}")

    # -----------------------------------------------------------------------
    # Step 2: Build & push Docker image
    # -----------------------------------------------------------------------
    print("\n[2] Building & pushing Docker image...")
    proxy_dir = os.path.join(REPO_ROOT, "proxy")
    run(f"az acr build --registry {ACR_NAME} --resource-group {RESOURCE_GROUP} --image sre-teams-proxy:latest {proxy_dir}")
    print(f"    Image: {ACR_IMAGE}")

    if build_only:
        print("\n--build-only specified, stopping here.")
        return

    # -----------------------------------------------------------------------
    # Step 3: Grant ACR pull permission to managed identity
    # -----------------------------------------------------------------------
    print("\n[3] Granting ACR pull permission to managed identity...")
    acr_id = run(f"az acr show --name {ACR_NAME} --resource-group {RESOURCE_GROUP} --query id -o tsv")
    msi_principal_id = run(
        f"az identity show --name {USER_ASSIGNED_IDENTITY_NAME} "
        f"--resource-group {RESOURCE_GROUP} --query principalId -o tsv"
    )
    run(
        f"az role assignment create --assignee-object-id {msi_principal_id} "
        f"--assignee-principal-type ServicePrincipal "
        f"--role AcrPull --scope {acr_id} 2>nul",
        check=False,
    )
    print(f"    AcrPull granted to principal {msi_principal_id}")

    # -----------------------------------------------------------------------
    # Step 4: Find or create Container Apps Environment
    # -----------------------------------------------------------------------
    print("\n[4] Container Apps Environment...")
    env_name = run(
        f"az containerapp env list --resource-group {RESOURCE_GROUP} "
        f"--query \"[0].name\" -o tsv 2>nul",
        check=False,
    )
    if not env_name:
        env_name = "cae-sre-proxy"
        print(f"    Creating environment: {env_name}")
        run(
            f"az containerapp env create --name {env_name} "
            f"--resource-group {RESOURCE_GROUP} --location {LOCATION}"
        )
    else:
        print(f"    Using existing environment: {env_name}")

    # -----------------------------------------------------------------------
    # Step 5: Deploy proxy via Bicep
    # -----------------------------------------------------------------------
    print("\n[5] Deploying proxy Container App via Bicep...")
    bicep_path = os.path.join(REPO_ROOT, "infra", "proxy.bicep")
    deployment_name = f"proxy-{int(time.time())}"

    params = {
        "environmentName": {"value": env_name},
        "proxyAppName": {"value": PROXY_APP_NAME},
        "containerImage": {"value": ACR_IMAGE},
        "srePlatformUrl": {"value": SRE_PLATFORM_URL},
        "srePlatformAudience": {"value": SRE_PLATFORM_AUDIENCE},
        "microsoftAppId": {"value": MSI_CLIENT_ID},
        "microsoftAppType": {"value": "UserAssignedMSI"},
        "microsoftAppTenantId": {"value": TENANT_ID},
        "userAssignedIdentityResourceId": {"value": MSI_RESOURCE_ID},
        "userAssignedIdentityClientId": {"value": MSI_CLIENT_ID},
        "acrLoginServer": {"value": f"{ACR_NAME}.azurecr.io"},
        "location": {"value": LOCATION},
    }
    params_json = json.dumps(params)

    # Write params to temp file to avoid shell quoting issues
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
        json.dump(params, f)
        params_file = f.name

    deploy_output = run(
        f'az deployment group create '
        f'--name {deployment_name} '
        f'--resource-group {RESOURCE_GROUP} '
        f'--template-file "{bicep_path}" '
        f'--parameters @"{params_file}" '
        f'--query "properties.outputs" -o json'
    )
    os.unlink(params_file)

    try:
        outputs = json.loads(deploy_output)
        proxy_fqdn = outputs["proxyFqdn"]["value"]
        proxy_url = outputs["proxyUrl"]["value"]
        proxy_endpoint = outputs["proxyMessagesEndpoint"]["value"]
    except (json.JSONDecodeError, KeyError) as e:
        print(f"    Warning: Could not parse outputs: {e}")
        # Fallback: query the app directly
        proxy_fqdn = run(
            f"az containerapp show --name {PROXY_APP_NAME} "
            f"--resource-group {RESOURCE_GROUP} "
            f"--query properties.configuration.ingress.fqdn -o tsv"
        )
        proxy_url = f"https://{proxy_fqdn}"
        proxy_endpoint = f"{proxy_url}/api/messages"

    print(f"    Proxy FQDN: {proxy_fqdn}")
    print(f"    Proxy URL:  {proxy_url}")
    print(f"    Messages:   {proxy_endpoint}")

    # -----------------------------------------------------------------------
    # Step 6: Verify health
    # -----------------------------------------------------------------------
    print("\n[6] Verifying proxy health...")
    for attempt in range(6):
        time.sleep(10)
        try:
            import urllib.request
            req = urllib.request.Request(f"{proxy_url}/health")
            resp = urllib.request.urlopen(req, timeout=10)
            health = json.loads(resp.read())
            print(f"    Health: {health}")
            break
        except Exception as e:
            print(f"    Attempt {attempt+1}/6: {e}")
    else:
        print("    WARNING: Health check failed, container may still be starting")

    # -----------------------------------------------------------------------
    # Step 7: Update Bot Service messaging endpoint
    # -----------------------------------------------------------------------
    if skip_bot:
        print("\n[7] Skipping Bot Service update (--skip-bot-update)")
    else:
        print(f"\n[7] Updating Bot Service messaging endpoint to proxy...")
        run(
            f"az bot update --name {BOT_NAME} --resource-group {RESOURCE_GROUP} "
            f'--endpoint "{proxy_endpoint}"'
        )
        print(f"    Bot endpoint updated to: {proxy_endpoint}")
        # Verify
        current = run(
            f"az bot show --name {BOT_NAME} --resource-group {RESOURCE_GROUP} "
            f"--query properties.endpoint -o tsv"
        )
        print(f"    Verified: {current}")

    # -----------------------------------------------------------------------
    # Summary
    # -----------------------------------------------------------------------
    print("\n" + "=" * 60)
    print("DEPLOYMENT COMPLETE")
    print("=" * 60)
    print(f"""
Proxy Container App: {PROXY_APP_NAME}
Proxy URL:           {proxy_url}
Messages Endpoint:   {proxy_endpoint}
Health Endpoint:     {proxy_url}/health

Bot Service:         {BOT_NAME}
Bot Endpoint:        {proxy_endpoint}

Architecture:
  Teams User  -->  Bot Service  -->  {proxy_endpoint}
                                         |
                                    SRE Teams Proxy
                                         |
                                    {SRE_PLATFORM_URL}/api/v1/threads
                                         |
                                    SRE Agent (7 sub-agents)

Next steps:
  1. Test in Teams: send a message to the AUT SRE Agent bot
  2. Check logs:    az containerapp logs show --name {PROXY_APP_NAME} --resource-group {RESOURCE_GROUP} --follow
  3. If issues:     az containerapp logs show --name {PROXY_APP_NAME} --resource-group {RESOURCE_GROUP} --type system

To revert (point bot back to SRE platform):
  az bot update --name {BOT_NAME} --resource-group {RESOURCE_GROUP} \\
    --endpoint "{SRE_PLATFORM_URL}/api/messages"
""")

    # Clean up temp file
    try:
        os.remove(params_file)
    except OSError:
        pass


if __name__ == "__main__":
    main()
