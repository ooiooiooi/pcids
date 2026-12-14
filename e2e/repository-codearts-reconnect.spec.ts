import { expect, test } from '@playwright/test'

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => {
    localStorage.setItem('token', 'repository-test')
    localStorage.setItem('pcids.repository.currentProject', JSON.stringify({ projectKey: 'proj_test', projectName: '回归项目' }))
  })
})

const appData = (path: string, permissions: string[]) => {
  if (path === '/api/auth/me') return { id: 20, username: 'operator' }
  if (path === '/api/license/status') return { valid: true }
  if (path === '/api/permissions/session') return { permissions, menus: [] }
  return []
}

test('CodeArts status recovers after network events and failed syncs', async ({ page }) => {
  const networkError = '当前网络无法到达 CodeArts IAM 服务，请确认已连接内网后重试'
  let reachable = true
  let statusChecks = 0
  let configRequests = 0
  let syncRequests = 0
  await page.clock.install()
  await page.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname
    let data: unknown = appData(path, ['repository:view', 'repository:sync'])
    if (path === '/api/repositories/tree') {
      data = [{ key: 'proj_test', title: '回归项目', node_type: 'project', project_id: 'test', children: [] }]
    } else if (path === '/api/repositories/projects/proj_test/permissions') {
      data = { _current_role: 'member' }
    } else if (path === '/api/repositories/codearts/config') {
      configRequests += 1
    } else if (path === '/api/repositories/codearts/status') {
      statusChecks += 1
      data = { connected: reachable, detail: reachable ? '' : networkError }
    } else if (path === '/api/repositories/codearts/sync') {
      syncRequests += 1
      return route.fulfill({ status: 502, json: { detail: networkError } })
    }
    await route.fulfill({ json: { code: 0, data } })
  })

  await page.goto('/#/repository')
  const connected = page.getByText('CodeArts已连接', { exact: true })
  const offline = page.getByText('CodeArts未连接', { exact: true })
  await expect(connected).toBeVisible()
  const initialConfigRequests = configRequests

  reachable = false
  await page.getByRole('button', { name: /同步CodeArts/ }).click()
  await expect(page.getByRole('alert')).toContainText(networkError)
  await expect(offline).toBeVisible()
  await expect(page.getByRole('button', { name: /同步CodeArts/ })).toBeEnabled()
  await expect(page.getByRole('heading', { name: '制品仓库' })).toBeVisible()

  reachable = true
  await page.clock.runFor(10_100)
  await expect(connected).toBeVisible()
  expect(configRequests).toBe(initialConfigRequests)
  expect(syncRequests).toBe(1)

  await page.evaluate(() => {
    Object.defineProperty(navigator, 'onLine', { configurable: true, value: false })
    window.dispatchEvent(new Event('offline'))
  })
  await expect(offline).toHaveAttribute('title', '当前网络已断开，恢复后会自动检测 CodeArts')
  const offlineChecks = statusChecks
  await page.clock.runFor(10_100)
  expect(statusChecks).toBe(offlineChecks)

  await page.evaluate(() => {
    Object.defineProperty(navigator, 'onLine', { configurable: true, value: true })
    window.dispatchEvent(new Event('online'))
  })
  await expect(connected).toBeVisible()
  expect(statusChecks).toBe(offlineChecks + 1)
})

test('an operator sees granted projects, and project creation follows its role permission', async ({ page }) => {
  let projectGranted = false
  let creationGranted = false
  let syncGranted = false
  await page.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname
    let data: unknown = appData(path, ['repository:view', ...(creationGranted ? ['repository:add'] : []), ...(syncGranted ? ['repository:sync'] : [])])
    if (path === '/api/repositories/tree') {
      data = projectGranted ? [{ key: 'proj_test', title: '授权项目', node_type: 'project', project_id: 'test', children: [] }] : []
    } else if (path === '/api/repositories/projects/proj_test/permissions') {
      data = { _current_role: 'member' }
    }
    await route.fulfill({ json: { code: 0, data } })
  })

  await page.goto('/#/repository')
  await expect(page.getByRole('heading', { name: '制品仓库' })).toBeVisible()
  const sync = page.getByRole('button', { name: /同步CodeArts/ })
  await expect(sync).toHaveCount(0)
  await expect(page.getByText('CodeArts未连接', { exact: true })).toHaveCount(0)

  projectGranted = true
  creationGranted = true
  await page.evaluate(() => window.dispatchEvent(new Event('focus')))
  await expect(page.getByRole('tree').getByText('授权项目')).toBeVisible()
  await expect(sync).toHaveCount(0)
  syncGranted = true
  await page.evaluate(() => window.dispatchEvent(new Event('focus')))
  await expect(sync).toBeVisible()
  syncGranted = false
  await page.evaluate(() => window.dispatchEvent(new Event('focus')))
  await expect(sync).toHaveCount(0)
  await page.getByRole('button', { name: '更多项目操作' }).click()
  await page.getByText('新增项目', { exact: true }).click()
  await expect(page.getByRole('dialog').getByText('新建项目', { exact: true })).toBeVisible()
})

test('a visible project shows connection status for a read-only user outside its member list', async ({ page }) => {
  let configRequests = 0
  await page.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname
    let data: unknown = appData(path, ['repository:view'])
    if (path === '/api/repositories/tree') {
      data = [{ key: 'proj_test', title: '可查看项目', node_type: 'project', project_id: 'test', children: [] }]
    }
    if (path === '/api/repositories/projects/proj_test/permissions') data = { _current_role: null }
    if (path === '/api/repositories/codearts/status') data = { connected: true }
    if (path === '/api/repositories/codearts/config') configRequests += 1
    await route.fulfill({ json: { code: 0, data } })
  })
  await page.goto('/#/repository')
  await expect(page.getByText('CodeArts已连接', { exact: true })).toBeVisible()
  await expect(page.getByRole('button', { name: /同步CodeArts/ })).toHaveCount(0)
  expect(configRequests).toBe(0)
})

test('project actions are controlled only by project group permissions', async ({ page }) => {
  let roleGrant = false
  let groupGrant = false
  let group = 'member'
  let check = 0
  await page.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname
    let data: unknown = appData(path, ['repository:view', ...(roleGrant ? ['repository:delete', 'repository:download', 'repository:perm_change'] : [])])
    if (path === '/api/repositories/tree') {
      data = [{ key: 'proj_test', title: '回归项目', project_id: 'test', node_type: 'project', children: [{
        id: 42, key: 'file-42', title: '回归制品.hex', repo_id: 42, project_id: 'test',
        node_type: 'file', isLeaf: true, local_exists: true, local_path: 'C:/test/firmware.hex',
      }] }]
    }
    if (path === '/api/repositories/projects/proj_test/permissions') {
      check++
      data = { _current_role: group, _effective_permissions: {
        invite_user: groupGrant, delete_user: groupGrant, delete_project: groupGrant,
        mark_flash_file: groupGrant, download_file: groupGrant, delete_file: groupGrant,
      } }
    }
    if (path === '/api/repositories/projects/proj_test/members') {
      data = [{ id: 1, user_id: 21, username: 'target', role: 'member' },
        { id: 2, user_id: 1, username: 'admin', role: 'admin' }]
    }
    await route.fulfill({ json: { code: 0, data } })
  })
  const refresh = async () => {
    const previous = check
    await page.evaluate(() => window.dispatchEvent(new Event('focus')))
    await expect.poll(() => check).toBeGreaterThan(previous)
  }
  const artifact = page.getByRole('tree').getByText('回归制品.hex', { exact: true })
  const artifactDelete = page.getByRole('main').getByRole('button', { name: /^删\s*除 down$/ })
  const more = page.getByRole('button', { name: '更多项目操作' })
  await page.goto('/#/repository')
  await artifact.click()
  await expect(artifactDelete).toHaveCount(0)
  await expect(more).toHaveCount(0)

  // 账号角色已授权，但项目组未授权时仍不展示项目操作
  roleGrant = true
  await refresh()
  await expect(artifactDelete).toHaveCount(0)
  await expect(more).toHaveCount(0)
  await expect(page.getByText(/当前项目成员组未授权：/)).toHaveCount(0)

  groupGrant = true
  await refresh()
  await expect(artifactDelete).toBeVisible()
  await more.click()
  await expect(page.getByText('删除当前项目', { exact: true })).toBeVisible()
  await page.getByText('项目成员及权限', { exact: true }).click()
  const dialog = page.getByRole('dialog', { name: '项目成员及权限' })
  await expect(dialog.getByRole('row', { name: /target/ }).getByRole('button', { name: '删除' })).toBeVisible()
  await expect(dialog.getByRole('row', { name: /admin/ }).getByRole('button', { name: '删除' })).toHaveCount(0)

  // 去掉账号角色授权也不影响项目操作：只由项目组权限控制
  roleGrant = false
  await refresh()
  await expect(dialog.getByRole('row', { name: /target/ }).getByRole('button', { name: '删除' })).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(artifactDelete).toBeVisible()

  group = ''
  await refresh()
  await expect(artifact).toBeVisible()
  await expect(artifactDelete).toHaveCount(0)
  await expect(more).toHaveCount(0)
  await expect(page.getByText(/你不是当前项目的成员/)).toBeVisible()
})

test('header uses the display name and a member sees only its granted artifact actions', async ({ page }) => {
  await page.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname
    let data: unknown = appData(path, ['all'])
    if (path === '/api/auth/me') data = { id: 1, username: 'admin', display_name: '项目值班人员' }
    if (path === '/api/repositories/tree') {
      data = [{ key: 'proj_test', title: '回归项目', project_id: 'test', node_type: 'project', children: [{
        key: 'file-42', title: '回归制品.hex', repo_id: 42, project_id: 'test', node_type: 'file', isLeaf: true,
        local_exists: true, local_path: 'C:/test/firmware.hex', remote_downloadable: true,
        download_uri: 'https://example.invalid/firmware.hex',
      }] }]
    }
    if (path === '/api/repositories/projects/proj_test/permissions') {
      data = { _current_role: 'member', _can_manage_permissions: true,
        _effective_permissions: { download_file: true, delete_file: false, delete_project: false } }
    }
    if (path === '/api/repositories/codearts/status') data = { connected: false }
    await route.fulfill({ json: { code: 0, data } })
  })

  await page.goto('/#/repository')
  await expect(page.getByTitle('项目值班人员', { exact: true })).toHaveText('人员')
  await page.getByRole('tree').getByText('回归制品.hex', { exact: true }).click()
  await expect(page.getByText('CodeArts未连接', { exact: true })).toBeVisible()
  await expect(page.getByRole('main').getByRole('button', { name: /^下\s*载 down$/ })).toBeVisible()
  await expect(page.getByRole('main').getByRole('button', { name: /^删\s*除 down$/ })).toHaveCount(0)
})

test('switching groups while the permission request is pending saves the selected group', async ({ page }) => {
  let holdEditorRequest = false
  let releaseEditorRequest = () => {}
  let pendingEditorRequest = false
  let saved: Record<string, unknown> | undefined
  const administrator = { download_file: true, delete_file: true, delete_project: true }
  const member = { download_file: false, delete_file: false, delete_project: false }
  await page.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname
    let data: unknown = appData(path, ['all'])
    if (path === '/api/repositories/tree') {
      data = [{ key: 'proj_test', title: '回归项目', project_id: 'test', node_type: 'project', children: [] }]
    }
    if (path === '/api/repositories/projects/proj_test/permissions') {
      if (route.request().method() === 'PUT') saved = route.request().postDataJSON()
      else if (holdEditorRequest && !pendingEditorRequest) {
        pendingEditorRequest = true
        await new Promise<void>((resolve) => { releaseEditorRequest = resolve })
      }
      data = { _current_role: 'admin', _can_manage_permissions: true, _effective_permissions: administrator,
        admin: administrator, member: saved ? { ...member, delete_file: true } : member }
    }
    await route.fulfill({ json: { code: 0, data } })
  })

  await page.goto('/#/repository')
  const more = page.getByRole('button', { name: '更多项目操作' })
  await more.click()
  const membersAction = page.getByText('项目成员及权限', { exact: true })
  await expect(membersAction).toBeVisible()
  holdEditorRequest = true
  await membersAction.click()
  const dialog = page.getByRole('dialog', { name: '项目成员及权限' })
  await dialog.getByRole('tab', { name: '权限设置' }).click()
  await expect.poll(() => pendingEditorRequest).toBe(true)
  await dialog.getByRole('button', { name: /成员（/ }).click()
  releaseEditorRequest()
  const deleteFile = dialog.getByRole('checkbox', { name: '删除文件', exact: true })
  await expect(deleteFile).toBeEnabled()
  await expect(deleteFile).not.toBeChecked()
  await expect(dialog.getByRole('checkbox', { name: '下载文件', exact: true })).not.toBeChecked()
  await deleteFile.check()
  await dialog.getByRole('button', { name: /^保\s*存$/ }).click()
  await expect.poll(() => saved).toMatchObject({ group: 'member', delete_file: true, download_file: false, delete_project: false })
})
