import { execFileSync } from 'node:child_process'
import { resolve } from 'node:path'
import { expect, test, type APIRequestContext, type Page } from '@playwright/test'
import { e2eDbUrlFile, screenshotDir } from './screenshot'

const API = process.env.E2E_MAIN_API_URL ?? 'http://127.0.0.1:8100/api/v1'
const PASSWORD = 'e2ePass123'
const SCREENSHOT_DIR = screenshotDir()
const BACKEND_PYTHON =
  process.platform === 'win32'
    ? resolve('../backend/.venv/Scripts/python.exe')
    : resolve('../backend/.venv/bin/python')

function uniqueEmail(prefix: string): string {
  return `${prefix}.${Date.now()}.${Math.random().toString(36).slice(2, 8)}@example.com`
}

async function registerUser(request: APIRequestContext, email: string): Promise<void> {
  const response = await request.post(`${API}/auth/register`, {
    data: { email, password: PASSWORD, nickname: 'E2E 详情用户' },
  })
  expect(response.status()).toBe(201)
}

async function apiLogin(request: APIRequestContext, email: string): Promise<string> {
  const response = await request.post(`${API}/auth/login`, {
    data: { email, password: PASSWORD },
  })
  expect(response.status()).toBe(200)
  const body = await response.json()
  return body.data.access_token as string
}

async function createTask(
  request: APIRequestContext,
  token: string,
  objective: string,
): Promise<{ id: string }> {
  const response = await request.post(`${API}/tasks`, {
    headers: {
      Authorization: `Bearer ${token}`,
      'Idempotency-Key': crypto.randomUUID(),
    },
    data: { objective },
  })
  expect(response.status()).toBe(201)
  const body = await response.json()
  return body.data as { id: string }
}

function seedTaskStates(email: string, selection = 'all'): { detail?: string } {
  const output = execFileSync(BACKEND_PYTHON, ['tests/e2e/seed_task_states.py', email, selection], {
    cwd: process.cwd(),
    encoding: 'utf8',
    stdio: ['ignore', 'pipe', 'pipe'],
    env: { ...process.env, E2E_DB_URL_FILE: e2eDbUrlFile() },
  })
  const line = output.trim().split(/\r?\n/).at(-1) ?? '{}'
  return (JSON.parse(line) as { tasks?: { detail?: string } }).tasks ?? {}
}

async function loginUi(page: Page, email: string): Promise<void> {
  await page.goto('/login')
  await page.getByLabel('邮箱').fill(email)
  await page.getByLabel('密码', { exact: true }).fill(PASSWORD)
  await page.locator('button[type=submit]').click()
  await expect(page).toHaveURL(/\/$/)
  await expect(page.getByRole('heading', { level: 1, name: '任务工作台' })).toBeVisible()
}

async function waitForToastsToClear(page: Page): Promise<void> {
  await expect(page.locator('[data-sonner-toast]')).toHaveCount(0, { timeout: 10_000 })
}

async function waitForRouteTransition(page: Page): Promise<void> {
  await expect(page.locator('main > div').first()).toHaveCSS('opacity', '1')
}

async function capture(page: Page, path: string): Promise<void> {
  // fullPage 截图会把 fixed/sticky 元素放在当前滚动位置；先回到顶部，
  // 避免切换主题或展开分组后侧边栏/顶栏出现在页面中部。
  await page.evaluate(() => window.scrollTo(0, 0))
  await page.waitForTimeout(80)
  await page.screenshot({ path, fullPage: true, animations: 'disabled' })
}

test('opens task detail from the dashboard and shows real run evidence', async ({
  page,
  request,
}) => {
  const email = uniqueEmail('detail-home')
  await registerUser(request, email)
  seedTaskStates(email, 'detail')
  await loginUi(page, email)
  await waitForToastsToClear(page)

  await page.getByRole('link', { name: /查看任务详情：.*详情任务/ }).click()
  await expect(page).toHaveURL(/\/tasks\/[0-9a-f-]+$/)
  await expect(page.getByRole('heading', { level: 1, name: '任务详情' })).toBeVisible()
  await expect(page.locator('[data-task-objective]')).toContainText('(128 * 36) + 579')
  await expect(page.locator('[data-task-detail]')).toContainText('已完成')

  // Latest run #2 is selected even though the API returns run_number ascending.
  await expect(page.locator('[data-run-id][data-selected="true"]')).toContainText('运行 #2')
  await expect(page.locator('[data-token="total_tokens"]')).toHaveAttribute(
    'data-token-value',
    '150',
  )
  await expect(page.locator('[data-final-answer="present"]')).toContainText('5187')
  await page.context().grantPermissions(['clipboard-read', 'clipboard-write'])
  await page.getByRole('button', { name: '复制任务结果' }).click()
  const copiedAnswer = await page.evaluate(() => navigator.clipboard.readText())
  expect(copiedAnswer).toContain('5187')
  const toolCard = page.locator('[data-tool-call-id]').first()
  await expect(toolCard).toContainText('calculator')
  // Tool input/output are collapsed by default; the full JSON appears on demand.
  await expect(toolCard.locator('[data-json-body]')).toHaveCount(0)
  await toolCard.locator('[data-json-toggle]', { hasText: '输出' }).last().click()
  await expect(toolCard).toContainText('5187')
})

test('opens task detail from the task list', async ({ page, request }) => {
  const email = uniqueEmail('detail-list')
  await registerUser(request, email)
  seedTaskStates(email, 'detail')
  await loginUi(page, email)
  await waitForToastsToClear(page)

  await page.getByRole('link', { name: /任务管理/ }).click()
  await expect(page.getByRole('heading', { level: 1, name: '任务管理' })).toBeVisible()
  await page.getByRole('link', { name: '查看详情' }).first().click()
  await expect(page.getByRole('heading', { level: 1, name: '任务详情' })).toBeVisible()
  await expect(page.locator('[data-task-objective]')).toContainText('详情任务')
})

test('switches between historical runs without losing real state', async ({ page, request }) => {
  const email = uniqueEmail('detail-runs')
  await registerUser(request, email)
  seedTaskStates(email, 'detail')
  await loginUi(page, email)
  await waitForToastsToClear(page)
  await page.getByRole('link', { name: /查看任务详情：.*详情任务/ }).click()
  await expect(page.locator('[data-run-id][data-selected="true"]')).toContainText('运行 #2')

  await page.locator('[data-run-id]', { hasText: '运行 #1' }).click()
  await expect(page).toHaveURL(/\/tasks\/[0-9a-f-]+\/runs\/[0-9a-f-]+$/)
  await expect(page.locator('[data-run-id][data-selected="true"]')).toContainText('运行 #1')
  await expect(page.locator('[data-task-detail]')).toContainText('执行失败')
  await expect(page.locator('[data-token="total_tokens"]')).toHaveAttribute(
    'data-token-value',
    'unknown',
  )
  await expect(page.locator('[data-step-status="failed"]')).toContainText('首次计算')
  await expect(page.locator('[data-tool-result-id]')).toContainText('工具执行超时')
  // The failed run surfaces a real error summary with a locate entry.
  await expect(page.locator('[data-failure-summary]')).toContainText('工具执行超时')
  await page.getByRole('button', { name: '定位到执行步骤' }).click()
  await expect(page.locator('[data-step-status="failed"]')).toBeVisible()
  // Task-level final answer remains from the completed task, but the selected run is failed.
  await expect(page.locator('[data-final-answer="present"]')).toContainText('5187')

  // Switching back to the latest run keeps the historical run available.
  await page.locator('[data-run-id]', { hasText: '运行 #2' }).click()
  await expect(page.locator('[data-token="total_tokens"]')).toHaveAttribute(
    'data-token-value',
    '150',
  )
  await expect(page.locator('[data-failure-summary]')).toHaveCount(0)
})

test('shows multiple plan versions and every tool attempt', async ({ page, request }) => {
  const email = uniqueEmail('detail-plans')
  await registerUser(request, email)
  seedTaskStates(email, 'detail')
  await loginUi(page, email)
  await waitForToastsToClear(page)
  await page.getByRole('link', { name: /查看任务详情：.*详情任务/ }).click()

  await expect(page.locator('[data-plan-version]')).toHaveCount(2)
  await expect(page.locator('[data-plan-version="2"]')).toContainText('最新版本')
  await expect(page.locator('[data-plan-version="1"] [data-step-id]')).toHaveCount(0)
  await page.locator('[data-plan-version="1"] button').first().click()
  await expect(page.locator('[data-plan-version="1"] [data-step-id]')).toContainText(
    '计算表达式（计划 v1）',
  )

  const retried = page.locator('[data-tool-call-id]', { hasText: 'logical-call-1' })
  await expect(retried).toContainText('第 1 次尝试')
  await expect(retried).toContainText('第 2 次尝试')
  await expect(retried).toContainText('第 1 次尝试超时')
  await expect(retried.locator('[data-json-body]')).toHaveCount(0)
  await retried.locator('[data-json-toggle]', { hasText: '输出' }).last().click()
  await expect(retried).toContainText('5187')
})

test('cancels a real pending task and keeps execution history reachable', async ({
  page,
  request,
}) => {
  const email = uniqueEmail('detail-cancel')
  await registerUser(request, email)
  const token = await apiLogin(request, email)
  const task = await createTask(request, token, 'E2E 详情页取消任务')
  await loginUi(page, email)
  await waitForToastsToClear(page)
  await page.getByRole('link', { name: /任务管理/ }).click()
  await page.getByRole('link', { name: '查看详情' }).first().click()
  await expect(page.getByRole('heading', { level: 1, name: '任务详情' })).toBeVisible()
  await expect(page.locator('[data-task-detail]')).toContainText('待执行')
  await page.getByRole('button', { name: '取消任务' }).click()
  await expect(page.getByRole('dialog')).toBeVisible()
  await page.getByRole('button', { name: '确认取消' }).click()
  await expect(page.getByText('任务已取消。')).toBeVisible()
  await expect(page.locator('[data-task-detail]')).toContainText('已取消')
  await expect(page.getByRole('button', { name: '取消任务' })).toHaveCount(0)

  const response = await request.get(`${API}/tasks/${task.id}`, {
    headers: { Authorization: `Bearer ${token}` },
  })
  const body = await response.json()
  expect(body.data.status).toBe('cancelled')
})

test('shows the real seeded approval record for a waiting task', async ({ page, request }) => {
  const email = uniqueEmail('detail-approval')
  await registerUser(request, email)
  seedTaskStates(email, 'waiting_approval')
  await loginUi(page, email)
  await waitForToastsToClear(page)
  await page
    .getByRole('link', { name: /查看任务详情：/ })
    .first()
    .click()

  await expect(page.locator('[data-task-detail]')).toContainText('等待审批')
  await expect(page.getByText('等待人工审批', { exact: true })).toBeVisible()
  // The seeded approval is the only pending record with this task_id. The card must
  // associate it through the public task_id field, not invent one from a tool name.
  await expect(page.locator('[data-task-approval]')).toContainText('E2E 高风险工具审批')
  await expect(page.locator('[data-task-approval]')).toContainText('高风险')
  await expect(page.locator('[data-task-approval]')).toContainText('隔离测试夹具：等待人工审批')
  await expect(
    page.locator('[data-task-approval]').getByRole('button', { name: '批准' }),
  ).toBeVisible()
  await expect(
    page.locator('[data-task-approval]').getByRole('button', { name: '拒绝' }),
  ).toBeVisible()
  // No decision is submitted by this test; the task stays waiting_approval.
  await expect(page.getByText('工具尚未返回结果。')).toBeVisible()
})

test('a different user receives 404 for another user task and run', async ({ request }) => {
  const ownerEmail = uniqueEmail('detail-owner')
  const otherEmail = uniqueEmail('detail-other')
  await registerUser(request, ownerEmail)
  await registerUser(request, otherEmail)
  const ownerToken = await apiLogin(request, ownerEmail)
  const otherToken = await apiLogin(request, otherEmail)
  const task = await createTask(request, ownerToken, 'E2E 跨用户任务')

  const runs = await request.get(`${API}/tasks/${task.id}/runs`, {
    headers: { Authorization: `Bearer ${ownerToken}` },
  })
  const runsBody = await runs.json()
  const runId = runsBody.data.items[0].id as string

  const taskResponse = await request.get(`${API}/tasks/${task.id}`, {
    headers: { Authorization: `Bearer ${otherToken}` },
  })
  expect(taskResponse.status()).toBe(404)
  const runResponse = await request.get(`${API}/runs/${runId}`, {
    headers: { Authorization: `Bearer ${otherToken}` },
  })
  expect(runResponse.status()).toBe(404)
  const stepsResponse = await request.get(`${API}/runs/${runId}/steps`, {
    headers: { Authorization: `Bearer ${otherToken}` },
  })
  expect(stepsResponse.status()).toBe(404)
})

test('task detail API failure shows a retryable error, not an empty page', async ({
  page,
  request,
}) => {
  const email = uniqueEmail('detail-error')
  await registerUser(request, email)
  const token = await apiLogin(request, email)
  const task = await createTask(request, token, 'E2E 详情错误状态')
  await loginUi(page, email)
  await waitForToastsToClear(page)

  await page.route(`**/api/v1/tasks/${task.id}`, async (route) => {
    await route.fulfill({
      status: 500,
      contentType: 'application/json',
      body: JSON.stringify({ code: 50001, message: 'internal error', details: null }),
    })
  })

  await page.getByRole('link', { name: /任务管理/ }).click()
  await page.getByRole('link', { name: '查看详情' }).first().click()
  await expect(page.getByText('任务详情加载失败')).toBeVisible()
  await expect(page.getByRole('button', { name: '重试' })).toBeVisible()
  await expect(page.getByText('任务不存在或无权访问')).toHaveCount(0)
})

test('execution log page selects a task instead of fabricating a global log', async ({
  page,
  request,
}) => {
  const emptyEmail = uniqueEmail('logs-empty')
  await registerUser(request, emptyEmail)
  await loginUi(page, emptyEmail)
  await waitForToastsToClear(page)
  await page.getByRole('link', { name: /执行日志/ }).click()
  await expect(page.getByRole('heading', { level: 1, name: '执行日志' })).toBeVisible()
  await expect(page.getByText('还没有可查看的任务')).toBeVisible()
  await expect(page.getByText('创建任务后，可在此选择任务并查看其 Run 执行记录。')).toBeVisible()

  const email = uniqueEmail('logs-select')
  await registerUser(request, email)
  seedTaskStates(email, 'detail')
  await loginUi(page, email)
  await waitForToastsToClear(page)
  await page.getByRole('link', { name: /执行日志/ }).click()
  await expect(page.locator('[data-log-task-id]')).toContainText('详情任务')
  await page.locator('[data-log-task-id]').first().click()
  await expect(page.getByRole('heading', { level: 1, name: '任务详情' })).toBeVisible()
  await expect(page.locator('[data-run-id]').first()).toBeVisible()
})

test('refreshing a protected page returns to login because tokens stay in memory', async ({
  page,
  request,
}) => {
  const email = uniqueEmail('detail-reload')
  await registerUser(request, email)
  seedTaskStates(email, 'detail')
  await loginUi(page, email)
  await waitForToastsToClear(page)
  await page
    .getByRole('link', { name: /查看任务详情：/ })
    .first()
    .click()
  await expect(page.getByRole('heading', { level: 1, name: '任务详情' })).toBeVisible()

  await page.reload()
  await expect(page).toHaveURL(/\/login/)
  const storage = await page.evaluate(() => ({
    local: Object.fromEntries(Object.entries(localStorage)),
    session: Object.fromEntries(Object.entries(sessionStorage)),
  }))
  expect(Object.keys(storage.local).every((key) => key === 'taskforge.theme')).toBe(true)
  expect(Object.keys(storage.session)).toEqual([])
})

test('detail and login screenshots in light, dark and mobile layouts', async ({
  page,
  request,
}) => {
  const email = uniqueEmail('detail-visual')
  await registerUser(request, email)
  const seeded = seedTaskStates(email, 'detail')
  const taskId = seeded.detail
  expect(taskId).toBeTruthy()

  await page.goto('/login')
  await page.getByRole('radio', { name: '浅色模式' }).click()
  await expect(page.locator('html')).not.toHaveClass(/dark/)
  await capture(page, `${SCREENSHOT_DIR}/login-light.png`)
  await page.getByRole('radio', { name: '深色模式' }).click()
  await capture(page, `${SCREENSHOT_DIR}/login-dark.png`)

  await loginUi(page, email)
  await waitForToastsToClear(page)
  await page.getByRole('link', { name: /查看任务详情：.*详情任务/ }).click()
  await expect(page.getByRole('heading', { level: 1, name: '任务详情' })).toBeVisible()
  await expect(page.locator('[data-plan-version="2"]')).toBeVisible()
  await page.getByRole('radio', { name: '浅色模式' }).click()
  await expect(page.locator('html')).not.toHaveClass(/dark/)
  await waitForRouteTransition(page)
  await capture(page, `${SCREENSHOT_DIR}/task-detail-light.png`)
  await page
    .locator('[data-tool-call-id]')
    .first()
    .screenshot({
      path: `${SCREENSHOT_DIR}/tool-io-light.png`,
      animations: 'disabled',
    })
  await page.locator('[data-final-answer="present"]').screenshot({
    path: `${SCREENSHOT_DIR}/final-answer-light.png`,
    animations: 'disabled',
  })
  await page.locator('[data-plan-version="1"] button').first().click()
  await capture(page, `${SCREENSHOT_DIR}/multi-version-plan-light.png`)

  await page.getByRole('radio', { name: '深色模式' }).click()
  await expect(page.locator('html')).toHaveClass(/dark/)
  await capture(page, `${SCREENSHOT_DIR}/task-detail-dark.png`)

  await page.setViewportSize({ width: 390, height: 844 })
  await page.getByRole('radio', { name: '浅色模式' }).click()
  await capture(page, `${SCREENSHOT_DIR}/task-detail-mobile.png`)
  const overflowsHorizontally = await page.evaluate(
    () => document.documentElement.scrollWidth > document.documentElement.clientWidth,
  )
  expect(overflowsHorizontally).toBe(false)

  const approvalEmail = uniqueEmail('detail-visual-approval')
  await registerUser(request, approvalEmail)
  seedTaskStates(approvalEmail, 'waiting_approval')
  await page.setViewportSize({ width: 1440, height: 1000 })
  await loginUi(page, approvalEmail)
  await waitForToastsToClear(page)
  await page
    .getByRole('link', { name: /查看任务详情：/ })
    .first()
    .click()
  await expect(page.getByText('等待人工审批', { exact: true })).toBeVisible()
  await expect(page.locator('[data-step-status]').first()).toBeVisible()
  await expect(page.locator('[data-tool-call-id]').first()).toBeVisible()
  await capture(page, `${SCREENSHOT_DIR}/waiting-approval-light.png`)
})
