import { expect, test } from '@playwright/test'

test('each SSH injection reveals its saved password only when requested', async ({ page }) => {
  test.setTimeout(30_000)
  const scenarios = [
    { id: 11, type: 'storage_full', title: '存储不足' },
    { id: 12, type: 'network_error', title: '网络中断' },
    { id: 13, type: 'permission_error', title: '权限缺失' },
  ]
  const revealed: number[] = []
  await page.addInitScript(() => localStorage.setItem('token', 'injection-password-test'))
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname
    let data: unknown = []
    if (path === '/api/license/status') data = { valid: true }
    if (path === '/api/auth/me') data = { id: 1, username: 'admin' }
    if (path === '/api/permissions/session') data = { permissions: ['all'], menus: [] }
    if (path === '/api/injections') data = scenarios.map(scenario => ({
      ...scenario,
      target: '192.0.2.10',
      config: JSON.stringify({ target_ip: '192.0.2.10', auth_type: 'password', login_password: '******', size: 80 }),
    }))
    const reveal = path.match(/^\/api\/injections\/(\d+)\/credentials\/reveal$/)
    if (reveal) {
      const id = Number(reveal[1])
      revealed.push(id)
      data = { login_password: `test-only-password-${id}` }
    }
    await route.fulfill({ json: { code: 0, data } })
  })

  await page.goto('/#/injection')
  await expect(page.getByText(/80%/)).toBeVisible()
  for (const scenario of scenarios) {
    const card = page.locator('.ant-card').filter({ has: page.getByText(scenario.title, { exact: true }) })
    await card.getByRole('button', { name: /执\s*行$/ }).click()
    const dialog = page.getByRole('dialog', { name: scenario.title })
    await expect(dialog.getByText('运行银河麒麟、统信等系统（或其他Linux系统）', { exact: false })).toBeVisible()
    const input = dialog.getByPlaceholder('已保存密码，可查看或输入新密码')
    await expect(input).toHaveValue('')
    await expect(input).toHaveAttribute('type', 'password')
    expect(revealed).not.toContain(scenario.id)

    const showPassword = dialog.getByRole('button', { name: '查看密码' })
    const hidePassword = dialog.getByRole('button', { name: '隐藏密码' })
    await expect(showPassword.locator('.anticon-eye-invisible')).toBeVisible()
    await showPassword.click()
    await expect(input).toHaveValue(`test-only-password-${scenario.id}`)
    await expect(input).toHaveAttribute('type', 'text')
    await expect(hidePassword.locator('.anticon-eye')).toBeVisible()
    await hidePassword.click()
    await expect(input).toHaveValue('')
    await expect(input).toHaveAttribute('type', 'password')
    await expect(showPassword.locator('.anticon-eye-invisible')).toBeVisible()
    await dialog.getByRole('button', { name: /^取\s*消$/ }).click()
  }
  expect(revealed).toEqual([11, 12, 13])
})

test('a transient monitoring failure is retried within the injection drawer', async ({ page }) => {
  const run = { id: 24, task_no: 'TEST-24', target: 'Test device', type: 'storage_full', exec_status: 1 }
  let attempts = 0
  await page.addInitScript(() => localStorage.setItem('token', 'injection-monitor-test'))
  await page.route('**/api/**', async route => {
    const url = new URL(route.request().url())
    let data: unknown = []
    if (url.pathname === '/api/license/status') data = { valid: true }
    if (url.pathname === '/api/auth/me') data = { id: 1, username: 'admin' }
    if (url.pathname === '/api/permissions/session') data = { permissions: ['all'], menus: [] }
    if (url.pathname === '/api/injections' && url.searchParams.get('type') === 'record') data = [run]
    if (url.pathname === `/api/injections/runs/${run.id}`) {
      if (++attempts === 1) return route.fulfill({ status: 503, json: { detail: 'PCIDS_BACKEND_PROXY_UNAVAILABLE' } })
      data = { ...run, exec_status: 2, result: '模拟监控已恢复' }
    }
    await route.fulfill({ json: { code: 0, data, total: Array.isArray(data) ? data.length : 0 } })
  })

  await page.goto('/#/injection')
  await page.getByRole('tab', { name: '执行记录' }).click()
  await page.getByRole('button', { name: '执行详情' }).click()
  await expect(page.getByText('监控暂时无法更新，正在重试')).toBeVisible()
  await expect(page.getByText('模拟监控已恢复')).toBeVisible()
  await expect(page.getByText('监控暂时无法更新，正在重试')).toBeHidden()
  await expect(page.getByText('本地服务不可用', { exact: true })).toBeHidden()
})
