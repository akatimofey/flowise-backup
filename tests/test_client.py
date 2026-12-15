"""Flowise API client: read-only routes, errors, pagination, TLS and redirects."""
import http.client
import http.server
import json
import shutil
import socket
import ssl
import subprocess
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from conftest import KEY
from flowise_backup import client as client_mod
from flowise_backup.client import FlowiseClient, NoRedirect, build_opener, tls_context, unpack, validate_rows
from flowise_backup.errors import BackupError
from flowise_backup.selftest import SELFTEST_URL, FakeOpener, synthetic_data


def _flows(n, kind='CHATFLOW', workspace='11111111-2222-4333-8444-555555555555'):
    return [{'id': f'00000000-0000-4000-8000-{i:012d}', 'name': f'flow {i}', 'type': kind, 'workspaceId': workspace,
             'flowData': '{"nodes": [], "edges": []}', 'updatedDate': 'x'} for i in range(n)]


# ---------------------------------------------------------------- read-only
@pytest.mark.parametrize('route', ['/prediction/abc', '/chatflows', '/chatflows/123', '/credentials', '/apikey',
                                   '/tools?page=1&limit=100&x=1', '/vector/upsert/abc', '/../prediction/x'])
def test_non_backup_routes_are_blocked(make_client, route):
    client, opener = make_client()
    with pytest.raises(BackupError, match='Request blocked'):
        client.get(route)
    assert opener.calls == []


def test_requests_are_get_with_bearer_header_only(make_client):
    client, opener = make_client()
    client.list('/chatflows?type=AGENTFLOW')
    client.get('/version')
    assert len(opener.calls) == 2
    for method, url, headers in opener.calls:
        assert method == 'GET'
        assert url.startswith(SELFTEST_URL + '/api/v1/')
        assert KEY not in url
        assert headers['Authorization'] == f'Bearer {KEY}'
        assert headers['Accept'] == 'application/json'
    assert client.requests == 2


def test_closed_client_cannot_send(make_client):
    client, opener = make_client()
    client.close()
    with pytest.raises(BackupError):
        client.get('/version')
    assert opener.calls == []
    assert KEY not in repr(client)


# ------------------------------------------------------------- HTTP errors
@pytest.mark.parametrize('code, title', [(401, 'Authentication failed'), (403, 'Access denied'), (404, 'Not found'),
                                         (429, 'Too many requests'), (500, 'Server error'), (502, 'Server error'),
                                         (302, 'Redirect blocked'), (418, 'Unexpected HTTP response')])
def test_http_errors_are_mapped(make_client, code, title):
    data = synthetic_data()
    data['version'] = code
    client, _ = make_client(data)
    with pytest.raises(BackupError) as info:
        client.get('/version')
    exc = info.value
    assert str(exc) == f'HTTP {code}'  # manifest-compatible reason
    assert exc.title == title and exc.hint
    assert KEY not in exc.display + exc.hint


@pytest.mark.parametrize('error, message', [
    (urllib.error.URLError(ssl.SSLCertVerificationError(1, 'certificate verify failed')),
     'TLS certificate verification failed'),
    (urllib.error.URLError(ssl.SSLError(1, 'handshake failure')), 'TLS connection error'),
    (urllib.error.URLError(TimeoutError('timed out')), 'Request timed out'),
    (urllib.error.URLError('timed out'), 'Request timed out'),
    (TimeoutError('read timed out'), 'Request timed out'),
    (socket.timeout('timed out'), 'Request timed out'),
    (urllib.error.URLError(socket.gaierror(11001, 'getaddrinfo failed')), 'Server address could not be resolved'),
    (urllib.error.URLError(ConnectionRefusedError(10061, 'refused')), 'Connection refused'),
    (ConnectionResetError(10054, 'reset'), 'Network error'),
    (http.client.RemoteDisconnected('closed'), 'Network error'),
    (http.client.BadStatusLine('garbage'), 'Network error'),
])
def test_network_errors_are_mapped(make_client, error, message):
    data = synthetic_data()
    data['version'] = error
    client, _ = make_client(data)
    with pytest.raises(BackupError) as info:
        client.get('/version')
    assert str(info.value) == message
    assert info.value.hint


@pytest.mark.parametrize('body', [b'<html><body>Sign in</body></html>', b'', b'{"a": NaN}', b'[Infinity]',
                                  b'\xff\xfe\x00garbage'])
def test_invalid_json_is_rejected(make_client, body):
    data = synthetic_data()
    data['version'] = body
    client, _ = make_client(data)
    with pytest.raises(BackupError, match='Invalid JSON response'):
        client.get('/version')


def test_oversized_response_is_rejected(make_client, monkeypatch):
    monkeypatch.setattr(client_mod, 'MAX_BYTES', 64)
    data = synthetic_data()
    data['version'] = {'version': 'x' * 200}
    client, _ = make_client(data)
    with pytest.raises(BackupError, match='exceeds 100 MiB'):
        client.get('/version')


# --------------------------------------------------------------- pagination
def test_pagination_collects_all_pages(make_client):
    data = synthetic_data()
    data['chatflows'] = _flows(250)
    client, opener = make_client(data, paginate={'chatflows': 100})
    rows = client.list('/chatflows?type=CHATFLOW')
    assert [r['id'] for r in rows] == [r['id'] for r in data['chatflows']]
    urls = [u for _, u, _ in opener.calls]
    assert urls[0].endswith('/chatflows?type=CHATFLOW')
    assert [u.split('?')[1] for u in urls[1:]] == [f'type=CHATFLOW&page={p}&limit=100' for p in (1, 2, 3)]


def test_pagination_on_route_without_query(make_client):
    data = synthetic_data()
    data['tools'] = [dict(r, id=f'00000000-0000-4000-8000-{i:012d}') for i, r in enumerate(data['tools'] * 120)]
    client, opener = make_client(data, paginate={'tools': 100})
    assert len(client.list('/tools')) == 120
    assert opener.calls[1][1].endswith('/tools?page=1&limit=100')


def test_unpaginated_envelope_is_accepted(make_client):
    data = synthetic_data()
    data['tools'] = {'data': data['tools'], 'total': 1}
    client, _ = make_client(data)
    assert len(client.list('/tools')) == 1


def test_pagination_total_change_is_detected(make_client):
    data = synthetic_data()
    data['chatflows'] = _flows(150)

    def hook(category, call):
        if category == 'chatflows' and call == 3:
            return {'data': _flows(150)[100:], 'total': 151}
    client, _ = make_client(data, paginate={'chatflows': 100}, hooks=[hook])
    with pytest.raises(BackupError, match='Total changed during pagination'):
        client.list('/chatflows?type=CHATFLOW')


def test_repeated_page_is_detected(make_client):
    data = synthetic_data()
    data['chatflows'] = _flows(150)

    def hook(category, call):
        if category == 'chatflows' and call == 3:
            return {'data': _flows(150)[:100], 'total': 150}
    client, _ = make_client(data, paginate={'chatflows': 100}, hooks=[hook])
    with pytest.raises(BackupError, match='Incomplete or repeated pagination page'):
        client.list('/chatflows?type=CHATFLOW')


def test_pagination_safety_limit(make_client):
    def hook(category, call):
        if category == 'chatflows':
            rows = _flows(1)
            rows[0]['id'] = f'00000000-0000-4000-8000-{call:012d}'
            return {'data': rows, 'total': 10 ** 6}
    client, opener = make_client(synthetic_data(), hooks=[hook])
    with pytest.raises(BackupError, match='safety limit'):
        client.list('/chatflows?type=CHATFLOW')
    assert len(opener.calls) == 101


@pytest.mark.parametrize('payload, message', [
    ({'data': [], 'total': -1}, 'Invalid pagination total'),
    ({'data': [], 'total': '3'}, 'Invalid pagination total'),
    ({'items': []}, 'Unexpected list response'),
    ('text', 'Unexpected list response'),
])
def test_unpack_rejects_bad_envelopes(payload, message):
    with pytest.raises(BackupError, match=message):
        unpack(payload)


def test_total_smaller_than_page_is_rejected(make_client):
    data = synthetic_data()
    data['tools'] = {'data': _flows(3), 'total': 2}
    client, _ = make_client(data)
    with pytest.raises(BackupError, match='Invalid pagination total'):
        client.list('/tools')


@pytest.mark.parametrize('rows, message', [
    ([{'id': 'not-a-uuid'}], 'non-UUID'),
    ([{'id': 5}], 'non-UUID'),
    (['text'], 'non-UUID'),
    (_flows(1) * 2, 'Duplicate record IDs'),
])
def test_validate_rows(rows, message):
    with pytest.raises(BackupError, match=message):
        validate_rows(rows)


# ------------------------------------------------------- TLS and redirects
def test_tls_context_always_verifies():
    context = tls_context()
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is True
    assert context.minimum_version >= ssl.TLSVersion.TLSv1_2
    opener = build_opener()
    https = [h for h in opener.handlers if isinstance(h, urllib.request.HTTPSHandler)]
    assert len(https) == 1 and https[0]._context.verify_mode == ssl.CERT_REQUIRED
    assert any(isinstance(h, NoRedirect) for h in opener.handlers)


class _Recorder(http.server.BaseHTTPRequestHandler):
    hits: list = []

    def do_GET(self):  # noqa: N802
        type(self).hits.append((self.path, self.headers.get('Authorization')))
        if self.path.endswith('/version'):
            self.send_response(302)
            self.send_header('Location', '/api/v1/elsewhere')
            self.end_headers()
        else:
            body = json.dumps({'version': '1'}).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def http_server():
    _Recorder.hits = []
    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), _Recorder)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()


def test_redirects_are_never_followed(http_server):
    client = FlowiseClient('https://flowise.example.com', KEY)
    client.base = f'http://127.0.0.1:{http_server.server_address[1]}/api/v1'  # local plain-HTTP test server
    with pytest.raises(BackupError) as info:
        client.get('/version')
    assert str(info.value) == 'HTTP 302' and info.value.title == 'Redirect blocked'
    assert [path for path, _ in _Recorder.hits] == ['/api/v1/version']  # the target was never requested


def _openssl():
    for candidate in (shutil.which('openssl'), r'C:\Program Files\Git\usr\bin\openssl.exe',
                      r'C:\Program Files\Git\mingw64\bin\openssl.exe'):
        if candidate and Path(candidate).is_file():
            return candidate
    return None


@pytest.fixture
def https_server(tmp_path):
    openssl = _openssl()
    if not openssl:
        pytest.skip('openssl not available to create a throwaway test certificate')
    cert, key = tmp_path / 'cert.pem', tmp_path / 'key.pem'
    subprocess.run([openssl, 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-keyout', str(key), '-out', str(cert),
                    '-days', '2', '-subj', '/CN=127.0.0.1', '-addext', 'subjectAltName=IP:127.0.0.1'],
                   check=True, capture_output=True, timeout=60)
    _Recorder.hits = []
    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), _Recorder)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server, cert
    server.shutdown()
    server.server_close()


def test_untrusted_certificate_is_rejected_before_any_request(https_server):
    server, cert = https_server
    port = server.server_address[1]
    client = FlowiseClient(f'https://127.0.0.1:{port}', KEY, timeout=10)
    with pytest.raises(BackupError, match='TLS certificate verification failed'):
        client.get('/document-store/store')
    assert _Recorder.hits == []  # the API key never reached the server

    # Control: the same server works when its certificate is explicitly trusted.
    trusted = ssl.create_default_context(cafile=str(cert))
    opener = urllib.request.build_opener(NoRedirect(), urllib.request.HTTPSHandler(context=trusted))
    ok = FlowiseClient(f'https://127.0.0.1:{port}', KEY, opener=opener, timeout=10)
    assert ok.get('/document-store/store') == {'version': '1'}


def test_silent_server_times_out():
    listener = socket.socket()
    listener.bind(('127.0.0.1', 0))
    listener.listen(1)
    accepted = []
    thread = threading.Thread(target=lambda: accepted.append(listener.accept()), daemon=True)
    thread.start()
    try:
        client = FlowiseClient(f'https://127.0.0.1:{listener.getsockname()[1]}', KEY, timeout=1)
        with pytest.raises(BackupError) as info:
            client.get('/version')
        assert str(info.value) == 'Request timed out'
        assert '1 seconds' in info.value.hint
    finally:
        for conn, _ in accepted:
            conn.close()
        listener.close()


def test_closed_port_is_connection_refused():
    probe = socket.socket()
    probe.bind(('127.0.0.1', 0))
    port = probe.getsockname()[1]
    probe.close()
    client = FlowiseClient(f'https://127.0.0.1:{port}', KEY, timeout=5)
    with pytest.raises(BackupError) as info:
        client.get('/version')
    assert str(info.value) in ('Connection refused', 'Request timed out')


def test_fake_opener_rejects_unknown_paths():
    opener = FakeOpener()
    with pytest.raises(urllib.error.HTTPError):
        opener.open(urllib.request.Request(SELFTEST_URL + '/api/v1/unknown'))
