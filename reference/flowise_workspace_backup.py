#!/usr/bin/env python3
"""Read-only Flowise workspace configuration backup, Python 3.10+ (stdlib only)."""
import argparse
import datetime as dt
import getpass
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import subprocess
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
import warnings

VERSION = '2.4'
ROUTES = {
    'agentflows_v2': ('/chatflows?type=AGENTFLOW', 'AGENTFLOW'),
    'agentflows_v1': ('/chatflows?type=MULTIAGENT', 'MULTIAGENT'),
    'chatflows': ('/chatflows?type=CHATFLOW', 'CHATFLOW'),
    'assistant_flows': ('/chatflows?type=ASSISTANT', 'ASSISTANT'),
    'assistants': ('/assistants', None),
    'tools': ('/tools', None),
    'variables': ('/variables', None),
    'document_stores': ('/document-store/store', None),
}
MAX_BYTES = 100 * 1024 * 1024
UUID_RE = re.compile(r'(?i)\b[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}\b')
VAR_RE = re.compile(r'\$vars\.([\w-]+)|\{\{\s*\$vars\.([\w-]+)\s*\}\}')

class BackupError(Exception):
    pass

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None

class Client:
    def __init__(self, base, key):
        if any(c.isspace() or ord(c) < 32 for c in base) or '\\' in base:
            raise BackupError('Invalid server address.')
        p = urllib.parse.urlsplit(base)
        _ = p.port  # Validate explicit port, if present.
        if p.scheme != 'https' or not p.hostname or p.username or p.password or p.query or p.fragment or p.path not in ('', '/'):
            raise BackupError('Use an HTTPS origin without path, credentials or query.')
        self.base = base.rstrip('/') + '/api/v1'
        self.opener = urllib.request.build_opener(NoRedirect())
        self.key = key
        self.requests = 0

    def get(self, route):
        self.requests += 1
        req = urllib.request.Request(self.base + route, headers={'Authorization': 'Bearer ' + self.key, 'Accept': 'application/json'}, method='GET')
        try:
            with self.opener.open(req, timeout=60) as response:
                raw = response.read(MAX_BYTES + 1)
            if len(raw) > MAX_BYTES:
                raise BackupError('Response exceeds 100 MiB limit')
            return json.loads(raw)
        except urllib.error.HTTPError as e:
            raise BackupError(f'HTTP {e.code}') from None
        except (urllib.error.URLError, TimeoutError, OSError):
            raise BackupError('Network/TLS/timeout error') from None
        except (ValueError, UnicodeError):
            raise BackupError('Invalid JSON response (possible login page)') from None

    def list(self, route):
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


def scope_rows(rows, workspace, allow_unverified=False):
    if any(r.get('workspaceId') and str(r['workspaceId']).lower() != workspace for r in rows):
        raise BackupError('Workspace mismatch; nothing from this collection saved')
    missing = sum(not r.get('workspaceId') for r in rows)
    if missing and not allow_unverified:
        raise BackupError(f'{missing} records lack workspaceId; scope not independently verified')
    return missing


def graph(record):
    value = record.get('flowData')
    try:
        value = json.loads(value) if isinstance(value, str) else value
    except ValueError:
        raise BackupError('Invalid flowData JSON') from None
    if not isinstance(value, dict) or not all(isinstance(value.get(k), list) for k in ('nodes', 'edges')):
        raise BackupError('flowData missing nodes/edges arrays')
    return value


def save_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')


def file_name(row):
    name = re.sub(r'[^\w.-]+', '_', str(row.get('name') or 'record')).strip(' ._')[:60] or 'record'
    return f'{name}_{row["id"]}.json'


def export_collection(folder, category, rows, kind):
    # Validate graphs before writing any files for this category.
    graphs = [graph(r) for r in rows] if kind else []
    save_json(folder / category / 'all_records.json', rows)
    for i, row in enumerate(rows):
        name = file_name(row)
        save_json(folder / category / 'records' / name, row)
        if kind:
            save_json(folder / category / 'graphs' / name, graphs[i])


def dependency_map(collections):
    lookup = {r['id'].lower(): (category, r.get('name') or '') for category, rows in collections.items() for r in rows}
    variables = {r.get('name'): r['id'] for r in collections.get('variables', []) if r.get('name')}
    result = []
    for category, rows in collections.items():
        if not ROUTES[category][1]:
            continue
        for row in rows:
            data = graph(row)
            text = json.dumps(data, ensure_ascii=False)
            ids = {x.lower() for x in UUID_RE.findall(text)} - {row['id'].lower()}
            # UUIDs may also identify nodes, credentials or unrelated objects.
            refs = [{'id': x, 'category': lookup[x][0], 'name': lookup[x][1]} for x in sorted(ids & lookup.keys())]
            names = sorted({a or b for a, b in VAR_RE.findall(text)})
            result.append({'flowId': row['id'], 'knownUuidReferences': refs,
                           'unclassifiedUuids': sorted(ids - lookup.keys()),
                           'variableReferences': [{'name': n, 'id': variables.get(n)} for n in names]})
    return {'method': 'heuristic UUID and $vars.name matching in flowData; not exhaustive', 'flows': result}


def digest(path):
    h = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def archive(folder):
    files = sorted(p for p in folder.rglob('*') if p.is_file())
    checksum = folder / 'checksums.sha256'
    checksum.write_text(''.join(f'{digest(p)}  {p.relative_to(folder).as_posix()}\n' for p in files), encoding='utf-8')
    files.append(checksum)
    path = folder.with_suffix('.zip')
    with zipfile.ZipFile(path, 'x', compression=zipfile.ZIP_DEFLATED) as z:
        for p in files:
            z.write(p, p.relative_to(folder).as_posix())
    with zipfile.ZipFile(path) as z:
        if z.testzip() is not None or len(z.namelist()) != len(files):
            raise BackupError('ZIP integrity check failed')
        for p in files:
            with z.open(p.relative_to(folder).as_posix()) as f:
                h = hashlib.sha256()
                for chunk in iter(lambda: f.read(1024 * 1024), b''):
                    h.update(chunk)
            if h.hexdigest() != digest(p):
                raise BackupError('ZIP SHA-256 verification failed')
    path.with_suffix('.zip.sha256').write_text(f'{digest(path)}  {path.name}\n', encoding='utf-8')
    return path


def discover_workspace(client, expected=None):
    """Use the first nonempty, fully scoped flow collection as the anchor."""
    expected = str(uuid.UUID(expected)) if expected else None
    cached = {}
    failures = []
    for category, (route, kind) in ROUTES.items():
        if not kind:
            continue
        try:
            rows = client.list(route)
        except BackupError as exc:
            failures.append(f'{category}: {exc}')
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
                raise BackupError('Cannot independently verify workspace: missing/invalid workspaceId') from None
        if len(ids) != 1:
            raise BackupError('Multiple workspaces returned. Select the intended workspace in Flowise/use its scoped token; no files saved.')
        workspace = ids.pop()
        if expected and workspace != expected:
            raise BackupError('Discovered workspace differs from requested workspace; no files saved.')
        scope_rows(rows, workspace)
        for row in rows:
            graph(row)
        return workspace, category, rows, cached
    details = '; '.join(failures)
    raise BackupError('No nonempty, scoped flow collection found. Cannot verify workspace.' + (f' ({details})' if details else ''))


def run(client, args):
    workspace, anchor_category, anchor, cached = discover_workspace(client, args.workspace_id)
    print(f'Workspace detected: {workspace}')
    print(f'Anchor: {anchor_category} ({len(anchor)} records)')
    root = Path(args.output).expanduser().resolve(strict=True)
    if not root.is_dir():
        raise BackupError('Output must be an existing approved directory')
    stamp = dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    folder = root / f'Flowise_Workspace_{stamp}_{uuid.uuid4().hex[:8]}'
    folder.mkdir(mode=0o700)
    summary = {}
    collections = {}
    try:
        version = client.get('/version')
        save_json(folder / 'server_version.json', version)
    except BackupError as exc:
        summary['server_version'] = {'status': 'UNAVAILABLE', 'reason': str(exc)}
    for category, (route, kind) in ROUTES.items():
        try:
            rows = cached[category] if category in cached else client.list(route)
            missing = scope_rows(rows, workspace, args.allow_unverified_scope)
            if kind and any(r.get('type') != kind for r in rows):
                raise BackupError('Unexpected flow type')
            if category == 'variables':
                # Avoid writing potentially sensitive variable values.
                rows = [{k: v for k, v in r.items() if k in ('id', 'name', 'type', 'workspaceId', 'createdDate', 'updatedDate')} for r in rows]
            export_collection(folder, category, rows, kind)
            collections[category] = rows
            status = 'SCOPE_UNVERIFIED' if missing else ('METADATA_ONLY' if category == 'variables' and rows else ('OK' if rows else 'EMPTY'))
            summary[category] = {'status': status, 'count': len(rows), 'endpoint': route, 'missingWorkspaceId': missing}
            print(f'[{status}] {category}: {len(rows)}')
        except BackupError as exc:
            summary[category] = {'status': 'FAILED', 'reason': str(exc), 'endpoint': route}
            print(f'[FAILED] {category}: {exc}')
    save_json(folder / 'dependencies' / 'references.json', dependency_map(collections))
    # Recheck the selected flow anchor (not an atomic snapshot).
    try:
        end = client.list(ROUTES[anchor_category][0])
        scope_rows(end, workspace)
        stable = {r['id']: (r.get('updatedDate'), r.get('flowData')) for r in end} == {r['id']: (r.get('updatedDate'), r.get('flowData')) for r in anchor}
    except BackupError:
        stable = False
    complete = stable and all(x['status'] in ('OK', 'EMPTY') for x in summary.values())
    save_json(folder / 'manifest.json', {
        'backupVersion': VERSION, 'createdAtUtc': dt.datetime.now(dt.timezone.utc).isoformat(),
        'source': args.base_url, 'workspaceId': workspace, 'status': 'SELECTED_SCOPE_OK' if complete else 'PARTIAL',
        'anchorCategory': anchor_category, 'anchorUnchanged': stable,
        'agentflowAnchorUnchanged': stable if anchor_category == 'agentflows_v2' else None,
        'requests': client.requests, 'collections': summary,
        'excluded': ['credential records and API keys', 'variable values', 'document files/chunks/vector indexes', 'chat and execution history', 'server database/configuration', 'workspace RBAC and other optional resources'],
        'notes': ['Raw API configurations may contain embedded secrets or proprietary data; not a sanitized export.', 'Not a transactionally consistent or native workspace-import archive.', 'EMPTY means API returned no visible records, not proof of no resources.', 'List responses saved as returned, except variable metadata allowlist; document store configs depend on API response.']
    })
    path = archive(folder)
    print(f'\nStatus: {"SELECTED_SCOPE_OK" if complete else "PARTIAL"}\nGET requests: {client.requests}\nFolder: {folder}\nZIP: {path}\nSHA256: {digest(path)}')
    return 0 if complete else 2


def normalize_base_url(raw):
    value = raw.strip().rstrip('/')
    if not value:
        raise BackupError('Flowise address is required.')
    if '://' not in value:
        value = 'https://' + value
    # Validate the origin before requesting credentials.
    Client(value, '')
    return value


def prompt_base_url():
    while True:
        try:
            return normalize_base_url(input('Flowise address (hostname or HTTPS URL): '))
        except (BackupError, ValueError):
            print('Enter a valid HTTPS server address without path, credentials or query.')


def prompt_output():
    while True:
        raw = input('Backup destination folder (existing path): ').strip()
        if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in ('"', "'"):
            raw = raw[1:-1]
        if raw:
            path = Path(os.path.expandvars(raw)).expanduser()
            if path.is_dir():
                return str(path.resolve())
        print('Folder does not exist. Enter an existing approved folder (or . for current directory).')


def is_ide_shell():
    # Thonny and IDLE replace the ordinary terminal input stream.
    stream_module = type(sys.stdin).__module__.lower()
    return (any(name in stream_module for name in ('thonny', 'idlelib'))
            or any(name == 'thonny' or name.startswith('thonny.')
                   or name == 'idlelib' or name.startswith('idlelib.')
                   for name in sys.modules))


# Run Tk in an independent interpreter, not inside the IDE's Tk/event loop.
TOKEN_DIALOG_CODE = r"""
import json
import sys
import tkinter as tk
from tkinter import ttk

root = tk.Tk()
root.title('Flowise API token')
root.resizable(False, False)
root.attributes('-topmost', True)
frame = ttk.Frame(root, padding=18)
frame.grid(sticky='nsew')
ttk.Label(frame, text='Paste the API token here, then click OK.').grid(row=0, column=0, columnspan=2, sticky='w', pady=(0, 10))
entry = ttk.Entry(frame, width=48, show='*')
entry.grid(row=1, column=0, columnspan=2, sticky='ew')
message = ttk.Label(frame, text='The token is hidden and will not be saved.')
message.grid(row=2, column=0, columnspan=2, sticky='w', pady=(8, 12))
result = None

def accept(event=None):
    global result
    value = entry.get().strip()
    if not value:
        message.configure(text='Please enter a token.')
        entry.focus_set()
        return
    result = value
    entry.delete(0, 'end')
    root.destroy()

def cancel(event=None):
    root.destroy()

ok = ttk.Button(frame, text='OK', command=accept)
ok.grid(row=3, column=0, sticky='e', padx=(0, 8))
ttk.Button(frame, text='Cancel', command=cancel).grid(row=3, column=1, sticky='w')
root.bind('<Return>', accept)
root.bind('<Escape>', cancel)
root.protocol('WM_DELETE_WINDOW', cancel)
root.update_idletasks()
w, h = root.winfo_reqwidth(), root.winfo_reqheight()
x = max(0, (root.winfo_screenwidth() - w) // 2)
y = max(0, (root.winfo_screenheight() - h) // 2)
root.geometry(f'+{x}+{y}')
root.lift()
root.after(100, lambda: (root.focus_force(), entry.focus_set()))
root.mainloop()
# stdout is a private pipe to the parent, not the IDE console.
if result is None:
    sys.exit(2)
sys.stdout.write(json.dumps(result, ensure_ascii=True))
sys.stdout.flush()
"""


def prompt_token(gui=False):
    if gui:
        print('Opening separate API token window. Paste the key in that window, not in the Shell, and click OK.', flush=True)
        try:
            child = subprocess.run(
                [sys.executable, '-I', '-c', TOKEN_DIALOG_CODE],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, encoding='utf-8', timeout=300,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0) if os.name == 'nt' else 0,
                check=False,
            )
        except subprocess.TimeoutExpired:
            raise BackupError('Token window timed out after 5 minutes. Retry or use PowerShell.') from None
        except OSError:
            raise BackupError('Cannot start separate token window. Run in PowerShell.') from None
        if child.returncode == 2:
            raise KeyboardInterrupt
        if child.returncode != 0:
            raise BackupError('Token window failed to open or close normally. Run in PowerShell.')
        try:
            key = json.loads(child.stdout)
        except (ValueError, TypeError):
            raise BackupError('Invalid response from token window. Run in PowerShell.') from None
        if not isinstance(key, str) or not key.strip():
            raise BackupError('Empty or invalid token returned by token window.')
        return key
    print('Waiting for API token (characters will not be displayed)...', flush=True)
    with warnings.catch_warnings():
        warnings.simplefilter('error', getpass.GetPassWarning)
        return getpass.getpass('Flowise API token (hidden): ')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base-url', help='Flowise HTTPS origin; prompted if omitted')
    parser.add_argument('--workspace-id', help='Optional expected workspace UUID; auto-detected if omitted')
    parser.add_argument('--output', help='Existing backup directory; prompted if omitted')
    parser.add_argument('--allow-unverified-scope', action='store_true', help='Only use if administrator confirms endpoints are scoped to active workspace. Mark missing workspace IDs as unverified.')
    parser.add_argument('--gui-token', action='store_true', help='Use a masked graphical token dialog instead of console getpass')
    args = parser.parse_args()
    gui_token = args.gui_token or is_ide_shell()
    interactive = sys.stdin.isatty() or gui_token
    prompt_mode = interactive and not args.base_url and not args.output
    if not interactive and (not args.base_url or not args.output or not os.getenv('FLOWISE_TOKEN')):
        parser.error('Noninteractive mode requires --base-url, --output and FLOWISE_TOKEN')
    try:
        print(f'Flowise Workspace Backup v{VERSION} (read-only GET)')
        args.base_url = normalize_base_url(args.base_url) if args.base_url else prompt_base_url()
        print(f'Server: {args.base_url}')
        # A plain interactive launch always asks for the token for the selected server.
        key = None if prompt_mode or args.gui_token else os.getenv('FLOWISE_TOKEN')
        if not key:
            key = prompt_token(gui=gui_token)
        if not key.strip():
            raise BackupError('Empty token')
        print('API token received (not displayed).', flush=True)
        if not args.output:
            args.output = prompt_output()
        print(f'Output: {args.output}')
        print('Raw configuration backup may contain confidential data. Use an approved folder.')
        print('Connecting to Flowise and detecting workspace (GET)...', flush=True)
        return run(Client(args.base_url, key.strip()), args)
    except (KeyboardInterrupt, EOFError):
        print('Cancelled.', file=sys.stderr)
        return 130
    except getpass.GetPassWarning:
        print('Backup aborted: hidden token input unavailable; use an interactive terminal.', file=sys.stderr)
        return 1
    except (BackupError, ValueError, OSError, zipfile.BadZipFile) as exc:
        print(f'Backup aborted: {exc if isinstance(exc, BackupError) else type(exc).__name__}', file=sys.stderr)
        return 1

if __name__ == '__main__':
    sys.exit(main())
