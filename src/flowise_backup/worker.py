"""Background worker that runs one backup and reports through a thread-safe queue."""
from __future__ import annotations

import queue
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .backup import run_backup
from .client import FlowiseClient
from .errors import BackupError, filesystem_error
from .events import ErrorEvent, FinishedEvent, LogEvent, ResultEvent


@dataclass
class BackupRequest:
    base_url: str
    api_key: str = field(repr=False)
    output_dir: Path

    def __repr__(self) -> str:  # explicit: the key must never appear in a repr
        return f'BackupRequest(base_url={self.base_url!r}, output_dir={str(self.output_dir)!r})'


class BackupWorker:
    """Runs run_backup() on a daemon thread. The GUI only reads the queue.

    Events, in order: LogEvent/ProgressEvent ..., then ResultEvent or
    ErrorEvent, then always exactly one FinishedEvent.
    """

    def __init__(self, request: BackupRequest, events: queue.Queue,
                 client_factory: Callable[..., object] = FlowiseClient):
        self._request: BackupRequest | None = request
        self._events = events
        self._client_factory = client_factory
        self._thread = threading.Thread(target=self._run, name='flowise-backup-worker', daemon=True)
        self._started = False

    def start(self) -> None:
        if self._started:
            raise RuntimeError('A backup worker can only be started once')
        self._started = True
        self._thread.start()

    def is_alive(self) -> bool:
        return self._thread.is_alive()

    def join(self, timeout: float | None = None) -> None:
        self._thread.join(timeout)

    @property
    def holds_key(self) -> bool:
        return self._request is not None

    def _run(self) -> None:
        emit = self._events.put
        client = None
        try:
            request = self._request
            client = self._client_factory(request.base_url, request.api_key)
            emit(LogEvent(f'Connecting to {request.base_url} (read-only GET requests)'))
            result = run_backup(client, request.output_dir, source=request.base_url, report=emit)
            emit(ResultEvent(result))
        except BackupError as exc:
            folder = str(exc.partial_folder) if exc.partial_folder else None
            emit(ErrorEvent(exc.display, exc.hint, folder))
        except OSError as exc:
            error = filesystem_error(exc)
            emit(ErrorEvent(error.display, error.hint))
        except Exception as exc:  # a bug: report the type only, never the details
            emit(ErrorEvent(f'Unexpected internal error ({type(exc).__name__})',
                            'The backup stopped unexpectedly. Try again; if it keeps failing, report the error name.'))
        finally:
            if client is not None and hasattr(client, 'close'):
                client.close()
            client = None
            request = None
            self._request = None  # drop the last reference to the API key
            emit(FinishedEvent())
