"""User-facing errors and their actionable explanations."""
from __future__ import annotations

import errno


class BackupError(Exception):
    """An expected failure that can be shown to the user.

    ``str(exc)`` is the short reason. It is written to manifest.json and keeps
    the wording of the original engine (for example ``HTTP 403``).
    ``title`` is an optional friendly name for the problem and ``hint`` tells
    the user what to do about it. None of them ever contain the API key.
    """

    def __init__(self, message: str, hint: str | None = None, title: str | None = None):
        super().__init__(message)
        self.hint = hint
        self.title = title
        self.partial_folder = None  # set when files were already written

    @property
    def display(self) -> str:
        message = str(self)
        if self.title and self.title not in message:
            return f'{self.title} ({message})'
        return message


_HTTP = {
    400: ('Bad request', 'The server rejected the request. Check that the address points to a Flowise server.'),
    401: ('Authentication failed', 'The API key was rejected. Check that it is complete, still active, and was created in this Flowise instance.'),
    403: ('Access denied', 'The API key is not allowed to read this resource. Use a key with read access to the workspace, or ask your Flowise administrator.'),
    404: ('Not found', 'Check that the address is the Flowise server root without a path. This Flowise version may not provide this resource.'),
    408: ('Request timed out', 'The server took too long to answer. Check your VPN or network connection and try again.'),
    429: ('Too many requests', 'The server is rate limiting requests. Wait a minute, then run the backup again.'),
}

_REDIRECT_HINT = ('The server answered with a redirect, often to a sign-in page or another address. '
                  'Redirects are never followed, to protect the API key. Enter the final HTTPS address of the Flowise server.')
_SERVER_HINT = 'The Flowise server could not process the request. Try again later or contact your Flowise administrator.'


def http_error(code: int) -> BackupError:
    """Map an HTTP status code to a BackupError whose message stays ``HTTP <code>``."""
    if code in _HTTP:
        title, hint = _HTTP[code]
    elif 300 <= code < 400:
        title, hint = 'Redirect blocked', _REDIRECT_HINT
    elif code >= 500:
        title, hint = 'Server error', _SERVER_HINT
    else:
        title, hint = 'Unexpected HTTP response', 'Check the server address and try again.'
    return BackupError(f'HTTP {code}', hint=hint, title=title)


def tls_error(certificate: bool) -> BackupError:
    if certificate:
        return BackupError(
            'TLS certificate verification failed',
            hint=('The server certificate is not trusted by Windows, has expired, or does not match the address. '
                  'Check the address. On a corporate network, make sure the company root certificate is installed '
                  'in Windows. Certificate checks are never disabled.'))
    return BackupError('TLS connection error',
                       hint='A secure connection could not be established. Check the address, VPN and proxy settings.')


def timeout_error(seconds: int) -> BackupError:
    return BackupError('Request timed out',
                       hint=f'The server did not answer within {seconds} seconds. Check your VPN or network connection and try again.')


def dns_error() -> BackupError:
    return BackupError('Server address could not be resolved',
                       hint='Check the spelling of the address and that you are connected to the right network or VPN.')


def connection_refused() -> BackupError:
    return BackupError('Connection refused', hint='The server is not accepting HTTPS connections. Check the address and port.')


def network_error() -> BackupError:
    return BackupError('Network error', hint='The server could not be reached. Check your network, VPN and proxy settings.')


def invalid_json() -> BackupError:
    return BackupError('Invalid JSON response (possible login page)',
                       hint=('The server returned something other than Flowise API data, typically a sign-in or proxy page. '
                             'Check the address and the API key.'))


DISK_FULL_HINT = 'Free up space on the destination drive or choose another folder, then run the backup again.'
PERMISSION_HINT = ('Choose a folder you can write to (for example in Documents), or ask your administrator for access. '
                   'Close programs that may lock files in that folder.')

_DISK_FULL_WINERRORS = {39, 112}  # ERROR_HANDLE_DISK_FULL, ERROR_DISK_FULL


def filesystem_error(exc: OSError) -> BackupError:
    """Explain an OSError raised while reading or writing local files."""
    winerror = getattr(exc, 'winerror', None)
    if exc.errno == errno.ENOSPC or winerror in _DISK_FULL_WINERRORS:
        return BackupError('Not enough disk space', hint=DISK_FULL_HINT)
    if isinstance(exc, PermissionError) or exc.errno in (errno.EACCES, errno.EPERM):
        return BackupError('Permission denied while writing the backup', hint=PERMISSION_HINT)
    if isinstance(exc, FileNotFoundError):
        return BackupError('Destination folder is no longer available',
                           hint='The folder may have been moved, deleted or disconnected. Choose the folder again.')
    return BackupError(f'File system error ({type(exc).__name__})',
                       hint='The backup files could not be written. Check the destination folder and try again.')
