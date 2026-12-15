"""Generate the application icon (assets/app.ico and the packaged copy).

Usage: python tools/make_icon.py [--preview DIR]
"""
import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from flowise_backup.icon import ICO_SIZES, build_ico, icon_png  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--preview', help='also write PNG previews to this folder')
    args = parser.parse_args()
    data = build_ico()
    for target in (ROOT / 'assets' / 'app.ico', ROOT / 'src' / 'flowise_backup' / 'assets' / 'app.ico'):
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        print(f'wrote {target.relative_to(ROOT)} ({len(data)} bytes, sizes {ICO_SIZES})')
    if args.preview:
        out = Path(args.preview)
        out.mkdir(parents=True, exist_ok=True)
        for size in (16, 24, 32, 48, 256):
            (out / f'icon_{size}.png').write_bytes(icon_png(size))
    return 0


if __name__ == '__main__':
    sys.exit(main())
