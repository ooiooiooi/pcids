import { expect, test } from '@playwright/test'

test('loading the default board does not repeat a CAN scan or its warning', async ({ page }) => {
  const canWarning = '未检测到可用支持经典CAN的适配器，请检查 USB-CAN、COM口、驱动或接线后重试'
  const canFdWarning = '未检测到可用 CAN FD 适配器，请检查 USB-CAN FD 设备、驱动或系统接口后重试'
  let loadProducts!: () => void
  const productsReady = new Promise<void>((resolve) => { loadProducts = resolve })
  const scannedProtocols: string[] = []

  await page.addInitScript(() => localStorage.setItem('token', 'protocol-scan-test'))
  await page.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname
    let data: unknown = []
    switch (path) {
      case '/api/license/status': data = { valid: true }; break
      case '/api/auth/me': data = { id: 1, username: 'admin' }; break
      case '/api/permissions/session': data = { permissions: ['all'], menus: [] }; break
      case '/api/products':
        await productsReady
        data = [{ id: 1, name: 'STM32 测试板' }]
        break
      case '/api/protocol-tests/channel/scan': {
        const { protocol } = route.request().postDataJSON()
        scannedProtocols.push(protocol)
        return route.fulfill({ status: 404, json: { detail: protocol === 'can' ? canWarning : canFdWarning } })
      }
    }
    await route.fulfill({ json: { code: 0, data } })
  })

  await page.goto('/#/protocol')
  await expect(page.getByText(canWarning, { exact: true })).toHaveCount(1)
  loadProducts()
  await expect(page.getByText('STM32 测试板', { exact: true })).toBeVisible()

  await page.getByText('CAN FD协议', { exact: true }).click()
  await expect(page.getByText(canFdWarning, { exact: true })).toHaveCount(1)
  expect(scannedProtocols).toEqual(['can', 'canfd'])
})
