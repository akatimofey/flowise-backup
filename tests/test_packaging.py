"""Icon, version metadata and packaging configuration."""
import re
import struct

from conftest import ROOT
from flowise_backup import __version__
from flowise_backup.icon import ICO_SIZES, build_ico, icon_png


def test_version():
    assert __version__ == '1.0.0-alpha.1'


def test_ico_structure():
    data = build_ico()
    reserved, kind, count = struct.unpack_from('<HHH', data, 0)
    assert (reserved, kind, count) == (0, 1, len(ICO_SIZES))
    for i, size in enumerate(ICO_SIZES):
        w, h, _, _, planes, bpp, length, offset = struct.unpack_from('<BBBBHHII', data, 6 + 16 * i)
        assert (w or 256, h or 256) == (size, size) and bpp == 32 and planes == 1
        payload = data[offset:offset + length]
        assert len(payload) == length
        if size >= 128:
            assert payload.startswith(b'\x89PNG\r\n\x1a\n')
        else:
            assert struct.unpack_from('<IiiHH', payload, 0) == (40, size, size * 2, 1, 32)


def test_committed_icons_are_current():
    data = build_ico()
    assert (ROOT / 'assets' / 'app.ico').read_bytes() == data
    assert (ROOT / 'src' / 'flowise_backup' / 'assets' / 'app.ico').read_bytes() == data


def test_png_header():
    png = icon_png(44)
    assert png.startswith(b'\x89PNG\r\n\x1a\n') and struct.unpack('>II', png[16:24]) == (44, 44)


def test_version_metadata_matches():
    text = (ROOT / 'packaging' / 'version_info.txt').read_text(encoding='utf-8')
    for field in ('FileVersion', 'ProductVersion'):
        assert re.search(rf"StringStruct\('{field}', '{re.escape(__version__)}'\)", text)
    assert "StringStruct('OriginalFilename', 'FlowiseBackup.exe')" in text
    assert 'filevers=(1, 0, 0, 0)' in text and 'prodvers=(1, 0, 0, 0)' in text


def test_spec_is_windowed_onefile_without_upx():
    spec = (ROOT / 'packaging' / 'FlowiseBackup.spec').read_text(encoding='utf-8')
    assert "name='FlowiseBackup'" in spec
    assert 'console=False' in spec and 'upx=False' in spec
    assert "collect_data_files('customtkinter'" in spec
    assert 'a.binaries' in spec and 'a.datas' in spec and 'COLLECT(' not in spec  # single file
    assert 'version_info.txt' in spec and 'app.ico' in spec
