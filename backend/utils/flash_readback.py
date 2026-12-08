"""Read back only the firmware's occupied ranges; never infer success from programming."""
from pathlib import Path
import os
import subprocess
import tempfile
import sys
import binascii
import struct


def _occupied_ranges(parts, address_bits):
    """Join adjacent bytes without allocating the holes in a sparse image."""
    result = []
    for address, data in sorted(parts):
        if not data:
            continue
        if address < 0 or address + len(data) > 1 << address_bits:
            raise ValueError('Firmware address exceeds %d bits' % address_bits)
        if result and address < result[-1][0] + len(result[-1][1]):
            raise ValueError('Overlapping firmware ranges at 0x%x' % address)
        if result and address == result[-1][0] + len(result[-1][1]):
            result[-1][1].extend(data)
        else:
            result.append((address, bytearray(data)))
    if not result:
        raise ValueError('Firmware contains no data')
    return [(address, bytes(data)) for address, data in result]


def _hex_ranges(stream, max_parts=None):
    # Format specification: https://www.keil.com/support/docs/1584/default.htm
    parts, base, ended = [], 0, False
    record_count = 0
    for number, line in enumerate(stream, 1):
        line = line.strip()
        if not line:
            continue
        record_count += 1
        if max_parts is not None and record_count > max_parts:
            raise ValueError('HEX record count exceeds %d' % max_parts)
        if ended:
            raise ValueError('HEX data after EOF at line %d' % number)
        try:
            if not line.startswith(b':') or len(line) > 521:
                raise ValueError('Invalid HEX record')
            record = binascii.unhexlify(line[1:])
            if len(record) < 5 or len(record) != record[0] + 5 or sum(record) % 256:
                raise ValueError('Invalid HEX length or checksum')
            offset = int.from_bytes(record[1:3], 'big')
            kind, data = record[3], record[4:-1]
            if kind == 0:
                parts.append((base + offset, data))
            elif kind in (1, 2, 3, 4, 5):
                expected = {1: 0, 2: 2, 3: 4, 4: 2, 5: 4}[kind]
                if offset or len(data) != expected:
                    raise ValueError('Invalid HEX control record')
                if kind == 1:
                    ended = True
                elif kind in (2, 4):
                    base = int.from_bytes(data, 'big') << (4 if kind == 2 else 16)
                # Start-address records describe execution, not bytes to verify.
            else:
                raise ValueError('Unsupported HEX record type')
        except (ValueError, binascii.Error) as exc:
            raise ValueError('HEX line %d: %s' % (number, exc)) from exc
    if not ended:
        raise ValueError('HEX EOF record is missing')
    return _occupied_ranges(parts, 32)


def _elf_ranges(stream, max_parts=None, max_bytes=None):
    # System V ABI: https://www.sco.com/developers/gabi/latest/ch5.pheader.html
    image = stream.read()
    if len(image) < 16 or image[:4] != b'\x7fELF' or image[4] not in (1, 2) or image[5] not in (1, 2) or image[6] != 1:
        raise ValueError('Invalid ELF identification')
    bits = 32 if image[4] == 1 else 64
    endian = '<' if image[5] == 1 else '>'
    header_format = endian + ('HHIIIIIHHHHHH' if bits == 32 else 'HHIQQQIHHHHHH')
    header_size = 16 + struct.calcsize(header_format)
    if len(image) < header_size:
        raise ValueError('Truncated ELF header')
    header = struct.unpack_from(header_format, image, 16)
    if header[2] != 1 or header[7] < header_size or header[7] > len(image):
        raise ValueError('Invalid ELF header version or size')
    offset, entry_size, count = header[4], header[8], header[9]
    if count == 0xffff:
        section_format = endian + ('IIIIIIIIII' if bits == 32 else 'IIQQQQIIQQ')
        section_size = struct.calcsize(section_format)
        if header[5] < header[7] or header[10] < section_size or header[5] + header[10] > len(image):
            raise ValueError('Invalid ELF extended program count')
        count = struct.unpack_from(section_format, image, header[5])[7]
    program_format = endian + ('IIIIIIII' if bits == 32 else 'IIQQQQQQ')
    if not count or offset < header[7] or entry_size < struct.calcsize(program_format) or offset + count * entry_size > len(image):
        raise ValueError('Invalid ELF program header table')
    if max_parts is not None and count > max_parts:
        raise ValueError('ELF program header count exceeds %d' % max_parts)
    parts = []
    total_size = 0
    for index in range(count):
        entry = struct.unpack_from(program_format, image, offset + index * entry_size)
        if entry[0] != 1:  # Only PT_LOAD contains the programming image.
            continue
        start, address, size, memory_size = (entry[1], entry[3], entry[4], entry[5]) if bits == 32 else (entry[2], entry[4], entry[5], entry[6])
        if size > memory_size or start + size > len(image):
            raise ValueError('Invalid ELF load segment bounds')
        if size:
            total_size += size
            if max_bytes is not None and total_size > max_bytes:
                raise ValueError('ELF load bytes exceed %d' % max_bytes)
            # BSS (p_memsz - p_filesz) is initialized by the loader, not in flash.
            parts.append((address, image[start:start + size]))
    return _occupied_ranges(parts, bits)


def firmware_ranges(path, address=None):
    path = Path(path)
    with path.open('rb') as stream:
        return firmware_ranges_from_stream(stream, path.suffix, address)


def firmware_ranges_from_stream(stream, suffix, address=None, *, max_parts=None, max_bytes=None):
    suffix = suffix.lower()
    if suffix == '.bin':
        if address is None or str(address).strip() == '':
            raise ValueError('Binary firmware requires a start address')
        return _occupied_ranges([(int(str(address), 16 if str(address).lower().startswith('0x') else 10), stream.read())], 64)
    if suffix in {'.hex', '.ihex'}:
        return _hex_ranges(stream, max_parts)
    if suffix in {'.elf', '.axf'}:
        return _elf_ranges(stream, max_parts, max_bytes)
    raise ValueError('Unsupported firmware format for readback')


def compare_ranges(ranges, read):
    if not ranges or not any(data for _, data in ranges):
        raise ValueError('Firmware contains no data')
    for address, expected in ranges:
        for offset in range(0, len(expected), 4096):
            chunk = expected[offset:offset + 4096]
            actual = bytes(read(address + offset, len(chunk)))
            if len(actual) != len(chunk):
                raise ValueError('Readback length mismatch at 0x%x' % (address + offset))
            if actual != chunk:
                first_difference = next(index for index, (written, wanted) in enumerate(zip(actual, chunk))
                                        if written != wanted)
                location = address + offset + first_difference
                all_ff = f'; all {len(actual)} readback bytes are 0xFF' if all(value == 0xFF for value in actual) else ''
                raise ValueError(
                    f'Readback data mismatch at 0x{location:08X}: '
                    f'expected 0x{chunk[first_difference]:02X}, read 0x{actual[first_difference]:02X}{all_ff}'
                )


def main():
    try:
        ranges = firmware_ranges(os.environ['FIRMWARE_PATH'], os.environ.get('START_ADDRESS'))
        if '--check' in sys.argv:
            if not ranges or not any(data for _, data in ranges):
                raise ValueError('Firmware contains no data')
            return 0
        print('[WRITE_VERIFY] START', flush=True)
        if os.environ.get('PCIDS_VERIFY_BACKEND') == 'gdlink':
            with tempfile.TemporaryDirectory(prefix='pcids-readback-') as root:
                def read(address, size):
                    output = Path(root) / 'readback.bin'
                    commands = Path(root) / 'readback.gdlink'
                    output.unlink(missing_ok=True)
                    commands.write_text('c %s\nsi %s\nsd %s\nConnect\nsavebin "%s", 0x%x, %d\nq\n' % (
                        os.environ['BURNER_SN'], '0' if os.environ.get('INTERFACE_TYPE') == 'JTAG' else '1',
                        os.environ['TARGET_CHIP'], output, address, size))
                    subprocess.run([os.environ['GDLINK_CLI'], '-speed', os.environ.get('WRITE_SPEED_KHZ') or '1000',
                                    '-commandfile', '-e', str(commands)], check=True, timeout=120)
                    return output.read_bytes()
                compare_ranges(ranges, read)
        else:
            from pyocd.core.helpers import ConnectHelper
            probes = list(ConnectHelper.get_all_connected_probes(blocking=False))
            matches = [probe for probe in probes if str(probe.unique_id).rstrip('\x00') == os.environ['BURNER_SN']]
            if len(matches) != 1:
                raise ValueError('Bound probe is missing or ambiguous')
            pack = os.environ.get('PYOCD_ACTIVE_PACK')
            session = ConnectHelper.session_with_chosen_probe(unique_id=matches[0].unique_id,
                target_override=os.environ['PYOCD_TARGET'], resume_on_disconnect=False, connect_mode='halt',
                frequency=int(os.environ.get('WRITE_SPEED_KHZ') or '1000') * 1000,
                dap_protocol='jtag' if os.environ.get('INTERFACE_TYPE') == 'JTAG' else 'swd',
                **({'pack': pack} if pack else {}))
            if session is None:
                raise ValueError('Bound probe not found')
            with session:
                session.target.halt()
                compare_ranges(ranges, lambda address, size: session.target.read_memory_block8(address, size))
        print('[WRITE_VERIFY] PASS', flush=True)
        return 0
    except Exception as exc:
        print(('[VERIFY_SETUP] FAIL: %s' if '--check' in sys.argv else '[WRITE_VERIFY] FAIL: %s') % exc, flush=True)
        return 3


if __name__ == '__main__':
    raise SystemExit(main())
