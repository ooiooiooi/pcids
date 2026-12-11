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


class ReadbackMismatch(ValueError):
    def __init__(self, address, expected, actual, chunk_length, all_ff):
        self.address = address
        self.all_ff = all_ff
        detail = f'; all {chunk_length} readback bytes are 0xFF' if all_ff else ''
        super().__init__(
            f'Readback data mismatch at 0x{address:08X}: expected 0x{expected:02X}, read 0x{actual:02X}{detail}'
        )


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
                raise ReadbackMismatch(
                    address + offset + first_difference, chunk[first_difference],
                    actual[first_difference], len(actual), all(value == 0xFF for value in actual),
                )


def verify_pyocd_readback(ranges, target, reset_and_halt=None):
    try:
        compare_ranges(ranges, target.read_memory_block8)
    except ReadbackMismatch as mismatch:
        if not (reset_and_halt and mismatch.all_ff and 0x08000000 <= mismatch.address < 0x08040000):
            raise
        chip_id = target.read32(0xE0042000) & 0xFFF
        if chip_id != 0x418:
            raise
        flash_size = target.read16(0x1FFFF7E0)
        boot_rom = target.read32(0x1FFFB000)
        if flash_size != 0xFFFF or boot_rom != 0xFFFFFFFF:
            raise
        # The memory window can temporarily read as all ones even when
        # programming succeeded. Reset once and compare the entire image again.
        print('[WRITE_VERIFY] RETRY: Flash and factory memory read all 0xFF; resetting once and reading again without rewriting', flush=True)
        reset_and_halt()
        compare_ranges(ranges, target.read_memory_block8)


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
                    commands.write_text('c %s\nsi %s\nsd %s\nConnect\nh\nsavebin "%s", 0x%x, %d\nq\n' % (
                        os.environ['BURNER_SN'], '0' if os.environ.get('INTERFACE_TYPE', '').upper() == 'JTAG' else '1',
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
                target = session.target
                target.halt()
                reset_and_halt = None
                completion = os.environ.get('COMPLETION_ACTION', '').strip().lower()
                if (
                    os.environ.get('PCIDS_VERIFY_STM32F1_RETRY') == '1'
                    and os.environ['PYOCD_TARGET'].startswith(('stm32f105', 'stm32f107'))
                    and completion in {'复位运行', '仅复位', 'reset-run', 'reset-halt', 'run', 'reset'}
                ):
                    from pyocd.core.target import Target

                    def reset_and_halt():
                        target.reset_and_halt(reset_type=Target.ResetType.SYSRESETREQ)
                        if target.get_state() != Target.State.HALTED:
                            raise ValueError('Target did not halt after software reset')

                verify_pyocd_readback(ranges, target, reset_and_halt)
        print('[WRITE_VERIFY] PASS', flush=True)
        return 0
    except Exception as exc:
        print(('[VERIFY_SETUP] FAIL: %s' if '--check' in sys.argv else '[WRITE_VERIFY] FAIL: %s') % exc, flush=True)
        return 3


if __name__ == '__main__':
    raise SystemExit(main())
