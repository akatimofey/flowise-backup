"""API key leakage prevention and other security properties."""
import re
import zipfile

from conftest import KEY, ROOT, files_under
from flowise_backup.backup import run_backup
from flowise_backup.client import FlowiseClient
from flowise_backup.errors import http_error
from flowise_backup.events import ErrorEvent
from flowise_backup.selftest import SELFTEST_URL, FakeOpener, synthetic_data

SRC = ROOT / 'src' / 'flowise_backup'


def _all_output_bytes(root):
    for path in files_under(root):
        yield path, path.read_bytes()
        if path.suffix == '.zip':
            with zipfile.ZipFile(path) as z:
                for name in z.namelist():
                    yield f'{path}!{name}', z.read(name)


def test_key_is_never_written_to_disk_or_events(tmp_path):
    data = synthetic_data()
    data['assistants'] = 403
    opener = FakeOpener(data)
    events = []
    client = FlowiseClient(SELFTEST_URL, KEY, opener=opener)
    result = run_backup(client, tmp_path, source=SELFTEST_URL, report=events.append)
    for where, raw in _all_output_bytes(tmp_path):
        assert KEY.encode() not in raw, where
        assert b'Bearer' not in raw and b'Authorization' not in raw, where
    assert KEY not in repr(events) and KEY not in repr(result)
    # The key is only ever sent in the Authorization header, never in a URL.
    for _, url, headers in opener.calls:
        assert KEY not in url
        assert [k for k, v in headers.items() if KEY in v] == ['Authorization']


def test_error_messages_do_not_contain_the_key(tmp_path):
    for code in (301, 400, 401, 403, 404, 408, 429, 500, 503):
        exc = http_error(code)
        assert KEY not in exc.display + (exc.hint or '')
    data = synthetic_data()
    for c in ('agentflows_v2', 'agentflows_v1', 'chatflows', 'assistant_flows'):
        data[c] = 401
    client = FlowiseClient(SELFTEST_URL, KEY, opener=FakeOpener(data))
    try:
        run_backup(client, tmp_path, source=SELFTEST_URL)
    except Exception as exc:  # noqa: BLE001
        text = f'{exc!r} {exc} {getattr(exc, "hint", "")} {ErrorEvent(str(exc))!r}'
        assert KEY not in text


def test_client_holds_key_only_until_closed():
    client = FlowiseClient(SELFTEST_URL, KEY, opener=FakeOpener())
    assert KEY not in repr(client) and KEY not in str(vars(client).get('base'))
    client.close()
    assert client._key is None


def test_every_request_is_a_read_only_backup_get(tmp_path):
    opener = FakeOpener()
    run_backup(FlowiseClient(SELFTEST_URL, KEY, opener=opener), tmp_path, source=SELFTEST_URL)
    allowed = re.compile(r'^/api/v1/(chatflows\?type=(AGENTFLOW|MULTIAGENT|CHATFLOW|ASSISTANT)|assistants|tools|'
                         r'variables|document-store/store|version)$')
    for method, url, _ in opener.calls:
        assert method == 'GET'
        assert allowed.match(url[len(SELFTEST_URL):]), url
        assert 'prediction' not in url.lower()


def _source_files():
    return [p for p in SRC.rglob('*.py')] + [ROOT / 'packaging' / 'FlowiseBackup.spec',
                                              ROOT / 'packaging' / 'version_info.txt']


def test_no_hardcoded_endpoints_in_application_source():
    allowed_hosts = {'flowise.example.com', 'flowise.selftest.invalid', 'flows.example.ai'}
    for path in _source_files():
        if not path.exists():
            continue
        for host in re.findall(r'https?://([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)', path.read_text(encoding='utf-8')):
            assert host in allowed_hosts, f'{path.name}: unexpected endpoint {host}'


def test_no_credential_persistence_or_telemetry_code():
    forbidden = re.compile(r'\b(winreg|keyring|configparser|shelve|sqlite3|telemetry|analytics|sentry|'
                           r'set_password|APPDATA)\b', re.I)
    for path in SRC.rglob('*.py'):
        text = path.read_text(encoding='utf-8')
        assert not forbidden.search(text), f'{path.name}: {forbidden.search(text).group(0)}'
        assert 'verify_mode = ssl.CERT_NONE' not in text and '_create_unverified_context' not in text
        assert 'check_hostname = False' not in text
