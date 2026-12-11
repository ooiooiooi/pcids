import { expect, test } from '@playwright/test'

const downloads = [
  { target: 'local', destination: '本地', targetServer: '', savedPath: 'C:/PCIDS/design_1_wrapper.bit.pcenc' },
  { target: 'server', destination: '服务器', targetServer: '192.0.2.1:22', savedPath: '/srv/artifacts/design_1_wrapper.bit.pcenc' },
  { target: 'server', destination: '本地', targetServer: '', savedPath: 'C:/PCIDS/design_1_wrapper.bit.pcenc' },
]

for (const { target, destination, targetServer, savedPath } of downloads) {
  test(`${target} 下载进度在保存到${destination}后收成一行`, async ({ page }) => {
    const artifact = {
      key: 'firmware', title: 'design_1_wrapper.bit', node_type: 'file', isLeaf: true,
      project_id: 'test', repo_id: 14, download_uri: '/firmware', remote_downloadable: true,
    }
    let downloadId = ''
    let progress: { stage: string; received_bytes: number; total_bytes: number | null; estimated_total: boolean } | null = null
    let completeDownload: (() => void) | undefined
    await page.route('**/api/**', async (route) => {
      const path = new URL(route.request().url()).pathname
      let data: unknown = {}
      if (path === '/api/repositories/tree') {
        data = [{ key: 'proj_test', title: '回归项目', node_type: 'project', project_id: 'test', children: [artifact] }]
      } else if (path === '/api/repositories/codearts/status') {
        data = { connected: true }
      } else if (path.endsWith('/permissions')) {
        data = { _current_role: 'member', _effective_permissions: { download_file: true, mark_flash_file: true } }
      } else if (path === '/api/repositories/codearts/download/server') {
        const body = route.request().postDataJSON()
        expect(body.target).toBe(target)
        downloadId = body.progress_id
        await new Promise<void>((resolve) => { completeDownload = resolve })
        data = { size: 8 * 1024 * 1024, saved_path: savedPath, target_server: targetServer }
      } else if (path.startsWith('/api/repositories/codearts/download/progress/')) {
        if (downloadId) expect(path.endsWith(downloadId)).toBe(true)
        data = progress
      }
      await route.fulfill({ json: { code: 0, data } })
    })

    await page.goto('/e2e/fixtures/burning-regression.html?repository')
    await page.locator('.repository-file-tree').getByText(artifact.title, { exact: true }).click()
    await page.getByRole('button', { name: '下载 down' }).click()
    const requestedDestination = target === 'server' ? '服务器' : '本地'
    await page.getByRole('menuitem', { name: `下载到${requestedDestination}` }).click()

    const card = page.getByRole('region', { name: `下载到${requestedDestination}` })
    const bar = card.getByRole('progressbar')
    await expect(card.getByText(artifact.title)).toBeVisible()
    await expect(page.getByRole('button', { name: /下载/ })).toHaveAttribute('aria-busy', 'true')
    await expect.poll(() => Boolean(completeDownload)).toBe(true)
    progress = { stage: 'browser', received_bytes: 0, total_bytes: null, estimated_total: false }
    await expect(card.getByRole('status')).toHaveText('正在通过浏览器下载')
    await expect(bar).not.toHaveAttribute('aria-valuenow')

    progress = { stage: 'downloading', received_bytes: 2 * 1024 * 1024, total_bytes: 8 * 1024 * 1024, estimated_total: false }
    await expect(bar).toHaveAttribute('aria-valuenow', '25')
    await expect(card.getByText('2.0 MB / 8.0 MB')).toBeVisible()

    progress = { ...progress, stage: 'saving', received_bytes: 8 * 1024 * 1024 }
    await expect(card.getByRole('status')).toHaveText('正在保存文件')
    await expect(bar).toHaveAttribute('aria-valuenow', '99')
    if (targetServer) {
      progress = { stage: 'transferring', received_bytes: 0, total_bytes: null, estimated_total: false }
      await expect(card.getByRole('status')).toHaveText('正在传输到服务器')
      await expect(bar).not.toHaveAttribute('aria-valuenow')
    }

    completeDownload?.()
    const result = page.getByRole('region', { name: `下载到${destination}` })
    await expect(result.getByRole('status')).toHaveText(`已下载到${destination}`)
    await expect(result.getByRole('progressbar')).toHaveCount(0)
    await expect(result.getByText(savedPath)).toBeVisible()
    expect((await result.boundingBox())?.height).toBeLessThan(32)
    await result.getByRole('button', { name: '关闭下载提示' }).click()
    await expect(result).toBeHidden()
    await expect(page.getByRole('button', { name: '下载 down' })).toHaveAttribute('aria-busy', 'false')
  })
}
