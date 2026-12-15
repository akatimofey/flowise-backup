"""CustomTkinter desktop interface.

Widgets are only touched on the Tk main thread: the worker thread posts
events to a queue.Queue that the GUI drains with ``after()`` polling.
"""
from __future__ import annotations

import base64
import os
import queue
import sys
import time
import tkinter as tk
import tkinter.font as tkfont
import warnings
from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk

from . import APP_NAME, APP_SUBTITLE, __version__
from .backup import BackupResult
from .client import FlowiseClient
from .errors import BackupError
from .events import TOTAL_STAGES, ErrorEvent, FinishedEvent, LogEvent, ProgressEvent, ResultEvent
from .icon import icon_png
from .resources import LABELS
from .validation import format_size, normalize_base_url, validate_api_key, validate_output_dir
from .worker import BackupRequest, BackupWorker

# Neutral palette with a single blue accent: (light mode, dark mode).
ACCENT = ('#2563EB', '#3B82F6')
ACCENT_HOVER = ('#1D4ED8', '#2563EB')
BG = ('#F3F4F6', '#18181B')
SURFACE = ('#FFFFFF', '#222226')
INSET = ('#F9FAFB', '#1B1B1F')
BORDER = ('#E5E7EB', '#34343A')
FIELD_BORDER = ('#D1D5DB', '#4B4B53')
TEXT = ('#111827', '#F4F4F5')
MUTED = ('#6B7280', '#A1A1AA')
SUCCESS = ('#15803D', '#4ADE80')
WARNING = ('#B45309', '#FBBF24')
DANGER = ('#B91C1C', '#F87171')
TRACK = ('#E5E7EB', '#3F3F46')
LOG_COLORS = {'ok': '#16A34A', 'warn': '#D97706', 'error': '#DC2626', 'time': '#9CA3AF'}

GLYPH_SHOW, GLYPH_HIDE, GLYPH_FOLDER = '', '', ''
GLYPH_WARNING, GLYPH_OK, GLYPH_ERROR = '', '', ''
MASK = '•'
URL_PLACEHOLDER = 'https://flowise.example.com'


def resource_path(*parts: str) -> Path:
    return Path(__file__).resolve().parent.joinpath(*parts)


def reveal_in_explorer(path: Path) -> None:
    """Open the containing folder in Explorer with ``path`` selected."""
    path = Path(path)
    try:
        import ctypes
        from ctypes import wintypes
        shell32 = ctypes.windll.shell32
        ctypes.windll.ole32.CoInitialize(None)
        shell32.ILCreateFromPathW.restype = ctypes.c_void_p
        shell32.ILCreateFromPathW.argtypes = [wintypes.LPCWSTR]
        shell32.SHOpenFolderAndSelectItems.argtypes = [ctypes.c_void_p, wintypes.UINT, ctypes.c_void_p, wintypes.DWORD]
        shell32.ILFree.argtypes = [ctypes.c_void_p]
        pidl = shell32.ILCreateFromPathW(str(path))
        if not pidl:
            raise OSError('path not found')
        try:
            if shell32.SHOpenFolderAndSelectItems(pidl, 0, None, 0) != 0:
                raise OSError('shell call failed')
        finally:
            shell32.ILFree(pidl)
    except Exception:
        os.startfile(str(path if path.is_dir() else path.parent))  # noqa: S606 - local folder only


class App(ctk.CTk):
    POLL_MS = 40
    MAX_EVENTS_PER_POLL = 200

    def __init__(self, client_factory=None):
        ctk.set_appearance_mode('system')
        ctk.set_default_color_theme('blue')
        super().__init__(fg_color=BG)
        self._client_factory = client_factory or FlowiseClient
        self._events: queue.Queue = queue.Queue()
        self._worker: BackupWorker | None = None
        self._started_at = 0.0
        self._last_result: BackupResult | None = None
        self._reveal_target: Path | None = None
        self._finished_listeners = []
        self._key_visible = False
        self._invalid: set = set()

        self.title(APP_NAME)
        self._set_window_icon()
        self._init_fonts()
        self._build()
        self._place_window()
        self.protocol('WM_DELETE_WINDOW', self._on_close)
        self._poll_id = self.after(self.POLL_MS, self._poll_events)

    # ----------------------------------------------------------------- setup
    def _set_window_icon(self) -> None:
        ico = resource_path('assets', 'app.ico')
        if ico.is_file():
            try:
                self.iconbitmap(str(ico))
                self.iconbitmap(default=str(ico))  # also for dialogs
            except tk.TclError:
                pass

    def _init_fonts(self) -> None:
        families = set(tkfont.families(self))
        base = 'Segoe UI' if 'Segoe UI' in families else None
        semibold = 'Segoe UI Semibold' if 'Segoe UI Semibold' in families else base
        mono = next((f for f in ('Cascadia Mono', 'Consolas', 'Courier New') if f in families), 'Courier')
        self._icon_family = next((f for f in ('Segoe Fluent Icons', 'Segoe MDL2 Assets') if f in families), None)
        self.f_title = ctk.CTkFont(family=semibold, size=20)
        self.f_subtitle = ctk.CTkFont(family=base, size=12)
        self.f_label = ctk.CTkFont(family=semibold, size=12)
        self.f_body = ctk.CTkFont(family=base, size=13)
        self.f_small = ctk.CTkFont(family=base, size=11)
        self.f_button = ctk.CTkFont(family=semibold, size=13)
        self.f_status = ctk.CTkFont(family=semibold, size=15)
        self.f_mono = ctk.CTkFont(family=mono, size=11)
        self.f_icon = ctk.CTkFont(family=self._icon_family, size=14) if self._icon_family else self.f_small
        self.f_icon_large = ctk.CTkFont(family=self._icon_family, size=18) if self._icon_family else self.f_status

    def _glyph(self, glyph: str, fallback: str) -> str:
        return glyph if self._icon_family else fallback

    def _build(self) -> None:
        self.grid_columnconfigure(0, weight=0)
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)

        left = ctk.CTkFrame(self, fg_color=SURFACE, corner_radius=12, border_width=1, border_color=BORDER)
        left.grid(row=0, column=0, sticky='nsew', padx=(18, 9), pady=18)
        left.grid_columnconfigure(0, weight=1)
        self._build_form(left)

        right = ctk.CTkFrame(self, fg_color=SURFACE, corner_radius=12, border_width=1, border_color=BORDER)
        right.grid(row=0, column=1, sticky='nsew', padx=(9, 18), pady=18)
        right.grid_columnconfigure(0, weight=1)
        right.grid_rowconfigure(1, weight=1)
        self._build_activity(right)

    def _header(self, parent) -> None:
        header = ctk.CTkFrame(parent, fg_color='transparent')
        header.grid(row=0, column=0, sticky='ew', padx=20, pady=(20, 16))
        size = round(44 * ctk.ScalingTracker.get_widget_scaling(self))
        self._logo_image = tk.PhotoImage(master=self, data=base64.b64encode(icon_png(size)))
        with warnings.catch_warnings():
            warnings.simplefilter('ignore')  # a plain PhotoImage is pre-scaled for the current DPI
            ctk.CTkLabel(header, text='', image=self._logo_image, width=44, height=44).grid(row=0, column=0, rowspan=2,
                                                                                          padx=(0, 12))
        ctk.CTkLabel(header, text=APP_NAME, font=self.f_title, text_color=TEXT, anchor='w', height=26).grid(
            row=0, column=1, sticky='sw')
        ctk.CTkLabel(header, text=APP_SUBTITLE, font=self.f_subtitle, text_color=MUTED, anchor='w', height=18).grid(
            row=1, column=1, sticky='nw')

    def _entry(self, parent, placeholder: str, **kwargs) -> ctk.CTkEntry:
        entry = ctk.CTkEntry(parent, height=36, corner_radius=8, border_width=1, border_color=FIELD_BORDER,
                             fg_color=INSET, text_color=TEXT, placeholder_text=placeholder,
                             placeholder_text_color=MUTED, font=self.f_body, **kwargs)
        entry.bind('<FocusIn>', lambda _e: entry.configure(border_color=ACCENT), add='+')
        entry.bind('<FocusOut>', lambda _e: entry.configure(
            border_color=DANGER if entry in self._invalid else FIELD_BORDER), add='+')
        entry.bind('<KeyRelease>', lambda e: self._on_edit(entry, e), add='+')
        entry.bind('<Return>', lambda _e: self.start_backup(), add='+')
        return entry

    def _on_edit(self, entry, event) -> None:
        if entry in self._invalid and event.keysym not in ('Return', 'Tab', 'Shift_L', 'Shift_R', 'Control_L',
                                                           'Control_R', 'Alt_L', 'Alt_R'):
            self._mark_valid(entry)

    def _icon_button(self, parent, glyph: str, command) -> ctk.CTkButton:
        return ctk.CTkButton(parent, text=glyph, width=36, height=36, corner_radius=8, border_width=1,
                             border_color=FIELD_BORDER, fg_color=INSET, hover_color=BORDER, text_color=TEXT,
                             font=self.f_icon, command=command)

    def _field(self, parent, row: int, label: str):
        ctk.CTkLabel(parent, text=label, font=self.f_label, text_color=TEXT, anchor='w', height=20).grid(
            row=row, column=0, sticky='ew', padx=20, pady=(0, 4))
        error = ctk.CTkLabel(parent, text='', font=self.f_small, text_color=DANGER, anchor='w', justify='left',
                             wraplength=330, height=16)
        error.grid(row=row + 2, column=0, sticky='ew', padx=22, pady=(3, 0))
        error.grid_remove()
        return error

    def _build_form(self, panel) -> None:
        self._header(panel)

        self.url_error = self._field(panel, 1, 'Flowise URL')
        self.url_entry = self._entry(panel, URL_PLACEHOLDER, width=330)
        self.url_entry.grid(row=2, column=0, sticky='ew', padx=20)

        panel.grid_rowconfigure(4, minsize=14)
        self.key_error = self._field(panel, 5, 'API Key')
        key_row = ctk.CTkFrame(panel, fg_color='transparent')
        key_row.grid(row=6, column=0, sticky='ew', padx=20)
        key_row.grid_columnconfigure(0, weight=1)
        self.key_entry = self._entry(key_row, 'Paste the API key', show=MASK)
        self.key_entry.grid(row=0, column=0, sticky='ew')
        self.eye_button = self._icon_button(key_row, self._glyph(GLYPH_SHOW, 'Show'), self.toggle_key_visibility)
        if not self._icon_family:
            self.eye_button.configure(width=56, font=self.f_small)
        self.eye_button.grid(row=0, column=1, padx=(8, 0))

        panel.grid_rowconfigure(8, minsize=14)
        self.dest_error = self._field(panel, 9, 'Backup destination')
        dest_row = ctk.CTkFrame(panel, fg_color='transparent')
        dest_row.grid(row=10, column=0, sticky='ew', padx=20)
        dest_row.grid_columnconfigure(0, weight=1)
        self.dest_entry = self._entry(dest_row, 'Choose a folder')
        self.dest_entry.grid(row=0, column=0, sticky='ew')
        self.folder_button = self._icon_button(dest_row, self._glyph(GLYPH_FOLDER, '...'), self.choose_folder)
        self.folder_button.grid(row=0, column=1, padx=(8, 0))
        self._error_labels = {self.url_entry: self.url_error, self.key_entry: self.key_error,
                              self.dest_entry: self.dest_error}

        note = ctk.CTkFrame(panel, fg_color='transparent')
        note.grid(row=12, column=0, sticky='ew', padx=20, pady=(16, 0))
        note.grid_columnconfigure(1, weight=1)
        if self._icon_family:
            ctk.CTkLabel(note, text=GLYPH_WARNING, font=self.f_icon, text_color=WARNING, width=18, height=18).grid(
                row=0, column=0, sticky='n', padx=(0, 8), pady=(1, 0))
        ctk.CTkLabel(note, text='Backups contain raw Flowise configurations and may include embedded secrets. '
                                'Store them only in an approved location.',
                     font=self.f_small, text_color=MUTED, anchor='w', justify='left', wraplength=300).grid(
            row=0, column=1, sticky='ew')

        panel.grid_rowconfigure(13, weight=1, minsize=16)
        self.start_button = ctk.CTkButton(panel, text='Create Backup', height=40, corner_radius=8, fg_color=ACCENT,
                                          hover_color=ACCENT_HOVER, text_color='#FFFFFF',
                                          text_color_disabled=('#E5E7EB', '#D4D4D8'), font=self.f_button,
                                          command=self.start_backup)
        self.start_button.grid(row=14, column=0, sticky='ew', padx=20)
        self.progress = ctk.CTkProgressBar(panel, height=6, corner_radius=3, progress_color=TRACK, fg_color=TRACK)
        self.progress.set(0)
        self.progress.grid(row=15, column=0, sticky='ew', padx=20, pady=(14, 6))
        self.progress_label = ctk.CTkLabel(panel, text='Ready', font=self.f_small, text_color=MUTED, anchor='w',
                                           height=16)
        self.progress_label.grid(row=16, column=0, sticky='ew', padx=20, pady=(0, 18))

    def _build_activity(self, panel) -> None:
        top = ctk.CTkFrame(panel, fg_color='transparent')
        top.grid(row=0, column=0, sticky='ew', padx=20, pady=(18, 8))
        top.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(top, text='Activity', font=self.f_label, text_color=TEXT, anchor='w', height=20).grid(
            row=0, column=0, sticky='w')
        ctk.CTkLabel(top, text=f'v{__version__}  ·  read-only GET', font=self.f_small, text_color=MUTED,
                     anchor='e', height=20).grid(row=0, column=1, sticky='e')

        self.log_box = ctk.CTkTextbox(panel, font=self.f_mono, wrap='word', corner_radius=8, border_width=1,
                                      border_color=BORDER, fg_color=INSET, text_color=TEXT, height=120,
                                      activate_scrollbars=True)
        self.log_box.grid(row=1, column=0, sticky='nsew', padx=20, pady=(0, 12))
        # Keep the newest lines visible when the result card makes the log shorter.
        self.log_box.bind('<Configure>', lambda _e: self.log_box.see('end'), add='+')
        for tag, color in LOG_COLORS.items():
            self.log_box.tag_config(tag, foreground=color)
        self.log_box.insert('end', 'Enter the Flowise URL, API key and destination folder, then select Create Backup.\n',
                            ('time',))
        self.log_box.configure(state='disabled')

        self.result_card = ctk.CTkFrame(panel, fg_color=INSET, corner_radius=10, border_width=1, border_color=BORDER)
        self.result_card.grid(row=2, column=0, sticky='ew', padx=20, pady=(0, 18))
        self.result_card.grid_columnconfigure(0, weight=1)
        self._build_result(self.result_card)
        self.result_card.grid_remove()

    def _build_result(self, card) -> None:
        head = ctk.CTkFrame(card, fg_color='transparent')
        head.grid(row=0, column=0, sticky='ew', padx=16, pady=(14, 2))
        head.grid_columnconfigure(1, weight=1)
        self.result_glyph = ctk.CTkLabel(head, text='', font=self.f_icon_large, width=22, height=24)
        self.result_glyph.grid(row=0, column=0, padx=(0, 8))
        self.result_title = ctk.CTkLabel(head, text='', font=self.f_status, text_color=TEXT, anchor='w', height=24)
        self.result_title.grid(row=0, column=1, sticky='w')

        self.result_summary = ctk.CTkLabel(card, text='', font=self.f_small, text_color=MUTED, anchor='w',
                                           justify='left', wraplength=440)
        self.result_summary.grid(row=1, column=0, sticky='ew', padx=16)

        self.counts_frame = ctk.CTkFrame(card, fg_color='transparent')
        self.counts_frame.grid(row=2, column=0, sticky='ew', padx=16, pady=(8, 0))
        for col in (0, 2):
            self.counts_frame.grid_columnconfigure(col, weight=1, uniform='counts')

        self.issues_label = ctk.CTkLabel(card, text='', font=self.f_small, text_color=WARNING, anchor='w',
                                         justify='left', wraplength=440)
        self.issues_label.grid(row=3, column=0, sticky='ew', padx=16, pady=(8, 0))

        details = ctk.CTkFrame(card, fg_color='transparent')
        details.grid(row=4, column=0, sticky='ew', padx=16, pady=(10, 0))
        details.grid_columnconfigure(1, weight=1)
        self.details_frame = details
        labels = {}
        for row, name in enumerate(('Archive', 'Size', 'SHA-256')):
            labels[name] = ctk.CTkLabel(details, text=name, font=self.f_small, text_color=MUTED, anchor='nw',
                                        width=64, height=18)
            labels[name].grid(row=row, column=0, sticky='nw', pady=2)
        self.archive_value = ctk.CTkLabel(details, text='', font=self.f_small, text_color=TEXT, anchor='w',
                                          justify='left', wraplength=380, height=18)
        self.archive_value.grid(row=0, column=1, sticky='ew', pady=2)
        self.size_value = ctk.CTkLabel(details, text='', font=self.f_small, text_color=TEXT, anchor='w', height=18)
        self.size_value.grid(row=1, column=1, sticky='ew', pady=2)
        self.sha_value = ctk.CTkEntry(details, height=26, corner_radius=6, border_width=1, border_color=BORDER,
                                      fg_color=SURFACE, text_color=TEXT, font=self.f_mono)
        self.sha_value.grid(row=2, column=1, sticky='ew', pady=2)
        self.sha_value.configure(state='readonly')

        self.open_button = ctk.CTkButton(card, text='Open Backup Folder', height=34, corner_radius=8,
                                         fg_color='transparent', border_width=1, border_color=ACCENT,
                                         text_color=ACCENT, hover_color=BORDER, font=self.f_button,
                                         command=self.open_backup_folder)
        self.open_button.grid(row=5, column=0, sticky='w', padx=16, pady=(12, 0))
        card.grid_rowconfigure(6, minsize=14)

    def _place_window(self) -> None:
        scale = ctk.ScalingTracker.get_window_scaling(self)
        screen_w = self.winfo_screenwidth() / scale
        screen_h = self.winfo_screenheight() / scale
        width = int(min(940, screen_w - 40))
        height = int(min(660, screen_h - 70))
        x = max(0, int((self.winfo_screenwidth() - width * scale) / 2))
        y = max(0, int((self.winfo_screenheight() - height * scale) / 3))
        self.geometry(f'{width}x{height}+{x}+{y}')
        self.minsize(min(800, width), min(560, height))

    # ------------------------------------------------------------- actions
    def toggle_key_visibility(self) -> None:
        self._key_visible = not self._key_visible
        self.key_entry.configure(show='' if self._key_visible else MASK)
        self.eye_button.configure(text=self._glyph(GLYPH_HIDE, 'Hide') if self._key_visible
                                  else self._glyph(GLYPH_SHOW, 'Show'))

    def choose_folder(self) -> None:
        current = self.dest_entry.get().strip().strip('"')
        initial = current if current and Path(current).is_dir() else str(Path.home())
        chosen = filedialog.askdirectory(parent=self, title='Choose backup destination', initialdir=initial,
                                         mustexist=True)
        if chosen:
            self._set_text(self.dest_entry, os.path.normpath(chosen))
            self._mark_valid(self.dest_entry)

    def start_backup(self) -> None:
        if self.is_running:
            return
        inputs = {}
        checks = ((self.url_entry, normalize_base_url, 'url'),
                  (self.key_entry, validate_api_key, 'key'),
                  (self.dest_entry, validate_output_dir, 'dest'))
        first_invalid = None
        for entry, check, name in checks:
            try:
                inputs[name] = check(entry.get())
                self._mark_valid(entry)
            except BackupError as exc:
                self._mark_invalid(entry, exc)
                first_invalid = first_invalid or entry
        if first_invalid is not None:
            first_invalid.focus_set()
            self.progress_label.configure(text='Check the highlighted fields')
            return

        self._set_text(self.url_entry, inputs['url'])
        self._set_text(self.dest_entry, str(inputs['dest']))
        self._prepare_run()
        request = BackupRequest(inputs['url'], inputs['key'], inputs['dest'])
        inputs.clear()
        self._worker = BackupWorker(request, self._events, self._client_factory)
        del request
        self._log(f'Starting backup to {self.dest_entry.get()}')
        self._worker.start()

    def open_backup_folder(self) -> None:
        if self._reveal_target is not None and Path(self._reveal_target).exists():
            reveal_in_explorer(self._reveal_target)

    @property
    def is_running(self) -> bool:
        return self._worker is not None

    def add_finished_listener(self, callback) -> None:
        self._finished_listeners.append(callback)

    # ------------------------------------------------------------ helpers
    @staticmethod
    def _set_text(entry: ctk.CTkEntry, text: str) -> None:
        entry.delete(0, 'end')
        entry.insert(0, text)

    def _mark_invalid(self, entry, exc: BackupError) -> None:
        label = self._error_labels[entry]
        label.configure(text=str(exc) + (f' {exc.hint}' if exc.hint else ''))
        label.grid()
        self._invalid.add(entry)
        entry.configure(border_color=DANGER)

    def _mark_valid(self, entry) -> None:
        label = self._error_labels[entry]
        label.configure(text='')
        label.grid_remove()
        self._invalid.discard(entry)
        focused = self.focus_get() is getattr(entry, '_entry', None)
        entry.configure(border_color=ACCENT if focused else FIELD_BORDER)

    def _set_inputs_enabled(self, enabled: bool) -> None:
        state = 'normal' if enabled else 'disabled'
        for widget in (self.url_entry, self.key_entry, self.dest_entry, self.eye_button, self.folder_button,
                       self.start_button):
            widget.configure(state=state)
        self.start_button.configure(text='Create Backup' if enabled else 'Backing up…')

    def _prepare_run(self) -> None:
        self._started_at = time.monotonic()
        self._last_result = None
        self._reveal_target = None
        self.result_card.grid_remove()
        self.progress.configure(progress_color=ACCENT)
        self.progress.set(0)
        self.progress_label.configure(text=f'Step 1 of {TOTAL_STAGES} · Starting')
        self.log_box.configure(state='normal')
        self.log_box.delete('1.0', 'end')
        self.log_box.configure(state='disabled')
        self._set_inputs_enabled(False)

    def _log(self, message: str, level: str = 'info') -> None:
        self.log_box.configure(state='normal')
        self.log_box.insert('end', time.strftime('%H:%M:%S') + '  ', ('time',))
        self.log_box.insert('end', message + '\n', (level,) if level in LOG_COLORS else None)
        self.log_box.configure(state='disabled')
        self.log_box.see('end')

    def _clear_key(self) -> None:
        self.key_entry.configure(state='normal')
        self.key_entry.delete(0, 'end')
        if self._key_visible:
            self.toggle_key_visibility()
        if self.focus_get() is not getattr(self.key_entry, '_entry', None) and hasattr(self.key_entry,
                                                                                         '_activate_placeholder'):
            self.key_entry._activate_placeholder()

    # ------------------------------------------------------------- events
    def _poll_events(self) -> None:
        try:
            for _ in range(self.MAX_EVENTS_PER_POLL):
                self.handle_event(self._events.get_nowait())
        except queue.Empty:
            pass
        self._poll_id = self.after(self.POLL_MS, self._poll_events)

    def handle_event(self, event) -> None:
        if isinstance(event, LogEvent):
            self._log(event.message, event.level)
        elif isinstance(event, ProgressEvent):
            self.progress.set(event.completed / event.total if event.total else 0)
            if event.completed >= event.total:
                self.progress_label.configure(text='Finishing')
            else:
                self.progress_label.configure(text=f'Step {event.completed + 1} of {event.total} · {event.stage}')
        elif isinstance(event, ResultEvent):
            self._show_result(event.result)
        elif isinstance(event, ErrorEvent):
            self._show_error(event)
        elif isinstance(event, FinishedEvent):
            self._finish()

    def _finish(self) -> None:
        worker, self._worker = self._worker, None
        if worker is not None:
            worker.join(timeout=1)
        self._set_inputs_enabled(True)
        self._clear_key()
        elapsed = time.monotonic() - self._started_at
        prefix = {True: 'Completed', False: 'Partial backup', None: 'Failed'}[
            None if self._last_result is None else self._last_result.complete]
        self.progress_label.configure(text=f'{prefix} in {elapsed:.1f} s')
        for callback in list(self._finished_listeners):
            callback(self._last_result)

    def _status(self, title: str, glyph: str, color) -> None:
        self.result_glyph.configure(text=self._glyph(glyph, ''), text_color=color)
        self.result_title.configure(text=title, text_color=color)

    def _show_counts(self, rows) -> None:
        for child in self.counts_frame.winfo_children():
            child.destroy()
        if rows:
            self.counts_frame.grid()
        else:
            self.counts_frame.grid_remove()
        for index, (label, value, color) in enumerate(rows):
            r, c = divmod(index, 2)
            ctk.CTkLabel(self.counts_frame, text=label, font=self.f_small, text_color=MUTED, anchor='w', height=18).grid(
                row=r, column=c * 2, sticky='w', pady=1)
            ctk.CTkLabel(self.counts_frame, text=value, font=self.f_label, text_color=color, anchor='e', width=36,
                         height=18).grid(row=r, column=c * 2 + 1, sticky='e', padx=(4, 18 if c == 0 else 0), pady=1)

    def _show_details(self, archive: str, size: str, sha: str) -> None:
        self.archive_value.configure(text=archive)
        self.size_value.configure(text=size)
        self.sha_value.configure(state='normal')
        self.sha_value.delete(0, 'end')
        self.sha_value.insert(0, sha)
        self.sha_value.configure(state='readonly')

    def _show_result(self, result: BackupResult) -> None:
        self._last_result = result
        self._reveal_target = result.zip_path
        complete = result.complete
        color = SUCCESS if complete else WARNING
        self._status('Backup complete' if complete else 'Partial backup', GLYPH_OK if complete else GLYPH_WARNING,
                     color)
        self.progress.configure(progress_color=ACCENT if complete else WARNING)
        seconds = (result.finished - result.started).total_seconds() if result.started and result.finished else 0
        self.result_summary.configure(
            text=f'Workspace {result.workspace_id}  ·  {result.requests} GET requests  ·  {seconds:.1f} s')
        rows = []
        for category, label, count, status in result.exported():
            rows.append((label, str(count), TEXT if status in ('OK', 'EMPTY') else WARNING))
        for category, info in result.collections.items():
            if info['status'] == 'FAILED':
                rows.append((LABELS.get(category, category), 'failed', DANGER))
        self._show_counts(rows)
        issues = result.issues()
        self.issues_label.configure(text='\n'.join(f'• {i}' for i in issues))
        if issues:
            self.issues_label.grid()
        else:
            self.issues_label.grid_remove()
        self.details_frame.grid()
        self._show_details(str(result.zip_path), format_size(result.zip_size), result.sha256)
        self.open_button.configure(text='Open Backup Folder')
        self.open_button.grid()
        self.result_card.grid()
        self._log(f'Status: {result.status}', 'ok' if complete else 'warn')
        self._log(f'ZIP: {result.zip_path} ({format_size(result.zip_size)})')
        self._log(f'SHA-256: {result.sha256}')

    def _show_error(self, event: ErrorEvent) -> None:
        self._last_result = None
        self._status('Backup failed', GLYPH_ERROR, DANGER)
        self.progress.configure(progress_color=DANGER)
        self.result_summary.configure(text=event.message)
        self._show_counts([])
        self.issues_label.configure(text=event.hint or '')
        if event.hint:
            self.issues_label.grid()
        else:
            self.issues_label.grid_remove()
        self.details_frame.grid_remove()
        if event.partial_folder:
            self._reveal_target = Path(event.partial_folder)
            self.open_button.configure(text='Open Incomplete Folder')
            self.open_button.grid()
        else:
            self.open_button.grid_remove()
        self.result_card.grid()
        self._log(f'Backup failed: {event.message}', 'error')
        if event.hint:
            self._log(event.hint, 'warn')
        if event.partial_folder:
            self._log(f'Incomplete files were left in {event.partial_folder}', 'warn')

    # ------------------------------------------------------------ lifecycle
    def report_callback_exception(self, exc, val, tb) -> None:  # noqa: D401 - Tk hook
        self._log(f'Internal error: {exc.__name__}', 'error')
        messagebox.showerror(APP_NAME, f'An unexpected error occurred ({exc.__name__}).', parent=self)

    def _on_close(self) -> None:
        if self.is_running and not messagebox.askyesno(
                APP_NAME, 'A backup is still running. Quit anyway? The incomplete backup folder will be left behind.',
                icon='warning', parent=self):
            return
        self.shutdown()

    def shutdown(self) -> None:
        try:
            self.after_cancel(self._poll_id)
        except (tk.TclError, ValueError):
            pass
        self.destroy()


def set_app_user_model_id() -> None:
    """Group the window under its own taskbar icon instead of python.exe's."""
    if sys.platform == 'win32':
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('FlowiseBackup.Desktop')
        except Exception:
            pass


def run() -> int:
    set_app_user_model_id()
    app = App()
    app.mainloop()
    return 0
