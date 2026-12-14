import { expect, test } from '@playwright/test'

test('storage injection submits the target utilization as a compact percentage field', async ({ page }) => {
  const config = { target_ip: '192.0.2.10', auth_type: 'password', login_password: '******', size: '50%' }
  const scenario = { id: 11, type: 'storage_full', target: config.target_ip, config: JSON.stringify(config) }
  let submitted: { size: number } | undefined
  await page.addInitScript(() => localStorage.setItem('token', 'storage-target-test'))
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname
    let data: unknown = []
    if (path === '/api/license/status') data = { valid: true }
    if (path === '/api/auth/me') data = { id: 1, username: 'admin' }
    if (path === '/api/permissions/session') data = { permissions: ['all'], menus: [] }
    if (path === '/api/injections') data = [scenario]
    if (path === '/api/injections/11' && route.request().method() === 'PUT') {
      submitted = JSON.parse(route.request().postDataJSON().config)
    }
    if (path === '/api/injections/11/execute') data = { run_id: 23 }
    if (path === '/api/injections/runs/23') {
      data = { ...scenario, id: 23, exec_status: 2, config: JSON.stringify(submitted) }
    }
    await route.fulfill({ json: { code: 0, data } })
  })

  await page.goto('/#/injection')
  const card = page.locator('.ant-card').filter({ hasText: '存储不足' })
  await expect(card).toContainText('目标占用率')
  await card.getByRole('button', { name: /执\s*行$/ }).click()
  const dialog = page.getByRole('dialog', { name: '存储不足' })
  await expect(dialog.getByText('目标占用率', { exact: true })).toBeVisible()
  await expect(dialog.getByRole('radio', { name: '50%' })).toBeChecked()
  await dialog.getByText('自定义', { exact: true }).click()
  const input = dialog.getByRole('spinbutton', { name: '自定义目标占用率' })
  await expect(input).toBeVisible()
  expect((await input.boundingBox())!.width).toBeLessThanOrEqual(120)
  const execute = dialog.getByRole('button', { name: /^执\s*行$/ })
  await expect(execute).toBeDisabled()
  await input.fill('63')
  await execute.click()
  await expect(dialog).toBeHidden()
  expect(submitted?.size).toBe(63)
  await expect(page.getByText('63%', { exact: true })).toBeVisible()
})
