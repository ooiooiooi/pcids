import { test, expect } from '@playwright/test'

test.use({ video: 'off' })
test.setTimeout(30_000)

const repo = { id: 1, project_key: 'proj_test', name: '回归固件.hex', version: '1.0', local_exists: true, local_path: 'C:/firmware.hex', file_url: 'C:/firmware.hex', sha256: 'b'.repeat(64) }
const otherProjectRepo = { ...repo, id: 2, project_key: 'proj_other', name: '其他项目固件.hex' }
const board = { id: 1, name: '回归板卡', chip_type: 'ARM', chip_model: 'STM32F103RC', burn_interface: '["SWD"]', serial_number: 'BOARD-123' }
const burner = { id: 1, name: '回归设备', type: 'ST-LINK', status: 0, is_enabled: true, sn: 'PROBE123', config_json: '{"device_category":"burner","supported_chips":["ARM"],"supported_interfaces":["SWD"]}' }
const script = { id: 1, name: '回归脚本', type: 'shell', is_system: 0, task_type: 'board', associated_board: '回归板卡', associated_burner: 'ST-LINK', content: 'echo test' }

test('AL321 Flash verification raises the default timeout and preserves a manual override', async ({ page }) => {
  const flashRepo = { ...repo, name: 'BOOT.bin', local_path: 'C:/BOOT.bin' }
  const fpgaBoard = { ...board, chip_type: 'FPGA', chip_model: 'XCZU9', burn_interface: '["JTAG"]' }
  const al321 = { ...burner, type: 'AL321', config_json: '{"device_category":"burner","supported_chips":["FPGA"],"supported_interfaces":["JTAG"]}' }
  const al321Script = { ...script, name: 'al321_fpga_mcu_flash', associated_burner: 'AL321', is_system: 1, default_config_json: JSON.stringify({
    execution_operation: 'SRAM下载', execution_operation_options: ['SRAM下载', 'Flash固化'],
    options: ['integrity', 'writeVerify'], timeout_seconds: 1200, flash_verify_timeout_seconds: 3600,
  }) }
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname
    const responses: Record<string, unknown> = {
      '/api/repositories': [flashRepo], '/api/products': [fpgaBoard], '/api/burners': [al321],
      '/api/scripts': [al321Script], '/api/scripts/1': al321Script,
    }
    await route.fulfill({ json: { code: 0, data: responses[path] ?? [] } })
  })
  await page.goto('/e2e/fixtures/burning-regression.html')
  await page.getByRole('button', { name: '创建任务' }).click()
  await expect(page.getByRole('cell', { name: flashRepo.name, exact: true })).toBeVisible()
  await page.getByRole('button', { name: /下一步/ }).click()
  await page.getByRole('row').filter({ hasText: fpgaBoard.name }).getByRole('radio').check()
  await page.getByRole('button', { name: /下一步/ }).click()
  const timeout = page.getByText('任务超时时间(S)', { exact: true }).locator('..').getByRole('spinbutton')
  await expect(timeout).toHaveValue('1200')
  await page.getByText('执行操作', { exact: true }).locator('..').locator('.ant-select').click()
  await page.locator('.ant-select-item-option-content').getByText('Flash固化', { exact: true }).click()
  const verify = page.getByRole('checkbox', { name: '写入后校验' })
  await expect(verify).toBeChecked()
  await expect(timeout).toHaveValue('3600')
  await verify.uncheck()
  await expect(timeout).toHaveValue('1200')
  await verify.check()
  await timeout.fill('5400')
  await timeout.press('Tab')
  await verify.uncheck()
  await expect(timeout).toHaveValue('5400')
})

for (const mismatch of [false, true]) {
  test(`wizard submits direct repository responses, mismatch=${mismatch}`, async ({ page }) => {
    const submissions: any[] = []
    const pageErrors: string[] = []
    page.on('pageerror', error => pageErrors.push(error.message))
    await page.route('**/api/**', async route => {
      const request = route.request()
      const pathname = new URL(request.url()).pathname
      let data: any = { code: 0, data: [], total: 0 }
      if (pathname === '/api/repositories/1') data = repo
      else if (pathname === '/api/repositories/2') data = otherProjectRepo
      else if (pathname === '/api/repositories') {
        expect(new URL(request.url()).searchParams.get('project_key')).toBe(repo.project_key)
        data = { code: 0, data: [otherProjectRepo, repo], total: 2 }
      }
      else if (pathname === '/api/products') data = { code: 0, data: [board], total: 1 }
      else if (pathname === '/api/burners') data = { code: 0, data: [burner], total: 1 }
      else if (pathname === '/api/scripts') data = { code: 0, data: [script], total: 1 }
      else if (pathname === '/api/scripts/1') data = { code: 0, data: script }
      else if (pathname.includes('baseline')) data = { code: 0, data: { has_baseline: true, history_checksum: repo.sha256 } }
      else if (pathname === '/api/tasks/wizard/context') data = { code: 0, data: {} }
      else if (pathname === '/api/tasks/preflight') data = { code: 0, data: {
        version_mismatch: mismatch, can_override: true, override_token: 'confirmation-token',
        baseline: repo.sha256, sha256: repo.sha256, integrity_passed: true,
        history_version: mismatch ? '0.9' : repo.version, current_version: repo.version,
      } }
      else if (pathname === '/api/tasks' && request.method() === 'POST') {
        submissions.push(request.postDataJSON())
        data = { code: 0, data: { id: 9, task_no: 'TEST9', auto_executed: false } }
      }
      await route.fulfill({ json: data })
    })
    await page.goto('/e2e/fixtures/burning-regression.html')
    await page.getByRole('button', { name: '创建任务' }).click()
    await expect(page.getByRole('cell', { name: repo.name, exact: true })).toBeVisible()
    await page.getByRole('button', { name: /下一步/ }).click()
    await page.getByRole('row').filter({ hasText: board.name }).getByRole('radio').check()
    await page.getByRole('button', { name: /下一步/ }).click()
    await expect(page.getByText('回归脚本', { exact: true })).toBeVisible()
    const finish = page.getByRole('button', { name: /^完\s*成$/ })
    if (mismatch) {
      const versionCheck = page.getByRole('checkbox', { name: /版本校验/ })
      await versionCheck.click()
      await expect(versionCheck).toBeChecked()
    }
    await finish.click()
    if (mismatch) {
      const dialog = page.getByRole('dialog', { name: '强制覆盖确认' })
      await expect.poll(async () => (await dialog.boundingBox())?.width).toBe(600)
      await expect(dialog).toBeVisible()
      await expect(dialog.getByText('上次烧录版本：0.9', { exact: true })).toBeVisible()
      await expect(dialog.getByText(`当前版本：${repo.version}`, { exact: true })).toBeVisible()
      expect(submissions).toHaveLength(0)
      await dialog.getByRole('button', { name: /^取\s*消$/ }).click()
      await expect(dialog).toBeHidden()
      await expect(finish).not.toHaveClass(/ant-btn-loading/)
      expect(submissions).toHaveLength(0)
      await finish.click()
      await expect(dialog).toBeVisible()
      await dialog.getByRole('button', { name: '覆盖并继续' }).click()
    }
    await expect.poll(() => submissions.length).toBe(1)
    expect(submissions[0].repository_id).toBe(repo.id)
    expect(submissions[0].project_key).toBe(repo.project_key)
    expect(submissions[0].serial_number).toBe(board.serial_number)
    expect(submissions[0].product_id).toBe(board.id)
    if (mismatch) expect(submissions[0].override_token).toBe('confirmation-token')
    await expect(page.getByText('无法重新确认制品文件状态，请刷新后重试')).toBeHidden()
    await expect(page.getByRole('button', { name: '创建任务' })).toBeVisible()
    expect(pageErrors).toEqual([])
  })
}

test('refreshing burner status keeps the selected device when it becomes unavailable', async ({ page }) => {
  const alternate = { ...burner, id: 2, name: '备用设备' }
  let refreshed = false
  await page.route('**/api/**', async (route) => {
    const url = new URL(route.request().url())
    let data: unknown = []
    if (url.pathname === '/api/repositories') data = [repo]
    if (url.pathname === '/api/products') data = [board]
    if (url.pathname === '/api/scripts') data = [script]
    if (url.pathname === '/api/scripts/1') data = script
    if (url.pathname === '/api/burners') {
      data = refreshed ? [{ ...burner, status: 1 }, alternate] : [burner, { ...alternate, status: 1 }]
    }
    await route.fulfill({ json: { code: 0, data, total: Array.isArray(data) ? data.length : 0 } })
  })
  await page.goto('/e2e/fixtures/burning-regression.html')
  await page.getByRole('button', { name: '创建任务' }).click()
  await expect(page.getByRole('cell', { name: repo.name, exact: true })).toBeVisible()
  await page.getByRole('button', { name: /下一步/ }).click()
  await page.getByRole('row').filter({ hasText: board.name }).getByRole('radio').check()
  await page.getByRole('button', { name: /下一步/ }).click()
  const selection = page.locator('.ant-select-selection-item').filter({ hasText: burner.name })
  await expect(selection).toBeVisible()
  await expect(page.getByText(/空闲 1 个，占用 0 个，离线 1 个/)).toBeVisible()
  refreshed = true
  await page.getByRole('button', { name: /刷新状态/ }).click()
  await expect(page.getByText('当前选择的设备离线，请切换为在线设备')).toBeVisible()
  await expect(selection).toBeVisible()
})

test('the selected artifact picks up a version change on a refreshed list', async ({ page }) => {
  let version = '1.0.0'
  let baselineChecks = 0
  await page.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname
    let data: unknown = []
    if (path === '/api/repositories') data = [{ ...repo, version, file_detail: { version: '1.0.0' } }]
    if (path === '/api/tasks/version-baseline') {
      baselineChecks += 1
      data = { has_baseline: false }
    }
    await route.fulfill({ json: { code: 0, data } })
  })
  await page.goto('/e2e/fixtures/burning-regression.html')
  await page.getByRole('button', { name: '创建任务' }).click()
  const row = page.getByRole('row').filter({ hasText: repo.name })
  await expect(row.getByRole('cell', { name: '1.0.0', exact: true })).toBeVisible()
  await expect(row.getByRole('radio')).toBeChecked()
  await expect.poll(() => baselineChecks).toBe(1)

  version = '2.0.0'
  await page.getByPlaceholder('请输入可执行文件名称').fill('回归固件')
  await expect(row.getByRole('cell', { name: '2.0.0', exact: true })).toBeVisible()
  await expect(row.getByRole('radio')).toBeChecked()
  await expect.poll(() => baselineChecks).toBe(2)
})

test('device page removes the type filter and new SD reader option', async ({ page }) => {
  await page.route('**/api/**', route => route.fulfill({ json: { code: 0, data: [], total: 0 } }))
  await page.goto('/e2e/fixtures/burning-regression.html?device')
  await expect(page.getByRole('columnheader', { name: '设备类型', exact: true })).toBeVisible()
  await expect(page.getByRole('columnheader', { name: '设备类型', exact: true }).locator('.ant-table-filter-trigger')).toHaveCount(0)
  await page.getByRole('button', { name: '新增设备' }).click()
  await page.getByLabel('选择设备类型', { exact: true }).press('ArrowDown')
  await expect(page.locator('.ant-select-item-option-content').getByText('烧录器', { exact: true })).toBeVisible()
  await expect(page.locator('.ant-select-item-option-content').getByText('SD读卡器', { exact: true })).toHaveCount(0)
})

test('incorrect CodeArts credentials show a sync error without leaving the repository', async ({ page }) => {
  await page.addInitScript(() => {
    localStorage.setItem('token', 'pcids-test-session')
  })
  const errorDetail = 'CodeArts IAM 认证失败：请检查租户名、IAM 用户名和密码'
  await page.route('**/api/**', async (route) => {
    const pathname = new URL(route.request().url()).pathname
    if (pathname === '/api/repositories/codearts/sync') {
      return route.fulfill({ status: 400, json: { detail: errorDetail } })
    }
    if (pathname === '/api/repositories/tree') {
      return route.fulfill({ json: { code: 0, data: [
        { key: repo.project_key, title: '回归项目', node_type: 'project', project_id: 'test', children: [] },
      ] } })
    }
    if (pathname === `/api/repositories/projects/${repo.project_key}/permissions`) {
      return route.fulfill({ json: { code: 0, data: { _current_role: 'admin', _can_manage_permissions: true } } })
    }
    return route.fulfill({ json: { code: 0, data: {} } })
  })
  await page.goto('/e2e/fixtures/burning-regression.html?repository')
  await expect(page.getByText('回归项目', { exact: true }).first()).toBeVisible()
  const sync = page.getByText('同步CodeArts', { exact: true })
  await sync.click()
  await expect(page.getByText(errorDetail, { exact: true }).first()).toBeVisible()
  await expect(sync).toBeVisible()
  expect(await page.evaluate(() => localStorage.getItem('token'))).toBe('pcids-test-session')
  expect(page.url()).toContain('?repository')
})

test('editing a project accepts an empty name and displays the synced name', async ({ page }) => {
  const saved: Array<Record<string, string>> = []
  let projectName = '原项目名称'
  await page.route('**/api/**', async (route) => {
    const request = route.request()
    const pathname = new URL(request.url()).pathname
    let data: unknown = {}
    if (pathname === '/api/repositories/tree') data = [
      { key: repo.project_key, title: projectName, node_type: 'project', project_id: 'test', children: [] },
    ]
    if (pathname === `/api/repositories/projects/${repo.project_key}/permissions`) {
      data = { _current_role: 'admin', _can_manage_permissions: true }
    }
    if (pathname === '/api/repositories/codearts/config') {
      if (request.method() === 'POST') {
        saved.push(request.postDataJSON())
      } else {
        data = {
          enabled: true, repository_mode: 'release', project_id: 'test', project_name: projectName,
          username: 'tester', domain_name: 'tenant', region: 'cn-cq-1', password_present: true,
        }
      }
    }
    if (pathname === '/api/repositories/codearts/sync') {
      projectName = 'CodeArts 项目名称'
      data = { project_name: projectName, synced_count: 0 }
    }
    await route.fulfill({ json: { code: 0, data } })
  })
  await page.goto('/e2e/fixtures/burning-regression.html?repository')
  await expect(page.getByText('原项目名称', { exact: true }).first()).toBeVisible()
  await page.getByRole('button', { name: '更多项目操作' }).click()
  await page.getByRole('menuitem', { name: '修改当前项目' }).click()
  const dialog = page.getByRole('dialog', { name: '修改项目' })
  const projectNameField = dialog.locator('input[name="project_name"]')
  await expect(projectNameField).toHaveValue('原项目名称')
  await projectNameField.clear()
  await dialog.getByRole('button', { name: /^确\s*定$/ }).click()
  await expect(dialog).toBeHidden()
  expect(saved).toHaveLength(1)
  expect(saved[0]).toMatchObject({ operation: 'edit', project_name: '' })
  await expect(page.getByText('CodeArts 项目名称', { exact: true }).first()).toBeVisible()
})
