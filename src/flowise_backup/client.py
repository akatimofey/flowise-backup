"""Read-only Flowise REST client (HTTPS GET only, no redirects, verified TLS)."""
from __future__ import annotations

import http.client
import json
import re
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request

from . import __version__
from .errors import (BackupError, connection_refused, dns_error, http_error, invalid_json, network_error, timeout_error,
                     tls_error)
from .resources import ROUTES, VERSION_ROUTE

MAX_BYTES = 100 * 1024 * 1024
TIMEOUT_SECONDS = 60
UUID_RE = re.compile(r'(?i)\b[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}\b')
USER_AGENT = f'FlowiseBackup/{__version__}'

# The client refuses any route that is not one of the backup's read-only list
# endpoints (optionally with page/limit), so it can never reach the
# Prediction API or anything else.
_ALLOWED_ROUTES = frozenset({route for route, _ in ROUTES.values()} | {VERSION_ROUTE})
_PAGE_SUFFIX_RE = re.compile(r'[?&]page=\d{1,3}&limit=\d{1,4}$')


def check_route(route: str) -> None:
    if _PAGE_SUFFIX_RE.sub('', route) not in _ALLOWED_ROUTES:
        raise BackupError('Request blocked: not a read-only backup endpoint')


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Turn every redirect into an HTTP error so the API key is never forwarded."""

    def redirect_request(self, *args, **kwargs):
        return None


def tls_context() -> ssl.SSLContext:
    """Default context: certificate chain and host name are always verified.

    On Windows it trusts the Windows certificate store, so corporate root
    certificates installed there are honoured.
    """
    context = ssl.create_default_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname
    return context


def build_opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(NoRedirect(), urllib.request.HTTPSHandler(context=tls_context()))


def validate_origin(base: str) -> None:
    """Same origin rules as the original engine's Client."""
    if any(c.isspace() or ord(c) < 32 for c in base) or '\\' in base:
        raise BackupError('Invalid server address.')
    try:
        parts = urllib.parse.urlsplit(base)
        _ = parts.port  # Validate explicit port, if present.
    except ValueError:
        raise BackupError('Invalid server address.') from None
    if (parts.scheme != 'https' or not parts.hostname or parts.username or parts.password or parts.query
            or parts.fragment or parts.path not in ('', '/')):
        raise BackupError('Use an HTTPS origin without path, credentials or query.')


def _connection_error(reason, timeout: int) -> BackupError:
    if isinstance(reason, ssl.SSLCertVerificationError):
        return tls_error(certificate=True)
    if isinstance(reason, ssl.SSLError):
        return tls_error(certificate=False)
    if isinstance(reason, TimeoutError) or (isinstance(reason, str) and 'timed out' in reason.lower()):
        return timeout_error(timeout)
    if isinstance(reason, socket.gaierror):
        return dns_error()
    if isinstance(reason, ConnectionRefusedError):
        return connection_refused()
    return network_error()


def _reject_constant(name):
    raise ValueError(f'non-standard JSON constant {name}')


def unpack(payload):
    if isinstance(payload, list):
        return payload, None
    if isinstance(payload, dict) and isinstance(payload.get('data'), list):
        total = payload.get('total')
        if total is not None and (type(total) is not int or total < 0):
            raise BackupError('Invalid pagination total')
        return payload['data'], total
    raise BackupError('Unexpected list response')


def validate_rows(rows):
    if any(not isinstance(r, dict) or not isinstance(r.get('id'), str) or not UUID_RE.fullmatch(r['id']) for r in rows):
        raise BackupError('Unexpected record structure or non-UUID ID')
    if len({r['id'] for r in rows}) != len(rows):
        raise BackupError('Duplicate record IDs')
    return rows


class FlowiseClient:
    """Minimal GET-only client. Holds the API key in memory until close()."""

    def __init__(self, base_url: str, api_key: str, *, opener=None, timeout: int = TIMEOUT_SECONDS):
        validate_origin(base_url)
        self.base_url = base_url.rstrip('/')
        self.base = self.base_url + '/api/v1'
        self._opener = opener if opener is not None else build_opener()
        self._key = api_key
        self.timeout = timeout
        self.requests = 0

    def __repr__(self) -> str:  # never include the key
        return f'FlowiseClient({self.base_url!r})'

    def close(self) -> None:
        self._key = None

    def get(self, route: str):
        check_route(route)
        if not self._key:
            raise BackupError('API key is no longer available')
        self.requests += 1
        request = urllib.request.Request(
            self.base + route, method='GET',
            headers={'Authorization': 'Bearer ' + self._key, 'Accept': 'application/json', 'User-Agent': USER_AGENT})
        try:
            with self._opener.open(request, timeout=self.timeout) as response:
                raw = response.read(MAX_BYTES + 1)
        except urllib.error.HTTPError as exc:
            code = exc.code
            try:
                exc.close()
            except Exception:
                pass
            raise http_error(code) from None
        except urllib.error.URLError as exc:
            raise _connection_error(exc.reason, self.timeout) from None
        except (OSError, http.client.HTTPException) as exc:
            raise _connection_error(exc, self.timeout) from None
        if len(raw) > MAX_BYTES:
            raise BackupError('Response exceeds 100 MiB limit',
                              hint='A single API response is larger than 100 MiB, which the backup refuses for safety.')
        try:
            return json.loads(raw, parse_constant=_reject_constant)
        except (ValueError, UnicodeError):
            raise invalid_json() from None

    def list(self, route: str):
        # Upstream defaults to no pagination. If an envelope is truncated,
        # use bounded page/limit requests and verify total and uniqueness.
        first = self.get(route)
        rows, total = unpack(first)
        if total is None or total == len(rows):
            return validate_rows(rows)
        if total < len(rows):
            raise BackupError('Invalid pagination total')
        result = []
        seen = set()
        for page in range(1, 101):
            sep = '&' if '?' in route else '?'
            batch, count = unpack(self.get(f'{route}{sep}page={page}&limit=100'))
            validate_rows(batch)
            if count is not None and count != total:
                raise BackupError('Total changed during pagination')
            if not batch or any(r['id'] in seen for r in batch):
                raise BackupError('Incomplete or repeated pagination page')
            seen.update(r['id'] for r in batch)
            result.extend(batch)
            if len(result) == total:
                return result
            if len(result) > total:
                break
        raise BackupError('Pagination incomplete or safety limit reached')
