"""Application entry point (used by PyInstaller and ``python -m flowise_backup``)."""
from __future__ import annotations

import os
import sys


def _ensure_streams() -> None:
    # A windowed executable has no console: sys.stdout/stderr are None, and
    # libraries that write warnings would crash. Send them nowhere instead.
    for name in ('stdout', 'stderr'):
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, 'w', encoding='utf-8'))


def main(argv: list[str] | None = None) -> int:
    _ensure_streams()
    args = list(sys.argv[1:] if argv is None else argv)
    if args[:1] == ['--self-test']:
        from .selftest import run_gui_selftest
        report = args[args.index('--report') + 1] if '--report' in args[:-1] else None
        return run_gui_selftest(report)
    from .gui import run
    return run()


if __name__ == '__main__':
    sys.exit(main())
