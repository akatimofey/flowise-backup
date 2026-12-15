"""Validation and normalization of the three user inputs."""
from __future__ import annotations

import ipaddress
import os
import re
import shutil
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from .errors import DISK_FULL_HINT, BackupError, filesystem_error

MIN_FREE_BYTES = 50 * 1024 * 1024
MAX_KEY_LENGTH = 4096
_LABEL_RE = re.compile(r'(?!-)[a-z0-9_-]{1,63}(?<!-)')
_URL_EXAMPLE = 'https://flowise.example.com'


def _invalid_address(detail: str | None = None) -> BackupError:
    return BackupError(detail or 'Invalid server address.',
                       hint=f'Enter the HTTPS address of the Flowise server, for example {_URL_EXAMPLE}')


def _normalize_host(host: str) -> str:
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None:
        return f'[{ip.compressed}]' if ip.version == 6 else str(ip)
    if '%' in host or ':' in host:
        raise _invalid_address()
    try:
        ascii_host = host.encode('idna').decode('ascii').lower()
    except UnicodeError:
        raise _invalid_address() from None
    ascii_host = ascii_host.removesuffix('.')
    if not ascii_host or len(ascii_host) > 253 or not all(_LABEL_RE.fullmatch(p) for p in ascii_host.split('.')):
        raise _invalid_address()
    return ascii_host


def normalize_base_url(raw: str | None) -> str:
    """Return ``https://host[:port]`` for a hostname or HTTPS origin.

    Accepts ``flowise.example.com``, ``https://flowise.example.com/`` and
    similar. Rejects plain HTTP, paths, queries, fragments and credentials, as
    the original engine did. Nothing is contacted here.
    """
    value = (raw or '').strip()
    if not value:
        raise BackupError('Flowise address is required.',
                          hint=f'Enter the HTTPS address of the Flowise server, for example {_URL_EXAMPLE}')
    if any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value) or '\\' in value:
        raise _invalid_address('The address contains spaces or invalid characters.')
    if '://' not in value:
        value = 'https://' + value
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        raise _invalid_address('The address has an invalid port or format.') from None
    scheme = parts.scheme.lower()
    if scheme == 'http':
        raise BackupError('HTTPS is required.',
                          hint='Plain HTTP would expose the API key on the network. Use the https:// address of the Flowise server.')
    if scheme != 'https':
        raise _invalid_address('Only https:// addresses are supported.')
    if parts.username is not None or parts.password is not None or '@' in parts.netloc:
        raise _invalid_address('The address must not contain a user name or password.')
    if parts.query or parts.fragment or '?' in value or '#' in value:
        raise _invalid_address('Remove the query (?...) or fragment (#...) from the address.')
    if not parts.hostname:
        raise _invalid_address()
    host = _normalize_host(parts.hostname)
    if parts.path.strip('/'):
        raise BackupError('The address must not contain a path.',
                          hint=f'Enter only the server address, for example https://{host}')
    if port == 0:
        raise _invalid_address('The address has an invalid port or format.')
    return f'https://{host}' + (f':{port}' if port not in (None, 443) else '')


def validate_api_key(raw: str | None) -> str:
    """Return the trimmed key. Error messages never include the key itself."""
    key = (raw or '').strip()
    if key[:7].lower() == 'bearer ':
        key = key[7:].strip()
    elif key.lower() == 'bearer':
        key = ''
    if not key:
        raise BackupError('API key is required.', hint='Paste an API key created in Flowise (Settings > API Keys).')
    if any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in key):
        raise BackupError('The API key contains spaces or line breaks.', hint='Copy the key again and paste only the key itself.')
    if not key.isascii() or not key.isprintable():
        raise BackupError('The API key contains unsupported characters.', hint='Copy the key again and paste only the key itself.')
    if len(key) > MAX_KEY_LENGTH:
        raise BackupError('The API key is too long.', hint='Copy the key again and paste only the key itself.')
    return key


def format_size(size: int) -> str:
    value = float(size)
    for unit in ('bytes', 'KB', 'MB', 'GB'):
        if value < 1024 or unit == 'GB':
            return f'{int(value)} bytes' if unit == 'bytes' else f'{value:.1f} {unit}'
        value /= 1024
    return f'{value:.1f} TB'  # pragma: no cover


def _check_writable(folder: Path) -> None:
    probe = folder / f'.flowise-backup-write-test-{uuid.uuid4().hex}.tmp'
    with open(probe, 'xb') as handle:
        handle.write(b'ok')
    probe.unlink()


def validate_output_dir(raw, min_free_bytes: int = MIN_FREE_BYTES) -> Path:
    """Return the resolved destination folder after checking it is usable."""
    text = '' if raw is None else str(raw).strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ('"', "'"):
        text = text[1:-1].strip()
    if not text:
        raise BackupError('Backup destination is required.', hint='Choose an existing folder with the folder button.')
    path = Path(os.path.expandvars(text)).expanduser()
    try:
        if not path.exists():
            raise BackupError('The destination folder does not exist.',
                              hint='Choose an existing folder with the folder button, or create the folder first.')
        if not path.is_dir():
            raise BackupError('The destination is not a folder.', hint='Choose a folder, not a file.')
        path = path.resolve(strict=True)
        _check_writable(path)
        free = shutil.disk_usage(path).free
    except OSError as exc:
        raise filesystem_error(exc) from None
    if free < min_free_bytes:
        raise BackupError('Not enough disk space',
                          hint=f'Only {format_size(free)} is free on the destination drive; at least '
                               f'{format_size(min_free_bytes)} is required. {DISK_FULL_HINT}')
    return path
