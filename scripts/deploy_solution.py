"""
Deploy or validate the Azure SRE Agent Teams solution end to end.

Default behavior deploys infrastructure, proxy, bot, connector, and agent YAMLs.
Use --check to run local validation only; it does not change Azure resources.
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import shlex
import subprocess
import sys
import tempfile
from typing import Iterable


REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
PUBLIC_SRE_AUDIENCE = "59f0a04a-b322-4310-adc9-39ac41e9631e"


def load_env_file(path: pathlib.Path) -> None:
    if not path.exists():
        return

    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


def run(command: list[str], *, dry_run: bool = False, capture: bool = False, check: bool = True) -> str:
    printable = subprocess.list2cmdline(command) if os.name == "nt" else " ".join(shlex.quote(part) for part in command)
    print(f"> {printable}")
    if dry_run:
        return ""

    result = subprocess.run(printable, cwd=REPO_ROOT, text=True, capture_output=capture, shell=True)
    if check and result.returncode != 0:
        if result.stdout:
            print(result.stdout)
        if result.stderr:
            print(result.stderr, file=sys.stderr)
        raise SystemExit(result.returncode)
    return result.stdout.strip() if capture else ""


def command_succeeds(command: list[str], *, dry_run: bool = False) -> bool:
    if dry_run:
        return False
    printable = subprocess.list2cmdline(command) if os.name == "nt" else " ".join(shlex.quote(part) for part in command)
    result = subprocess.run(printable, cwd=REPO_ROOT, text=True, capture_output=True, shell=True)
    return result.returncode == 0


def require_env(names: Iterable[str]) -> dict[str, str]:
    values: dict[str, str] = {}
    missing: list[str] = []
    placeholders: list[str] = []
    for name in names:
        value = os.environ.get(name, "").strip()
        if not value:
            missing.append(name)
        elif "<" in value and ">" in value:
            placeholders.append(name)
        else:
            values[name] = value

    if missing or placeholders:
        if missing:
            print("Missing environment variables: " + ", ".join(missing))
        if placeholders:
            print("Replace placeholder values for: " + ", ".join(placeholders))
        print("Copy values.example.env to .env and fill in real deployment values.")
        raise SystemExit(2)

    return values


def bicep_build(file_name: str) -> None:
    run(["az", "bicep", "build", "--file", str(REPO_ROOT / "infra" / file_name)])


def local_check() -> None:
    print("Running local validation checks")
    for file_name in ["proxy.bicep", "teams-bot.bicep", "connector.bicep", "deploy-connector.bicep"]:
        bicep_build(file_name)

    run([
        sys.executable,
        "-m",
        "py_compile",
        "scripts/deploy_agents.py",
        "scripts/deploy_proxy.py",
        "scripts/create_connector.py",
        "scripts/deploy_solution.py",
    ])
    run([sys.executable, "scripts/deploy_agents.py", "--list"])
    print("Local validation completed")


def az_json(command: list[str]) -> object:
    output = run(command, capture=True)
    return json.loads(output) if output else None


def first_resource(resources: list[dict[str, object]], resource_type: str, name_contains: str = "") -> dict[str, object] | None:
    matches = [resource for resource in resources if str(resource.get("type", "")).lower() == resource_type.lower()]
    if name_contains:
        matches = [resource for resource in matches if name_contains.lower() in str(resource.get("name", "")).lower()]
    return matches[0] if matches else None


def import_existing(args: argparse.Namespace) -> None:
    subscription_id = args.subscription or os.environ.get("AZURE_SUBSCRIPTION_ID", "")
    resource_group = args.resource_group or os.environ.get("RESOURCE_GROUP", "")
    if not subscription_id or not resource_group:
        print("Import requires --subscription and --resource-group, or AZURE_SUBSCRIPTION_ID and RESOURCE_GROUP in the environment.")
        raise SystemExit(2)

    run(["az", "account", "set", "--subscription", subscription_id])
    account = az_json(["az", "account", "show", "-o", "json"])
    resources = az_json(["az", "resource", "list", "--resource-group", resource_group, "-o", "json"])
    assert isinstance(account, dict)
    assert isinstance(resources, list)

    agent = first_resource(resources, "Microsoft.App/agents")
    proxy = first_resource(resources, "Microsoft.App/containerApps", "proxy")
    bot = first_resource(resources, "Microsoft.BotService/botServices")
    acr = first_resource(resources, "Microsoft.ContainerRegistry/registries")
    container_env = first_resource(resources, "Microsoft.App/managedEnvironments")
    identity = first_resource(resources, "Microsoft.ManagedIdentity/userAssignedIdentities", "sreagent") or first_resource(resources, "Microsoft.ManagedIdentity/userAssignedIdentities")

    missing = [
        name for name, resource in {
            "SRE Agent": agent,
            "Teams proxy Container App": proxy,
            "Bot Service": bot,
            "Container Registry": acr,
            "Container Apps Environment": container_env,
            "Managed Identity": identity,
        }.items() if resource is None
    ]
    if missing:
        print("Could not import all required resources: " + ", ".join(missing))
        raise SystemExit(2)

    proxy_details = az_json(["az", "containerapp", "show", "--name", str(proxy["name"]), "--resource-group", resource_group, "-o", "json"])
    bot_details = az_json(["az", "bot", "show", "--name", str(bot["name"]), "--resource-group", resource_group, "-o", "json"])
    identity_details = az_json(["az", "identity", "show", "--name", str(identity["name"]), "--resource-group", resource_group, "-o", "json"])
    agent_details = az_json(["az", "resource", "show", "--name", str(agent["name"]), "--resource-group", resource_group, "--resource-type", "Microsoft.App/agents", "-o", "json"])
    assert isinstance(proxy_details, dict)
    assert isinstance(bot_details, dict)
    assert isinstance(identity_details, dict)
    assert isinstance(agent_details, dict)

    fqdn = proxy_details.get("properties", {}).get("configuration", {}).get("ingress", {}).get("fqdn", "")
    bot_properties = bot_details.get("properties", {})
    agent_properties = agent_details.get("properties", {})
    client_id = identity_details.get("clientId") or bot_properties.get("msaAppId", "")
    tenant_id = str(account.get("tenantId", ""))

    env_values = {
        "AZURE_SUBSCRIPTION_ID": subscription_id,
        "TENANT_ID": tenant_id,
        "RESOURCE_GROUP": resource_group,
        "LOCATION": str(proxy.get("location") or container_env.get("location") or "eastus2"),
        "SRE_AGENT_NAME": str(agent["name"]),
        "SRE_PLATFORM_URL": str(agent_properties.get("agentEndpoint") or os.environ.get("SRE_PLATFORM_URL", "https://<AGENT_ENDPOINT_HOST>")),
        "SRE_PLATFORM_AUDIENCE": PUBLIC_SRE_AUDIENCE,
        "AAD_APP_CLIENT_ID": str(bot_properties.get("msaAppId") or client_id),
        "BOT_ID": str(bot_properties.get("msaAppId") or client_id),
        "BOT_SERVICE_NAME": str(bot["name"]),
        "BOT_DOMAIN": str(fqdn),
        "BOT_NAME": str(bot_properties.get("displayName") or "AUT SRE Agent"),
        "MICROSOFT_APP_TYPE": str(bot_properties.get("msaAppType") or "UserAssignedMsi"),
        "MICROSOFT_APP_TENANT_ID": str(bot_properties.get("msaAppTenantId") or tenant_id),
        "RESOURCE_SUFFIX": "sre-agent",
        "PROXY_APP_NAME": str(proxy["name"]),
        "CONTAINER_APPS_ENVIRONMENT": str(container_env["name"]),
        "ACR_NAME": str(acr["name"]),
        "MSI_CLIENT_ID": str(client_id),
        "USER_ASSIGNED_IDENTITY_NAME": str(identity["name"]),
        "USER_ASSIGNED_IDENTITY_RESOURCE_ID": str(identity["id"]),
        "TEAMS_CONNECTOR_NAME": os.environ.get("TEAMS_CONNECTOR_NAME", "sre-teams-connector"),
        "CONNECTOR_IDENTITY_RESOURCE_ID": str(identity["id"]),
    }

    env_path = REPO_ROOT / args.env_file
    lines = [
        "# Generated by scripts/deploy_solution.py --import-existing.",
        "# This file is intentionally ignored by git.",
        "",
    ]
    lines.extend(f'{key}="{value}"' if " " in value else f"{key}={value}" for key, value in env_values.items())
    env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Imported existing deployment values to {env_path}")
    if "<" in env_values["SRE_PLATFORM_URL"]:
        print("SRE_PLATFORM_URL could not be inferred from Azure Resource Manager. Edit .env and set it to the Azure SRE Agent endpoint before full deployment.")


def deploy(args: argparse.Namespace) -> None:
    skip_connector = getattr(args, "skip_connector", False)
    required = [
        "AZURE_SUBSCRIPTION_ID",
        "TENANT_ID",
        "RESOURCE_GROUP",
        "LOCATION",
        "ACR_NAME",
        "PROXY_APP_NAME",
        "BOT_SERVICE_NAME",
        "USER_ASSIGNED_IDENTITY_NAME",
    ]
    if not skip_connector:
        required.extend(["SRE_AGENT_NAME", "SRE_PLATFORM_URL"])
    values = require_env(required)

    resource_group = values["RESOURCE_GROUP"]
    location = values["LOCATION"]
    acr_name = values["ACR_NAME"]
    proxy_app_name = values["PROXY_APP_NAME"]
    bot_service_name = values["BOT_SERVICE_NAME"]
    identity_name = values["USER_ASSIGNED_IDENTITY_NAME"]
    sre_platform_url = values.get("SRE_PLATFORM_URL", "https://placeholder.invalid").rstrip("/")
    container_env_name = os.environ.get("CONTAINER_APPS_ENVIRONMENT", "cae-sre-proxy")
    container_image = f"{acr_name}.azurecr.io/sre-teams-proxy:latest"

    run(["az", "account", "set", "--subscription", values["AZURE_SUBSCRIPTION_ID"]], dry_run=args.dry_run)
    run(["az", "group", "create", "--name", resource_group, "--location", location], dry_run=args.dry_run)

    if command_succeeds(["az", "identity", "show", "--name", identity_name, "--resource-group", resource_group, "-o", "none"], dry_run=args.dry_run):
        print(f"Managed identity exists: {identity_name}")
    else:
        run(["az", "identity", "create", "--name", identity_name, "--resource-group", resource_group, "--location", location], dry_run=args.dry_run)

    identity_resource_id = os.environ.get("USER_ASSIGNED_IDENTITY_RESOURCE_ID") or run(
        ["az", "identity", "show", "--name", identity_name, "--resource-group", resource_group, "--query", "id", "-o", "tsv"],
        dry_run=args.dry_run, capture=True,
    ) or f"/subscriptions/{values['AZURE_SUBSCRIPTION_ID']}/resourceGroups/{resource_group}/providers/Microsoft.ManagedIdentity/userAssignedIdentities/{identity_name}"

    client_id = os.environ.get("AAD_APP_CLIENT_ID") or run(
        ["az", "identity", "show", "--name", identity_name, "--resource-group", resource_group, "--query", "clientId", "-o", "tsv"],
        dry_run=args.dry_run, capture=True,
    ) or "<PENDING_CLIENT_ID>"

    if command_succeeds(["az", "acr", "show", "--name", acr_name, "--resource-group", resource_group, "-o", "none"], dry_run=args.dry_run):
        print(f"ACR exists: {acr_name}")
    else:
        run(["az", "acr", "create", "--name", acr_name, "--resource-group", resource_group, "--location", location, "--sku", "Basic", "--admin-enabled", "false"], dry_run=args.dry_run)

    run(["az", "acr", "build", "--registry", acr_name, "--resource-group", resource_group, "--image", "sre-teams-proxy:latest", str(REPO_ROOT / "proxy")], dry_run=args.dry_run)

    if command_succeeds(["az", "containerapp", "env", "show", "--name", container_env_name, "--resource-group", resource_group, "-o", "none"], dry_run=args.dry_run):
        print(f"Container Apps environment exists: {container_env_name}")
    else:
        run(["az", "containerapp", "env", "create", "--name", container_env_name, "--resource-group", resource_group, "--location", location], dry_run=args.dry_run)

    acr_id = run(["az", "acr", "show", "--name", acr_name, "--resource-group", resource_group, "--query", "id", "-o", "tsv"], dry_run=args.dry_run, capture=True)
    principal_id = run(["az", "identity", "show", "--name", identity_name, "--resource-group", resource_group, "--query", "principalId", "-o", "tsv"], dry_run=args.dry_run, capture=True)
    if not args.dry_run:
        run(["az", "role", "assignment", "create", "--assignee-object-id", principal_id, "--assignee-principal-type", "ServicePrincipal", "--role", "AcrPull", "--scope", acr_id], check=False)

    proxy_params = {
        "environmentName": {"value": container_env_name},
        "proxyAppName": {"value": proxy_app_name},
        "containerImage": {"value": container_image},
        "srePlatformUrl": {"value": sre_platform_url},
        "srePlatformAudience": {"value": PUBLIC_SRE_AUDIENCE},
        "microsoftAppId": {"value": client_id},
        "microsoftAppType": {"value": "UserAssignedMSI"},
        "microsoftAppTenantId": {"value": values["TENANT_ID"]},
        "userAssignedIdentityResourceId": {"value": identity_resource_id},
        "userAssignedIdentityClientId": {"value": client_id},
        "acrLoginServer": {"value": f"{acr_name}.azurecr.io"},
        "location": {"value": location},
    }
    proxy_outputs = deploy_bicep("proxy.bicep", resource_group, proxy_params, "proxy-solution", args.dry_run)
    proxy_fqdn = proxy_outputs.get("proxyFqdn", {}).get("value", f"{proxy_app_name}.example.invalid")
    proxy_url = proxy_outputs.get("proxyUrl", {}).get("value", f"https://{proxy_fqdn}")
    proxy_endpoint = proxy_outputs.get("proxyMessagesEndpoint", {}).get("value", f"{proxy_url}/api/messages")

    bot_params = {
        "resourceBaseName": {"value": bot_service_name},
        "botAadAppClientId": {"value": client_id},
        "botAppDomain": {"value": proxy_fqdn},
        "botDisplayName": {"value": os.environ.get("BOT_NAME", "AUT SRE Agent")},
        "microsoftAppType": {"value": os.environ.get("MICROSOFT_APP_TYPE", "UserAssignedMsi")},
        "microsoftAppTenantId": {"value": values["TENANT_ID"]},
        "microsoftAppManagedIdentityResourceId": {"value": identity_resource_id},
    }
    deploy_bicep("teams-bot.bicep", resource_group, bot_params, "teams-bot", args.dry_run)

    bot_service_id = f"/subscriptions/{values['AZURE_SUBSCRIPTION_ID']}/resourceGroups/{resource_group}/providers/Microsoft.BotService/botServices/{bot_service_name}"
    if skip_connector:
        print("Skipping Teams connector deploy and bot endpoint update (--skip-connector).")
    else:
        connector_params = {
            "agentName": {"value": values["SRE_AGENT_NAME"]},
            "connectorName": {"value": os.environ.get("TEAMS_CONNECTOR_NAME", "sre-teams-connector")},
            "botServiceId": {"value": bot_service_id},
            "managedIdentityId": {"value": identity_resource_id},
        }
        deploy_bicep("deploy-connector.bicep", resource_group, connector_params, "teams-connector", args.dry_run)

    if not args.skip_agents and not skip_connector:
        run([sys.executable, "scripts/deploy_agents.py"], dry_run=args.dry_run)

    if not args.dry_run and not skip_connector:
        run(["az", "bot", "update", "--name", bot_service_name, "--resource-group", resource_group, "--endpoint", proxy_endpoint])
        run([sys.executable, "-c", f"import json,urllib.request; print(json.load(urllib.request.urlopen('{proxy_url}/health', timeout=20)))"])

    print("Deployment flow completed")


def deploy_bicep(file_name: str, resource_group: str, params: dict[str, object], deployment_name: str, dry_run: bool) -> dict[str, object]:
    template = REPO_ROOT / "infra" / file_name
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as handle:
        json.dump(params, handle)
        params_file = handle.name
    try:
        output = run([
            "az",
            "deployment",
            "group",
            "create",
            "--name",
            deployment_name,
            "--resource-group",
            resource_group,
            "--template-file",
            str(template),
            "--parameters",
            f"@{params_file}",
            "--query",
            "properties.outputs",
            "-o",
            "json",
        ], dry_run=dry_run, capture=True)
    finally:
        os.unlink(params_file)

    return json.loads(output) if output else {}


def main() -> None:
    parser = argparse.ArgumentParser(description="Deploy the Azure SRE Agent Teams solution end to end.")
    parser.add_argument("--env-file", default=".env", help="Path to a local env file. Defaults to .env.")
    parser.add_argument("--import-existing", action="store_true", help="Import values from existing Azure resources into the env file.")
    parser.add_argument("--subscription", help="Azure subscription ID/name to import or deploy against.")
    parser.add_argument("--resource-group", help="Azure resource group name to import from.")
    parser.add_argument("--check", action="store_true", help="Run local validation only; no Azure changes.")
    parser.add_argument("--dry-run", action="store_true", help="Print deployment commands without executing them.")
    parser.add_argument("--skip-agents", action="store_true", help="Deploy infrastructure only; skip SRE agent apply calls.")
    parser.add_argument("--skip-connector", action="store_true", help="Skip Teams connector Bicep and bot endpoint update. Use when no SRE Agent resource exists yet.")
    args = parser.parse_args()

    load_env_file(REPO_ROOT / args.env_file)
    if args.import_existing:
        import_existing(args)
    elif args.check:
        local_check()
    else:
        deploy(args)


if __name__ == "__main__":
    main()