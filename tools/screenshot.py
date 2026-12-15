"""Render the GUI in a given state and save a PNG of the window.

Used for design review and for docs/screenshot.png. Everything runs against
the offline synthetic API; nothing is contacted. ``--mode demo`` generates a
random, realistic-looking workspace and shows a neutral destination path
instead of the real temporary folder.

Usage:
  python tools/screenshot.py OUT.png [--mode demo|idle|result|partial|error|invalid]
                                     [--scale 1.5] [--dark] [--seed N]
"""
import argparse
import ctypes
import dataclasses
import json
import random
import shutil
import struct
import sys
import tempfile
import uuid
import zlib
from ctypes import wintypes
from pathlib import Path, PureWindowsPath

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

import customtkinter as ctk  # noqa: E402

from flowise_backup.client import FlowiseClient  # noqa: E402
from flowise_backup.events import ErrorEvent, ResultEvent  # noqa: E402
from flowise_backup.gui import App  # noqa: E402
from flowise_backup.selftest import SELFTEST_URL, FakeOpener, synthetic_data  # noqa: E402

DEMO_URL = 'https://flowise.example.com'
DEMO_DESTINATION = r'D:\Backups\Flowise'


def ensure_shapes_font() -> None:
    """Match the packaged app's rendering when Windows cannot load fonts from the venv's location."""
    from customtkinter.windows.widgets.core_rendering import DrawEngine
    from customtkinter.windows.widgets.font import FontManager
    if DrawEngine.preferred_drawing_method == 'font_shapes':
        return
    copy = Path(tempfile.gettempdir()) / 'fb-ctk-shapes-font.otf'
    shutil.copyfile(Path(ctk.__file__).parent / 'assets' / 'fonts' / 'CustomTkinter_shapes_font.otf', copy)
    if FontManager.load_font(str(copy)):
        DrawEngine.preferred_drawing_method = 'font_shapes'


# ----------------------------------------------------------------- capture
class RECT(ctypes.Structure):
    _fields_ = [('left', ctypes.c_long), ('top', ctypes.c_long), ('right', ctypes.c_long), ('bottom', ctypes.c_long)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [('biSize', wintypes.DWORD), ('biWidth', ctypes.c_long), ('biHeight', ctypes.c_long),
                ('biPlanes', wintypes.WORD), ('biBitCount', wintypes.WORD), ('biCompression', wintypes.DWORD),
                ('biSizeImage', wintypes.DWORD), ('biXPelsPerMeter', ctypes.c_long),
                ('biYPelsPerMeter', ctypes.c_long), ('biClrUsed', wintypes.DWORD), ('biClrImportant', wintypes.DWORD)]


def write_png(path: Path, width: int, height: int, rgb_rows) -> None:
    def chunk(tag, data):
        return struct.pack('>I', len(data)) + tag + data + struct.pack('>I', zlib.crc32(tag + data) & 0xFFFFFFFF)
    raw = b''.join(b'\x00' + row for row in rgb_rows)
    path.write_bytes(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0))
                     + chunk(b'IDAT', zlib.compress(raw, 9)) + chunk(b'IEND', b''))


def capture(hwnd: int, path: Path) -> None:
    """PrintWindow the whole window, then crop to the visible frame (no invisible resize borders)."""
    user32, gdi32 = ctypes.windll.user32, ctypes.windll.gdi32
    window = RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(window))
    frame = RECT()
    if ctypes.windll.dwmapi.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(frame), ctypes.sizeof(frame)) != 0:
        frame = window  # DWMWA_EXTENDED_FRAME_BOUNDS unavailable
    w, h = window.right - window.left, window.bottom - window.top
    hdc = user32.GetWindowDC(hwnd)
    mem = gdi32.CreateCompatibleDC(hdc)
    bmp = gdi32.CreateCompatibleBitmap(hdc, w, h)
    gdi32.SelectObject(mem, bmp)
    user32.PrintWindow(hwnd, mem, 2)  # PW_RENDERFULLCONTENT
    info = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
    buf = ctypes.create_string_buffer(w * h * 4)
    gdi32.GetDIBits(mem, bmp, 0, h, buf, ctypes.byref(info), 0)
    gdi32.DeleteObject(bmp)
    gdi32.DeleteDC(mem)
    user32.ReleaseDC(hwnd, hdc)
    x0, y0 = frame.left - window.left, frame.top - window.top
    cw, ch = frame.right - frame.left, frame.bottom - frame.top
    raw = buf.raw
    rows = []
    for y in range(y0, y0 + ch):
        line = raw[(y * w + x0) * 4:(y * w + x0 + cw) * 4]
        out = bytearray(cw * 3)
        out[0::3], out[1::3], out[2::3] = line[2::4], line[1::4], line[0::4]
        rows.append(bytes(out))
    write_png(path, cw, ch, rows)


# --------------------------------------------------------------- demo data
_DOMAINS = ['Invoice', 'Support', 'Onboarding', 'Contract', 'Procurement', 'HR Policy', 'IT Helpdesk', 'Sales Lead',
            'Compliance', 'Knowledge Base', 'Travel', 'Expense', 'Order Status', 'Release Notes', 'Quality Review',
            'Warranty', 'Field Service', 'Marketing Brief', 'Security Advisory', 'Customer Feedback', 'Inventory',
            'Shipping', 'Product FAQ', 'Training', 'Meeting Notes', 'Vendor Risk', 'Lab Request', 'Data Quality']
_ROLES = ['Agent', 'Router', 'Assistant', 'Triage', 'Summarizer', 'Classifier', 'Researcher', 'Reviewer', 'Extractor',
          'Planner', 'Responder', 'Drafting Agent']
_TOOLS = ['lookup_order', 'search_tickets', 'create_ticket', 'get_weather', 'convert_currency', 'query_inventory',
          'fetch_policy', 'send_summary', 'parse_invoice', 'check_status', 'translate_text', 'list_projects',
          'get_exchange_rate', 'validate_address', 'score_lead', 'find_document']
_VARIABLES = ['API_BASE_URL', 'REGION', 'MODEL_NAME', 'MAX_TOKENS', 'SUPPORT_EMAIL', 'DEFAULT_LOCALE', 'TIMEOUT_MS',
              'INDEX_NAME']
_STORES = ['Product Docs', 'HR Handbook', 'Support KB', 'Engineering Wiki', 'Policies', 'Release Archive',
           'Sales Playbook', 'Training Material']


def demo_data(seed: int) -> dict:
    """A random workspace that looks like a real one (no real data)."""
    rng = random.Random(seed)

    def new_id():
        return str(uuid.UUID(int=rng.getrandbits(128), version=4))
    workspace = new_id()
    stamp = '2026-12-{:02d}T{:02d}:{:02d}:00.000Z'

    def when():
        return stamp.format(rng.randint(1, 14), rng.randint(7, 18), rng.randint(0, 59))
    tools = [{'id': new_id(), 'name': name, 'description': f'{name.replace("_", " ").capitalize()}',
              'workspaceId': workspace, 'color': '#4F46E5', 'iconSrc': None, 'schema': '[]',
              'func': 'return JSON.stringify({ ok: true });', 'createdDate': when(), 'updatedDate': when()}
             for name in rng.sample(_TOOLS, rng.randint(10, 15))]
    variables = [{'id': new_id(), 'name': name, 'value': uuid.UUID(int=rng.getrandbits(128)).hex, 'type': 'static',
                  'workspaceId': workspace, 'createdDate': when(), 'updatedDate': when()}
                 for name in rng.sample(_VARIABLES, rng.randint(2, 5))]
    stores = [{'id': new_id(), 'name': name, 'description': '', 'status': 'SYNC', 'loaders': '[]', 'whereUsed': '[]',
               'vectorStoreConfig': None, 'embeddingConfig': None, 'recordManagerConfig': None,
               'workspaceId': workspace, 'createdDate': when(), 'updatedDate': when()}
              for name in rng.sample(_STORES, rng.randint(2, 6))]

    def flow(kind, name):
        nodes = [{'id': 'startAgentflow_0', 'data': {'name': 'startAgentflow', 'inputs': {}}}]
        for i, tool in enumerate(rng.sample(tools, rng.randint(0, 2))):
            nodes.append({'id': f'toolAgentflow_{i}', 'data': {'inputs': {'selectedTool': tool['id']}}})
        if rng.random() < 0.5:
            nodes.append({'id': 'retrieverAgentflow_0', 'data': {'inputs': {'documentStore': rng.choice(stores)['id']}}})
        if variables and rng.random() < 0.4:
            nodes.append({'id': 'httpAgentflow_0', 'data': {'inputs': {'url': f'{{{{ $vars.{variables[0]["name"]} }}}}'}}})
        return {'id': new_id(), 'name': name, 'type': kind, 'workspaceId': workspace, 'deployed': rng.random() < 0.6,
                'isPublic': False, 'flowData': json.dumps({'nodes': nodes, 'edges': []}), 'createdDate': when(),
                'updatedDate': when()}
    names = rng.sample([f'{d} {r}' for d in _DOMAINS for r in _ROLES], 80)
    agentflows = [flow('AGENTFLOW', names.pop()) for _ in range(rng.randint(40, 70))]
    chatflows = [flow('CHATFLOW', names.pop()) for _ in range(rng.randint(4, 7))]
    assistants = [{'id': new_id(), 'workspaceId': workspace, 'type': 'CUSTOM',
                   'details': json.dumps({'name': names.pop(), 'instructions': 'Be concise.'}), 'iconSrc': None,
                   'createdDate': when(), 'updatedDate': when()} for _ in range(rng.randint(1, 3))]
    return {'agentflows_v2': agentflows, 'agentflows_v1': [], 'chatflows': chatflows, 'assistant_flows': [],
            'assistants': assistants, 'tools': tools, 'variables': variables, 'document_stores': stores,
            'version': {'version': '3.0.11'}}


class DemoApp(App):
    """Shows a neutral destination path instead of the real temporary folder."""

    def __init__(self, real_root: Path, display_root: str, **kwargs):
        self._real_root = str(real_root)
        self._display_root = display_root
        super().__init__(**kwargs)

    def _mask(self, text: str) -> str:
        return text.replace(self._real_root, self._display_root)

    def _log(self, message: str, level: str = 'info') -> None:
        super()._log(self._mask(message), level)

    def handle_event(self, event) -> None:
        if isinstance(event, ResultEvent):
            r = event.result
            event = ResultEvent(dataclasses.replace(r, folder=PureWindowsPath(self._mask(str(r.folder))),
                                                    zip_path=PureWindowsPath(self._mask(str(r.zip_path)))))
        elif isinstance(event, ErrorEvent) and event.partial_folder:
            event = dataclasses.replace(event, partial_folder=self._mask(event.partial_folder))
        super().handle_event(event)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('out')
    parser.add_argument('--scale', type=float, default=1.0)
    parser.add_argument('--mode', default='result')
    parser.add_argument('--dark', action='store_true')
    parser.add_argument('--seed', type=int, default=None)
    args = parser.parse_args()
    ensure_shapes_font()
    if args.scale != 1.0:
        ctk.set_widget_scaling(args.scale)
        ctk.set_window_scaling(args.scale)
    work = Path(tempfile.mkdtemp(prefix='fb-shot-')).resolve()
    if args.mode == 'demo':
        seed = args.seed if args.seed is not None else random.SystemRandom().randrange(2 ** 32)
        data, url, delay = demo_data(seed), DEMO_URL, 0.12
    else:
        data, url, delay = synthetic_data(), SELFTEST_URL, 0.0
        if args.mode == 'partial':
            data['assistants'] = 403
        if args.mode == 'error':
            for c in ('agentflows_v2', 'agentflows_v1', 'chatflows', 'assistant_flows'):
                data[c] = 401
    opener = FakeOpener(data, delay=delay)
    app = DemoApp(work, DEMO_DESTINATION, client_factory=lambda u, k: FlowiseClient(u, k, opener=opener))
    ctk.set_appearance_mode('dark' if args.dark else 'light')
    outcome = {}

    def shoot(_result=None):
        if args.mode == 'demo':
            app._set_text(app.dest_entry, DEMO_DESTINATION)
            visible_text = app.log_box.get('1.0', 'end') + app.archive_value.cget('text') + app.dest_entry.get()
            outcome['leak'] = str(work) in visible_text or str(Path.home()) in visible_text
        app.update()
        app.after(800, lambda: (capture(int(app.wm_frame(), 16), Path(args.out)), app.shutdown()))

    def go():
        if args.mode == 'idle':
            app.url_entry.insert(0, 'flowise.example.com')
            shoot()
            return
        app.url_entry.insert(0, 'http://bad' if args.mode == 'invalid' else url)
        if args.mode != 'invalid':
            app.key_entry.insert(0, uuid.uuid4().hex)
            app.dest_entry.insert(0, str(work))
        app.start_backup()
        if args.mode == 'invalid':
            shoot()

    app.add_finished_listener(shoot)
    app.after(500, go)
    app.after(60000, app.shutdown)
    app.mainloop()
    if outcome.get('leak'):
        Path(args.out).unlink(missing_ok=True)
        print('local path visible in the window; screenshot discarded', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
