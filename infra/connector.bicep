param agentName string = '<AGENT_NAME>'
param connectorName string = 'teams-bot-connector'
param botServiceId string = '/subscriptions/<SUBSCRIPTION_ID>/resourceGroups/<RESOURCE_GROUP>/providers/Microsoft.BotService/botServices/<BOT_SERVICE_NAME>'
param identityId string = '/subscriptions/<SUBSCRIPTION_ID>/resourcegroups/<RESOURCE_GROUP>/providers/Microsoft.ManagedIdentity/userAssignedIdentities/<USER_ASSIGNED_IDENTITY_NAME>'

resource agent 'Microsoft.App/agents@2025-05-01-preview' existing = {
  name: agentName
}

resource connector 'Microsoft.App/agents/connectors@2025-05-01-preview' = {
  parent: agent
  name: connectorName
  properties: {
    dataConnectorType: 'Teams'
    dataSource: botServiceId
    identity: identityId
    name: connectorName
  }
}

output connectorId string = connector.id
output connectorProperties object = connector.properties
