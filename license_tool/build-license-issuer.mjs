import { spawnSync } from 'node:child_process'
import fs from 'node:fs'
import path from 'node:path'
import process from 'node:process'
import { fileURLToPath } from 'node:url'

const toolDir = path.dirname(fileURLToPath(import.meta.url))
const root = path.dirname(toolDir)
const isWindows = process.platform === 'win32'
const venvPython = isWindows
  ? path.join(root, '.venv', 'Scripts', 'python.exe')
  : path.join(root, '.venv', 'bin', 'python')
const python = process.env.PCIDS_PYTHON_BIN || (fs.existsSync(venvPython) ? venvPython : (isWindows ? 'python' : 'python3'))
const output = path.join(toolDir, 'dist')
const work = path.join(toolDir, 'build', 'python')
const projectIssuerDir = path.join(toolDir, 'local')

if (spawnSync(python, ['-c', 'import PyInstaller'], { stdio: 'ignore' }).status !== 0) {
  const install = spawnSync(python, ['-m', 'pip', 'install', 'pyinstaller'], { cwd: root, stdio: 'inherit' })
  if (install.status !== 0) process.exit(install.status || 1)
}

fs.mkdirSync(output, { recursive: true })
const result = spawnSync(
  python,
  [
    '-m', 'PyInstaller',
    '--noconfirm',
    '--clean',
    '--onefile',
    '--windowed',
    '--name', 'PCIDS-License-Issuer',
    '--distpath', output,
    '--workpath', work,
    '--specpath', work,
    '--paths', root,
    path.join(toolDir, 'license_issuer.py'),
  ],
  { cwd: root, stdio: 'inherit' },
)
if (result.status === 0 && isWindows && fs.existsSync(path.join(projectIssuerDir, 'issuer_private_key.pem'))) {
  const executable = 'PCIDS-License-Issuer.exe'
  const source = path.join(output, executable)
  let destination = path.join(projectIssuerDir, executable)
  try {
    fs.copyFileSync(source, destination)
  } catch (error) {
    if (!['EBUSY', 'EPERM'].includes(error.code)) throw error
    destination = path.join(projectIssuerDir, `PCIDS-License-Issuer-${Date.now()}.exe`)
    fs.copyFileSync(source, destination, fs.constants.COPYFILE_EXCL)
  }
  console.log(`项目签发工具已生成: ${destination}`)
}
process.exit(result.status || 0)
