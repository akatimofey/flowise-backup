"""Backup orchestration: workspace discovery, export, manifest and archive.

The sequence of API calls, the files written and the manifest fields follow
the original flowise_workspace_backup.py engine, so backups made with
this application have the same layout and can be compared with older ones.
"""
from __future__ import annotations

import datetime as dt
import shutil
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import BACKUP_FORMAT_VERSION, __version__
from .archive import create_zip, digest, verify_checksum_file, verify_zip, write_checksums, write_sidecar
from .dependencies import dependency_map
from .errors import DISK_FULL_HINT, BackupError, filesystem_error, http_error
from .events import TOTAL_STAGES, LogEvent, ProgressEvent
from .resources import EXCLUDED, LABELS, NOTES, ROUTES, VARIABLE_METADATA_FIELDS, VERSION_ROUTE
from .serialization import export_collection, graph, save_json, variable_metadata
from .validation import MIN_FREE_BYTES, format_size

Report = Callable[[object], None]
COMPLETE = 'SELECTED_SCOPE_OK'
PARTIAL = 'PARTIAL'


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _folder_suffix() -> str:
    return uuid.uuid4().hex[:8]


@dataclass
class BackupResult:
    status: str
    workspace_id: str
    anchor_category: str
    anchor_unchanged: bool
    collections: dict
    folder: Path
    zip_path: Path
    zip_size: int
    sha256: str
    requests: int
    source: str
    started: dt.datetime | None = None
    finished: dt.datetime | None = None
    notes: list = field(default_factory=list)

    @property
    def complete(self) -> bool:
        return self.status == COMPLETE

    def exported(self):
        """(category, label, count, status) for categories that were saved."""
        return [(c, LABELS[c], s['count'], s['status']) for c, s in self.collections.items()
                if c in ROUTES and s['status'] != 'FAILED']

    def issues(self):
        """Human-readable reasons why the backup is not complete."""
        items = []
        for category, s in self.collections.items():
            label = LABELS.get(category, category)
            if s['status'] == 'FAILED':
                items.append(f'{label}: {s.get("detail") or s["reason"]}')
            elif s['status'] == 'UNAVAILABLE':
                items.append(f'{label}: unavailable ({s.get("detail") or s["reason"]})')
            elif s['status'] == 'SCOPE_UNVERIFIED':
                items.append(f'{label}: {s["missingWorkspaceId"]} records without workspace ID')
            elif s['status'] == 'METADATA_ONLY':
                items.append(f'{label}: names only; values are intentionally not exported')
        if not self.anchor_unchanged:
            items.append(f'{LABELS[self.anchor_category]} changed during the backup; run it again for a consistent copy')
        return items


class _Progress:
    def __init__(self, report: Report):
        self.report = report
        self.completed = 0

    def stage(self, name: str) -> None:
        self.report(ProgressEvent(self.completed, TOTAL_STAGES, name))

    def done(self) -> None:
        self.completed += 1

    def finish(self) -> None:
        self.completed = TOTAL_STAGES
        self.report(ProgressEvent(TOTAL_STAGES, TOTAL_STAGES, 'Done'))

    def log(self, message: str, level: str = 'info') -> None:
        self.report(LogEvent(message, level))


def scope_rows(rows, workspace, allow_unverified=False):
    if any(r.get('workspaceId') and str(r['workspaceId']).lower() != workspace for r in rows):
        raise BackupError('Workspace mismatch; nothing from this collection saved')
    missing = sum(not r.get('workspaceId') for r in rows)
    if missing and not allow_unverified:
        raise BackupError(f'{missing} records lack workspaceId; scope not independently verified')
    return missing


def discover_workspace(client, expected=None):
    """Use the first nonempty, fully scoped flow collection as the anchor."""
    expected = str(uuid.UUID(expected)) if expected else None
    cached = {}
    failures = []
    errors = []
    for category, (route, kind) in ROUTES.items():
        if not kind:
            continue
        try:
            rows = client.list(route)
        except BackupError as exc:
            failures.append(f'{category}: {exc}')
            errors.append(exc)
            continue
        cached[category] = rows
        if not rows:
            continue
        if any(r.get('type') != kind for r in rows):
            raise BackupError(f'{category}: unexpected flow type')
        ids = set()
        for row in rows:
            try:
                ids.add(str(uuid.UUID(str(row.get('workspaceId')))))
            except (ValueError, AttributeError, TypeError):
                raise BackupError('Cannot independently verify workspace: missing/invalid workspaceId',
                                  hint='Flow records do not carry a workspace ID, so the backup cannot prove it is '
                                       'limited to one workspace. Use a Flowise version with workspaces.') from None
        if len(ids) != 1:
            raise BackupError('Multiple workspaces returned. Select the intended workspace in Flowise/use its scoped token; no files saved.',
                              hint='Use an API key that belongs to exactly one workspace.')
        workspace = ids.pop()
        if expected and workspace != expected:
            raise BackupError('Discovered workspace differs from requested workspace; no files saved.')
        scope_rows(rows, workspace)
        for row in rows:
            graph(row)
        return workspace, category, rows, cached
    details = '; '.join(failures)
    if errors and not cached and len({str(e) for e in errors}) == 1 and str(errors[0]).startswith('HTTP '):
        # Every flow endpoint failed the same way (typically 401/403): say so plainly.
        exc = http_error(int(str(errors[0]).split()[1]))
        raise BackupError(f'{exc.title} ({errors[0]}) on all flow endpoints', hint=exc.hint)
    if errors and not cached:
        first = errors[0]
        raise BackupError(f'{first.display} on all flow endpoints', hint=first.hint)
    raise BackupError('No nonempty, scoped flow collection found. Cannot verify workspace.' + (f' ({details})' if details else ''),
                      hint='The workspace must contain at least one flow (Agentflow, Chatflow or Assistant) so that its '
                           'workspace ID can be verified. Check that the API key belongs to the intended workspace.')


def _resolve_root(output_dir) -> Path:
    try:
        root = Path(output_dir).expanduser().resolve(strict=True)
        if not root.is_dir():
            raise BackupError('Output must be an existing approved directory')
        free = shutil.disk_usage(root).free
    except OSError as exc:
        raise filesystem_error(exc) from None
    if free < MIN_FREE_BYTES:
        raise BackupError('Not enough disk space',
                          hint=f'Only {format_size(free)} is free on the destination drive. {DISK_FULL_HINT}')
    return root


def run_backup(client, output_dir, *, source: str, workspace_id: str | None = None,
               allow_unverified_scope: bool = False, report: Report | None = None) -> BackupResult:
    """Run a complete backup. Raises BackupError for fatal problems."""
    progress = _Progress(report or (lambda event: None))
    started = _now()
    root = _resolve_root(output_dir)

    progress.stage('Detecting workspace')
    workspace, anchor_category, anchor, cached = discover_workspace(client, workspace_id)
    progress.log(f'Workspace detected: {workspace}', 'ok')
    progress.log(f'Anchor: {anchor_category} ({len(anchor)} records)')
    progress.done()

    stamp = _now().strftime('%Y%m%dT%H%M%SZ')
    folder = root / f'Flowise_Workspace_{stamp}_{_folder_suffix()}'
    try:
        folder.mkdir(mode=0o700)
    except OSError as exc:
        raise filesystem_error(exc) from None
    progress.log(f'Backup folder: {folder}')
    try:
        return _export(client, folder, workspace, anchor_category, anchor, cached, progress,
                       source=source, allow_unverified_scope=allow_unverified_scope, started=started)
    except BackupError as exc:
        exc.partial_folder = folder
        raise
    except OSError as exc:
        error = filesystem_error(exc)
        error.partial_folder = folder
        raise error from None


def _export(client, folder, workspace, anchor_category, anchor, cached, progress, *, source,
            allow_unverified_scope, started) -> BackupResult:
    summary = {}
    collections = {}

    progress.stage('Reading server version')
    try:
        version = client.get(VERSION_ROUTE)
        save_json(folder / 'server_version.json', version)
        progress.log('Server version saved', 'ok')
    except BackupError as exc:
        summary['server_version'] = {'status': 'UNAVAILABLE', 'reason': str(exc)}
        progress.log(f'Server version unavailable: {exc.display}', 'warn')
    progress.done()

    for category, (route, kind) in ROUTES.items():
        progress.stage(f'Exporting {LABELS[category]}')
        try:
            rows = cached[category] if category in cached else client.list(route)
            missing = scope_rows(rows, workspace, allow_unverified_scope)
            if kind and any(r.get('type') != kind for r in rows):
                raise BackupError('Unexpected flow type')
            if category == 'variables':
                # Avoid writing potentially sensitive variable values.
                rows = variable_metadata(rows)
            export_collection(folder, category, rows, kind)
            collections[category] = rows
            status = 'SCOPE_UNVERIFIED' if missing else ('METADATA_ONLY' if category == 'variables' and rows else ('OK' if rows else 'EMPTY'))
            summary[category] = {'status': status, 'count': len(rows), 'endpoint': route, 'missingWorkspaceId': missing}
            progress.log(f'[{status}] {LABELS[category]}: {len(rows)}', 'ok' if status in ('OK', 'EMPTY') else 'warn')
        except BackupError as exc:
            summary[category] = {'status': 'FAILED', 'reason': str(exc), 'endpoint': route}
            if exc.title or exc.hint:
                summary[category]['detail'] = exc.display
            progress.log(f'[FAILED] {LABELS[category]}: {exc.display}', 'error')
        progress.done()

    progress.stage('Mapping dependencies')
    save_json(folder / 'dependencies' / 'references.json', dependency_map(collections))
    progress.done()

    # Recheck the selected flow anchor (not an atomic snapshot).
    progress.stage('Checking consistency')
    try:
        end = client.list(ROUTES[anchor_category][0])
        scope_rows(end, workspace)
        key = lambda rows: {r['id']: (r.get('updatedDate'), r.get('flowData')) for r in rows}
        stable = key(end) == key(anchor)
    except BackupError:
        stable = False
    progress.log('Anchor unchanged during backup' if stable else 'Anchor changed or could not be re-read during backup',
                 'ok' if stable else 'warn')
    progress.done()

    progress.stage('Writing manifest')
    complete = stable and all(x['status'] in ('OK', 'EMPTY') for x in summary.values())
    status = COMPLETE if complete else PARTIAL
    save_json(folder / 'manifest.json', {
        'backupVersion': BACKUP_FORMAT_VERSION, 'createdAtUtc': _now().isoformat(),
        'source': source, 'workspaceId': workspace, 'status': status,
        'anchorCategory': anchor_category, 'anchorUnchanged': stable,
        'agentflowAnchorUnchanged': stable if anchor_category == 'agentflows_v2' else None,
        'requests': client.requests, 'collections': summary,
        'excluded': list(EXCLUDED),
        'notes': list(NOTES),
        'generator': f'Flowise Backup {__version__}',
        'variableFieldsSaved': list(VARIABLE_METADATA_FIELDS),
    })
    progress.done()

    progress.stage('Creating ZIP archive')
    files = write_checksums(folder)
    zip_path = create_zip(folder, files)
    progress.done()

    progress.stage('Verifying archive')
    verify_checksum_file(folder)
    verify_zip(zip_path, folder, files)
    sha = write_sidecar(zip_path)
    progress.log('ZIP archive verified (CRC and SHA-256)', 'ok')
    progress.finish()

    return BackupResult(status=status, workspace_id=workspace, anchor_category=anchor_category, anchor_unchanged=stable,
                        collections=summary, folder=folder, zip_path=zip_path, zip_size=zip_path.stat().st_size,
                        sha256=sha, requests=client.requests, source=source, started=started, finished=_now())


__all__ = ['BackupResult', 'COMPLETE', 'PARTIAL', 'discover_workspace', 'run_backup', 'scope_rows', 'digest']
