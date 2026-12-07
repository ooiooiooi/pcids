import { expect, test } from '@playwright/test'

test('desktop title bar switches between maximize and restore icons', async ({ page }) => {
  await page.addInitScript(() => {
    let maximized = false
    Object.defineProperty(window, 'electronAPI', { value: { windowControls: {
      minimize: () => {},
      toggleMaximize: async () => { maximized = !maximized; return maximized },
      isMaximized: async () => maximized,
      close: () => {},
      setMode: () => {},
    } } })
  })
  await page.route('**/api/license/status', (route) => route.fulfill({ json: { code: 0, data: { valid: true } } }))
  await page.goto('/#/login')
  const maximize = page.getByRole('button', { name: '最大化' })
  const restore = page.getByRole('button', { name: '向下还原' })
  await expect(maximize.locator('.desktop-window-controls__maximize-icon')).toHaveCSS('width', '10px')
  await maximize.click()
  await expect(restore.locator('.desktop-window-controls__maximize-icon')).toHaveCSS('width', '8px')
  await restore.click()
  await expect(maximize).toBeVisible()
})

test('sidebar navigation and the install wizard show loading until ready', async ({ page }) => {
  const project = { key: 'proj_test', title: '回归项目', node_type: 'project', project_id: 'test' }
  const artifact = {
    id: 42, name: '回归固件.hex', version: '1.0', project_key: project.key,
    download_uri: '/firmware', remote_downloadable: true,
  }
  await page.addInitScript((context) => {
    localStorage.setItem('token', 'navigation-test')
    localStorage.setItem('pcids.repository.currentProject', JSON.stringify(context))
  }, { projectKey: project.key, projectName: project.title })

  let loadRepository: (() => void) | undefined
  let loadBurning: (() => void) | undefined
  let locateArtifact: (() => void) | undefined
  await page.route(/\/src\/pages\/Repository\/index\.tsx(?:\?|$)/, async (route) => {
    await new Promise<void>((resolve) => { loadRepository = resolve })
    await route.continue()
  })
  await page.route(/\/src\/pages\/Burning\/index\.tsx(?:\?|$)/, async (route) => {
    await new Promise<void>((resolve) => { loadBurning = resolve })
    await route.continue()
  })
  await page.route('**/api/**', async (route) => {
    const url = new URL(route.request().url())
    let data: unknown = []
    switch (url.pathname) {
      case '/api/license/status': data = { valid: true, state: 'valid' }; break
      case '/api/auth/me': data = { id: 1, username: 'admin' }; break
      case '/api/permissions/session': data = { permissions: ['all'], menus: [] }; break
      case '/api/repositories/codearts/status': data = { connected: true }; break
      case '/api/repositories/projects/proj_test/permissions':
        data = { _current_role: 'admin', _effective_permissions: { download_file: true, mark_flash_file: true } }
        break
      case '/api/repositories/tree':
        data = [{ ...project, children: [{
          ...artifact, key: `file-${artifact.id}`, title: artifact.name, node_type: 'file', isLeaf: true,
          project_id: 'test', repo_id: artifact.id,
        }] }]
        break
      case '/api/repositories':
        if (url.searchParams.get('focus_id') === String(artifact.id)) {
          await new Promise<void>((resolve) => { locateArtifact = resolve })
        }
        return route.fulfill({ json: { code: 0, data: [artifact], page: 1, total: 1 } })
    }
    await route.fulfill({ json: { code: 0, data } })
  })

  await page.goto('/#/workbench')
  await page.getByRole('menuitem', { name: '制品仓库' }).click()
  const pageLoading = page.getByText('正在加载页面…', { exact: true })
  await expect(pageLoading).toBeVisible()
  await expect.poll(() => Boolean(loadRepository)).toBe(true)
  loadRepository?.()
  await page.locator('.repository-file-tree').getByText(artifact.name, { exact: true }).click()
  await expect(pageLoading).toBeHidden()

  await page.getByRole('button', { name: '在线安装' }).click()
  await expect(pageLoading).toBeVisible()
  await expect.poll(() => Boolean(loadBurning)).toBe(true)
  loadBurning?.()
  const locating = page.getByText('正在定位选中的制品…', { exact: true })
  await expect(locating).toBeVisible()
  await expect.poll(() => Boolean(locateArtifact)).toBe(true)
  locateArtifact?.()
  await expect(page.getByRole('row').filter({ hasText: artifact.name }).getByRole('radio')).toBeChecked()
  await expect(locating).toBeHidden()

  await page.goBack()
  await expect(page).toHaveURL(/#\/repository$/)
  await expect(page.locator('.repository-file-tree').getByText(artifact.name, { exact: true })).toBeVisible()
})
