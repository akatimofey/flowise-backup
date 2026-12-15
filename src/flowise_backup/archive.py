"""SHA-256 checksums, ZIP creation and archive integrity verification."""
from __future__ import annotations

import hashlib
import zipfile
import zlib
from pathlib import Path

from .errors import BackupError

CHUNK = 1024 * 1024
CHECKSUM_FILE = 'checksums.sha256'


def _hash_stream(handle) -> str:
    h = hashlib.sha256()
    for chunk in iter(lambda: handle.read(CHUNK), b''):
        h.update(chunk)
    return h.hexdigest()


def digest(path: Path) -> str:
    with path.open('rb') as handle:
        return _hash_stream(handle)


def write_checksums(folder: Path) -> list[Path]:
    """Write checksums.sha256 for every file in the folder; return files incl. the checksum file."""
    files = sorted(p for p in folder.rglob('*') if p.is_file())
    checksum = folder / CHECKSUM_FILE
    checksum.write_text(''.join(f'{digest(p)}  {p.relative_to(folder).as_posix()}\n' for p in files), encoding='utf-8')
    files.append(checksum)
    return files


def create_zip(folder: Path, files: list[Path]) -> Path:
    path = folder.with_suffix('.zip')
    with zipfile.ZipFile(path, 'x', compression=zipfile.ZIP_DEFLATED) as z:
        for p in files:
            z.write(p, p.relative_to(folder).as_posix())
    return path


def sidecar_path(zip_path: Path) -> Path:
    return zip_path.with_name(zip_path.name + '.sha256')


def verify_zip(zip_path: Path, folder: Path, files: list[Path]) -> None:
    """Check CRCs, the entry list and the SHA-256 of every entry against the source files."""
    expected = [p.relative_to(folder).as_posix() for p in files]
    try:
        with zipfile.ZipFile(zip_path) as z:
            if z.testzip() is not None or len(z.namelist()) != len(files) or sorted(z.namelist()) != sorted(expected):
                raise BackupError('ZIP integrity check failed')
            for p, name in zip(files, expected):
                with z.open(name) as handle:
                    if _hash_stream(handle) != digest(p):
                        raise BackupError('ZIP SHA-256 verification failed')
    except (zipfile.BadZipFile, zlib.error, EOFError):
        raise BackupError('ZIP integrity check failed') from None


def write_sidecar(zip_path: Path) -> str:
    """Write <archive>.zip.sha256 and confirm it matches the archive on disk."""
    sha = digest(zip_path)
    side = sidecar_path(zip_path)
    side.write_text(f'{sha}  {zip_path.name}\n', encoding='utf-8')
    recorded = side.read_text(encoding='utf-8').split()[0]
    if recorded != sha or digest(zip_path) != sha:
        raise BackupError('ZIP SHA-256 verification failed')
    return sha


def verify_checksum_file(folder: Path) -> None:
    """Re-check every line of checksums.sha256 against the files in the folder."""
    lines = (folder / CHECKSUM_FILE).read_text(encoding='utf-8').splitlines()
    for line in lines:
        sha, _, name = line.partition('  ')
        if digest(folder / name) != sha:
            raise BackupError('Checksum mismatch in backup folder')


def archive(folder: Path) -> Path:
    """Original script behaviour in one call: checksums, ZIP, verification, sidecar."""
    files = write_checksums(folder)
    path = create_zip(folder, files)
    verify_zip(path, folder, files)
    write_sidecar(path)
    return path
