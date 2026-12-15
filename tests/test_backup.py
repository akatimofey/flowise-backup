"""Backup orchestration: discovery, export, partial results, dependencies, archive."""
import collections
import errno
import json
import zipfile
from pathlib import Path

import pytest

from conftest import files_under
from flowise_backup import backup as backup_mod
from flowise_backup import serialization
from flowise_backup.archive import digest, sidecar_path, verify_checksum_file, verify_zip
from flowise_backup.backup import COMPLETE, PARTIAL, discover_workspace, run_backup
from flowise_backup.errors import BackupError
from flowise_backup.events import TOTAL_STAGES, LogEvent, ProgressEvent
from flowise_backup.selftest import IDS, SECRET_VARIABLE_VALUE, SELFTEST_URL, WORKSPACE, synthetic_data

OTHER_WS = '99999999-8888-4777-8666-555555555555'


def run(make_client, tmp_path, data=None, events=None, **kwargs):
    client, opener = make_client(data, **kwargs)
    result = run_backup(client, tmp_path, source=SELFTEST_URL, report=(events.append if events is not None else None))
    return result, opener


def no_variables():
    data = synthetic_data()
    data['variables'] = []
    return data


# ---------------------------------------------------------------- discovery
def test_anchor_is_first_nonempty_flow_collection(make_client):
    client, _ = make_client()
    workspace, anchor, rows, cached = discover_workspace(client)
    assert (workspace, anchor, len(rows)) == (WORKSPACE, 'agentflows_v2', 2)
    assert list(cached) == ['agentflows_v2']


def test_anchor_skips_failed_and_empty_collections(make_client):
    data = synthetic_data()
    data['agentflows_v2'] = 403
    client, _ = make_client(data)
    workspace, anchor, rows, cached = discover_workspace(client)
    assert anchor == 'chatflows' and set(cached) == {'agentflows_v1', 'chatflows'}


def test_expected_workspace_mismatch(make_client):
    client, _ = make_client()
    with pytest.raises(BackupError, match='differs from requested workspace'):
        discover_workspace(client, OTHER_WS)
    client, _ = make_client()
    assert discover_workspace(client, WORKSPACE.upper())[0] == WORKSPACE


def test_multiple_workspaces_are_rejected_without_writing(make_client, tmp_path):
    data = synthetic_data()
    data['agentflows_v2'][1]['workspaceId'] = OTHER_WS
    with pytest.raises(BackupError, match='Multiple workspaces returned') as info:
        run(make_client, tmp_path, data)
    assert info.value.partial_folder is None
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize('value', [None, '', 'not-a-uuid', 42])
def test_missing_workspace_id_in_anchor_is_rejected(make_client, tmp_path, value):
    data = synthetic_data()
    data['agentflows_v2'][0]['workspaceId'] = value
    with pytest.raises(BackupError, match='missing/invalid workspaceId'):
        run(make_client, tmp_path, data)
    assert list(tmp_path.iterdir()) == []


def test_no_flows_cannot_verify_workspace(make_client, tmp_path):
    data = synthetic_data()
    data['agentflows_v2'] = []
    data['chatflows'] = []
    with pytest.raises(BackupError, match='No nonempty, scoped flow collection') as info:
        run(make_client, tmp_path, data)
    assert 'at least one flow' in info.value.hint


@pytest.mark.parametrize('code, title', [(401, 'Authentication failed'), (403, 'Access denied')])
def test_auth_failure_on_all_flow_endpoints(make_client, tmp_path, code, title):
    data = synthetic_data()
    for category in ('agentflows_v2', 'agentflows_v1', 'chatflows', 'assistant_flows'):
        data[category] = code
    with pytest.raises(BackupError) as info:
        run(make_client, tmp_path, data)
    assert str(info.value) == f'{title} (HTTP {code}) on all flow endpoints'
    assert info.value.hint


def test_unexpected_flow_type_in_anchor(make_client, tmp_path):
    data = synthetic_data()
    data['agentflows_v2'][0]['type'] = 'CHATFLOW'
    with pytest.raises(BackupError, match='unexpected flow type'):
        run(make_client, tmp_path, data)


# ------------------------------------------------------------------- export
def test_complete_backup_layout(make_client, tmp_path):
    result, opener = run(make_client, tmp_path, no_variables())
    assert result.status == COMPLETE and result.complete
    folder = result.folder
    assert folder.parent == tmp_path.resolve() and folder.name.startswith('Flowise_Workspace_')
    rel = {p.relative_to(folder).as_posix() for p in files_under(folder)}
    for category in ('agentflows_v2', 'agentflows_v1', 'chatflows', 'assistant_flows', 'assistants', 'tools',
                     'variables', 'document_stores'):
        assert f'{category}/all_records.json' in rel
    assert {'server_version.json', 'manifest.json', 'checksums.sha256', 'dependencies/references.json'} <= rel
    assert result.zip_path == folder.with_suffix('.zip') and result.zip_path.is_file()
    assert sidecar_path(result.zip_path).read_text(encoding='utf-8') == f'{result.sha256}  {result.zip_path.name}\n'
    manifest = json.loads((folder / 'manifest.json').read_text(encoding='utf-8'))
    assert manifest['status'] == 'SELECTED_SCOPE_OK' and manifest['workspaceId'] == WORKSPACE
    assert manifest['backupVersion'] == '2.4' and manifest['source'] == SELFTEST_URL
    assert manifest['anchorCategory'] == 'agentflows_v2' and manifest['agentflowAnchorUnchanged'] is True
    assert manifest['requests'] == result.requests == len(opener.calls) == 10
    assert all(method == 'GET' for method, _, _ in opener.calls)


def test_agentflow_json_export(make_client, tmp_path):
    data = synthetic_data()
    result, _ = run(make_client, tmp_path, data)
    base = result.folder / 'agentflows_v2'
    assert json.loads((base / 'all_records.json').read_text(encoding='utf-8')) == data['agentflows_v2']
    main = data['agentflows_v2'][0]
    name = f'Support_Agent_v2_{main["id"]}.json'
    assert json.loads((base / 'records' / name).read_text(encoding='utf-8')) == main
    assert json.loads((base / 'graphs' / name).read_text(encoding='utf-8')) == json.loads(main['flowData'])
    router = data['agentflows_v2'][1]
    assert (base / 'records' / f'Router_Agent_Ünïcode_{router["id"]}.json').is_file()
    assert result.collections['agentflows_v2'] == {'status': 'OK', 'count': 2, 'endpoint': '/chatflows?type=AGENTFLOW',
                                                   'missingWorkspaceId': 0}


def test_custom_tools_export(make_client, tmp_path):
    data = synthetic_data()
    result, _ = run(make_client, tmp_path, data)
    tool = data['tools'][0]
    saved = json.loads((result.folder / 'tools' / 'records' / f'lookup_item_{tool["id"]}.json').read_text('utf-8'))
    assert saved == tool and 'fetch($vars.API_BASE_URL' in saved['func']
    assert not (result.folder / 'tools' / 'graphs').exists()
    assert result.collections['tools']['status'] == 'OK'


def test_variable_values_are_never_written(make_client, tmp_path):
    result, _ = run(make_client, tmp_path)
    assert result.collections['variables']['status'] == 'METADATA_ONLY'
    assert result.status == PARTIAL  # same rule as the original script
    saved = json.loads((result.folder / 'variables' / 'all_records.json').read_text(encoding='utf-8'))
    assert saved == [{'id': IDS['variable'], 'name': 'API_BASE_URL', 'type': 'static', 'workspaceId': WORKSPACE,
                      'createdDate': '2026-11-04T09:00:00.000Z', 'updatedDate': '2026-11-04T09:00:00.000Z'}]
    for path in files_under(tmp_path):
        raw = path.read_bytes()
        assert SECRET_VARIABLE_VALUE.encode() not in raw, path
    with zipfile.ZipFile(result.zip_path) as z:
        for name in z.namelist():
            assert SECRET_VARIABLE_VALUE.encode() not in z.read(name)
    assert any('values are intentionally not exported' in issue for issue in result.issues())


def test_failed_category_gives_partial_backup(make_client, tmp_path):
    data = no_variables()
    data['assistants'] = 403
    result, _ = run(make_client, tmp_path, data)
    assert result.status == PARTIAL
    assert result.collections['assistants'] == {'status': 'FAILED', 'reason': 'HTTP 403', 'endpoint': '/assistants',
                                                'detail': 'Access denied (HTTP 403)'}
    assert not (result.folder / 'assistants').exists()
    assert result.issues() == ['Assistants: Access denied (HTTP 403)']
    assert all(c != 'assistants' for c, *_ in result.exported())


def test_server_version_unavailable_gives_partial(make_client, tmp_path):
    data = no_variables()
    data['version'] = 500
    result, _ = run(make_client, tmp_path, data)
    assert result.status == PARTIAL
    assert result.collections['server_version'] == {'status': 'UNAVAILABLE', 'reason': 'HTTP 500'}
    assert not (result.folder / 'server_version.json').exists()


def test_invalid_flow_data_fails_only_that_category(make_client, tmp_path):
    data = no_variables()
    data['chatflows'][0]['flowData'] = '{"nodes": []}'
    result, _ = run(make_client, tmp_path, data)
    assert result.collections['chatflows']['reason'] == 'flowData missing nodes/edges arrays'
    assert not (result.folder / 'chatflows').exists()
    assert result.collections['agentflows_v2']['status'] == 'OK'


def test_foreign_workspace_record_is_not_saved(make_client, tmp_path):
    data = no_variables()
    data['tools'][0]['workspaceId'] = OTHER_WS
    result, _ = run(make_client, tmp_path, data)
    assert result.collections['tools']['reason'] == 'Workspace mismatch; nothing from this collection saved'
    assert not (result.folder / 'tools').exists()


def test_record_without_workspace_is_scope_failure(make_client, tmp_path):
    data = no_variables()
    del data['document_stores'][0]['workspaceId']
    result, _ = run(make_client, tmp_path, data)
    assert result.collections['document_stores']['reason'] == \
        '1 records lack workspaceId; scope not independently verified'
    client, _ = make_client(data)
    unverified = run_backup(client, tmp_path, source=SELFTEST_URL, allow_unverified_scope=True)
    assert unverified.collections['document_stores']['status'] == 'SCOPE_UNVERIFIED'
    assert unverified.status == PARTIAL


def test_anchor_change_during_backup_is_reported(make_client, tmp_path):
    def hook(category, call):
        if category == 'agentflows_v2' and call == 2:
            rows = synthetic_data()['agentflows_v2']
            rows[0]['updatedDate'] = '2026-12-15T12:00:00.000Z'
            return rows
    result, _ = run(make_client, tmp_path, no_variables(), hooks=[hook])
    assert result.status == PARTIAL and result.anchor_unchanged is False
    manifest = json.loads((result.folder / 'manifest.json').read_text(encoding='utf-8'))
    assert manifest['anchorUnchanged'] is False and manifest['status'] == 'PARTIAL'
    assert any('changed during the backup' in issue for issue in result.issues())


def test_pagination_in_full_backup(make_client, tmp_path):
    data = no_variables()
    rows = []
    for i in range(230):
        row = dict(data['chatflows'][0])
        row['id'] = f'c2000000-0000-4000-8000-{i:012d}'
        row['name'] = f'Chatflow {i}'
        rows.append(row)
    data['chatflows'] = rows
    result, _ = run(make_client, tmp_path, data, paginate={'chatflows': 100})
    assert result.collections['chatflows']['count'] == 230
    assert len(list((result.folder / 'chatflows' / 'records').iterdir())) == 230


# --------------------------------------------------------------- dependencies
def test_dependency_map(make_client, tmp_path):
    result, _ = run(make_client, tmp_path)
    refs = json.loads((result.folder / 'dependencies' / 'references.json').read_text(encoding='utf-8'))
    assert refs['method'].startswith('heuristic')
    by_flow = {f['flowId']: f for f in refs['flows']}
    assert set(by_flow) == {IDS['agent_main'], IDS['agent_router'], IDS['chat']}
    main = by_flow[IDS['agent_main']]
    assert {(r['id'], r['category'], r['name']) for r in main['knownUuidReferences']} == {
        (IDS['tool'], 'tools', 'lookup_item'), (IDS['store'], 'document_stores', 'Product docs')}
    assert main['unclassifiedUuids'] == [IDS['credential']]
    assert main['variableReferences'] == [{'name': 'API_BASE_URL', 'id': IDS['variable']},
                                          {'name': 'REGION', 'id': None}]
    router = by_flow[IDS['agent_router']]
    assert [(r['id'], r['category']) for r in router['knownUuidReferences']] == [(IDS['chat'], 'chatflows')]


# ---------------------------------------------------------- archive integrity
def test_zip_matches_folder_and_checksums(make_client, tmp_path):
    result, _ = run(make_client, tmp_path)
    folder = result.folder
    files = files_under(folder)
    with zipfile.ZipFile(result.zip_path) as z:
        assert z.testzip() is None
        assert sorted(z.namelist()) == sorted(p.relative_to(folder).as_posix() for p in files)
        for p in files:
            assert z.read(p.relative_to(folder).as_posix()) == p.read_bytes()
    lines = (folder / 'checksums.sha256').read_text(encoding='utf-8').splitlines()
    assert len(lines) == len(files) - 1  # every file except the checksum file itself
    for line in lines:
        sha, name = line.split('  ', 1)
        assert digest(folder / name) == sha
    assert digest(result.zip_path) == result.sha256
    assert result.zip_size == result.zip_path.stat().st_size


def test_tampering_is_detected(make_client, tmp_path):
    result, _ = run(make_client, tmp_path)
    folder = result.folder
    files = sorted(p for p in folder.rglob('*') if p.is_file() and p.name != 'checksums.sha256')
    files.append(folder / 'checksums.sha256')
    verify_zip(result.zip_path, folder, files)
    verify_checksum_file(folder)
    target = folder / 'tools' / 'all_records.json'
    target.write_bytes(target.read_bytes() + b' ')
    with pytest.raises(BackupError, match='SHA-256'):
        verify_zip(result.zip_path, folder, files)
    with pytest.raises(BackupError, match='Checksum mismatch'):
        verify_checksum_file(folder)


def test_corrupted_zip_is_detected(make_client, tmp_path):
    result, _ = run(make_client, tmp_path)
    folder = result.folder
    files = sorted(p for p in folder.rglob('*') if p.is_file() and p.name != 'checksums.sha256')
    files.append(folder / 'checksums.sha256')
    raw = bytearray(result.zip_path.read_bytes())
    with zipfile.ZipFile(result.zip_path) as z:
        info = z.getinfo('manifest.json')
    offset = info.header_offset + 30 + len(info.filename.encode()) + len(info.extra) + 5
    raw[offset] ^= 0xFF
    result.zip_path.write_bytes(bytes(raw))
    with pytest.raises(BackupError, match='ZIP'):
        verify_zip(result.zip_path, folder, files)


# ---------------------------------------------------------- progress events
def test_progress_events_are_real_stages(make_client, tmp_path):
    events = []
    run(make_client, tmp_path, events=events)
    progress = [e for e in events if isinstance(e, ProgressEvent)]
    assert all(e.total == TOTAL_STAGES == 15 for e in progress)
    completed = [e.completed for e in progress]
    assert completed == sorted(completed) and completed[0] == 0 and completed[-1] == 15
    assert len({e.stage for e in progress if e.completed < 15}) == 15
    logs = [e.message for e in events if isinstance(e, LogEvent)]
    assert logs[0] == f'Workspace detected: {WORKSPACE}'
    assert '[OK] Custom Tools: 1' in logs and '[METADATA_ONLY] Variables: 1' in logs


# ------------------------------------------------------- filesystem failures
def test_destination_must_exist(make_client, tmp_path):
    client, opener = make_client()
    with pytest.raises(BackupError, match='no longer available'):
        run_backup(client, tmp_path / 'missing', source=SELFTEST_URL)
    (tmp_path / 'file.txt').write_text('x')
    with pytest.raises(BackupError, match='existing approved directory'):
        run_backup(client, tmp_path / 'file.txt', source=SELFTEST_URL)
    assert opener.calls == []  # checked before contacting the server


def test_low_disk_space_before_start(make_client, tmp_path, monkeypatch):
    usage = collections.namedtuple('usage', 'total used free')
    monkeypatch.setattr(backup_mod.shutil, 'disk_usage', lambda p: usage(10 ** 12, 0, 10))
    client, opener = make_client()
    with pytest.raises(BackupError, match='Not enough disk space'):
        run_backup(client, tmp_path, source=SELFTEST_URL)
    assert opener.calls == []


@pytest.mark.parametrize('error, message', [
    (OSError(errno.ENOSPC, 'No space left on device'), 'Not enough disk space'),
    (PermissionError(errno.EACCES, 'Access is denied'), 'Permission denied while writing the backup'),
    (OSError(errno.EIO, 'I/O error'), 'File system error (OSError)'),
])
def test_write_failures_are_explained(make_client, tmp_path, monkeypatch, error, message):
    original = serialization.save_json
    calls = {'n': 0}

    def failing(path, payload):
        calls['n'] += 1
        if calls['n'] == 4:
            raise error
        return original(path, payload)
    monkeypatch.setattr(serialization, 'save_json', failing)
    monkeypatch.setattr(backup_mod, 'save_json', failing)
    with pytest.raises(BackupError) as info:
        run(make_client, tmp_path)
    assert str(info.value) == message and info.value.hint
    assert isinstance(info.value.partial_folder, Path) and info.value.partial_folder.is_dir()
