import { test, expect } from '@playwright/test'

test.use({ video: 'off' })
test('permissions propagate to mounted components and logout revokes access', async ({ page }) => {
  const errors: string[] = []
  page.on('pageerror', error => errors.push(error.message))
  await page.goto('/e2e/fixtures/permission-regression.html')
  await expect(page.getByText('禁止创建')).toBeVisible()
  await expect(page.getByRole('button', { name: '创建任务' })).toHaveCount(0)
  await page.getByRole('button', { name: '授予权限' }).click()
  await expect(page.getByRole('button', { name: '创建任务' })).toBeVisible()
  await expect(page.getByText('任务菜单可见')).toBeVisible()
  await page.getByRole('button', { name: '退出登录' }).click()
  await expect(page.getByRole('button', { name: '创建任务' })).toHaveCount(0)
  await expect(page.getByText('禁止创建')).toBeVisible()
  await expect(page.getByText('任务菜单隐藏')).toBeVisible()
  await page.reload()
  await expect(page.getByText('禁止创建')).toBeVisible()
  expect(errors).toEqual([])
})
