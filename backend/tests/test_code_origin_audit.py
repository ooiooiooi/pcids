"""Audit counts and hashes must describe the committed input, not a claimed rate."""
import hashlib
import importlib.util
from pathlib import Path


def load_auditor():
    path = Path(__file__).parents[2] / 'scripts' / 'audit-code-origin.py'
    spec = importlib.util.spec_from_file_location('code_origin_audit', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_audit_preserves_vendor_and_unknown_materials_without_claiming_ownership():
    audit = load_auditor()
    report = audit.audit('HEAD')
    paths = audit.git('ls-tree', '-rz', '--name-only', 'HEAD').decode().strip('\0').split('\0')
    assert {f['path'] for f in report['files']} == set(paths)
    assert report['totals']['files'] == len(paths)
    assert sum(v['files'] for v in report['categories'].values()) == len(paths)
    assert report['assessment']['independently_measured_core_rate'] is None
    assert report['assessment']['independently_measured_overall_rate'] is None
    assert report['assessment']['status'] == 'NOT_VERIFIED'
    for row in report['files']:
        assert row['ownership'] == row['domestic_origin'] == 'unverified'
    sample = next(f for f in report['files'] if f['path'] == 'backend/utils/flash_readback.py')
    body = audit.git('show', 'HEAD:backend/utils/flash_readback.py')
    assert sample['sha256'] == hashlib.sha256(body).hexdigest()
    assert sample['bytes'] == len(body)
    assert audit.category('tools/burners/ST-LINK/ST-LINK-Utility-CLI-3.6/ST-LINK_CLI.exe') == 'vendor_payload'
    assert audit.category('backend/assets/sylixos_ls2k/hdd0/boot/test.html') == 'target_payload_unknown'
    assert audit.category('src/services/permissionState.ts') == 'frontend_candidate'
    assert 'backend/config/license_public_key.pem' not in report['license_notice_paths']
    assert all(d['ownership'] == 'third-party' for d in report['npm_lock_entries'])
    assert '尚不能证明' in audit.render(report)
