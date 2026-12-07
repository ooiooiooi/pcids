import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import test from 'node:test'
import { localizeBurningFailure } from '../src/pages/Burning/failureMessage'

const source = fs.readFileSync(
  path.resolve(process.cwd(), 'src/pages/Burning/index.tsx'),
  'utf8',
)

test('historical debug faults suggest checking the selected board without assuming a mismatch', () => {
  const result = localizeBurningFailure('Memory transfer fault (SWD/JTAG communication failure (FAULT ACK)) @ 0x2001feb0-0x2001ffff [__main__]')
  assert.match(result, /核对所选产品/)
  assert.match(result, /0x2001feb0-0x2001ffff/)
  assert.doesNotMatch(result, /板卡型号不匹配/)
})

test('historical readback failures keep their Flash address', () => {
  assert.match(localizeBurningFailure('FAIL: Readback data mismatch at 0x8000000'), /Flash 地址 0x8000000 的读回内容与固件不一致/)
})

test('burning wizard does not persist mutable business selection state', () => {
  assert.doesNotMatch(source, /pcids-burning-wizard-last-selection/)
  assert.doesNotMatch(source, /readWizardLastSelection/)
  assert.doesNotMatch(source, /persistWizardLastSelection/)
  assert.doesNotMatch(source, /rememberedSelection/)
})

test('artifact source display and submission use current repository state', () => {
  assert.match(
    source,
    /const effectiveInstallSource = requestedInstallSource \|\| defaultInstallSource/,
  )
  assert.match(source, /install_source: currentInstallSource/)
  assert.match(source, /effectiveInstallSource === 'server'/)
  assert.match(source, /effectiveInstallSource === 'codearts'/)
  assert.match(source, /repositoryApi\.getList\(\{\s*catalog: 'burning',\s*project_key: projectKey,\s*page: artifactPage,\s*page_size: artifactPageSize,/)
  assert.match(source, /repositoryApi\.getById\(Number\(selectedRepository\.id\), 'burning'\)/)
  assert.match(source, /currentInstallSource === 'local' && !freshLocationState\.localExists/)
  assert.match(source, /currentInstallSource === 'server' && !freshLocationState\.serverExists/)
  assert.doesNotMatch(source, /explicitLocalExists \?\? Boolean\(localPath\)/)
  assert.match(source, /taskApi\.preflight\(submission\)/)
})
