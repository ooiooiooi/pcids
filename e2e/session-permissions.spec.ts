import { expect, test, type Page } from '@playwright/test'
import { apiJson, loginAsAdmin, newApi } from './helpers'

async function signIn(page: Page, account: string, password = 'test-password') {
  await page.getByPlaceholder('请输入账号').fill(account)
  await page.getByPlaceholder('请输入密码').fill(password)
  await page.locator('button[type=submit]').click()
}

test('accounts can use their granted pages with an older backend', async ({ page }) => {
  const dashboardAccounts: string[] = []
  const legacyReads: string[] = []
  await page.route('**/api/**', async (route) => {
    const request = route.request()
    const path = new URL(request.url()).pathname
    const account = request.headers().authorization?.split(' ').at(-1)
    let data: unknown = []
    if (path === '/api/auth/login') {
      const username = new URLSearchParams(request.postData() || '').get('username')
      return route.fulfill({ json: { access_token: username, token_type: 'bearer' } })
    }
    if (path === '/api/license/status') data = { valid: true }
    if (path === '/api/auth/me') data = { id: 1, username: account }
    if (path === '/api/permissions/session') {
      return route.fulfill({ status: 404, json: { detail: 'Not Found' } })
    }
    if (path === '/api/permissions/my') {
      legacyReads.push(`${account}:permissions`)
      data = account === 'admin' ? ['all'] : account === 'operator' ? ['repository:view'] : []
    }
    if (path === '/api/permissions/menus') {
      legacyReads.push(`${account}:menus`)
      const repository = { name: '制品仓库', path: '/repository', children: [] }
      data = account === 'admin'
        ? [{ name: '工作台', path: '/workbench', children: [] }, repository]
        : account === 'operator' ? [repository] : []
    }
    if (path === '/api/dashboard/stats') dashboardAccounts.push(account || '')
    await route.fulfill({ json: { code: 0, data } })
  })

  await page.goto('/#/login')
  await signIn(page, 'admin')
  await expect(page.getByRole('menuitem', { name: '工作台' })).toBeVisible()
  await expect.poll(() => dashboardAccounts).toContain('admin')

  await page.goto('/#/login')
  await signIn(page, 'operator')
  await expect(page.getByRole('heading', { name: '制品仓库' })).toBeVisible()
  await expect(page.getByRole('menuitem', { name: '工作台' })).toHaveCount(0)

  await page.goto('/#/login')
  await signIn(page, 'restricted')
  await expect(page.getByText('当前没有可访问的页面')).toBeVisible()
  expect(legacyReads).toEqual(expect.arrayContaining(
    ['admin', 'operator', 'restricted'].flatMap((account) => [`${account}:permissions`, `${account}:menus`]),
  ))
  expect(dashboardAccounts.every((account) => account === 'admin')).toBe(true)
})

test('login retries access and late responses cannot restore a previous account grant', async ({ page }) => {
  let failFirstRead = true
  let granted = true
  let holdOldResponse: (() => void) | null = null
  let deferOldResponse = false
  await page.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname
    const account = route.request().headers().authorization?.split(' ').at(-1)
    let data: unknown = []
    if (path === '/api/auth/login') {
      const account = new URLSearchParams(route.request().postData() || '').get('username')
      return route.fulfill({ json: { access_token: account, token_type: 'bearer' } })
    }
    if (path === '/api/license/status') data = { valid: true }
    if (path === '/api/auth/me') data = { id: account === 'first' ? 1 : 2, username: account }
    if (path === '/api/permissions/session') {
      if (failFirstRead) {
        failFirstRead = false
        return route.fulfill({ status: 503, json: { detail: 'temporary access error' } })
      }
      data = { permissions: ['repository:view', ...(account === 'first' && granted ? ['repository:add'] : [])], menus: [] }
      if (account === 'first' && deferOldResponse) {
        await new Promise<void>((resolve) => { holdOldResponse = resolve })
      }
    }
    await route.fulfill({ json: { code: 0, data } })
  })

  await page.goto('/#/login')
  await signIn(page, 'first')
  await expect(page.getByText('暂时无法读取账号权限，正在重试')).toBeVisible()
  const more = page.getByRole('button', { name: '更多项目操作' })
  await expect(more).toBeVisible()

  const refresh = () => page.evaluate(() => window.dispatchEvent(new Event('online')))
  granted = false
  await refresh()
  await expect(more).toHaveCount(0)

  granted = true
  deferOldResponse = true
  await refresh()
  await expect.poll(() => Boolean(holdOldResponse)).toBe(true)
  await page.evaluate(() => { window.location.hash = '#/login' })
  await signIn(page, 'second')
  await expect(page.getByRole('heading', { name: '制品仓库' })).toBeVisible()
  const lateResponse = page.waitForResponse((response) => response.url().endsWith('/permissions/session')
    && response.request().headers().authorization === 'Bearer first')
  holdOldResponse?.()
  await lateResponse
  await expect(more).toHaveCount(0)
  await page.reload()
  await expect(page.getByRole('heading', { name: '制品仓库' })).toBeVisible()
  await expect(more).toHaveCount(0)
})

test('real role changes are visible on login, focus, and reload', async ({ page }) => {
  const origin = process.env.PCIDS_E2E_BACKEND_URL
  test.skip(!origin, 'Requires an explicitly configured, isolated test backend')
  const dashboardRequests: string[] = []
  page.on('request', (request) => {
    if (new URL(request.url()).pathname === '/api/dashboard/stats') dashboardRequests.push(request.url())
  })
  const api = await newApi()
  try {
    const health = await api.get('/health')
    expect((await health.json()).license.state).toBe('disabled')
    const admin = await loginAsAdmin(api)
    const { data: permissions } = await apiJson<{ data: { id: number; code: string }[] }>(api, 'GET', '/api/permissions/permissions', admin)
    const view = permissions.find((entry) => entry.code === 'repository:view')!.id
    const add = permissions.find((entry) => entry.code === 'repository:add')!.id
    const suffix = Date.now().toString(36)
    const account = `permissions${suffix}`
    const password = 'Trial-password-42!'
    const { data: role } = await apiJson<{ data: { id: number } }>(api, 'POST', '/api/roles', admin,
      { name: `权限回归${suffix}`, data_scope: 'self', status: 1, permission_ids: [view] })
    const setGrant = (granted: boolean) => apiJson(api, 'PUT', `/api/roles/${role.id}`, admin,
      { permission_ids: granted ? [view, add] : [view] })
    const loginUrl = `/?backendOrigin=${encodeURIComponent(origin!)}#/login`
    let userId: number | undefined
    try {
      const { data: user } = await apiJson<{ data: { id: number } }>(api, 'POST', '/api/users', admin,
        { username: account, display_name: `验收${suffix}`, password, role_id: role.id, status: 1 })
      userId = user.id
      await setGrant(true)
      await page.goto(loginUrl)
      await signIn(page, account, password)
      const more = page.getByRole('button', { name: '更多项目操作' })
      await expect(more).toBeVisible()
      await setGrant(false)
      await page.evaluate(() => window.dispatchEvent(new Event('focus')))
      await expect(more).toHaveCount(0)
      await setGrant(true)
      await page.reload()
      await expect(more).toBeVisible()
      await setGrant(false)
      await page.goto(loginUrl)
      await signIn(page, account, password)
      await expect(page.getByRole('heading', { name: '制品仓库' })).toBeVisible()
      await expect(more).toHaveCount(0)
      expect(dashboardRequests).toEqual([])
    } finally {
      if (userId) await apiJson(api, 'DELETE', `/api/users/${userId}`, admin)
      await apiJson(api, 'DELETE', `/api/roles/${role.id}`, admin)
    }
  } finally {
    await api.dispose()
  }
})
