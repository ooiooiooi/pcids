import { expect, test } from '@playwright/test'

test('CodeArts status recovers after network events and failed syncs', async ({ page }) => {
  const networkError = '当前网络无法到达 CodeArts IAM 服务，请确认已连接内网后重试'
  let reachable = true
  let statusChecks = 0
  let configRequests = 0
  let syncRequests = 0
  await page.clock.install()
  await page.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname
    let data: unknown = {}
    if (path === '/api/repositories/tree') {
      data = [{ key: 'proj_test', title: '回归项目', node_type: 'project', project_id: 'test', children: [] }]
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

  await page.goto('/e2e/fixtures/burning-regression.html?repository')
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
