import { expect, test } from '@playwright/test'

test('burning task history explains a chip model error and preserves the raw log', async ({ page, context }) => {
  const rawError = "V6.04 could not uniquely match target 'HDSC MCU'; candidates:"
  const failureHint = '找不到目标芯片型号「HDSC MCU」。请核对板卡的实际芯片型号，并在烧录配置中填写完整型号。'
  const task = {
    id: 1,
    task_no: '20261203001',
    task_type: 'board',
    board_name: 'HDSC MCU开发板',
    executor: 'operator123',
    executor_user: { username: 'operator123', display_name: '测试小林' },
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
  await expect(row.getByText('测试小林', { exact: true })).toBeVisible()
  await expect(row.getByText('小林', { exact: true })).toBeVisible()
  await expect(row.getByText('operator123', { exact: true })).toHaveCount(0)
  await row.getByText('失败', { exact: true }).hover()
  await expect(page.getByRole('tooltip')).toHaveText(failureHint)

  await row.getByRole('button', { name: '详情' }).click()
  const detail = page.getByRole('dialog', { name: '烧录安装任务详情' })
  await expect(detail.getByText('失败原因', { exact: true })).toBeVisible()
  await expect(detail.getByText('测试小林', { exact: true })).toBeVisible()
  await expect(detail.getByText(failureHint, { exact: true }).first()).toBeVisible()
  await expect(detail.getByRole('region', { name: '执行日志' }).getByText(failureHint, { exact: true })).toBeVisible()
  await context.grantPermissions(['clipboard-read', 'clipboard-write'])
  await detail.getByRole('button', { name: '复制日志' }).click()
  await expect.poll(() => page.evaluate(() => navigator.clipboard.readText())).toContain(rawError)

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

for (const { name, verification, legacy } of [
  { name: 'passed', verification: true, legacy: false },
  { name: 'failed', verification: false, legacy: false },
  { name: 'skipped', verification: null, legacy: false },
  { name: 'passed on a legacy backend', verification: true, legacy: true },
]) {
  test(`the open task drawer refreshes verification when it is ${name}`, async ({ page }) => {
    const running = {
      id: 1,
      task_no: '20261204002',
      task_type: 'board',
      board_name: 'AL321',
      status: 1,
      progress_percent: 70,
    }
    const terminal = {
      ...running,
      status: verification === false ? 3 : 2,
      progress_percent: verification === false ? 88 : 100,
      finished_at: '2026-12-04T17:25:00+08:00',
    }
    let completed = false
    let detailRequests = 0
    await page.route('**/api/**', async (route) => {
      const pathname = new URL(route.request().url()).pathname
      const current = completed ? terminal : running
      const result = completed ? verification : null
      if (pathname === '/api/tasks') {
        await route.fulfill({ json: { code: 0, data: [current], total: 1 } })
      } else if (pathname === '/api/tasks/1') {
        detailRequests += 1
        await route.fulfill({ json: { code: 0, data: { ...current, write_verify_result: result } } })
      } else if (pathname === '/api/tasks/1/events') {
        const data = legacy ? current : { ...current, write_verify_result: result }
        await route.fulfill({ contentType: 'application/x-ndjson', body: JSON.stringify({ code: 0, data }) + '\n' })
      } else {
        await route.fulfill({ json: { code: 0, data: [], total: 0 } })
      }
    })

    await page.goto('/e2e/fixtures/burning-regression.html')
    const row = page.getByRole('row').filter({ hasText: running.task_no })
    await row.getByRole('button', { name: '详情' }).click()
    const detail = page.getByRole('dialog', { name: '烧录安装任务详情' })
    const verificationValue = detail.getByText('写入后校验结果', { exact: true }).locator('+ div')
    await expect(verificationValue).toHaveText('--')
    await expect(detail.getByText('70%', { exact: true })).toBeVisible()

    completed = true
    await expect(detail.getByText(`${terminal.progress_percent}%`, { exact: true })).toBeVisible()
    await expect(verificationValue).toHaveText(verification === null ? '--' : verification ? '通过' : '未通过')
    expect(detailRequests).toBe(legacy ? 2 : 1)
  })
}

test('a stalled event stream falls back to the final verification without reopening the drawer', async ({ page }) => {
  const running = { id: 1, task_no: '20261204002', task_type: 'board', status: 1, progress_percent: 70 }
  const terminal = { ...running, status: 2, progress_percent: 100, write_verify_result: true }
  await page.addInitScript((task) => {
    const originalFetch = window.fetch
    window.fetch = (input, init) => {
      if (typeof input !== 'string' || !input.endsWith('/tasks/1/events')) return originalFetch(input, init)
      const body = new ReadableStream({
        start(stream) {
          stream.enqueue(new TextEncoder().encode(JSON.stringify({ code: 0, data: task }) + '\n'))
          init?.signal?.addEventListener('abort', () => stream.error(new DOMException('Aborted', 'AbortError')), { once: true })
        },
      })
      return Promise.resolve(new Response(body, { headers: { 'Content-Type': 'application/x-ndjson' } }))
    }
  }, running)

  let statusRequests = 0
  await page.route('**/api/**', async (route) => {
    const pathname = new URL(route.request().url()).pathname
    if (pathname === '/api/tasks') {
      await route.fulfill({ json: { code: 0, data: [statusRequests ? terminal : running], total: 1 } })
    } else if (pathname === '/api/tasks/1') {
      await route.fulfill({ json: { code: 0, data: running } })
    } else if (pathname === '/api/tasks/1/status') {
      statusRequests += 1
      await route.fulfill({ json: { code: 0, data: terminal } })
    } else {
      await route.fulfill({ json: { code: 0, data: [], total: 0 } })
    }
  })

  await page.goto('/e2e/fixtures/burning-regression.html')
  await page.getByRole('row').filter({ hasText: running.task_no }).getByRole('button', { name: '详情' }).click()
  const detail = page.getByRole('dialog', { name: '烧录安装任务详情' })
  await expect(detail.getByText('70%', { exact: true })).toBeVisible()
  await expect(detail.getByText('100%', { exact: true })).toBeVisible()
  await expect(detail.getByText('通过', { exact: true })).toBeVisible()
  expect(statusRequests).toBeGreaterThan(0)
})

test('a late detail response cannot overwrite another open task', async ({ page }) => {
  const first = { id: 1, task_no: '20261204001', task_type: 'board', status: 3, last_error: '第一条任务失败' }
  const second = { id: 2, task_no: '20261204002', task_type: 'board', status: 2, write_verify_result: true }
  let finishFirstRequest = () => {}
  const firstRequestPending = new Promise<void>((resolve) => { finishFirstRequest = resolve })
  await page.route('**/api/**', async (route) => {
    const pathname = new URL(route.request().url()).pathname
    if (pathname === '/api/tasks') {
      await route.fulfill({ json: { code: 0, data: [first, second], total: 2 } })
    } else if (pathname === '/api/tasks/1') {
      await firstRequestPending
      await route.fulfill({ json: { code: 0, data: first } })
    } else if (pathname === '/api/tasks/2') {
      await route.fulfill({ json: { code: 0, data: second } })
    } else {
      await route.fulfill({ json: { code: 0, data: [], total: 0 } })
    }
  })

  await page.goto('/e2e/fixtures/burning-regression.html')
  const detail = page.getByRole('dialog', { name: '烧录安装任务详情' })
  const firstRequest = page.waitForRequest('**/api/tasks/1')
  await page.getByRole('row').filter({ hasText: first.task_no }).getByRole('button', { name: '详情' }).click()
  await firstRequest
  await detail.getByRole('button', { name: 'Close' }).click()
  await page.getByRole('row').filter({ hasText: second.task_no }).getByRole('button', { name: '详情' }).click()
  await expect(detail.getByText(second.task_no, { exact: true })).toBeVisible()

  const response = page.waitForResponse('**/api/tasks/1')
  finishFirstRequest()
  await (await response).finished()
  await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))))
  await expect(detail.getByText(second.task_no, { exact: true })).toBeVisible()
  await expect(detail.getByText(first.task_no, { exact: true })).toHaveCount(0)
})

test('switching projects discards a delayed task list from the old project', async ({ page }) => {
  const oldTask = { id: 1, task_no: '20261204001', status: 2 }
  const newTask = { id: 2, task_no: '20261204002', status: 2 }
  let finishOldRequest = () => {}
  const oldRequestPending = new Promise<void>((resolve) => { finishOldRequest = resolve })
  let oldRouteFinished = () => {}
  const oldRouteSettled = new Promise<void>((resolve) => { oldRouteFinished = resolve })
  await page.route('**/api/**', async (route) => {
    const url = new URL(route.request().url())
    if (url.pathname !== '/api/tasks') {
      await route.fulfill({ json: { code: 0, data: [], total: 0 } })
    } else if (url.searchParams.get('project_key') === 'proj_test') {
      await oldRequestPending
      try {
        await route.fulfill({ json: { code: 0, data: [oldTask], total: 1 } })
      } finally {
        oldRouteFinished()
      }
    } else {
      await route.fulfill({ json: { code: 0, data: [newTask], total: 1 } })
    }
  })

  const oldRequest = page.waitForRequest((request) => request.url().includes('/api/tasks?') && request.url().includes('project_key=proj_test'))
  await page.goto('/e2e/fixtures/burning-regression.html')
  await oldRequest
  await page.evaluate(() => {
    localStorage.setItem('pcids.repository.currentProject', JSON.stringify({ projectKey: 'proj_other', projectName: '新项目' }))
    window.dispatchEvent(new CustomEvent('pcids:repository-project-change'))
  })
  await expect(page.getByRole('row').filter({ hasText: newTask.task_no })).toBeVisible()
  finishOldRequest()
  await oldRouteSettled
  await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))))
  await expect(page.getByRole('row').filter({ hasText: newTask.task_no })).toBeVisible()
  await expect(page.getByRole('row').filter({ hasText: oldTask.task_no })).toHaveCount(0)
})

test('a delayed list refresh cannot roll back a second task completion', async ({ page }) => {
  const tasks = [
    { id: 1, task_no: '20261204001', status: 1 },
    { id: 2, task_no: '20261204002', status: 1 },
  ]
  let listRequests = 0
  let releaseFirstRefresh = () => {}
  const firstRefreshPending = new Promise<void>((resolve) => { releaseFirstRefresh = resolve })
  let settleFirstRefresh = () => {}
  const firstRefreshSettled = new Promise<void>((resolve) => { settleFirstRefresh = resolve })
  await page.route('**/api/**', async (route) => {
    const pathname = new URL(route.request().url()).pathname
    if (pathname === '/api/tasks') {
      const snapshot = tasks.map((task) => ({ ...task }))
      if (++listRequests === 2) {
        await firstRefreshPending
        try {
          await route.fulfill({ json: { code: 0, data: snapshot, total: snapshot.length } })
        } finally {
          settleFirstRefresh()
        }
      } else {
        await route.fulfill({ json: { code: 0, data: snapshot, total: snapshot.length } })
      }
    } else if (pathname.endsWith('/events')) {
      const data = tasks.find((task) => pathname === `/api/tasks/${task.id}/events`)
      await route.fulfill({ contentType: 'application/x-ndjson', body: JSON.stringify({ code: 0, data }) + '\n' })
    } else {
      await route.fulfill({ json: { code: 0, data: [], total: 0 } })
    }
  })

  await page.goto('/e2e/fixtures/burning-regression.html')
  const firstRow = page.getByRole('row').filter({ hasText: tasks[0].task_no })
  const secondRow = page.getByRole('row').filter({ hasText: tasks[1].task_no })
  await expect(secondRow.getByText('执行中', { exact: true })).toBeVisible()
  tasks[0].status = 2
  await expect.poll(() => listRequests).toBe(2)
  tasks[1].status = 2
  await expect.poll(() => listRequests).toBe(3)
  await expect(secondRow.getByText('成功', { exact: true })).toBeVisible()
  releaseFirstRefresh()
  await firstRefreshSettled
  await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))))
  await expect(firstRow.getByText('成功', { exact: true })).toBeVisible()
  await expect(secondRow.getByText('成功', { exact: true })).toBeVisible()
})
