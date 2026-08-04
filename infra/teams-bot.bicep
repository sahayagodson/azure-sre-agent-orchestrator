@description('Base name for the Bot Service resource')
param resourceBaseName string

@description('Managed identity Client ID used as the bot App ID')
param botAadAppClientId string

@description('Agent container app FQDN (no https://)')
param botAppDomain string

@description('Display name shown in Teams')
param botDisplayName string = 'AUT SRE Agent'

@description('Authentication type — UserAssignedMsi for managed identity')
@allowed(['UserAssignedMsi'])
param microsoftAppType string = 'UserAssignedMsi'

@description('Entra tenant ID')
param microsoftAppTenantId string

@description('Full resource ID of the user-assigned managed identity')
param microsoftAppManagedIdentityResourceId string

resource botService 'Microsoft.BotService/botServices@2022-09-15' = {
  name: resourceBaseName
  location: 'global'
  kind: 'azurebot'
  sku: {
    name: 'S1'
  }
  properties: {
    displayName: botDisplayName
    endpoint: 'https://${botAppDomain}/api/messages'
    msaAppId: botAadAppClientId
    msaAppType: microsoftAppType
    msaAppTenantId: microsoftAppTenantId
    msaAppMSIResourceId: microsoftAppManagedIdentityResourceId
  }
}

resource teamsChannel 'Microsoft.BotService/botServices/channels@2022-09-15' = {
  parent: botService
  name: 'MsTeamsChannel'
  location: 'global'
  properties: {
    channelName: 'MsTeamsChannel'
    properties: {
      isEnabled: true
    }
  }
}

output botServiceName string = botService.name
output messagingEndpoint string = botService.properties.endpoint
