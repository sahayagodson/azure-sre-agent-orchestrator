// ---------------------------------------------------------------------------
// Bicep: Deploy the Teams-to-ThreadAPI proxy as an Azure Container App
// Uses the SAME user-assigned managed identity as the SRE Agent platform
// so it can authenticate with both Bot Service and Thread API.
// ---------------------------------------------------------------------------

@description('Location for all resources')
param location string = resourceGroup().location

@description('Name of the Container Apps Environment (must already exist)')
param environmentName string

@description('Name for the proxy Container App')
param proxyAppName string = 'sre-teams-proxy'

@description('Container image to deploy (ACR path)')
param containerImage string

@description('SRE Agent platform URL (no trailing slash)')
param srePlatformUrl string

@description('SRE platform audience for token acquisition')
param srePlatformAudience string = '59f0a04a-b322-4310-adc9-39ac41e9631e'

@description('Bot App ID (the managed identity client ID)')
param microsoftAppId string

@description('Bot App Type')
param microsoftAppType string = 'UserAssignedMSI'

@description('Tenant ID')
param microsoftAppTenantId string

@description('Resource ID of the user-assigned managed identity')
param userAssignedIdentityResourceId string

@description('Client ID of the user-assigned managed identity (same as microsoftAppId)')
param userAssignedIdentityClientId string

@description('Poll interval for Thread API (seconds)')
param pollIntervalSeconds string = '4'

@description('Poll timeout for Thread API (seconds)')
param pollTimeoutSeconds string = '120'

@description('ACR login server (e.g. myacr.azurecr.io)')
param acrLoginServer string = ''

// --- Authorization & MFA ---------------------------------------------------
@description('Object ID of the AAD security group for Tier 1 (read-only / triage) users')
param aadGroupTier1Id string = ''

@description('Display label for the Tier 1 group (shown to users)')
param aadGroupTier1Name string = 'Tier1-Triage'

@description('Comma-separated SRE sub-agent names Tier 1 may invoke')
param aadGroupTier1Agents string = 'alert-listing-triage,investigation-rca,alert-creation,report-sending,o365-tenant-alerts,azure-service-health'

@description('Object ID of the AAD security group for Tier 2 (operators) users')
param aadGroupTier2Id string = ''

@description('Display label for the Tier 2 group')
param aadGroupTier2Name string = 'Tier2-Operators'

@description('Comma-separated SRE sub-agent names Tier 2 may invoke')
param aadGroupTier2Agents string = 'alert-listing-triage,investigation-rca,alert-creation,report-sending,diagram-visualisation,o365-tenant-alerts,azure-service-health'

@description('How long an MFA verification stays valid (seconds)')
param mfaTtlSeconds string = '3600'

@description('Issuer label shown in the user\'s authenticator app')
param totpIssuer string = 'AUT-SRE-Agent'

// Reference the existing Container Apps Environment
resource environment 'Microsoft.App/managedEnvironments@2024-03-01' existing = {
  name: environmentName
}

resource proxyApp 'Microsoft.App/containerApps@2024-03-01' = {
  name: proxyAppName
  location: location
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: {
      '${userAssignedIdentityResourceId}': {}
    }
  }
  properties: {
    managedEnvironmentId: environment.id
    configuration: {
      activeRevisionsMode: 'Single'
      registries: acrLoginServer != '' ? [
        {
          server: acrLoginServer
          identity: userAssignedIdentityResourceId
        }
      ] : []
      ingress: {
        external: true
        targetPort: 3978
        transport: 'http'
        allowInsecure: false
      }
    }
    template: {
      containers: [
        {
          name: 'sre-teams-proxy'
          image: containerImage
          resources: {
            cpu: json('0.5')
            memory: '1Gi'
          }
          env: [
            { name: 'MicrosoftAppId', value: microsoftAppId }
            { name: 'MicrosoftAppType', value: microsoftAppType }
            { name: 'MicrosoftAppTenantId', value: microsoftAppTenantId }
            { name: 'SRE_PLATFORM_URL', value: srePlatformUrl }
            { name: 'SRE_PLATFORM_AUDIENCE', value: srePlatformAudience }
            { name: 'SRE_AGENT_NAME', value: 'sre-orchestrator' }
            { name: 'AZURE_CLIENT_ID', value: userAssignedIdentityClientId }
            { name: 'POLL_INTERVAL_SECONDS', value: pollIntervalSeconds }
            { name: 'POLL_TIMEOUT_SECONDS', value: pollTimeoutSeconds }
            { name: 'PORT', value: '3978' }
            // ---- Auth & MFA ----
            { name: 'AAD_GROUP_TIER1_ID', value: aadGroupTier1Id }
            { name: 'AAD_GROUP_TIER1_NAME', value: aadGroupTier1Name }
            { name: 'AAD_GROUP_TIER1_AGENTS', value: aadGroupTier1Agents }
            { name: 'AAD_GROUP_TIER2_ID', value: aadGroupTier2Id }
            { name: 'AAD_GROUP_TIER2_NAME', value: aadGroupTier2Name }
            { name: 'AAD_GROUP_TIER2_AGENTS', value: aadGroupTier2Agents }
            { name: 'MFA_TTL_SECONDS', value: mfaTtlSeconds }
            { name: 'TOTP_ISSUER', value: totpIssuer }
            { name: 'AUTH_DISABLED', value: 'false' }
          ]
        }
      ]
      scale: {
        minReplicas: 1
        maxReplicas: 3
        rules: [
          {
            name: 'http-scaling'
            http: {
              metadata: {
                concurrentRequests: '20'
              }
            }
          }
        ]
      }
    }
  }
}

output proxyFqdn string = proxyApp.properties.configuration.ingress.fqdn
output proxyUrl string = 'https://${proxyApp.properties.configuration.ingress.fqdn}'
output proxyMessagesEndpoint string = 'https://${proxyApp.properties.configuration.ingress.fqdn}/api/messages'
