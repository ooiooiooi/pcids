import { expect, test } from '@playwright/test'

test('burning task history explains a chip model error and preserves the raw log', async ({ page }) => {
  const rawError = "V6.04 could not uniquely match target 'HDSC MCU'; candidates:"
  const failureHint = '找不到目标芯片型号「HDSC MCU」。请核对板卡的实际芯片型号，并在烧录配置中填写完整型号。'
  const task = {
    id: 1,
    task_no: '20261203001',
    task_type: 'board',
    board_name: 'HDSC MCU开发板',
    status: 3,
    last_error: rawError,
    result: [`[ERROR] ${rawError}`, ...Array(40).fill('烧录测试输出'), '日志末尾'].join('\n'),
  }

  await page.route('**/api/**', async (route) => {
    const pathname = new URL(route.request().url()).pathname
    if (pathname === '/api/tasks') {
      await route.fulfill({ json: { code: 0, data: [task], total: 1 } })
    } else if (pathname === '/api/tasks/1') {
      await route.fulfill({ json: { code: 0, data: task } })
    } else {
      await route.fulfill({ json: { code: 0, data: [], total: 0 } })
    }
  })

  await page.goto('/e2e/fixtures/burning-regression.html')
  const row = page.getByRole('row').filter({ hasText: task.task_no })
  await row.getByText('失败', { exact: true }).hover()
  await expect(page.getByRole('tooltip')).toHaveText(failureHint)

  await row.getByRole('button', { name: '详情' }).click()
  const detail = page.getByRole('dialog', { name: '烧录安装任务详情' })
  await expect(detail.getByText('失败原因', { exact: true })).toBeVisible()
  await expect(detail.getByText(failureHint, { exact: true })).toBeVisible()
  await expect(detail.getByText(rawError, { exact: true })).toBeVisible()

  await expect(page.locator('.ant-drawer-content-wrapper')).toHaveCSS('-webkit-app-region', 'no-drag')
  await expect.poll(() => detail.boundingBox()).toMatchObject({ y: 56 })
  await expect.poll(() => page.locator('.ant-drawer-mask').boundingBox()).toMatchObject({ y: 56 })
  await page.setViewportSize({ width: 1280, height: 600 })
  await expect.poll(() => detail.boundingBox()).toMatchObject({ y: 56, height: 544 })
  const lastLogLine = detail.getByText('日志末尾')
  await lastLogLine.scrollIntoViewIfNeeded()
  await expect(lastLogLine).toBeInViewport()
  await detail.getByRole('tab', { name: '软件及任务配置' }).click()
  await expect(detail.getByText('软件及版本信息')).toBeVisible()
  await detail.getByRole('button', { name: 'Close' }).click()
  await expect(detail).toBeHidden()
})

test('a running burn shows new read-back log lines without reopening the drawer', async ({ page }) => {
  const task = {
    id: 1,
    task_no: '20261204002',
    task_type: 'board',
    board_name: 'AL321',
    status: 1,
    progress_percent: 70,
    result: [...Array(40).fill('开始读回校验'), 'Vitis 复读偏移 0x1C0000 通过'].join('\n'),
  }
  await page.route('**/api/**', async (route) => {
    const pathname = new URL(route.request().url()).pathname
    if (pathname === '/api/tasks') {
      await route.fulfill({ json: { code: 0, data: [task], total: 1 } })
    } else if (pathname === '/api/tasks/1') {
      await route.fulfill({ json: { code: 0, data: task } })
    } else if (pathname === '/api/tasks/1/events') {
      await route.fulfill({ contentType: 'application/x-ndjson', body: JSON.stringify({ code: 0, data: task }) + '\n' })
    } else {
      await route.fulfill({ json: { code: 0, data: [], total: 0 } })
    }
  })

  await page.goto('/e2e/fixtures/burning-regression.html')
  await page.getByRole('row').filter({ hasText: task.task_no }).getByRole('button', { name: '详情' }).click()
  const panel = page.getByRole('region', { name: '执行日志' })
  await expect(panel.getByText('Vitis 复读偏移 0x1C0000 通过')).toBeInViewport()
  task.result += '\nVitis 复读偏移 0x250000 通过'
  await expect(panel.getByText('Vitis 复读偏移 0x250000 通过')).toBeInViewport()

  await panel.evaluate(element => { element.scrollTop = 0 })
  await expect(panel.getByText('开始读回校验').first()).toBeInViewport()
  task.result += '\nVitis 复读偏移 0x260000 通过'
  await expect(panel.getByText('Vitis 复读偏移 0x260000 通过')).toHaveCount(1)
  await expect(panel.getByText('开始读回校验').first()).toBeInViewport()
})
