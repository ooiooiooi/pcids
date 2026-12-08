#!/usr/bin/env python3
"""Inventory a committed tree without claiming ownership from filenames or LOC.

No packages are installed and no application code is imported or executed.
Outputs contain metadata only, never source bodies or runtime credentials.
"""
import argparse
import collections
import csv
import hashlib
import html
import json
from pathlib import Path, PurePosixPath
import re
import subprocess


ROOT = Path(__file__).resolve().parents[1]
SOURCE_SUFFIXES = {'.py', '.ts', '.tsx', '.js', '.mjs', '.cjs', '.go', '.css', '.html', '.sh', '.ps1', '.cmd', '.bat', '.nsh'}
LABELS = {
    'backend_candidate': '后端项目源码候选（权属待核验）',
    'frontend_candidate': '前端项目源码候选（权属待核验）',
    'desktop_candidate': '桌面壳源码候选（权属待核验）',
    'adapter_build_candidate': '适配及构建源码候选（权属待核验）',
    'issuer_candidate': '授权工具源码候选（权属待核验）',
    'vendor_payload': 'ST-LINK 厂商交付物',
    'target_payload_unknown': '目标机镜像及资源（来源待核验）',
    'tests': '测试源码及夹具',
    'test_output': '已跟踪测试产物',
    'debug_reference': '调试及参考材料',
    'ui_assets_unknown': '界面图片及标识（来源待核验）',
    'documentation': '文档',
    'configuration': '配置及其他元数据',
}
MODULES = [
    ('任务编排与部署', ['backend/routers/tasks.py', 'backend/utils/task_', 'scripts/pcids_install.py'], ['FastAPI', 'SQLAlchemy', 'Paramiko', 'pyserial', '厂商 CLI']),
    ('制品管理与同步', ['backend/routers/repositories.py', 'backend/utils/repository_', 'tools/codearts_release_debugger/browser_runtime/codearts_web_session.js'], ['HTTPX', 'Playwright', 'Node.js', 'cryptography']),
    ('烧录适配与固件验证', ['backend/utils/flash_readback.py', 'backend/utils/firmware_policy.py', 'backend/utils/burner_', 'backend/utils/runtime_dependencies.py', 'tools/burners/'], ['pyOCD', '厂商 CLI/SDK', 'Keil 器件包']),
    ('协议与异常注入', ['backend/routers/protocol_tests.py', 'backend/routers/injections.py', 'backend/utils/can_adapters.py', 'backend/utils/gpio_', 'backend/utils/wch_gpio.py', 'backend/utils/network_injection.py', 'backend/utils/power_supply.py'], ['pyserial', '厂商 SDK', '操作系统接口']),
    ('权限认证与安全', ['backend/routers/auth.py', 'backend/routers/license.py', 'backend/utils/license_manager.py', 'backend/utils/artifact_crypto.py', 'backend/utils/key_management.py', 'backend/utils/permission.py', 'src/services/permissionState.ts', 'src/hooks/usePermission.tsx'], ['python-jose', 'passlib', 'bcrypt', 'cryptography', 'React']),
    ('记录及报告', ['backend/routers/records.py', 'backend/utils/report_pdf.py'], ['SQLAlchemy', 'ReportLab']),
]
FINDINGS = [
    {'priority': 'P0', 'title': '无法复算评审自研率', 'evidence': ['用户提供的截图反馈'], 'detail': '缺少核心范围、计数单位、相似度结果、分子分母及第三方依赖计入规则。43.54% 和 52.52% 为用户反馈，未独立复算。', 'action': '保留全部依赖披露，提交本台账与模块边界给评审方确认后复测；不输出推定的达标比例。'},
    {'priority': 'P1', 'title': '项目源码归属缺少集中证据', 'evidence': ['Git 历史', 'backend/', 'src/', 'scripts/'], 'detail': '本工具将路径识别为项目源码候选，不自动认定自研、国内来源或法律权属。提交记录也不能独立证明原始来源。', 'action': '组织补充研发立项、设计说明、作者及权属声明、代码评审、第三方引用和改编记录。'},
    {'priority': 'P1', 'title': '厂商工具与目标机材料需要分别核验', 'evidence': ['tools/burners/ST-LINK/ST-LINK-Utility-CLI-3.6/', 'backend/assets/sylixos_ls2k/', 'tools/build-backend.mjs'], 'detail': '仓库跟踪 CLI、驱动、FlashLoader 和目标机资源，常规后端构建会带入 assets；不得将这些文件直接计作项目自研源码。目标机资源也不能仅凭目录推定为外部代码。', 'action': '补充来源、版本、哈希、再分发许可和用途；先确认交付及评审边界，保留所需材料，不以删文件改统计。'},
    {'priority': 'P1', 'title': '缺少集中维护的第三方声明及完整交付 SBOM', 'evidence': ['package-lock.json', 'requirements.txt', 'package.json', 'license_tool/windows/go.mod'], 'detail': 'NPM 锁文件提供版本和许可证元数据，但不等于完整许可证原文及再分发义务证明。Python 传递依赖、打包解释器、浏览器、SDK 和厂商二进制尚未形成同一份交付清单。', 'action': '本报告建立候选台账；正式安装包应另外生成完整 SBOM 并核验随包许可证。'},
    {'priority': 'P1', 'title': '烧录驱动和运行环境仍存在外部依赖', 'evidence': ['backend/utils/runtime_dependencies.py', 'backend/utils/flash_readback.py', 'tools/build-backend.mjs'], 'detail': '自主任务编排和固件解析不会使 pyOCD、ST-LINK/J-Link 等 CLI、器件包或操作系统自动成为自研实现。', 'action': '保留清晰的适配边界；按设备逐项建立协议及测试证据，只有具备公开接口和验收条件的部分才独立替换。'},
    {'priority': 'P2', 'title': 'Python 环境不能仅凭直接需求文件复原', 'evidence': ['requirements.txt', 'requirements-win7-web.txt', 'tools/build-backend.mjs'], 'detail': '直接依赖固定了部分版本，但传递依赖没有完整锁定，PyInstaller 安装未指定版本；pyOCD 通过外部运行环境提供。', 'action': '分别从正式 Win10/Win7 构建环境导出带版本和哈希的锁定清单；不将本机 macOS 环境当作 Windows 交付实物。'},
    {'priority': 'P2', 'title': '审计输入包含调试和测试产物', 'evidence': ['test-results/', 'tmp_codearts_api.txt', '.codex/'], 'detail': '这类材料需要独立标注，不能用于证明产品核心代码规模。它们是否影响原评审比例尚不清楚。', 'action': '保留追溯记录，在评审认可的边界下单独提交测试证据和参考材料。'},
]


def git(*args):
    return subprocess.check_output(['git', *args], cwd=ROOT)


def category(path):
    if path.startswith('tools/burners/ST-LINK/ST-LINK-Utility-CLI-3.6/'):
        return 'vendor_payload'
    if path.startswith('backend/assets/'):
        return 'target_payload_unknown'
    if path.startswith('test-results/'):
        return 'test_output'
    if path.startswith('.codex/') or path == 'tmp_codearts_api.txt':
        return 'debug_reference'
    if path.startswith(('backend/tests/', 'tests/', 'e2e/', 'artifact_preflight_samples/')):
        return 'tests'
    if path.startswith(('src/assets/', 'assets/', 'public/')):
        return 'ui_assets_unknown'
    if path.startswith('docs/') or path.endswith('.md'):
        return 'documentation'
    if PurePosixPath(path).suffix.lower() not in SOURCE_SUFFIXES:
        return 'configuration'
    for prefix, kind in [('backend/', 'backend_candidate'), ('src/', 'frontend_candidate'), ('electron/', 'desktop_candidate'), ('license_tool/', 'issuer_candidate')]:
        if path.startswith(prefix):
            return kind
    return 'adapter_build_candidate'


def tree_contents(revision):
    entries = []
    for line in git('ls-tree', '-rlz', revision).split(b'\0'):
        if not line:
            continue
        metadata, path = line.split(b'\t', 1)
        mode, kind, oid, size = metadata.split()
        if kind != b'blob':
            raise ValueError('Non-blob tree entry requires manual inventory: ' + path.decode())
        entries.append((path.decode('utf-8'), oid.decode(), int(size), mode.decode()))
    output = subprocess.run(['git', 'cat-file', '--batch'], input=('\n'.join(e[1] for e in entries) + '\n').encode(), cwd=ROOT, check=True, stdout=subprocess.PIPE).stdout
    offset = 0
    for path, oid, size, mode in entries:
        end = output.index(b'\n', offset)
        returned_oid, kind, returned_size = output[offset:end].split()
        if returned_oid.decode() != oid or kind != b'blob' or int(returned_size) != size:
            raise ValueError('Unexpected Git batch output')
        content = output[end + 1:end + 1 + size]
        offset = end + size + 2
        yield path, oid, mode, content


def audit(revision):
    files, contents = [], {}
    summary = collections.defaultdict(lambda: {'files': 0, 'bytes': 0, 'nonblank_source_lines': 0})
    for path, oid, mode, body in tree_contents(revision):
        try:
            text = body.decode('utf-8') if b'\0' not in body else None
        except UnicodeDecodeError:
            text = None
        if path.endswith(('.json', '.txt', '.mod')) or path in ('backend/utils/flash_readback.py', 'src/services/permissionState.ts'):
            contents[path] = text
        kind = category(path)
        source_lines = sum(bool(line.strip()) for line in text.splitlines()) if text is not None and PurePosixPath(path).suffix.lower() in SOURCE_SUFFIXES else 0
        row = dict(path=path, category=kind, git_blob=oid, sha256=hashlib.sha256(body).hexdigest(), bytes=len(body), nonblank_source_lines=source_lines, encoding='utf-8' if text is not None else 'binary-or-other', mode=mode, ownership='unverified', domestic_origin='unverified')
        files.append(row)
        summary[kind]['files'] += 1
        summary[kind]['bytes'] += len(body)
        summary[kind]['nonblank_source_lines'] += source_lines
    npm = []
    direct = []
    for manifest_path, lock_path in [('package.json', 'package-lock.json'), ('tools/codearts_release_debugger/browser_runtime/package.json', 'tools/codearts_release_debugger/browser_runtime/package-lock.json')]:
        manifest = json.loads(contents[manifest_path])
        packages = json.loads(contents[lock_path]).get('packages', {})
        for install_path, value in packages.items():
            if not install_path:
                continue
            name = value.get('name') or install_path.rsplit('node_modules/', 1)[-1]
            npm.append(dict(ecosystem='npm', source=lock_path, install_path=install_path, name=name, version=value.get('version'), license_metadata=value.get('license'), integrity=value.get('integrity'), dev=bool(value.get('dev')), optional=bool(value.get('optional')), ownership='third-party', domestic_origin='unverified'))
        for section in ['dependencies', 'devDependencies']:
            for name, declared in manifest.get(section, {}).items():
                locked = packages.get('node_modules/' + name, {})
                direct.append(dict(source=manifest_path, section=section, name=name, declared=declared, locked=locked.get('version'), license_metadata=locked.get('license'), runtime_note='Electron is a delivered desktop runtime even though declared in devDependencies' if name == 'electron' else 'Actual inclusion requires analysis of the final build'))
    python = []
    for name in ['requirements.txt', 'requirements-dev.txt', 'requirements-win7-web.txt']:
        for number, line in enumerate(contents[name].splitlines(), 1):
            line = line.strip()
            if line and not line.startswith('#'):
                python.append(dict(source=name, line=number, declaration=line, kind='include' if line.startswith('-r ') else 'requirement', license_metadata=None, note='Declared constraints, not a resolved environment or transitive SBOM'))
    go = []
    for line in contents['license_tool/windows/go.mod'].splitlines():
        match = re.match(r'\s*(\S+/\S+)\s+(v\S+)', line)
        if match:
            go.append(dict(name=match[1], version=match[2], indirect='// indirect' in line, source='license_tool/windows/go.mod', license_metadata=None))
    modules = []
    for title, prefixes, dependencies in MODULES:
        candidates = [f for f in files if f['category'].endswith('_candidate') and any(f['path'].startswith(prefix) for prefix in prefixes)]
        modules.append(dict(name=title, proposed_scope_only=True, files=[f['path'] for f in candidates], nonblank_source_lines=sum(f['nonblank_source_lines'] for f in candidates), external_dependencies=dependencies, ownership='unverified'))
    notices = [f['path'] for f in files if re.search(r'(^|/)(LICENSE|LICENCE|COPYING|NOTICE|THIRD[_-]PARTY[_-]NOTICES?)(\.(txt|md|rst|html))?$', f['path'], re.I)]
    replacements = {
        'firmware_parser': '_hex_ranges' in (contents.get('backend/utils/flash_readback.py') or '') and not re.search(r'(?m)^(intelhex|pyelftools)[=<>]', contents['requirements.txt']),
        'permission_state': 'src/services/permissionState.ts' in contents and 'zustand' not in json.loads(contents['package.json']).get('dependencies', {}),
    }
    return dict(schema_version=1, revision=git('rev-parse', revision).decode().strip(), branch=git('branch', '--show-current').decode().strip(), replacements_in_snapshot=replacements, methodology={
        'input': 'All blobs in the named committed Git tree. Working tree, ignored files, installed dependencies and build artifacts outside Git are not inventoried.',
        'classification': 'Path-based provisional categories; never a determination of ownership, country of origin or evaluation eligibility.',
        'line_unit': 'Nonblank physical lines for recognized source extensions, including comments and docstrings. Not effective LOC or an ownership metric.',
        'npm_unit': 'Lockfile installation entries. Duplicated versions and platform-specific optional entries remain distinct; counts are not delivered package counts.',
        'limits': ['No external similarity corpus was queried.', 'Binary and SDK internals are not source-audited.', 'License fields are unverified package metadata, not legal review. Notice discovery checks conventional filenames only, not all possible embedded notices.', 'Current Python environment and final Windows installers were not represented as delivered SBOMs.', 'Git history alone is not proof of authorship or intellectual property ownership.'],
    }, assessment=dict(reported_core_rate=43.54, reported_overall_rate=52.52, target_rate=80, independently_measured_core_rate=None, independently_measured_overall_rate=None, status='NOT_VERIFIED', reason='Evaluator denominator, core scope and similarity report unavailable'), totals=dict(files=len(files), bytes=sum(f['bytes'] for f in files), nonblank_source_lines=sum(f['nonblank_source_lines'] for f in files)), categories=dict(sorted(summary.items())), core_modules=modules, findings=FINDINGS, license_notice_paths=notices, npm_direct=direct, npm_lock_entries=npm, python_declarations=python, go_declarations=go, files=files)


def table(headers, rows):
    cell = lambda value: html.escape(str(value))
    return '<table><thead><tr>' + ''.join('<th>' + cell(h) + '</th>' for h in headers) + '</tr></thead><tbody>' + ''.join('<tr>' + ''.join('<td>' + cell(v) + '</td>' for v in row) + '</tr>' for row in rows) + '</tbody></table>'


def render(report):
    sections = ['<h1>PCIDS 代码来源与自主实现审计</h1>', '<p>审计提交：<code>' + report['revision'] + '</code>。所有分类均为初步范围建议，不能直接作为自研认定。</p>', '<p><strong>结论：尚不能证明核心及整体自研率达到 80%。</strong> 原反馈为 43.54% / 52.52%；当前缺少评审口径和相似度明细，本报告不生成替代比例。</p>', '<p>完整逐文件台账：<a href="code-origin-files.csv">CSV</a>；依赖和方法：<a href="code-origin-audit.json">JSON</a>。这些附件保留所有依赖披露，不通过改名、排除依赖、注释堆量或删除交付材料制造比例。</p>']
    sections += ['<h2>范围及规模</h2>', '<p>行数为非空物理行，含注释和文档字符串；字节及文件数量不表示自研贡献。项目源码候选仍需要权属证据。</p>', table(['分类', '文件数', '字节', '非空源码行'], [(LABELS[k], v['files'], v['bytes'], v['nonblank_source_lines']) for k, v in report['categories'].items()])]
    sections += ['<h2>核心模块建议边界</h2>', table(['模块', '候选源码文件数', '非空源码行', '外部依赖（非穷尽）'], [(m['name'], len(m['files']), m['nonblank_source_lines'], '、'.join(m['external_dependencies'])) for m in report['core_modules']])]
    sections += ['<h2>问题与整改顺序</h2>', table(['优先级', '问题', '证据路径', '判断', '下一步'], [(f['priority'], f['title'], '\n'.join(f['evidence']), f['detail'], f['action']) for f in report['findings']])]
    sections += ['<h2>本快照的自主替换</h2>', table(['项目', '快照中已接入'], [(name, active) for name, active in report['replacements_in_snapshot'].items()]), '<p>firmware_parser：项目内标准库实现承接 HEX/ELF 地址段解析，移除 intelhex 和 pyelftools 两项直接需求。pyOCD 环境自身可能仍传递依赖这些库，不能宣称交付物彻底移除。permission_state：项目内状态和订阅承接权限及菜单，React 原生订阅接入组件，移除 Zustand 直接依赖，保留服务端授权检查。状态仅表明快照中是否接入，不等于评审归属认定。</p>', '<p>保留 React/Electron、FastAPI/SQLAlchemy、密码学库及硬件驱动。不能将其包装调用记作自主密码算法、数据库引擎、桌面引擎或烧录驱动实现。尚未开展国产 CPU/操作系统实机兼容验收。</p>']
    sections += ['<h2>NPM 直接声明</h2>', '<p>devDependencies 不等于不交付：Electron 是桌面运行时。许可证来自锁文件元数据；没有据此推定任何组件为国产。</p>', table(['声明文件', '依赖', '类别', '声明版本', '锁定版本', '许可证元数据'], [(d['source'], d['name'], d['section'], d['declared'], d['locked'], d['license_metadata']) for d in report['npm_direct']])]
    sections += ['<h2>Python 需求声明</h2>', '<p>包括 Win7 与测试需求覆盖项；不是安装后的完整包集合。第三方许可和来源仍需核验。</p>', table(['文件', '行', '声明'], [(d['source'], d['line'], d['declaration']) for d in report['python_declarations']])]
    sections += ['<h2>辅助授权工具 Go 依赖</h2>', table(['依赖', '版本', '间接'], [(d['name'], d['version'], d['indirect']) for d in report['go_declarations']])]
    if report.get('verification'):
        sections += ['<h2>本快照验证记录</h2>', table(['检查', '结果', '说明'], [(c['name'], c['result'], c['detail']) for c in report['verification']['checks']]), '<p>命令、日志哈希及未验证范围保留在 JSON verification 字段中。基线已存在的失败单独列出，不计为通过。</p>']
    sections += ['<h2>复测及验收材料</h2>', '<ol><li>由评审方确认核心目录、统计单位、第三方和工具链边界，以及 80% 的正式要求。</li><li>逐模块补齐设计、开发任务、作者/组织权属、评审记录和第三方来源/修改记录。</li><li>分别对最终 Windows 安装包、厂商工具、Python 环境、Electron/浏览器运行时及 SDK 生成完整版本/哈希/许可证清单。</li><li>以真实自主实现替换清晰边界的依赖并保留回归证据；按相同评审口径再次检测，报告达标前不宣称完成。</li></ol>', '<h2>公开格式依据</h2><p>实现参考格式定义，未复制第三方解析器源码：<a href="https://www.keil.com/support/docs/1584/default.htm">Keil Intel HEX 格式说明</a>；<a href="https://www.sco.com/developers/gabi/latest/ch5.pheader.html">System V ABI 程序头</a>。输入范围和限制详见 JSON methodology。</p>']
    return '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>PCIDS 自主实现审计</title><style>body{font:15px/1.7 system-ui,sans-serif;max-width:1240px;margin:40px auto;padding:0 24px;color:#20242a}h1,h2{line-height:1.3}table{border-collapse:collapse;width:100%;margin:16px 0 28px;font-size:13px}td,th{border:1px solid #d5dce4;padding:8px;text-align:left;vertical-align:top;overflow-wrap:anywhere;white-space:pre-line}th{background:#edf2f7}code{overflow-wrap:anywhere}a{color:#1456a0}@media print{body{margin:0;padding:0}thead{display:table-header-group}tr{break-inside:avoid}}</style>' + ''.join(sections) + '</html>'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--revision', default='HEAD')
    parser.add_argument('--output', type=Path, default=ROOT / 'docs' / 'acceptance' / 'code-origin')
    parser.add_argument('--verification', type=Path, help='Optional verification receipt for exactly this revision')
    args = parser.parse_args()
    revision = git('rev-parse', '--verify', args.revision + '^{commit}').decode().strip()
    report = audit(revision)
    if args.verification:
        verification = json.loads(args.verification.read_text(encoding='utf-8'))
        if verification['revision'] != revision:
            raise ValueError('Verification receipt belongs to a different revision')
        report['verification'] = verification
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / 'code-origin-audit.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    fields = list(report['files'][0])
    with (args.output / 'code-origin-files.csv').open('w', encoding='utf-8-sig', newline='') as output:
        writer = csv.DictWriter(output, fieldnames=fields, lineterminator='\n')
        writer.writeheader()
        writer.writerows(report['files'])
    (args.output / 'code-origin-audit.html').write_text(render(report), encoding='utf-8')
    print(json.dumps({'revision': revision, 'totals': report['totals'], 'categories': report['categories'], 'npm_lock_entries': len(report['npm_lock_entries']), 'assessment': report['assessment'], 'output': str(args.output)}, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
