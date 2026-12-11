import { expect, test } from '@playwright/test'

test('editing project settings and member roles shows loading during requests', async ({ page }) => {
  let holdConfigRequest = false
  let finishConfigRequest: (() => void) | undefined
  let finishRoleRequest: (() => void) | undefined
  let roleUpdates = 0
  await page.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname
    let data: unknown = []
    if (path === '/api/repositories/tree') {
      data = [{ key: 'proj_test', title: '回归项目', node_type: 'project', project_id: 'test', children: [] }]
    } else if (path === '/api/repositories/codearts/config') {
      if (holdConfigRequest) await new Promise<void>((resolve) => { finishConfigRequest = resolve })
      data = { username: 'test', project_id: 'test', password_present: true }
    } else if (path === '/api/repositories/codearts/status') {
      data = { connected: true }
    } else if (path.endsWith('/permissions')) {
      data = { _current_role: 'admin', _can_manage_permissions: true, _effective_permissions: {} }
    } else if (path.endsWith('/members')) {
      data = [{ user_id: 2, username: 'reviewer', role: 'member' }]
    } else if (path.endsWith('/members/2') && route.request().method() === 'PUT') {
      roleUpdates += 1
      await new Promise<void>((resolve) => { finishRoleRequest = resolve })
    }
    await route.fulfill({ json: { code: 0, data } })
  })

  await page.goto('/e2e/fixtures/burning-regression.html?repository')
  await expect(page.getByText('CodeArts已连接')).toBeVisible()
  const more = page.getByRole('button', { name: '更多项目操作' })
  holdConfigRequest = true
  await more.click()
  await page.getByRole('menuitem', { name: '修改当前项目' }).click()
  await expect(more).toHaveClass(/ant-btn-loading/)
  await expect.poll(() => Boolean(finishConfigRequest)).toBe(true)
  holdConfigRequest = false
  finishConfigRequest?.()
  const editDialog = page.getByRole('dialog', { name: '修改项目' })
  await expect(editDialog).toBeVisible()
  await expect(more).toHaveAttribute('aria-busy', 'false')
  await editDialog.getByRole('button', { name: /取\s*消/ }).click()
  await expect(editDialog).toBeHidden()

  await more.click()
  await page.getByRole('menuitem', { name: '项目成员及权限' }).click()
  await page.getByRole('button', { name: '权限变更' }).click()
  const roleDialog = page.getByRole('dialog', { name: '权限变更' })
  const confirm = roleDialog.getByRole('button', { name: /确\s*定/ })
  await confirm.click()
  await expect(confirm).toHaveClass(/ant-btn-loading/)
  await expect.poll(() => Boolean(finishRoleRequest)).toBe(true)
  await confirm.dispatchEvent('click')
  finishRoleRequest?.()
  await expect(roleDialog).toBeHidden()
  expect(roleUpdates).toBe(1)
})
