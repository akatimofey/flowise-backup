"""Background worker lifecycle and event protocol."""
import queue
import threading

import pytest

from conftest import KEY
from flowise_backup.client import FlowiseClient
from flowise_backup.events import ErrorEvent, FinishedEvent, LogEvent, ProgressEvent, ResultEvent
from flowise_backup.selftest import SELFTEST_URL, FakeOpener, synthetic_data
from flowise_backup.worker import BackupRequest, BackupWorker


def drain(events: queue.Queue):
    items = []
    while True:
        try:
            items.append(events.get_nowait())
        except queue.Empty:
            return items


def start(tmp_path, data=None, factory=None, **opener_kwargs):
    events = queue.Queue()
    clients = []

    def default_factory(url, key):
        client = FlowiseClient(url, key, opener=FakeOpener(data, **opener_kwargs))
        clients.append(client)
        return client
    worker = BackupWorker(BackupRequest(SELFTEST_URL, KEY, tmp_path), events, factory or default_factory)
    worker.start()
    worker.join(timeout=30)
    assert not worker.is_alive()
    return worker, drain(events), clients


def test_successful_run_event_sequence(tmp_path):
    worker, events, clients = start(tmp_path)
    assert isinstance(events[-1], FinishedEvent)
    assert sum(isinstance(e, FinishedEvent) for e in events) == 1
    results = [e for e in events if isinstance(e, ResultEvent)]
    assert len(results) == 1 and events.index(results[0]) == len(events) - 2
    assert not any(isinstance(e, ErrorEvent) for e in events)
    assert any(isinstance(e, ProgressEvent) and e.completed == e.total for e in events)
    assert results[0].result.zip_path.is_file()
    assert worker.holds_key is False  # request (and key) dropped
    assert clients[0]._key is None  # client closed


def test_backup_error_becomes_error_event(tmp_path):
    data = synthetic_data()
    for c in ('agentflows_v2', 'agentflows_v1', 'chatflows', 'assistant_flows'):
        data[c] = 401
    worker, events, clients = start(tmp_path, data)
    errors = [e for e in events if isinstance(e, ErrorEvent)]
    assert len(errors) == 1 and 'Authentication failed' in errors[0].message and errors[0].hint
    assert not any(isinstance(e, ResultEvent) for e in events)
    assert isinstance(events[-1], FinishedEvent)
    assert worker.holds_key is False and clients[0]._key is None


def test_unexpected_exception_reports_type_only(tmp_path):
    class Broken:
        requests = 0

        def list(self, route):
            raise RuntimeError(f'boom {KEY}')

        def close(self):
            self.closed = True
    broken = Broken()
    worker, events, _ = start(tmp_path, factory=lambda url, key: broken)
    (error,) = [e for e in events if isinstance(e, ErrorEvent)]
    assert error.message == 'Unexpected internal error (RuntimeError)'
    assert KEY not in repr(events)
    assert broken.closed and isinstance(events[-1], FinishedEvent)


def test_os_error_is_explained(tmp_path):
    def factory(url, key):
        raise PermissionError(13, 'Access is denied')
    _, events, _ = start(tmp_path, factory=factory)
    (error,) = [e for e in events if isinstance(e, ErrorEvent)]
    assert error.message == 'Permission denied while writing the backup'


def test_partial_folder_is_reported(tmp_path, monkeypatch):
    from flowise_backup import backup as backup_mod

    def explode(folder):
        raise OSError(28, 'No space left on device')
    monkeypatch.setattr(backup_mod, 'write_checksums', explode)
    _, events, _ = start(tmp_path)
    (error,) = [e for e in events if isinstance(e, ErrorEvent)]
    assert error.message == 'Not enough disk space' and error.partial_folder


def test_worker_runs_off_the_main_thread(tmp_path):
    seen = []

    def factory(url, key):
        seen.append(threading.current_thread() is threading.main_thread())
        return FlowiseClient(url, key, opener=FakeOpener())
    start(tmp_path, factory=factory)
    assert seen == [False]


def test_worker_starts_only_once(tmp_path):
    worker, _, _ = start(tmp_path)
    with pytest.raises(RuntimeError):
        worker.start()


def test_request_repr_hides_key(tmp_path):
    request = BackupRequest(SELFTEST_URL, KEY, tmp_path)
    assert KEY not in repr(request) and KEY not in str(request)
