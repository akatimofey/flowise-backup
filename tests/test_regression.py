"""Regression: the new engine must produce the same backup as the original
flowise_workspace_backup.py for the same API responses.

Both engines run against identical synthetic responses with a frozen clock and
folder suffix. Every file must be byte-identical, except manifest.json, where
the new engine may only *add* fields, and the checksum/ZIP files that depend
on it.
"""
import datetime as real_dt
import importlib.util
import json
import types
import uuid
import zipfile
from argparse import Namespace
from pathlib import Path

import pytest

from conftest import KEY, ROOT, files_under
from flowise_backup import backup as backup_mod
from flowise_backup.backup import COMPLETE, run_backup
from flowise_backup.client import FlowiseClient
from flowise_backup.selftest import SELFTEST_URL, FakeOpener, synthetic_data

FIXED = real_dt.datetime(2026, 12, 15, 9, 30, 0, tzinfo=real_dt.timezone.utc)
SUFFIX_UUID = uuid.UUID('abcdef12-3456-4789-8abc-def123456789')
NEW_MANIFEST_FIELDS = {'generator', 'variableFieldsSaved'}


@pytest.fixture(scope='module')
def original():
    path = ROOT / 'reference' / 'flowise_workspace_backup.py'
    spec = importlib.util.spec_from_file_location('original_backup', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.VERSION == '2.4'
    return module


class _FixedDatetime(real_dt.datetime):
    @classmethod
    def now(cls, tz=None):
        return FIXED


def _paginated_data():
    data = synthetic_data()
    base = data['chatflows'][0]
    data['chatflows'] = [dict(base, id=f'c3000000-0000-4000-8000-{i:012d}', name=f'Chat {i}') for i in range(160)]
    return data


def _changing_anchor(category, call):
    if category == 'agentflows_v2' and call == 2:
        rows = synthetic_data()['agentflows_v2']
        rows[1]['updatedDate'] = '2026-12-15T09:31:00.000Z'
        return rows


def _scenario(name):
    data = synthetic_data()
    kwargs = {}
    if name == 'complete':
        data['variables'] = []
    elif name == 'partial_errors':
        data['assistants'] = 403
        data['version'] = 500
        data['agentflows_v1'] = 404
        data['tools'][0]['workspaceId'] = '99999999-8888-4777-8666-555555555555'
    elif name == 'paginated':
        data = _paginated_data()
        kwargs['paginate'] = {'chatflows': 100}
    elif name == 'anchor_changed':
        kwargs['hooks'] = [_changing_anchor]
    elif name == 'chatflow_anchor':
        data['agentflows_v2'] = []
    return data, kwargs


def _run_original(original, monkeypatch, tmp_path, data, kwargs, capsys):
    monkeypatch.setattr(original, 'dt', types.SimpleNamespace(datetime=_FixedDatetime, timezone=real_dt.timezone))
    client = original.Client(SELFTEST_URL, KEY)
    opener = FakeOpener(data, **kwargs)
    client.opener = opener
    out = tmp_path / 'original'
    out.mkdir()
    args = Namespace(workspace_id=None, output=str(out), allow_unverified_scope=False, base_url=SELFTEST_URL)
    code = original.run(client, args)
    capsys.readouterr()
    (folder,) = [p for p in out.iterdir() if p.is_dir()]
    return code, folder, opener


def _run_new(monkeypatch, tmp_path, data, kwargs):
    monkeypatch.setattr(backup_mod, '_now', lambda: FIXED)
    opener = FakeOpener(data, **kwargs)
    client = FlowiseClient(SELFTEST_URL, KEY, opener=opener)
    out = tmp_path / 'new'
    out.mkdir()
    result = run_backup(client, out, source=SELFTEST_URL)
    return result, opener


@pytest.mark.parametrize('scenario', ['default', 'complete', 'partial_errors', 'paginated', 'anchor_changed',
                                      'chatflow_anchor'])
def test_same_output_as_original_engine(original, monkeypatch, tmp_path, capsys, scenario):
    monkeypatch.setattr(uuid, 'uuid4', lambda: SUFFIX_UUID)
    data, kwargs = _scenario(scenario)
    code, old_folder, old_opener = _run_original(original, monkeypatch, tmp_path, json.loads(json.dumps(data)),
                                                 kwargs, capsys)
    result, new_opener = _run_new(monkeypatch, tmp_path, json.loads(json.dumps(data)), kwargs)
    new_folder = result.folder

    # Same request sequence and same completion status.
    assert [u for _, u, _ in new_opener.calls] == [u for _, u, _ in old_opener.calls]
    assert (code == 0) == (result.status == COMPLETE)
    assert new_folder.name == old_folder.name

    old_files = {p.relative_to(old_folder).as_posix(): p for p in files_under(old_folder)}
    new_files = {p.relative_to(new_folder).as_posix(): p for p in files_under(new_folder)}
    assert set(new_files) == set(old_files)
    for rel, old_path in old_files.items():
        if rel in ('manifest.json', 'checksums.sha256'):
            continue
        assert new_files[rel].read_bytes() == old_path.read_bytes(), rel

    old_manifest = json.loads(old_files['manifest.json'].read_text(encoding='utf-8'))
    new_manifest = json.loads(new_files['manifest.json'].read_text(encoding='utf-8'))
    assert set(new_manifest) - set(old_manifest) == NEW_MANIFEST_FIELDS
    for key, value in old_manifest.items():
        if key == 'collections':
            stripped = {c: {k: v for k, v in s.items() if k != 'detail'} for c, s in new_manifest[key].items()}
            assert stripped == value
        else:
            assert new_manifest[key] == value, key

    def checksum_lines(folder):
        lines = (folder / 'checksums.sha256').read_text(encoding='utf-8').splitlines()
        return sorted(line for line in lines if not line.endswith('  manifest.json'))
    assert checksum_lines(new_folder) == checksum_lines(old_folder)

    old_zip, new_zip = old_folder.with_suffix('.zip'), new_folder.with_suffix('.zip')
    with zipfile.ZipFile(old_zip) as a, zipfile.ZipFile(new_zip) as b:
        assert a.namelist() == b.namelist()
    assert Path(str(old_zip) + '.sha256').is_file() and Path(str(new_zip) + '.sha256').is_file()


def test_original_rejections_are_preserved(original, make_client, tmp_path):
    """Inputs the original engine refused are still refused."""
    for bad in ('http://flowise.example.com', 'https://flowise.example.com/path', 'https://u:p@flowise.example.com',
                'https://flowise.example.com/?q=1'):
        with pytest.raises(original.BackupError):
            original.Client(bad, KEY)
        with pytest.raises(Exception):
            FlowiseClient(bad, KEY, opener=object())
    data = synthetic_data()
    data['agentflows_v2'][1]['workspaceId'] = '99999999-8888-4777-8666-555555555555'
    old_client = original.Client(SELFTEST_URL, KEY)
    old_client.opener = FakeOpener(json.loads(json.dumps(data)))
    with pytest.raises(original.BackupError, match='Multiple workspaces'):
        original.discover_workspace(old_client)
    client, _ = make_client(data)
    with pytest.raises(Exception, match='Multiple workspaces'):
        run_backup(client, tmp_path, source=SELFTEST_URL)
