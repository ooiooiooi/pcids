import { expect, test } from '@playwright/test'

for (const mode of ['delayed-options', 'legacy-options', 'denied-options'] as const) {
  test(`user edit shows the assigned role name with ${mode}`, async ({ page }) => {
    test.setTimeout(25_000)
    let legacyReads = 0
    let releaseOptions = () => {}
    const optionsReady = new Promise<void>((resolve) => { releaseOptions = resolve })
    const roles = [{ id: 2, name: '操作员' }, { id: 3, name: '访客' }]
    await page.addInitScript(() => localStorage.setItem('token', 'test-user-session'))
    await page.route('**/api/**', async (route) => {
      const path = new URL(route.request().url()).pathname
      let data: unknown = []
      if (path === '/api/license/status') data = { valid: true }
      if (path === '/api/auth/me') data = { id: 1, username: 'admin' }
      if (path === '/api/permissions/session') data = { permissions: ['user:view', 'user:edit'], menus: [] }
      if (path === '/api/users') {
        data = [{ id: 7, username: 'a123', display_name: 'a1212', status: 1, role_id: 2,
          ...(mode === 'legacy-options' ? {} : { role_name: '操作员' }) }]
      }
      if (path === '/api/roles/options') {
        if (mode === 'legacy-options') {
          return route.fulfill({ status: 422, json: { detail: [{ loc: ['path', 'role_id'], type: 'int_parsing' }] } })
        }
        if (mode === 'denied-options') return route.fulfill({ status: 403, json: { detail: '无权限访问' } })
        await optionsReady
        data = roles
      }
      if (path === '/api/roles') {
        legacyReads += 1
        data = roles
      }
      await route.fulfill({ json: { code: 0, data, total: Array.isArray(data) ? data.length : undefined } })
    })

    try {
      await page.goto('/#/user', { waitUntil: 'domcontentloaded' })
      const row = page.getByRole('row').filter({ hasText: 'a123' })
      await expect(row.getByText('操作员')).toBeVisible()
      await row.getByRole('button', { name: '编辑' }).click()
      const dialog = page.getByRole('dialog', { name: '用户编辑' })
      await expect(dialog.getByText('操作员', { exact: true })).toBeVisible()
      await expect(dialog.getByText('2', { exact: true })).toHaveCount(0)
      releaseOptions()
      if (mode === 'legacy-options') {
        await dialog.getByRole('combobox').press('ArrowDown')
        await page.locator('.ant-select-item-option').filter({ hasText: '访客' }).click()
        await expect(dialog.getByTitle('访客', { exact: true })).toBeVisible()
      }
      const saving = page.waitForRequest((request) => request.method() === 'PUT' && request.url().endsWith('/api/users/7'))
      await dialog.getByRole('button', { name: /保\s*存/ }).click()
      const payload = (await saving).postDataJSON()
      expect(payload.role_id).toBe(mode === 'legacy-options' ? 3 : 2)
      expect(payload).not.toHaveProperty('role_name')
      expect(legacyReads > 0).toBe(mode === 'legacy-options')
    } finally {
      releaseOptions()
    }
  })
}
