param agentName string = '<AGENT_NAME>'
param connectorName string = 'sre-teams-connector'

param botServiceId string = '/subscriptions/<SUBSCRIPTION_ID>/resourceGroups/<RESOURCE_GROUP>/providers/Microsoft.BotService/botServices/<BOT_SERVICE_NAME>'
param managedIdentityId string = '/subscriptions/<SUBSCRIPTION_ID>/resourcegroups/<RESOURCE_GROUP>/providers/Microsoft.ManagedIdentity/userAssignedIdentities/<USER_ASSIGNED_IDENTITY_NAME>'

resource agent 'Microsoft.App/agents@2025-05-01-preview' existing = {
  name: agentName
}

resource teamsConnector 'Microsoft.App/agents/connectors@2025-05-01-preview' = {
  name: connectorName
  parent: agent
  properties: {
    dataConnectorType: 'Teams'
    dataSource: {
      botServiceResourceId: botServiceId
    }
    identity: managedIdentityId
  }
}
