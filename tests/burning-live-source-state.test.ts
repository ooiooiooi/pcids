import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import test from 'node:test'

const source = fs.readFileSync(
  path.resolve(process.cwd(), 'src/pages/Burning/index.tsx'),
  'utf8',
)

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
