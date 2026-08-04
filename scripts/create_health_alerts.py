"""
Create Azure Service Health alerts for all AUT subscriptions.
5 alert types: Service Issues, Planned Maintenance, Health Advisories,
Security Advisories, Resource Health.
Sends to SRE action groups based on severity.
"""
import json
import subprocess
import sys
import time

MGMT_SUB = "<SUBSCRIPTION_ID>"
RG = "mgmnt-alz-aue-loganalytics-rg"

# Action group IDs
AG_CRITICAL = f"/subscriptions/{MGMT_SUB}/resourceGroups/{RG}/providers/microsoft.insights/actionGroups/ag-critical-central"
AG_HIGH = f"/subscriptions/{MGMT_SUB}/resourceGroups/{RG}/providers/microsoft.insights/actionGroups/ag-high-central"
AG_LOW = f"/subscriptions/{MGMT_SUB}/resourceGroups/{RG}/providers/microsoft.insights/actionGroups/ag-low-info-health-central"

# All 28 AUT subscriptions
ALL_SUBS = [
    "<SUBSCRIPTION_ID>",  # Management
    "<GUID>",  # Connectivity
    "<GUID>",  # Identity
    "<GUID>",  # Sandbox
    "<GUID>",  # AUT AI PROD
    "<GUID>",  # Academic Prod
    "<GUID>",  # AUT Sentinel Prod
    "<GUID>",  # AUT ICTdev WebApp Prod
    "<GUID>",  # AUT Integration Prod
    "<GUID>",  # AUT Old Integration Prod
    "<GUID>",  # AUT CoE Prod
    "<GUID>",  # AUT Arion Prod
    "<GUID>",  # AUT Digital Experience Prod
    "<GUID>",  # AUT Integration Stage
    "<GUID>",  # AUT Old Integration Stage
    "<GUID>",  # AUT Arion Stage
    "<GUID>",  # AUT ICTdev WebApp Stage
    "<GUID>",  # AUT Digital Experience Stage
    "<GUID>",  # AUT Integration Test
    "<GUID>",  # AUT Old Integration Test
    "<GUID>",  # AUT Integration Dev
    "<GUID>",  # AUT Arion Dev
    "<GUID>",  # AUT ICTdev WebApp Test
    "<GUID>",  # AUT Arion Test
    "<GUID>",  # AUT Digital Experience Test
    "<GUID>",  # UAT DEV Subscription
    "<GUID>",  # PROD Subscription
    "<GUID>",  # AUT Tārua
]

SCOPES = [f"/subscriptions/{s}" for s in ALL_SUBS]

TAGS = {
    "ManagedBy": "SREAgent",
    "Source": "ServiceHealth",
    "environment": "prod",
    "costcentre": "110 - ICT",
    "dataclassification": "private",
    "developer": "ICT Infrastructure Services",
    "service": "ALL",
}

# 5 alert definitions
ALERTS = [
    {
        "name": "sre-health-service-issues",
        "description": "Service Issues — Active incidents affecting Azure services used by AUT. Fires on all service impacting events across all 28 subscriptions.",
        "event_type": "Incident",
        "action_groups": [AG_CRITICAL, AG_HIGH],
    },
    {
        "name": "sre-health-planned-maintenance",
        "description": "Planned Maintenance — Upcoming maintenance events that may impact AUT resources. Covers all 28 subscriptions.",
        "event_type": "Maintenance",
        "action_groups": [AG_HIGH, AG_LOW],
    },
    {
        "name": "sre-health-advisories",
        "description": "Health Advisories — Azure service recommendations, deprecations, and feature changes affecting AUT. Covers all 28 subscriptions.",
        "event_type": "Informational",
        "action_groups": [AG_LOW],
    },
    {
        "name": "sre-health-security-advisories",
        "description": "Security Advisories — Security-related notifications for Azure services affecting AUT. Covers all 28 subscriptions.",
        "event_type": "Security",
        "action_groups": [AG_CRITICAL, AG_HIGH],
    },
    {
        "name": "sre-health-resource-health",
        "description": "Resource Health — Fires when any AUT resource becomes unavailable or degraded. Covers all 28 subscriptions.",
        "event_type": "ResourceHealth",
        "action_groups": [AG_CRITICAL, AG_HIGH],
    },
]


def build_service_health_body(alert_def, sub_id):
    """Build the REST API body for a Service Health activity log alert."""
    action_group_refs = [
        {"actionGroupId": ag, "webhookProperties": {}}
        for ag in alert_def["action_groups"]
    ]

    scope = f"/subscriptions/{sub_id}"

    # Service Health alerts use category=ServiceHealth with properties.incidentType
    # Resource Health alerts use category=ResourceHealth
    if alert_def["event_type"] == "ResourceHealth":
        conditions = [
            {"field": "category", "equals": "ResourceHealth"},
            {
                "field": "properties.currentHealthStatus",
                "containsAny": ["Unavailable", "Degraded"],
            },
            {
                "field": "properties.previousHealthStatus",
                "containsAny": ["Available"],
            },
        ]
    else:
        conditions = [
            {"field": "category", "equals": "ServiceHealth"},
            {"field": "properties.incidentType", "equals": alert_def["event_type"]},
        ]

    body = {
        "location": "Global",
        "tags": TAGS,
        "properties": {
            "enabled": True,
            "description": alert_def["description"],
            "scopes": [scope],
            "condition": {"allOf": conditions},
            "actions": {"actionGroups": action_group_refs},
        },
    }
    return body


def ensure_rg_exists(sub_id, rg_name):
    """Create the resource group if it doesn't exist."""
    result = subprocess.run(
        f'az group show --name "{rg_name}" --subscription {sub_id} -o json',
        capture_output=True, text=True, shell=True,
    )
    if result.returncode != 0:
        # Create it
        result2 = subprocess.run(
            f'az group create --name "{rg_name}" --location australiaeast --subscription {sub_id} --tags ManagedBy=SREAgent',
            capture_output=True, text=True, shell=True,
        )
        if result2.returncode != 0:
            return False
    return True


def deploy_alert(alert_def, sub_id, sub_label, rg_name):
    """Deploy a single Service Health alert via REST API."""
    body = build_service_health_body(alert_def, sub_id)
    body_path = f"health-alert-{alert_def['name']}-{sub_id[:8]}.json"
    with open(body_path, "w", encoding="utf-8") as f:
        json.dump(body, f, indent=2)

    alert_name = alert_def["name"]
    url = (
        f"https://management.azure.com/subscriptions/{sub_id}"
        f"/resourceGroups/{rg_name}/providers/Microsoft.Insights"
        f"/activityLogAlerts/{alert_name}?api-version=2020-10-01"
    )

    result = subprocess.run(
        f'az rest --method PUT --url "{url}" --body "@{body_path}"',
        capture_output=True, text=True, shell=True,
    )

    if result.returncode == 0:
        return True
    else:
        print(f"    [FAIL] {result.stderr.strip()[:120]}")
        return False


# Subscription label map
SUB_LABELS = {
    "<SUBSCRIPTION_ID>": "Management",
    "<GUID>": "Connectivity",
    "<GUID>": "Identity",
    "<GUID>": "Sandbox",
    "<GUID>": "AUT-AI-PROD",
    "<GUID>": "Academic-Prod",
    "<GUID>": "Sentinel-Prod",
    "<GUID>": "ICTdev-WebApp-Prod",
    "<GUID>": "Integration-Prod",
    "<GUID>": "Old-Integration-Prod",
    "<GUID>": "CoE-Prod",
    "<GUID>": "Arion-Prod",
    "<GUID>": "Digital-Experience-Prod",
    "<GUID>": "Integration-Stage",
    "<GUID>": "Old-Integration-Stage",
    "<GUID>": "Arion-Stage",
    "<GUID>": "ICTdev-WebApp-Stage",
    "<GUID>": "Digital-Experience-Stage",
    "<GUID>": "Integration-Test",
    "<GUID>": "Old-Integration-Test",
    "<GUID>": "Integration-Dev",
    "<GUID>": "Arion-Dev",
    "<GUID>": "ICTdev-WebApp-Test",
    "<GUID>": "Arion-Test",
    "<GUID>": "Digital-Experience-Test",
    "<GUID>": "UAT-DEV",
    "<GUID>": "PROD",
    "<GUID>": "AUT-Tarua",
}

# RG to use in each sub for health alerts
HEALTH_ALERT_RG = "rg-sre-health-alerts"


def main():
    print("=" * 60)
    print("Creating Service Health Alerts for ALL AUT Subscriptions")
    print(f"Alert types: {len(ALERTS)} | Subscriptions: {len(ALL_SUBS)}")
    print(f"Total alerts to create: {len(ALERTS) * len(ALL_SUBS)}")
    print("=" * 60)

    ok_count = 0
    fail_count = 0
    skip_count = 0

    for sub_id in ALL_SUBS:
        label = SUB_LABELS.get(sub_id, sub_id[:8])
        print(f"\n--- {label} ({sub_id[:8]}...) ---")

        # Ensure RG exists in this sub
        if not ensure_rg_exists(sub_id, HEALTH_ALERT_RG):
            print(f"  [SKIP] Cannot create RG in {label}")
            skip_count += len(ALERTS)
            continue

        for alert_def in ALERTS:
            ok = deploy_alert(alert_def, sub_id, label, HEALTH_ALERT_RG)
            if ok:
                ok_count += 1
                print(f"  [OK] {alert_def['name']}")
            else:
                fail_count += 1

    print("\n" + "=" * 60)
    print("DEPLOYMENT SUMMARY")
    print("=" * 60)
    print(f"  Created:  {ok_count}")
    print(f"  Failed:   {fail_count}")
    print(f"  Skipped:  {skip_count}")
    print(f"  Total:    {ok_count + fail_count + skip_count}")

    if fail_count:
        sys.exit(1)


if __name__ == "__main__":
    main()
