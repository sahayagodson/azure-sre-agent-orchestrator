#!/bin/bash
set -euo pipefail

# Load environment variables
if [ -f .env ]; then
    set -a
    source .env
    set +a
else
    echo "ERROR: .env file not found. Create it from ../values.example.env first."
    exit 1
fi

echo "=== SRE Agent Teams Bot Build Script ==="
echo "Teams App ID:    $TEAMS_APP_ID"
echo "AAD Client ID:   $AAD_APP_CLIENT_ID"
echo "Bot Domain:      $BOT_DOMAIN"
echo "Bot Name:        $BOT_NAME"
echo "Resource Suffix: $RESOURCE_SUFFIX"
echo "App Type:        $MICROSOFT_APP_TYPE"
echo "Tenant ID:       $MICROSOFT_APP_TENANT_ID"
echo "Resource Group:  $RESOURCE_GROUP"
echo ""

# Step 1: Deploy Bot Service
echo "=== Step 1: Deploying Bot Service ==="
az deployment group create \
  --name sre-agent-bot \
  --resource-group "$RESOURCE_GROUP" \
    --template-file ../infra/teams-bot.bicep \
  --parameters \
    resourceBaseName="bot-${RESOURCE_SUFFIX}" \
    botAadAppClientId="$AAD_APP_CLIENT_ID" \
    botAppDomain="$BOT_DOMAIN" \
    botDisplayName="$BOT_NAME" \
    microsoftAppType="$MICROSOFT_APP_TYPE" \
    microsoftAppTenantId="$MICROSOFT_APP_TENANT_ID" \
    microsoftAppManagedIdentityResourceId="/subscriptions/$(az account show --query id -o tsv)/resourcegroups/${RESOURCE_GROUP}/providers/Microsoft.ManagedIdentity/userAssignedIdentities/$(az resource list -g "$RESOURCE_GROUP" --resource-type Microsoft.ManagedIdentity/userAssignedIdentities --query "[?contains(name,'g4d2')].name" -o tsv)"
echo "Bot Service deployed."

# Step 2: Update manifest template
echo ""
echo "=== Step 2: Building Teams app package ==="
cp manifest.json manifest.tmp.json

# Substitute values using sed
sed -i "s/\${{TEAMS_APP_ID}}/$TEAMS_APP_ID/g" manifest.tmp.json 2>/dev/null || true
sed -i "s/\${{BOT_ID}}/$AAD_APP_CLIENT_ID/g" manifest.tmp.json 2>/dev/null || true

# If the manifest already has hardcoded values, just use it as-is
if grep -q "$TEAMS_APP_ID" manifest.json; then
    echo "Manifest already has correct values."
    cp manifest.json manifest.tmp.json
fi

# Step 3: Create appPackage.zip
rm -f appPackage.zip
zip appPackage.zip manifest.tmp.json color.png outline.png
mv appPackage.zip appPackage.zip

# Rename manifest back
rm -f manifest.tmp.json

echo ""
echo "=== Build complete ==="
echo "appPackage.zip created. Upload it to Teams Admin Center."
