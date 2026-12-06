"""Format vectors built from the published HEX and ELF layouts, without parsers."""
import base64
import gzip
import os
from pathlib import Path
import random
import re
import struct
import subprocess
import sys

import pytest

from backend.utils.flash_readback import firmware_ranges


def hex_record(kind, address=0, data=b''):
    body = bytes([len(data)]) + address.to_bytes(2, 'big') + bytes([kind]) + data
    return ':' + (body + bytes([-sum(body) & 255])).hex().upper()


def write_hex(tmp_path, records):
    path = tmp_path / 'firmware.hex'
    path.write_text('\n'.join(records) + '\n', encoding='ascii')
    return path


def elf_image(bits=32, endian='<', segments=None, extended=False):
    # A small executable with physical addresses different from virtual addresses.
    segments = segments if segments is not None else [(1, 0x8001000, b'abc', 9)]
    header_size, program_size, section_size = (52, 32, 40) if bits == 32 else (64, 56, 64)
    data_offset = header_size + program_size * len(segments) + (section_size if extended else 0)
    ident = b'\x7fELF' + bytes([1 if bits == 32 else 2, 1 if endian == '<' else 2, 1]) + b'\0' * 9
    fields = (2, 40, 1, 0, header_size, header_size + program_size * len(segments) if extended else 0,
              0, header_size, program_size, 0xffff if extended else len(segments), section_size, 1 if extended else 0, 0)
    header = struct.pack(endian + ('HHIIIIIHHHHHH' if bits == 32 else 'HHIQQQIHHHHHH'), *fields)
    programs, payload = b'', b''
    for kind, address, data, memory_size in segments:
        offset = data_offset + len(payload)
        values = (kind, offset, 0x1000, address, len(data), memory_size, 5, 1) if bits == 32 else (kind, 5, offset, 0x1000, address, len(data), memory_size, 1)
        programs += struct.pack(endian + ('IIIIIIII' if bits == 32 else 'IIQQQQQQ'), *values)
        payload += data
    section = struct.pack(endian + ('IIIIIIIIII' if bits == 32 else 'IIQQQQIIQQ'), 0, 0, 0, 0, 0, 0, 0, len(segments), 0, 0) if extended else b''
    return ident + header + programs + section + payload


def test_hex_published_vector(tmp_path):
    path = write_hex(tmp_path, [':02000004FFFFFC', ':10246200464C5549442050524F46494C4500464C33', ':00000001FF'])
    assert firmware_ranges(path) == [(0xFFFF2462, b'FLUID PROFILE\x00FL')]


def test_hex_sparse_unsorted_and_address_modes(tmp_path):
    path = write_hex(tmp_path, [hex_record(4, data=b'\x08\x00'), hex_record(0, 4, b'ef'),
        hex_record(0, 0, b'abcd'), hex_record(5, data=b'\x08\x00\x00\x01'),
        hex_record(2, data=b'\x12\x00'), hex_record(0, 0x10, b'xy'),
        hex_record(3, data=b'\x00\x01\x00\x02'), hex_record(1)])
    assert firmware_ranges(path) == [(0x12010, b'xy'), (0x8000000, b'abcdef')]


@pytest.mark.parametrize('records', [
    [':0100000041FF', hex_record(1)],  # checksum
    [':0200000041BD', hex_record(1)],  # byte count
    [':01000000GG00', hex_record(1)],
    ['0100000041BE', hex_record(1)],
    [hex_record(0, data=b'x')],  # missing EOF
    [hex_record(1), hex_record(0, data=b'x')],
    [hex_record(2, 1, b'\0\0'), hex_record(1)],
    [hex_record(4, data=b'\0'), hex_record(1)],
    [hex_record(5, data=b'\0'), hex_record(1)],
    [hex_record(6), hex_record(1)],
    [hex_record(0, data=b'abc'), hex_record(0, 2, b'cd'), hex_record(1)],
    [hex_record(4, data=b'\xff\xff'), hex_record(0, 0xffff, b'ab'), hex_record(1)],
    [hex_record(1)],
])
def test_hex_rejects_ambiguous_or_corrupt_image(tmp_path, records):
    with pytest.raises(ValueError):
        firmware_ranges(write_hex(tmp_path, records))


def test_hex_seeded_sparse_image(tmp_path):
    generator = random.Random(731)
    expected = [(0x8000000 + index * 512, bytes(generator.randrange(256) for _ in range(70))) for index in range(60)]
    records = [hex_record(0, address & 0xffff, data) for address, data in expected]
    generator.shuffle(records)
    assert firmware_ranges(write_hex(tmp_path, [hex_record(4, data=b'\x08\x00'), *records, hex_record(1)])) == expected


@pytest.mark.parametrize('bits', [32, 64])
@pytest.mark.parametrize('endian', ['<', '>'])
@pytest.mark.parametrize('extended', [False, True])
def test_elf_classes_byte_orders_and_extended_count(tmp_path, bits, endian, extended):
    path = tmp_path / 'firmware.axf'
    address = 0x8001000 if bits == 32 else 0x100001000
    path.write_bytes(elf_image(bits, endian, [(1, address, b'abc', 100), (4, 0, b'note', 4), (1, address + 8, b'xy', 2), (1, address + 16, b'', 20)], extended))
    assert firmware_ranges(path) == [(address, b'abc'), (address + 8, b'xy')]


@pytest.mark.parametrize('cut', [0, 4, 15, 40, 52, 70, 85])
def test_truncated_elf_rejected(tmp_path, cut):
    path = tmp_path / 'firmware.elf'
    path.write_bytes(elf_image()[:cut])
    with pytest.raises(ValueError):
        firmware_ranges(path)


@pytest.mark.parametrize('segments', [
    [(1, 0x1000, b'abc', 2)],
    [(1, 0xffffffff, b'ab', 2)],
    [(1, 0x1000, b'abc', 3), (1, 0x1002, b'def', 3)],
    [(4, 0x1000, b'abc', 3)],
    [(1, 0x1000, b'', 100)],
])
def test_elf_rejects_invalid_or_empty_load_ranges(tmp_path, segments):
    path = tmp_path / 'firmware.elf'
    path.write_bytes(elf_image(segments=segments))
    with pytest.raises(ValueError):
        firmware_ranges(path)


@pytest.mark.parametrize('index,value', [(0, 0), (4, 3), (5, 0), (6, 0), (20, 0), (40, 1), (42, 1)])
def test_elf_invalid_header_fields(tmp_path, index, value):
    image = bytearray(elf_image())
    image[index] = value
    path = tmp_path / 'firmware.elf'
    path.write_bytes(image)
    with pytest.raises(ValueError):
        firmware_ranges(path)


@pytest.mark.parametrize('address,data', [('-1', b'x'), ('0xffffffffffffffff', b'xx'), ('0x1000', b'')])
def test_binary_invalid_ranges(tmp_path, address, data):
    path = tmp_path / 'firmware.bin'
    path.write_bytes(data)
    with pytest.raises(ValueError):
        firmware_ranges(path, address)


def test_standalone_helper_has_no_parser_dependency_and_fits_windows_command_line(tmp_path):
    from backend.utils.burner_automation import _readback_setup
    script = _readback_setup('pyocd')
    assert max(map(len, script.splitlines())) < 8191
    payload = re.search(r"FromBase64String\('([^']+)'\)", script).group(1)
    source = gzip.decompress(base64.b64decode(payload))
    assert source == (Path(__file__).parents[1] / 'utils' / 'flash_readback.py').read_bytes()
    helper = tmp_path / 'verify.py'
    helper.write_bytes(source)
    for suffix, image in [('hex', b':0100000041BE\n:00000001FF\n'), ('elf', elf_image())]:
        firmware = tmp_path / ('standalone.' + suffix)
        firmware.write_bytes(image)
        result = subprocess.run([sys.executable, '-I', '-S', str(helper), '--check'], env={**os.environ, 'FIRMWARE_PATH': str(firmware)}, capture_output=True, text=True)
        assert result.returncode == 0, result.stdout + result.stderr
        firmware.write_bytes(b'invalid')
        result = subprocess.run([sys.executable, '-I', '-S', str(helper), '--check'], env={**os.environ, 'FIRMWARE_PATH': str(firmware)}, capture_output=True, text=True)
        assert result.returncode == 3
        assert '[VERIFY_SETUP] FAIL' in result.stdout


def test_optional_differential_reference_parsers(tmp_path, monkeypatch):
    """Reference libraries are test-only and can be installed in an external folder.

    PCIDS_REFERENCE_PARSERS=/tmp/reference npm run test:backend -- \
        backend/tests/test_firmware_formats.py -k differential -q
    """
    reference = os.environ.get('PCIDS_REFERENCE_PARSERS')
    if not reference:
        pytest.skip('Optional reference parsers require PCIDS_REFERENCE_PARSERS')
    monkeypatch.syspath_prepend(reference)
    from intelhex import IntelHex
    from elftools.elf.elffile import ELFFile
    generator = random.Random(20261207)
    for case in range(100):
        mode = 2 if case % 2 else 4
        base = generator.randrange(65536)
        records = [hex_record(0, i * 257, generator.randbytes(generator.randrange(1, 70))) for i in range(100)]
        generator.shuffle(records)
        path = write_hex(tmp_path, [hex_record(mode, data=base.to_bytes(2, 'big')), *records, hex_record(1)])
        original = IntelHex(str(path))
        expected = [(a, bytes(original.tobinarray(start=a, end=b - 1))) for a, b in original.segments()]
        assert firmware_ranges(path) == expected
    fixtures = [Path(__file__).parents[1] / 'assets/sylixos_ls2k/hdd0/bspls2kpcm2k01.elf']
    for bits in [32, 64]:
        for endian in ['<', '>']:
            path = tmp_path / ('firmware-%s-%s.elf' % (bits, 'le' if endian == '<' else 'be'))
            path.write_bytes(elf_image(bits, endian, [(1, 0x1000, b'abc', 10), (1, 0x1003, b'def', 3), (1, 0x2000, b'xy', 2)]))
            fixtures.append(path)
    for path in fixtures:
        ranges = firmware_ranges(path)
        with path.open('rb') as stream:
            original = ELFFile(stream)
            expected = [(int(s['p_paddr']), s.data()) for s in original.iter_segments() if s['p_type'] == 'PT_LOAD' and s['p_filesz']]
        assert sum(len(data) for _, data in ranges) == sum(len(data) for _, data in expected)
        for address, data in expected:
            found = [payload[address - start:address - start + len(data)] for start, payload in ranges if start <= address and address + len(data) <= start + len(payload)]
            assert found == [data]
