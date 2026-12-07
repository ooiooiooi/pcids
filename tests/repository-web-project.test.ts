import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import test from 'node:test'

const source = fs.readFileSync(
  path.resolve(process.cwd(), 'src/pages/Repository/index.tsx'),
  'utf8',
)
const apiSource = fs.readFileSync(
  path.resolve(process.cwd(), 'src/services/api.ts'),
  'utf8',
)

test('Web 页面库保留独立项目模式并支持修改项目', () => {
  assert.match(source, /private_source \|\| n\.repo_detail\?\.private_source/)
  assert.match(source, /key: 'edit-project', label: '修改当前项目'/)
  assert.match(source, /projectConfigIntent === 'edit' \? '修改项目' : '新建项目'/)
  assert.match(source, /configurationMode === 'web'\s*\?\s*\{\}\s*:\s*\{ project_name:/)
  assert.match(source, /configurationMode !== 'web'\s*\?\s*\(/)
  assert.doesNotMatch(source, /无需填写；保存后会从制品仓库页面同步/)
  assert.match(source, /syncResult\?\.data\?\.project_name/)
  assert.doesNotMatch(source, /false && configurationMode === 'web'/)
  assert.match(source, /autoComplete="one-time-code"/)
  assert.doesNotMatch(source, /devops_url/)
  assert.doesNotMatch(source, /DevOps 域名/)
  assert.doesNotMatch(source, /VITE_CODEARTS_PRIVATE_TEST_PASSWORD/)
  assert.doesNotMatch(source, /cwgy-57373/)
})

test('Web 页面库展示详情版本和时间，并在下载失败时给出轻提示', () => {
  assert.match(source, /label: '发布版本'/)
  assert.match(source, /fileDetail\.versionName/)
  assert.match(source, /fileDetail\.created_time/)
  assert.match(source, /fileDetail\.modified_time/)
  assert.match(source, /finishDownload\('error', String\(errorText\)\)/)
})

test('CodeArts 项目同步完成后触发数据仓库同步', () => {
  assert.match(source, /triggerCodeartsAutoSync/)
  assert.match(source, /trigger_source: 'codearts_project_sync'/)
  assert.match(source, /await triggerRepositoryDataSync\(projectKey\)/)
})

test('repository page only exposes release projects and hides repository mode labels', () => {
  assert.match(source, /const repositoryMode: CodeartsRepositoryMode = 'release'/)
  assert.match(source, /if \(n\.repository_mode === 'private'\) continue/)
  assert.doesNotMatch(source, /<Segmented/)
  assert.doesNotMatch(source, /label: '(发布库|私有库|Web 页面库)'/)
  assert.doesNotMatch(source, /setRepositoryMode/)
  assert.match(source, /if \(!key\) return \[\]/)
  assert.match(source, /projects\.find\(\(project\) => project\.repositoryMode === repositoryMode\)/)
  assert.match(source, /currentProject\.repositoryMode === repositoryMode/)
  assert.match(source, /initialProjectContextRef\.current = \{ projectKey: '', projectName: '' \}/)
  assert.match(source, /setRepositoryProjectContext\(\{ projectKey: '', projectName: '' \}\)/)
})

test('new project follows the currently selected repository mode', () => {
  assert.match(source, /const configurationMode: CodeartsRepositoryMode = configurationModeOverride \|\| repositoryMode/)
  assert.match(source, /repository_mode: configurationMode === 'web' \? 'private' : configurationMode/)
  assert.match(source, /configurationMode === 'web'\s*\?\s*\{ private_source: 'web' \}/)
  assert.match(source, /configurationMode === 'private'\s*\?\s*\{ private_source: 'api', private_repo_id: repoIds\[0\] \|\| '' \}/)
  assert.match(source, /:\s*\{ private_source: null, repo_ids: repoIds \}/)
})

test('failed first sync rolls back the newly-created project', () => {
  assert.match(source, /let createdProjectId = ''/)
  assert.match(source, /configResult\?\.data\?\.created/)
  assert.match(source, /await repositoryApi\.rollbackNewCodeartsProject\(createdProjectId\)/)
})

test('CodeArts project sync allows the backend Web session to run for 31 minutes', () => {
  assert.match(
    apiSource,
    /syncCodeartsProject:[\s\S]*?\/repositories\/codearts\/sync[\s\S]*?timeout:\s*31 \* 60 \* 1000/,
  )
})

test('an unknown initial sync result preserves the newly-created project configuration', () => {
  assert.match(source, /function isCodeartsSyncOutcomeUnknown\(error: any\)/)
  assert.match(source, /return timedOut \|\| !error\?\.response/)
  assert.match(source, /if \(createdProjectId && !syncOutcomeUnknown\)/)
  assert.match(source, /已保留项目配置，请稍后刷新仓库确认同步结果/)
})
