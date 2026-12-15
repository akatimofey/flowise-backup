"""Flowise resources included in the backup (same set and order as the original script)."""

# category: (read-only API route, expected flow type or None for non-flow records)
ROUTES = {
    'agentflows_v2': ('/chatflows?type=AGENTFLOW', 'AGENTFLOW'),
    'agentflows_v1': ('/chatflows?type=MULTIAGENT', 'MULTIAGENT'),
    'chatflows': ('/chatflows?type=CHATFLOW', 'CHATFLOW'),
    'assistant_flows': ('/chatflows?type=ASSISTANT', 'ASSISTANT'),
    'assistants': ('/assistants', None),
    'tools': ('/tools', None),
    'variables': ('/variables', None),
    'document_stores': ('/document-store/store', None),
}

VERSION_ROUTE = '/version'

LABELS = {
    'agentflows_v2': 'Agentflows V2',
    'agentflows_v1': 'Agentflows V1',
    'chatflows': 'Chatflows',
    'assistant_flows': 'Assistant Flows',
    'assistants': 'Assistants',
    'tools': 'Custom Tools',
    'variables': 'Variables',
    'document_stores': 'Document Stores',
    'server_version': 'Server version',
}

# Only these fields of a variable are saved; values are never written.
VARIABLE_METADATA_FIELDS = ('id', 'name', 'type', 'workspaceId', 'createdDate', 'updatedDate')

EXCLUDED = ['credential records and API keys', 'variable values', 'document files/chunks/vector indexes',
            'chat and execution history', 'server database/configuration', 'workspace RBAC and other optional resources']

NOTES = ['Raw API configurations may contain embedded secrets or proprietary data; not a sanitized export.',
         'Not a transactionally consistent or native workspace-import archive.',
         'EMPTY means API returned no visible records, not proof of no resources.',
         'List responses saved as returned, except variable metadata allowlist; document store configs depend on API response.']
