"""URL, API key and destination folder validation."""
import collections
import errno
import os

import pytest

from conftest import KEY
from flowise_backup import validation
from flowise_backup.client import FlowiseClient, validate_origin
from flowise_backup.errors import BackupError
from flowise_backup.validation import normalize_base_url, validate_api_key, validate_output_dir


@pytest.mark.parametrize('raw, expected', [
    ('flowise.example.com', 'https://flowise.example.com'),
    ('https://flowise.example.com/', 'https://flowise.example.com'),
    ('  https://Flows.Test.Example.AI/  ', 'https://flows.test.example.ai'),
    ('flows.dev1.example.ai/', 'https://flows.dev1.example.ai'),
    ('HTTPS://flowise.example.com', 'https://flowise.example.com'),
    ('https://flowise.example.com:8443', 'https://flowise.example.com:8443'),
    ('https://flowise.example.com:443/', 'https://flowise.example.com'),
    ('https://flowise.example.com//', 'https://flowise.example.com'),
    ('flowise.example.com.', 'https://flowise.example.com'),
    ('10.1.2.3', 'https://10.1.2.3'),
    ('https://[::1]:3000', 'https://[::1]:3000'),
    ('localhost:3000', 'https://localhost:3000'),
    ('https://bücher.example', 'https://xn--bcher-kva.example'),
])
def test_normalize_accepts_origins_and_hostnames(raw, expected):
    assert normalize_base_url(raw) == expected
    validate_origin(expected)  # the client accepts every normalized value
    FlowiseClient(expected, KEY, opener=object())


@pytest.mark.parametrize('raw, fragment', [
    ('', 'required'),
    ('   ', 'required'),
    (None, 'required'),
    ('http://flowise.example.com', 'HTTPS is required'),
    ('ftp://flowise.example.com', 'Only https://'),
    ('https://user:pw@flowise.example.com', 'user name or password'),
    ('https://flowise.example.com/api/v1', 'must not contain a path'),
    ('https://flowise.example.com/agentflows', 'must not contain a path'),
    ('https://flowise.example.com/?x=1', 'query'),
    ('https://flowise.example.com/#top', 'query'),
    ('flowise example.com', 'invalid characters'),
    ('https://flowise.example.com:99999', 'invalid port'),
    ('https://flowise.example.com:abc', 'invalid port'),
    ('https://flowise.example.com:0', 'invalid port'),
    ('https://-bad-.example.com', 'Invalid server address'),
    ('https://exa..mple.com', 'Invalid server address'),
    ('https://', 'Invalid server address'),
    ('C:\\Flowise', 'invalid characters'),
])
def test_normalize_rejects_invalid_addresses(raw, fragment):
    with pytest.raises(BackupError) as info:
        normalize_base_url(raw)
    assert fragment in str(info.value)
    assert info.value.hint


def test_path_error_suggests_origin():
    with pytest.raises(BackupError) as info:
        normalize_base_url('flows.example.ai/canvas/123')
    assert 'https://flows.example.ai' in info.value.hint


@pytest.mark.parametrize('raw, expected', [
    (KEY, KEY),
    (f'  {KEY}\n', KEY),
    (f'Bearer {KEY}', KEY),
    (f'bearer   {KEY}', KEY),
])
def test_api_key_is_trimmed(raw, expected):
    assert validate_api_key(raw) == expected


@pytest.mark.parametrize('raw, fragment', [
    ('', 'required'),
    ('   ', 'required'),
    ('Bearer ', 'required'),
    (f'{KEY} extra', 'spaces or line breaks'),
    (f'{KEY}\nsecond', 'spaces or line breaks'),
    (KEY + 'é', 'unsupported characters'),
    ('k' * 5000, 'too long'),
])
def test_api_key_rejections_never_echo_the_key(raw, fragment):
    with pytest.raises(BackupError) as info:
        validate_api_key(raw)
    assert fragment in str(info.value)
    assert KEY not in str(info.value) and KEY not in (info.value.hint or '')


def test_output_dir_ok_and_quotes_stripped(tmp_path):
    assert validate_output_dir(str(tmp_path)) == tmp_path.resolve()
    assert validate_output_dir(f'"{tmp_path}"') == tmp_path.resolve()
    assert not list(tmp_path.iterdir()), 'write probe must be removed'


def test_output_dir_expands_environment_variables(tmp_path, monkeypatch):
    monkeypatch.setenv('FB_TEST_DEST', str(tmp_path))
    assert validate_output_dir('%FB_TEST_DEST%' if os.name == 'nt' else '$FB_TEST_DEST') == tmp_path.resolve()


@pytest.mark.parametrize('kind', ['missing', 'file', 'empty'])
def test_output_dir_invalid(tmp_path, kind):
    target = {'missing': tmp_path / 'nope', 'file': tmp_path / 'f.txt', 'empty': ''}[kind]
    if kind == 'file':
        target.write_text('x')
    with pytest.raises(BackupError) as info:
        validate_output_dir(target)
    assert {'missing': 'does not exist', 'file': 'not a folder', 'empty': 'required'}[kind] in str(info.value)


def test_output_dir_not_writable(tmp_path, monkeypatch):
    def deny(folder):
        raise PermissionError(errno.EACCES, 'Access is denied')
    monkeypatch.setattr(validation, '_check_writable', deny)
    with pytest.raises(BackupError) as info:
        validate_output_dir(tmp_path)
    assert 'Permission denied' in str(info.value)
    assert 'folder you can write to' in info.value.hint


def test_output_dir_insufficient_space(tmp_path, monkeypatch):
    usage = collections.namedtuple('usage', 'total used free')
    monkeypatch.setattr(validation.shutil, 'disk_usage', lambda p: usage(10 ** 12, 0, 1024 * 1024))
    with pytest.raises(BackupError) as info:
        validate_output_dir(tmp_path)
    assert str(info.value) == 'Not enough disk space'
    assert '1.0 MB' in info.value.hint


def test_format_size():
    assert validation.format_size(512) == '512 bytes'
    assert validation.format_size(2048) == '2.0 KB'
    assert validation.format_size(5 * 1024 * 1024) == '5.0 MB'
