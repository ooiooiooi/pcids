"""Read back only the firmware's occupied ranges; never infer success from programming."""
from pathlib import Path
import os
import subprocess
import tempfile
import sys


def firmware_ranges(path, address=None):
    path = Path(path)
    if path.suffix.lower() == '.bin':
        if address is None or str(address).strip() == '':
            raise ValueError('Binary firmware requires a start address')
        return [(int(str(address), 16 if str(address).lower().startswith('0x') else 10), path.read_bytes())]
    if path.suffix.lower() in {'.hex', '.ihex'}:
        from intelhex import IntelHex
        image = IntelHex(str(path))
        return [(start, bytes(image.tobinarray(start=start, end=end - 1))) for start, end in image.segments()]
    if path.suffix.lower() in {'.elf', '.axf'}:
        from elftools.elf.elffile import ELFFile
        with path.open('rb') as stream:
            image = ELFFile(stream)
            return [(int(seg['p_paddr']), seg.data()) for seg in image.iter_segments()
                    if seg['p_type'] == 'PT_LOAD' and seg['p_filesz'] > 0]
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
