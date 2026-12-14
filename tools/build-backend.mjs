import { spawnSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import fs from 'node:fs'
import path from 'node:path'
import process from 'node:process'

const projectRoot = process.cwd()
const backendDir = path.join(projectRoot, 'backend')
const buildRoot = path.join(backendDir, 'build', 'pyinstaller')
const distRoot = process.env.PCIDS_BACKEND_DIST_DIR
  ? path.resolve(projectRoot, process.env.PCIDS_BACKEND_DIST_DIR)
  : path.join(backendDir, 'dist')
const backendSourcePath = path.join(projectRoot, 'backend')
const backendEntryPath = path.join(backendSourcePath, 'run_backend.py')
const agentConfigPath = path.join(backendSourcePath, 'config', 'agent.json')
const licensePublicKeyPath = path.join(backendSourcePath, 'config', 'license_public_key.pem')
const repositoryIntranetConfigPath = path.join(backendSourcePath, 'config', 'repository_download.intranet.json')
const pyocdPacks = {
  'Keil.STM32F1xx_DFP.2.4.1.pack': '807ea15da5b172b916bbc47b2b87f1e621240ad208d38e82a417a2ef8191e9d1',
  'Keil.STM32F4xx_DFP.3.1.1.pack': '345231106fe697df24bbe9133aeeec1b0383d7891c4adf4f47bbb8b478e9f2f0',
}
const projectIssuerPublicKey = path.join(projectRoot, 'license_tool', 'local', 'license_public_key.pem')
const isWindows = process.platform === 'win32'
const execName = isWindows ? 'pcids_backend.exe' : 'pcids_backend'
const venvPython = isWindows
  ? path.join(projectRoot, '.venv', 'Scripts', 'python.exe')
  : path.join(projectRoot, '.venv', 'bin', 'python')
const pythonCandidates = [
  process.env.PCIDS_PYTHON_BIN,
  fs.existsSync(venvPython) ? venvPython : null,
  isWindows ? 'python' : 'python3',
  isWindows ? 'py' : 'python',
].filter(Boolean)

function run(command, args, options = {}) {
  const result = spawnSync(command, args, {
    cwd: projectRoot,
    stdio: 'inherit',
    ...options,
  })
  return result.status === 0
}

function resolvePython() {
  for (const candidate of pythonCandidates) {
    const result = spawnSync(candidate, ['--version'], {
      cwd: projectRoot,
      stdio: 'ignore',
    })
    if (result.status === 0) return candidate
  }
  throw new Error('未找到可用的 Python 3 解释器，请先安装 Python 3.10+，或设置 PCIDS_PYTHON_BIN')
}

function ensurePyInstaller(pythonBin) {
  const exists = spawnSync(pythonBin, ['-c', 'import PyInstaller'], {
    cwd: projectRoot,
    stdio: 'ignore',
  })
  if (exists.status === 0) return

  console.log('>>> 正在安装 PyInstaller...')
  if (!run(pythonBin, ['-m', 'pip', 'install', 'pyinstaller'])) {
    throw new Error('PyInstaller 安装失败')
  }
}

function ensurePyocdPack(name, sha256) {
  const packDirectory = path.join(backendSourcePath, 'config', 'pyocd-packs')
  const packPath = path.join(packDirectory, name)
  const matchesHash = (file) => fs.existsSync(file)
    && createHash('sha256').update(fs.readFileSync(file)).digest('hex') === sha256
  if (matchesHash(packPath)) return

  fs.mkdirSync(packDirectory, { recursive: true })
  const staging = fs.mkdtempSync(path.join(packDirectory, '.download-'))
  const downloaded = path.join(staging, name)
  try {
    console.log(`>>> 下载离线器件包 ${name}`)
    const url = 'https://www.keil.com/pack/' + name
    if (!run('curl', ['--fail', '--location', '--max-time', '420', '--output', downloaded, url]) || !matchesHash(downloaded)) {
      throw new Error(`无法取得已校验的器件包，请将 ${name} 放到 ${packDirectory}`)
    }
    fs.renameSync(downloaded, packPath)
  } finally {
    if (fs.existsSync(downloaded)) fs.unlinkSync(downloaded)
    fs.rmdirSync(staging)
  }
}

function main() {
  if (!fs.existsSync(agentConfigPath)) {
    throw new Error(
      'backend/config/agent.json is missing. Refusing to build a package with LAN Agent authentication disabled.',
    )
  }
  if (!fs.existsSync(licensePublicKeyPath)) {
    throw new Error(
      'backend/config/license_public_key.pem is missing. Refusing to build a package without offline license verification.',
    )
  }
  if (!fs.existsSync(repositoryIntranetConfigPath)) {
    throw new Error('缺少 backend/config/repository_download.intranet.json，无法构建内网版后端。')
  }
  const pythonBin = resolvePython()
  if (isWindows && !run(pythonBin, ['-m', 'tools.generate_burner_scripts', '--check'])) {
    throw new Error('随包烧录脚本与系统脚本定义不一致。')
  }
  ensurePyInstaller(pythonBin)
  for (const [name, sha256] of Object.entries(pyocdPacks)) ensurePyocdPack(name, sha256)

  fs.mkdirSync(buildRoot, { recursive: true })
  fs.mkdirSync(distRoot, { recursive: true })

  const existingBinaryPath = path.join(distRoot, execName)
  if (fs.existsSync(existingBinaryPath)) {
    fs.rmSync(existingBinaryPath, { force: true })
  }

  const addDataSeparator = isWindows ? ';' : ':'
  const backendDataDirs = process.env.PCIDS_WIN7_WEB_BUILD === '1'
    ? ['config']
    : ['assets', 'config', 'scripts']
  const projectIssuerData = fs.existsSync(projectIssuerPublicKey)
    ? ['--add-data', `${projectIssuerPublicKey}${addDataSeparator}${path.join('backend', 'config', 'project-issuer')}`]
    : []
  const pyinstallerArgs = [
    '-m',
    'PyInstaller',
    '--noconfirm',
    '--clean',
    '--onefile',
    '--name',
    'pcids_backend',
    '--distpath',
    distRoot,
    '--workpath',
    buildRoot,
    '--specpath',
    buildRoot,
    '--paths',
    projectRoot,
    '--collect-submodules',
    'backend',
    '--collect-submodules',
    'passlib.handlers',
    ...['flash_readback.py', 'pyocd_preflight.py'].flatMap((name) => [
      '--add-data',
      `${path.join(backendSourcePath, 'utils', name)}${addDataSeparator}backend/utils`,
    ]),
    '--exclude-module',
    'backend.tests',
    ...backendDataDirs.flatMap((name) => [
      '--add-data',
      `${path.join(backendSourcePath, name)}${addDataSeparator}${path.join('backend', name)}`,
    ]),
    ...projectIssuerData,
    backendEntryPath,
  ]
  if (process.env.PCIDS_WIN7_WEB_BUILD === '1') {
    pyinstallerArgs.splice(
      pyinstallerArgs.length - 1,
      0,
      '--exclude-module',
      'cryptography.hazmat.bindings._rust',
    )
  }

  console.log('>>> 打包 Python 后端（CodeArts 内网配置）...')
  if (!run(pythonBin, pyinstallerArgs)) {
    throw new Error('Python 后端打包失败')
  }

  if (isWindows) {
    const burnerScriptDirectory = path.join(distRoot, 'burner-scripts')
    fs.mkdirSync(burnerScriptDirectory, { recursive: true })
    fs.cpSync(
      path.join(backendSourcePath, 'utils', 'burner_scripts'),
      path.join(burnerScriptDirectory, 'burner_scripts'),
      { recursive: true },
    )
    fs.copyFileSync(
      path.join(projectRoot, 'tools', 'burners', 'AL321', 'run-program-flash-stream.ps1'),
      path.join(burnerScriptDirectory, 'burner_scripts', 'run-program-flash-stream.ps1'),
    )
    for (const name of ['pwlink_v2_arm_mcu_flash.bat', 'pyocd_preflight.py', 'flash_readback.py']) {
      fs.copyFileSync(path.join(backendSourcePath, 'utils', name), path.join(burnerScriptDirectory, name))
    }
  }

  console.log(`>>> 后端打包完成: backend/dist/${execName}`)
}

main()
