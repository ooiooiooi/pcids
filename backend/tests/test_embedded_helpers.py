import base64
import gzip
import random
import re

import pytest

from backend.utils import burner_automation as scripts


@pytest.mark.parametrize('setup,source,encoding', [
    ('_pyocd_preflight_script_setup', '_pyocd_preflight_helper_source', 'utf-8'),
    ('_stream_command_helper_setup', '_stream_command_helper_source', 'utf-8-sig'),
    ('_xds510plus_usb_preflight_setup', '_xds510plus_usb_preflight_source', 'utf-8-sig'),
    ('_xds510plus_dss_setup', '_xds510plus_dss_source', 'utf-8'),
    ('_al321_xsdb_scan_script_setup', '_al321_xsdb_scan_script_source', 'utf-8'),
    ('_al321_xsdb_sram_script_setup', '_al321_xsdb_sram_script_source', 'utf-8'),
])
def test_embedded_helper_round_trip_preserves_encoding_and_contents(setup, source, encoding):
    script = getattr(scripts, setup)()
    payload = re.search(r"FromBase64String\('([^']+)'\)", script).group(1)
    assert gzip.decompress(base64.b64decode(payload)) == getattr(scripts, source)().encode(encoding)
    assert max(map(len, script.splitlines())) < 8000


@pytest.mark.parametrize('item', scripts.SYSTEM_SCRIPT_CATALOG, ids=lambda item: item['name'])
def test_all_system_scripts_fit_windows_physical_command_line_limit(item):
    script = scripts.build_system_script_content(item['name'], item['burner'])
    assert max(map(len, script.splitlines())) < 8000


def test_helper_writer_rejects_oversized_payload_and_untrusted_variable_name():
    with pytest.raises(ValueError, match='line limit'):
        scripts._write_compressed_helper(random.Random(123).randbytes(10000), 'HELPER')
    with pytest.raises(ValueError, match='environment variable'):
        scripts._write_compressed_helper(b'code', 'HELPER;Invoke-Expression')
