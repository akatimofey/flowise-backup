"""Offline synthetic Flowise API and the packaged-application self-test.

``FakeOpener`` stands in for urllib's opener: it answers the client's GET
requests from in-memory synthetic data, so the complete pipeline (GUI, worker,
client, export, archive) can be exercised without any network access. It is
used by the automated tests and by ``FlowiseBackup.exe --self-test``.
"""
from __future__ import annotations

import io
import json
import secrets
import shutil
import sys
import tempfile
import time
import urllib.error
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

WORKSPACE = '11111111-2222-4333-8444-555555555555'
SELFTEST_URL = 'https://flowise.selftest.invalid'
SECRET_VARIABLE_VALUE = 'synthetic-variable-secret-value-0001'

IDS = {
    'agent_main': 'a1000000-0000-4000-8000-000000000001',
    'agent_router': 'a1000000-0000-4000-8000-000000000002',
    'chat': 'c1000000-0000-4000-8000-000000000001',
    'assistant': 'b1000000-0000-4000-8000-000000000001',
    'tool': 'd1000000-0000-4000-8000-000000000001',
    'variable': 'e1000000-0000-4000-8000-000000000001',
    'store': 'f1000000-0000-4000-8000-000000000001',
    'credential': '99999999-0000-4000-8000-000000000001',
}


def _flow(flow_id, name, kind, nodes, edges=(), workspace=WORKSPACE, updated='2026-12-01T10:00:00.000Z'):
    return {'id': flow_id, 'name': name, 'type': kind, 'workspaceId': workspace, 'deployed': False,
            'isPublic': False, 'flowData': json.dumps({'nodes': list(nodes), 'edges': list(edges)}),
            'createdDate': '2026-11-01T09:00:00.000Z', 'updatedDate': updated}


def synthetic_data(workspace: str = WORKSPACE) -> dict:
    """Category -> list payload, plus 'version'."""
    agent_nodes = [
        {'id': 'startAgentflow_0', 'data': {'name': 'startAgentflow', 'inputs': {}}},
        {'id': 'toolAgentflow_0', 'data': {'name': 'toolAgentflow', 'inputs': {
            'selectedTool': IDS['tool'], 'url': '{{ $vars.API_BASE_URL }}/items', 'region': '$vars.REGION'}}},
        {'id': 'retrieverAgentflow_0', 'data': {'name': 'retrieverAgentflow',
                                                'inputs': {'documentStore': IDS['store'] + ':Product docs'}}},
        {'id': 'llmAgentflow_0', 'data': {'name': 'llmAgentflow', 'credential': IDS['credential']}},
    ]
    agent_edges = [{'id': 'e1', 'source': 'startAgentflow_0', 'target': 'toolAgentflow_0'}]
    router_nodes = [{'id': 'executeFlowAgentflow_0', 'data': {'inputs': {'selectedFlow': IDS['chat']}}}]
    return {
        'agentflows_v2': [
            _flow(IDS['agent_main'], 'Support Agent (v2)', 'AGENTFLOW', agent_nodes, agent_edges, workspace),
            _flow(IDS['agent_router'], 'Router/Agent: Ünïcode', 'AGENTFLOW', router_nodes, (), workspace),
        ],
        'agentflows_v1': [],
        'chatflows': [_flow(IDS['chat'], 'FAQ Chatflow', 'CHATFLOW',
                            [{'id': 'chatOpenAI_0', 'data': {'credential': IDS['credential']}}], (), workspace)],
        'assistant_flows': [],
        'assistants': [{'id': IDS['assistant'], 'workspaceId': workspace, 'type': 'CUSTOM',
                        'details': json.dumps({'name': 'Helper', 'instructions': 'Be brief.'}),
                        'credential': IDS['credential'], 'iconSrc': None,
                        'createdDate': '2026-11-02T09:00:00.000Z', 'updatedDate': '2026-11-02T09:00:00.000Z'}],
        'tools': [{'id': IDS['tool'], 'name': 'lookup_item', 'description': 'Look up an item by ID',
                   'color': 'linear-gradient(#000,#fff)', 'iconSrc': None, 'workspaceId': workspace,
                   'schema': json.dumps([{'property': 'itemId', 'type': 'string', 'required': True}]),
                   'func': 'const res = await fetch($vars.API_BASE_URL + "/items/" + $itemId);\nreturn res.text();',
                   'createdDate': '2026-11-03T09:00:00.000Z', 'updatedDate': '2026-11-03T09:00:00.000Z'}],
        'variables': [{'id': IDS['variable'], 'name': 'API_BASE_URL', 'value': SECRET_VARIABLE_VALUE,
                       'type': 'static', 'workspaceId': workspace,
                       'createdDate': '2026-11-04T09:00:00.000Z', 'updatedDate': '2026-11-04T09:00:00.000Z'}],
        'document_stores': [{'id': IDS['store'], 'name': 'Product docs', 'description': 'Synthetic store',
                             'status': 'SYNC', 'loaders': '[]', 'whereUsed': json.dumps([IDS['agent_main']]),
                             'vectorStoreConfig': None, 'embeddingConfig': None, 'recordManagerConfig': None,
                             'workspaceId': workspace, 'createdDate': '2026-11-05T09:00:00.000Z',
                             'updatedDate': '2026-11-05T09:00:00.000Z'}],
        'version': {'version': '3.0.11'},
    }


_PATHS = {
    ('/api/v1/chatflows', 'AGENTFLOW'): 'agentflows_v2',
    ('/api/v1/chatflows', 'MULTIAGENT'): 'agentflows_v1',
    ('/api/v1/chatflows', 'CHATFLOW'): 'chatflows',
    ('/api/v1/chatflows', 'ASSISTANT'): 'assistant_flows',
    ('/api/v1/assistants', None): 'assistants',
    ('/api/v1/tools', None): 'tools',
    ('/api/v1/variables', None): 'variables',
    ('/api/v1/document-store/store', None): 'document_stores',
    ('/api/v1/version', None): 'version',
}


class _Response(io.BytesIO):
    status = 200


class FakeOpener:
    """Synthetic Flowise API answering urllib Requests.

    ``data``: category -> payload (list, dict, int HTTP status or Exception).
    ``paginate``: category -> page size; the first unpaged call then returns
    an envelope with a truncated ``data`` list and the full ``total``.
    ``hooks``: called with (category, call_number) before answering; may
    return a replacement payload (used to simulate concurrent changes).
    """

    def __init__(self, data=None, *, paginate=None, hooks=None, delay=0.0):
        self.data = synthetic_data() if data is None else data
        self.paginate = paginate or {}
        self.hooks = hooks or []
        self.delay = delay
        self.calls = []  # (method, url, headers)
        self.counts = {}

    def open(self, request, timeout=None):
        url = request.full_url
        self.calls.append((request.get_method(), url, dict(request.header_items())))
        if self.delay:
            time.sleep(self.delay)
        parts = urlsplit(url)
        query = parse_qs(parts.query)
        category = _PATHS.get((parts.path, query.get('type', [None])[0]))
        if category is None:
            raise urllib.error.HTTPError(url, 404, 'Not Found', {}, io.BytesIO(b'{"message":"not found"}'))
        self.counts[category] = self.counts.get(category, 0) + 1
        payload = self.data.get(category, [])
        for hook in self.hooks:
            replaced = hook(category, self.counts[category])
            if replaced is not None:
                payload = replaced
        if isinstance(payload, BaseException):
            raise payload
        if isinstance(payload, int):
            raise urllib.error.HTTPError(url, payload, 'error', {}, io.BytesIO(b'{"message":"error"}'))
        if isinstance(payload, bytes):
            return _Response(payload)
        if category in self.paginate and isinstance(payload, list):
            size = self.paginate[category]
            if 'page' in query:
                page, limit = int(query['page'][0]), int(query['limit'][0])
                size = min(size, limit)
                body = {'data': payload[(page - 1) * size:page * size], 'total': len(payload)}
            else:
                body = {'data': payload[:size], 'total': len(payload)}
            return _Response(json.dumps(body).encode())
        return _Response(json.dumps(payload).encode())


def run_gui_selftest(report_path: str | None = None) -> int:
    """Drive the real GUI through a full offline backup and record the outcome."""
    from customtkinter.windows.widgets.core_rendering import DrawEngine

    from . import __version__
    from .archive import digest, sidecar_path
    from .client import FlowiseClient
    from .gui import App, set_app_user_model_id

    set_app_user_model_id()
    work = Path(tempfile.mkdtemp(prefix='FlowiseBackup-selftest-'))
    opener = FakeOpener(delay=0.02)
    key = secrets.token_urlsafe(24)  # random dummy value; only ever sent to the in-memory fake API
    report = {'version': __version__, 'frozen': bool(getattr(sys, 'frozen', False)), 'ok': False}
    outcome = {}

    def factory(url, api_key):
        return FlowiseClient(url, api_key, opener=opener)

    app = App(client_factory=factory)

    def finished(result):
        outcome['result'] = result
        outcome['key_field'] = app.key_entry.get()
        outcome['inputs_enabled'] = app.url_entry.cget('state') == 'normal'
        outcome['progress'] = app.progress.get()
        outcome['log'] = app.log_box.get('1.0', 'end')
        app.after(600, app.shutdown)

    def start():
        app.url_entry.insert(0, SELFTEST_URL)
        app.key_entry.insert(0, key)
        app.dest_entry.insert(0, str(work))
        app.start_backup()
        outcome['disabled_while_running'] = app.start_button.cget('state') == 'disabled'

    app.add_finished_listener(finished)
    app.after(400, start)
    app.after(60000, app.shutdown)  # hard stop
    app.mainloop()

    result = outcome.get('result')
    try:
        checks = {
            'gui_finished': 'result' in outcome,
            'status_partial_due_to_variable_metadata': bool(result) and result.status == 'PARTIAL',
            'zip_exists': bool(result) and result.zip_path.is_file(),
            'zip_sha256_matches': bool(result) and digest(result.zip_path) == result.sha256
            and sidecar_path(result.zip_path).read_text(encoding='utf-8').split()[0] == result.sha256,
            'progress_full': outcome.get('progress', 0) >= 0.999,
            'inputs_disabled_while_running': outcome.get('disabled_while_running') is True,
            'inputs_reenabled': outcome.get('inputs_enabled') is True,
            'api_key_field_cleared': key not in (outcome.get('key_field') or ''),
            'api_key_not_logged': key not in outcome.get('log', ''),
            'only_get_requests': all(method == 'GET' for method, _, _ in opener.calls),
            'customtkinter_assets_loaded': DrawEngine.preferred_drawing_method == 'font_shapes',
        }
        report.update(checks=checks, ok=all(checks.values()),
                      counts={c: s.get('count') for c, s in result.collections.items()} if result else None,
                      requests=len(opener.calls))
    finally:
        shutil.rmtree(work, ignore_errors=True)
    if report_path:
        Path(report_path).write_text(json.dumps(report, indent=2), encoding='utf-8')
    return 0 if report['ok'] else 1
