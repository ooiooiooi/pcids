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

test('CAN FD sends short input, shows a short success message and keeps invalid input in the form', async ({ page }) => {
  const adapterKey = 'fixture:canfd'
  const config = {
    adapter_key: adapterKey,
    adapter_options: [{ label: 'CAN FD 测试适配器', value: adapterKey }],
    physical_channel: 'CAN0',
    physical_channel_options: ['CAN0'],
    data_length: 8,
  }
  const sent: Array<{ data: string; config: { data_length: number } }> = []
  await page.addInitScript(() => localStorage.setItem('token', 'protocol-send-test'))
  await page.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname
    let data: unknown = []
    switch (path) {
      case '/api/license/status': data = { valid: true }; break
      case '/api/auth/me': data = { id: 1, username: 'admin' }; break
      case '/api/permissions/session': data = { permissions: ['all'], menus: [] }; break
      case '/api/products': data = [{ id: 1, name: 'STM32 测试板' }]; break
      case '/api/protocol-tests/channel/scan':
        data = { protocol: route.request().postDataJSON().protocol, config }
        break
      case '/api/protocol-tests/channel/connect':
        data = { id: 1, protocol: 'canfd', status: 1, config }
        break
      case '/api/protocol-tests/1/logs':
        return route.fulfill({ json: { code: 0, data: [], status: 1, tx: sent.length, rx: 0 } })
      case '/api/protocol-tests/1/send':
        sent.push(route.request().postDataJSON())
        return route.fulfill({ json: { code: 0, message: 'CAN FD 帧发送成功，未配置接收验证条件，按发送成功判定本次验证通过' } })
    }
    return route.fulfill({ json: { code: 0, data } })
  })

  await page.goto('/#/protocol')
  await page.getByText('CAN FD协议', { exact: true }).click()
  await expect(page.getByText('CAN FD 测试适配器', { exact: true })).toBeVisible()
  await page.getByRole('button', { name: /连接通道$/ }).click()
  await expect(page.getByRole('button', { name: /断开通道$/ })).toBeVisible()
  await page.locator('input[name="frame_id"]').fill('0x123')
  const payload = page.locator('textarea[name="data"]')
  const send = page.getByRole('button', { name: /发\s*送$/ })
  await payload.fill('A 02')
  await send.click()
  await expect(page.getByText('发送成功', { exact: true })).toBeVisible()
  await expect(page.getByText(/按发送成功判定/)).toHaveCount(0)
  expect(sent).toHaveLength(1)
  expect(sent[0]).toMatchObject({ data: 'A 02', config: { data_length: 8 } })

  await payload.fill('01 02 03 04 05 06 07 08 09')
  await send.click()
  await expect(page.getByText('输入数据长度不能超过配置的数据长度（输入 9 字节，配置 8 字节）')).toBeVisible()
  expect(sent).toHaveLength(1)
})
