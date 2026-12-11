import { expect, test } from '@playwright/test'

for (const { action, connected } of [
  { action: '在线安装', connected: true },
  { action: '在线安装', connected: false },
  { action: '离线安装', connected: true },
]) {
  const expected = connected ? 'opens the wizard on the selected page' : 'shows feedback when the connection fails'
  test(`${action} ${expected}`, async ({ page }) => {
    const project = { key: 'proj_test', title: '回归项目', node_type: 'project', project_id: 'test' }
    const artifacts = Array.from({ length: 12 }, (_, index) => ({
      id: 100 - index, project_key: project.key, name: `回归固件 ${index + 1}.hex`, version: '1.0',
      download_uri: '/firmware', remote_downloadable: true, local_exists: true, local_path: 'C:/firmware.hex',
      file_detail: { created_user_name: `固件创建人 ${index + 1}` },
      repo_detail: { created_user_name: '仓库创建人' },
      responsible_user: { display_name: '项目责任人' },
    }))
    const selected = artifacts[7]
    const focusedRequests: string[] = []
    let holdConnectionCheck = false
    let finishConnectionCheck: (() => void) | undefined
    await page.route('**/api/**', async (route) => {
      const url = new URL(route.request().url())
      let data: unknown = []
      if (url.pathname === '/api/repositories/tree') {
        data = [{ ...project, children: [{
          ...selected, key: `artifact-${selected.id}`, title: selected.name, node_type: 'file', isLeaf: true,
          project_id: 'test', repo_id: selected.id,
        }] }]
      } else if (url.pathname === '/api/repositories/codearts/status') {
        if (holdConnectionCheck) {
          await new Promise<void>((resolve) => { finishConnectionCheck = resolve })
          data = { connected }
        } else {
          data = { connected: true }
        }
      } else if (url.pathname.endsWith('/permissions')) {
        data = { _current_role: 'member', _effective_permissions: { download_file: true, mark_flash_file: true } }
      } else if (url.pathname === '/api/repositories') {
        expect(url.searchParams.get('project_key')).toBe(project.key)
        const size = Number(url.searchParams.get('page_size'))
        const focusId = url.searchParams.get('focus_id')
        if (focusId) focusedRequests.push(focusId)
        const found = artifacts.findIndex((artifact) => String(artifact.id) === focusId)
        const current = found < 0 ? Number(url.searchParams.get('page')) : Math.floor(found / size) + 1
        return route.fulfill({ json: {
          code: 0, data: artifacts.slice((current - 1) * size, current * size), total: artifacts.length, page: current,
        } })
      }
      return route.fulfill({ json: { code: 0, data } })
    })

    await page.goto('/e2e/fixtures/burning-regression.html?install-jump')
    await page.locator('.repository-file-tree').getByText(selected.name, { exact: true }).click()
    const creator = selected.file_detail.created_user_name
    await expect(page.getByText(creator, { exact: true })).toBeVisible()
    const installButton = page.getByRole('button', { name: action })
    if (action === '在线安装') {
      await expect(installButton).toHaveAttribute('aria-busy', 'false')
      holdConnectionCheck = true
      await installButton.click()
      await expect(installButton).toHaveAttribute('aria-busy', 'true')
      await expect(installButton).toHaveClass(/ant-btn-loading/)
      await expect.poll(() => Boolean(finishConnectionCheck)).toBe(true)
      await installButton.dispatchEvent('click')
      holdConnectionCheck = false
      finishConnectionCheck?.()
    } else {
      await installButton.click()
    }
    if (!connected) {
      await expect(page.getByText('CodeArts 当前无法连接，请使用已下载到本地的制品进行离线安装')).toBeVisible()
      await expect(installButton).toBeHidden()
      await expect(page.getByRole('button', { name: '离线安装' })).toBeEnabled()
      expect(focusedRequests).toEqual([])
      return
    }
    const selectedRow = page.getByRole('row').filter({ hasText: selected.name })
    await expect(page.getByRole('columnheader', { name: '创建人' })).toBeVisible()
    await expect(selectedRow.getByText(creator, { exact: true })).toBeVisible()
    await expect(selectedRow.getByRole('radio')).toBeChecked()
    await expect(page.locator('.ant-pagination-item-active')).toHaveText('2')

    await page.locator('.ant-pagination-item[title="1"]').click()
    await expect(page.getByText(artifacts[0].name, { exact: true })).toBeVisible()
    await page.locator('.ant-pagination-item[title="2"]').click()
    await expect(selectedRow.getByRole('radio')).toBeChecked()
    expect(focusedRequests).toEqual([String(selected.id)])
  })
}
