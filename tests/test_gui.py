"""GUI behaviour driven through the real CustomTkinter window (offline data)."""
import threading
import time
import tkinter as tk

import pytest

from conftest import KEY
from flowise_backup.client import FlowiseClient
from flowise_backup.events import ErrorEvent, LogEvent, ProgressEvent
from flowise_backup.gui import MASK, App
from flowise_backup.selftest import SELFTEST_URL, FakeOpener, synthetic_data

pytestmark = pytest.mark.gui


@pytest.fixture
def make_app():
    apps = []

    def factory(data=None, **kwargs):
        opener = FakeOpener(synthetic_data() if data is None else data, **kwargs)
        try:
            app = App(client_factory=lambda url, key: FlowiseClient(url, key, opener=opener))
        except tk.TclError as exc:  # pragma: no cover - headless machine
            pytest.skip(f'no display: {exc}')
        apps.append(app)
        app.update()
        return app, opener
    yield factory
    for app in apps:
        try:
            app.shutdown()
        except tk.TclError:
            pass


def fill(app, tmp_path, url=SELFTEST_URL, key=KEY):
    app.url_entry.insert(0, url)
    app.key_entry.insert(0, key)
    app.dest_entry.insert(0, str(tmp_path))


def pump_until_idle(app, timeout=30):
    deadline = time.monotonic() + timeout
    while app.is_running and time.monotonic() < deadline:
        app.update()
        time.sleep(0.01)
    app.update()
    assert not app.is_running, 'backup did not finish'


def visible(widget):
    return bool(widget.winfo_manager())


def test_full_backup_through_gui(make_app, tmp_path):
    app, opener = make_app(delay=0.01)
    finished = []
    app.add_finished_listener(finished.append)
    fill(app, tmp_path, url='flowise.selftest.invalid/')
    app.start_backup()
    assert app.is_running
    for widget in (app.url_entry, app.key_entry, app.dest_entry, app.start_button, app.folder_button, app.eye_button):
        assert widget.cget('state') == 'disabled'
    assert app.url_entry.get() == SELFTEST_URL  # normalized
    pump_until_idle(app)

    (result,) = finished
    assert result.status == 'PARTIAL'  # variable values are excluded by design
    assert app.progress.get() == pytest.approx(1.0)
    assert visible(app.result_card) and visible(app.open_button)
    assert app.result_title.cget('text') == 'Partial backup'
    assert app.sha_value.get() == result.sha256
    assert str(result.zip_path) in app.archive_value.cget('text')
    assert app.key_entry.get() == ''  # key cleared after the run
    for widget in (app.url_entry, app.key_entry, app.dest_entry, app.start_button):
        assert widget.cget('state') == 'normal'
    log = app.log_box.get('1.0', 'end')
    assert 'Status: PARTIAL' in log and KEY not in log
    assert all(method == 'GET' for method, _, _ in opener.calls)


def test_complete_backup_is_shown_as_complete(make_app, tmp_path):
    data = synthetic_data()
    data['variables'] = []
    app, _ = make_app(data)
    fill(app, tmp_path)
    app.start_backup()
    pump_until_idle(app)
    assert app.result_title.cget('text') == 'Backup complete'
    assert not visible(app.issues_label)
    assert app.progress_label.cget('text').startswith('Completed in')


def test_failed_category_listed_in_partial_result(make_app, tmp_path):
    data = synthetic_data()
    data['assistants'] = 403
    app, _ = make_app(data)
    fill(app, tmp_path)
    app.start_backup()
    pump_until_idle(app)
    assert 'Assistants: Access denied (HTTP 403)' in app.issues_label.cget('text')
    texts = [w.cget('text') for w in app.counts_frame.winfo_children()]
    assert 'failed' in texts


def test_authentication_failure_shows_error_and_clears_key(make_app, tmp_path):
    data = synthetic_data()
    for c in ('agentflows_v2', 'agentflows_v1', 'chatflows', 'assistant_flows'):
        data[c] = 401
    app, _ = make_app(data)
    fill(app, tmp_path)
    app.start_backup()
    pump_until_idle(app)
    assert app.result_title.cget('text') == 'Backup failed'
    assert 'Authentication failed' in app.result_summary.cget('text')
    assert 'API key' in app.issues_label.cget('text')
    assert not visible(app.open_button)
    assert app.key_entry.get() == ''
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize('field, value, fragment', [
    ('url', 'http://flowise.example.com', 'HTTPS is required'),
    ('key', '', 'API key is required'),
    ('dest', 'Z:\\definitely\\missing\\folder', 'does not exist'),
])
def test_invalid_input_never_starts_a_backup(make_app, tmp_path, field, value, fragment):
    app, opener = make_app()
    fill(app, tmp_path)
    entry = {'url': app.url_entry, 'key': app.key_entry, 'dest': app.dest_entry}[field]
    entry.delete(0, 'end')
    if value:
        entry.insert(0, value)
    app.start_backup()
    app.update()
    label = {'url': app.url_error, 'key': app.key_error, 'dest': app.dest_error}[field]
    assert not app.is_running and opener.calls == []
    assert visible(label) and fragment in label.cget('text')
    assert entry in app._invalid


def test_progress_and_log_events_update_widgets(make_app):
    app, _ = make_app()
    app.handle_event(ProgressEvent(5, 15, 'Exporting Chatflows'))
    assert app.progress.get() == pytest.approx(5 / 15)
    assert app.progress_label.cget('text') == 'Step 6 of 15 \u00b7 Exporting Chatflows'
    app.handle_event(LogEvent('[OK] Chatflows: 3', 'ok'))
    assert '[OK] Chatflows: 3' in app.log_box.get('1.0', 'end')
    app.handle_event(ErrorEvent('Request timed out', 'Check VPN.'))
    assert app.result_title.cget('text') == 'Backup failed' and visible(app.result_card)


def test_events_are_handled_on_the_main_thread(make_app, tmp_path):
    app, _ = make_app()
    threads = []
    original = app.handle_event

    def spy(event):
        threads.append(threading.current_thread() is threading.main_thread())
        original(event)
    app.handle_event = spy
    fill(app, tmp_path)
    app.start_backup()
    pump_until_idle(app)
    assert threads and all(threads)


def test_key_visibility_toggle(make_app):
    app, _ = make_app()
    app.key_entry.insert(0, KEY)
    assert app.key_entry._entry.cget('show') == MASK
    app.toggle_key_visibility()
    assert app.key_entry._entry.cget('show') == ''
    app.toggle_key_visibility()
    assert app.key_entry._entry.cget('show') == MASK


def test_second_start_is_ignored_while_running(make_app, tmp_path):
    app, opener = make_app(delay=0.05)
    fill(app, tmp_path)
    app.start_backup()
    worker = app._worker
    app.start_backup()
    assert app._worker is worker
    pump_until_idle(app)
    assert len([p for p in tmp_path.iterdir() if p.is_dir()]) == 1
