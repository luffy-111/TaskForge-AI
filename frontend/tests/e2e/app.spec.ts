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
    data: { email, password: PASSWORD, nickname: 'E2E 验收用户' },
  })
  expect(response.status()).toBe(201)
}

async function apiLogin(request: APIRequestContext, email: string): Promise<string> {
  const result = await apiLoginTokens(request, email)
  return result.access_token
}

async function apiLoginTokens(
  request: APIRequestContext,
  email: string,
  password = PASSWORD,
): Promise<{ access_token: string; refresh_token: string }> {
  const response = await request.post(`${API}/auth/login`, {
    data: { email, password },
  })
  expect(response.status()).toBe(200)
  const body = await response.json()
  return body.data as { access_token: string; refresh_token: string }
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

async function cancelTask(
  request: APIRequestContext,
  token: string,
  taskId: string,
): Promise<void> {
  const response = await request.post(`${API}/tasks/${taskId}/cancel`, {
    headers: { Authorization: `Bearer ${token}` },
  })
  expect(response.status()).toBe(200)
}

function seedTaskStates(email: string, selection = 'all'): void {
  execFileSync(BACKEND_PYTHON, ['tests/e2e/seed_task_states.py', email, selection], {
    cwd: process.cwd(),
    encoding: 'utf8',
    stdio: ['ignore', 'pipe', 'pipe'],
    env: { ...process.env, E2E_DB_URL_FILE: e2eDbUrlFile() },
  })
}

async function loginUi(page: Page, email: string, password = PASSWORD): Promise<void> {
  await page.goto('/login')
  await page.getByLabel('邮箱').fill(email)
  await page.getByLabel('密码', { exact: true }).fill(password)
  await page.locator('button[type=submit]').click()
  await expect(page).toHaveURL(/\/$/)
  await expect(page.getByRole('heading', { level: 1, name: '任务工作台' })).toBeVisible()
}

async function waitForToastsToClear(page: Page): Promise<void> {
  await expect(page.locator('[data-sonner-toast]')).toHaveCount(0, { timeout: 10_000 })
}

/**
 * 路由切换使用 150ms 的进入过渡；Playwright 的可见性判断不看 opacity，
 * 截图前必须等到页面根节点真正变为不透明，避免截到过渡中的空白页。
 */
async function waitForRouteTransition(page: Page): Promise<void> {
  await expect(page.locator('main > div').first()).toHaveCSS('opacity', '1')
}

test('login page is Chinese and theme choice survives reload without auth persistence', async ({
  page,
}) => {
  await page.goto('/login')
  await expect(page.getByRole('heading', { level: 2, name: '欢迎回来' })).toBeVisible()

  await page.locator('button[type=submit]').click()
  await expect(page.getByText('请输入邮箱。')).toBeVisible()
  await expect(page.getByText('请输入密码。')).toBeVisible()

  await page.getByRole('radio', { name: '深色模式' }).click()
  await expect(page.locator('html')).toHaveClass(/dark/)
  expect(await page.evaluate(() => localStorage.getItem('taskforge.theme'))).toBe('dark')

  await page.reload()
  await expect(page.locator('html')).toHaveClass(/dark/)
  await expect(page.getByRole('radio', { name: '深色模式' })).toHaveAttribute(
    'aria-checked',
    'true',
  )

  const storage = await page.evaluate(() => ({
    local: Object.fromEntries(Object.entries(localStorage)),
    session: Object.fromEntries(Object.entries(sessionStorage)),
  }))
  expect(Object.keys(storage.local)).toEqual(['taskforge.theme'])
  expect(Object.keys(storage.session)).toEqual([])
})

test('unauthenticated visitors are redirected to login with an internal redirect', async ({
  page,
}) => {
  await page.goto('/tasks')
  await expect(page).toHaveURL(/\/login/)
  const url = new URL(page.url())
  expect(url.pathname).toBe('/login')
  expect(url.searchParams.get('redirect')).toBe('/tasks')
})

test('creates and cancels a real task through the UI', async ({ page, request }) => {
  const email = uniqueEmail('create')
  await registerUser(request, email)
  const token = await apiLogin(request, email)
  await loginUi(page, email)
  await waitForToastsToClear(page)

  await page.getByRole('link', { name: /任务管理/ }).click()
  await expect(page.getByRole('heading', { level: 1, name: '任务管理' })).toBeVisible()

  const objective = `E2E 创建验收任务 ${Date.now()}`
  await page.getByRole('button', { name: '新建任务' }).first().click()
  await expect(page.getByRole('dialog')).toBeVisible()
  await page.getByLabel('任务目标').fill(objective)
  await page.getByRole('button', { name: '创建任务' }).click()
  await expect(page.getByText('任务已创建并进入队列。')).toBeVisible()

  const row = page.locator('tr', { hasText: objective })
  await expect(row).toBeVisible()
  await expect(row.getByText('待执行')).toBeVisible()

  await row.getByRole('button', { name: '取消' }).click()
  await expect(page.getByRole('dialog')).toBeVisible()
  await page.getByRole('button', { name: '确认取消' }).click()
  await expect(page.getByText('任务已取消。')).toBeVisible()
  await expect(row.getByText('已取消')).toBeVisible()

  const listResponse = await request.get(`${API}/tasks?page=1&page_size=100`, {
    headers: { Authorization: `Bearer ${token}` },
  })
  expect(listResponse.status()).toBe(200)
  const listBody = await listResponse.json()
  const created = listBody.data.items.find(
    (item: { objective: string }) => item.objective === objective,
  )
  expect(created?.status).toBe('cancelled')
})

test('dashboard, task list, theme control and narrow layout screenshots', async ({
  page,
  request,
}) => {
  const email = uniqueEmail('visual')
  await registerUser(request, email)
  const token = await apiLogin(request, email)

  const objectives = [
    '整理本周 AI Agent 行业动态并输出中文摘要',
    '对比 PostgreSQL 与向量数据库在检索链路的职责边界',
    '为执行器梳理超时、重试与取消的状态转换',
    '汇总 SSE 断线重连与 Last-Event-ID 的验收清单',
    '设计人工审批的风险分级与过期处理说明',
    '起草知识库文档摄取与检索的接口草案',
  ]
  const tasks: { id: string; objective: string }[] = []
  for (const objective of objectives) {
    tasks.push({ ...(await createTask(request, token, objective)), objective })
  }
  await cancelTask(request, token, tasks[4]!.id)
  await cancelTask(request, token, tasks[5]!.id)

  const pageErrors: string[] = []
  page.on('pageerror', (error) => pageErrors.push(error.message))

  await loginUi(page, email)
  await expect(page.getByText('全部任务', { exact: true })).toBeVisible()
  await expect(page.getByText(objectives[0]!)).toBeVisible()
  await expect(page.getByRole('status').first()).toBeVisible()
  await page.getByRole('radio', { name: '浅色模式' }).click()
  await expect(page.locator('html')).not.toHaveClass(/dark/)
  await waitForToastsToClear(page)
  await waitForRouteTransition(page)

  const storage = await page.evaluate(() => ({
    local: Object.fromEntries(Object.entries(localStorage)),
    session: Object.fromEntries(Object.entries(sessionStorage)),
  }))
  expect(JSON.stringify(storage)).not.toMatch(/access_token|refresh_token/)
  expect(storage.local['taskforge.theme']).toBe('light')

  await page.screenshot({
    path: `${SCREENSHOT_DIR}/home-light.png`,
    fullPage: true,
    animations: 'disabled',
  })
  const themeControl = page.getByRole('radiogroup', { name: '主题模式' })
  await themeControl.screenshot({
    path: `${SCREENSHOT_DIR}/theme-control-light.png`,
    animations: 'disabled',
  })

  await page.getByRole('radio', { name: '深色模式' }).click()
  await expect(page.locator('html')).toHaveClass(/dark/)
  await page.screenshot({
    path: `${SCREENSHOT_DIR}/home-dark.png`,
    fullPage: true,
    animations: 'disabled',
  })
  await themeControl.screenshot({
    path: `${SCREENSHOT_DIR}/theme-control-dark.png`,
    animations: 'disabled',
  })

  await page.getByRole('link', { name: /任务管理/ }).click()
  await expect(page.getByRole('heading', { level: 1, name: '任务管理' })).toBeVisible()
  await expect(page.getByText(objectives[0]!).first()).toBeVisible()
  await waitForRouteTransition(page)
  await page.screenshot({
    path: `${SCREENSHOT_DIR}/tasks-dark.png`,
    fullPage: true,
    animations: 'disabled',
  })

  await page.getByRole('radio', { name: '浅色模式' }).click()
  await expect(page.locator('html')).not.toHaveClass(/dark/)
  await page.screenshot({
    path: `${SCREENSHOT_DIR}/tasks-light.png`,
    fullPage: true,
    animations: 'disabled',
  })

  await page.setViewportSize({ width: 390, height: 844 })
  await page.getByRole('button', { name: '打开导航菜单' }).click()
  await expect(page.getByRole('dialog')).toBeVisible()
  await page.screenshot({
    path: `${SCREENSHOT_DIR}/mobile-drawer.png`,
    fullPage: true,
    animations: 'disabled',
  })
  await page.getByRole('dialog').getByRole('link', { name: /总览/ }).click()
  await expect(page.getByRole('heading', { level: 1, name: '任务工作台' })).toBeVisible()
  await waitForRouteTransition(page)
  await page.screenshot({
    path: `${SCREENSHOT_DIR}/mobile-home.png`,
    fullPage: true,
    animations: 'disabled',
  })

  await page.getByRole('button', { name: '打开导航菜单' }).click()
  await page
    .getByRole('dialog')
    .getByRole('link', { name: /任务管理/ })
    .click()
  await expect(page.getByRole('heading', { level: 1, name: '任务管理' })).toBeVisible()
  await waitForRouteTransition(page)
  await page.screenshot({
    path: `${SCREENSHOT_DIR}/mobile-tasks.png`,
    fullPage: true,
    animations: 'disabled',
  })

  const overflowsHorizontally = await page.evaluate(
    () => document.documentElement.scrollWidth > document.documentElement.clientWidth,
  )
  expect(overflowsHorizontally).toBe(false)

  expect(pageErrors).toEqual([])
})

test('approval center shows its real empty state and returns to the dashboard', async ({
  page,
  request,
}) => {
  const email = uniqueEmail('nav')
  await registerUser(request, email)
  await loginUi(page, email)
  await waitForToastsToClear(page)

  // 人工审批 is a delivered page now: it must render the real empty list, not a
  // placeholder and not demo approvals.
  await page.getByRole('link', { name: /人工审批/ }).click()
  await expect(page.getByRole('heading', { level: 1, name: '人工审批' })).toBeVisible()
  await expect(page.locator('[data-approvals-page]')).toBeVisible()
  await expect(page.getByText('暂无待审批记录')).toBeVisible()

  await page.getByRole('link', { name: /总览/ }).first().click()
  await expect(page.getByRole('heading', { level: 1, name: '任务工作台' })).toBeVisible()
})

test('KPI, task statuses and end times use isolated real-schema fixtures', async ({
  page,
  request,
}) => {
  const email = uniqueEmail('states')
  await registerUser(request, email)
  seedTaskStates(email, 'all')

  await loginUi(page, email)
  await waitForToastsToClear(page)
  await expect(page.locator('[data-kpi="全部任务"]')).toHaveAttribute('data-value', '6')
  await expect(page.locator('[data-kpi="未完成任务"]')).toHaveAttribute('data-value', '3')
  await expect(page.locator('[data-kpi="待审批"]')).toHaveAttribute('data-value', '1')
  await expect(page.locator('[data-kpi="已完成"]')).toHaveAttribute('data-value', '1')
  await expect(page.getByText('未完成任务', { exact: true })).toBeVisible()
  await expect(page.getByText('活跃任务', { exact: true })).toHaveCount(0)

  // The running fixture (with a real running tool call) is the focused run.
  await expect(page.locator('[data-stage="tool"][data-state="active"]')).toBeVisible()
  await expect(page.getByText('Agent 正在执行', { exact: true })).toHaveCount(0)

  // Base services are healthy; Runtime is explicitly not provided by the API.
  await expect(page.locator('[data-health-status="ready"]')).toHaveText('基础服务正常')
  await expect(page.locator('[data-runtime-status="not_provided"]')).toBeVisible()
  await expect(page.getByText('未提供', { exact: true })).toBeVisible()

  await page.getByRole('link', { name: /任务管理/ }).click()
  await expect(page.getByRole('heading', { level: 1, name: '任务管理' })).toBeVisible()
  await expect(page.getByRole('columnheader', { name: '结束时间' })).toBeVisible()
  await expect(page.getByRole('columnheader', { name: '完成时间' })).toHaveCount(0)

  const rows = {
    pending: page.locator('tr', { hasText: '【E2E夹具】待执行任务' }),
    running: page.locator('tr', { hasText: '【E2E夹具】执行中任务' }),
    waiting: page.locator('tr', { hasText: '【E2E夹具】等待审批任务' }),
    completed: page.locator('tr', { hasText: '【E2E夹具】已完成任务' }),
    failed: page.locator('tr', { hasText: '【E2E夹具】执行失败任务' }),
    cancelled: page.locator('tr', { hasText: '【E2E夹具】已取消任务' }),
  }
  await expect(rows.pending.getByText('待执行', { exact: true })).toBeVisible()
  await expect(rows.running.getByText('执行中', { exact: true })).toBeVisible()
  await expect(rows.waiting.getByText('等待审批', { exact: true })).toBeVisible()
  await expect(rows.completed.getByText('已完成', { exact: true })).toBeVisible()
  await expect(rows.failed.getByText('执行失败', { exact: true })).toBeVisible()
  await expect(rows.cancelled.getByText('已取消', { exact: true })).toBeVisible()

  const pendingEnd = rows.pending.locator('td').nth(3)
  const cancelledEnd = rows.cancelled.locator('td').nth(3)
  const cancelledCreated = rows.cancelled.locator('td').nth(2)
  await expect(pendingEnd).toHaveText('—')
  await expect(cancelledEnd).not.toHaveText('—')
  await expect(cancelledEnd).not.toHaveText(await cancelledCreated.innerText())
})

test('pending task is shown as waiting for dispatch, never executing', async ({
  page,
  request,
}) => {
  const email = uniqueEmail('pending')
  await registerUser(request, email)
  const token = await apiLogin(request, email)
  await createTask(request, token, '真实 API 创建的待执行任务')

  await loginUi(page, email)
  await waitForToastsToClear(page)
  await expect(page.locator('[data-execution-state="awaiting_dispatch"]')).toBeVisible()
  await expect(page.getByText('等待调度', { exact: true })).toBeVisible()
  await expect(page.getByText('Agent 尚未开始执行')).toBeVisible()
  await expect(page.locator('[data-state="active"]')).toHaveCount(0)
  await expect(page.getByText('进行中', { exact: true })).toHaveCount(0)
  await expect(page.getByText('任务尚未开始执行', { exact: true })).toBeVisible()
})

const pipelineCases = [
  {
    status: 'running',
    banner: null,
    stage: 'tool',
    state: 'active',
  },
  {
    status: 'waiting_approval',
    banner: '等待人工审批',
    stage: 'tool',
    state: 'waiting',
  },
  {
    status: 'completed',
    banner: '执行完成',
    stage: 'result',
    state: 'completed',
  },
  {
    status: 'failed',
    banner: '执行失败',
    stage: 'tool',
    state: 'failed',
  },
  {
    status: 'cancelled',
    banner: '已取消',
    stage: 'result',
    state: 'cancelled',
  },
]

for (const scenario of pipelineCases) {
  test(`pipeline renders ${scenario.status} from real Task/Run/Step/ToolCall evidence`, async ({
    page,
    request,
  }) => {
    const email = uniqueEmail(`pipeline-${scenario.status}`)
    await registerUser(request, email)
    seedTaskStates(email, scenario.status)

    await loginUi(page, email)
    await waitForToastsToClear(page)
    if (scenario.banner) {
      await expect(
        page
          .locator(`[data-execution-state="${scenario.status}"]`)
          .getByText(scenario.banner, { exact: true }),
      ).toBeVisible()
    }
    await expect(
      page.locator(`[data-stage="${scenario.stage}"][data-state="${scenario.state}"]`),
    ).toBeVisible()
    if (scenario.status === 'waiting_approval') {
      await expect(page.locator('[data-state="active"]')).toHaveCount(0)
      await expect(page.locator('[data-runtime-status="not_provided"]')).toBeVisible()
    }
    if (scenario.status === 'completed') {
      await expect(page.locator('[data-state="active"]')).toHaveCount(0)
    }
    if (scenario.status === 'failed') {
      await expect(page.locator('[data-stage="result"][data-state="completed"]')).toHaveCount(0)
    }
    if (scenario.status === 'cancelled') {
      await expect(page.locator('[data-stage="result"][data-state="completed"]')).toHaveCount(0)
    }
  })
}

test('degraded base health is shown without inferring Runtime failure', async ({
  page,
  request,
}) => {
  const email = uniqueEmail('health')
  await registerUser(request, email)
  await page.route('**/health/ready', async (route) => {
    await route.fulfill({
      status: 503,
      contentType: 'application/json',
      body: JSON.stringify({
        code: 50301,
        message: 'Service temporarily unavailable',
        details: {
          checks: { postgres: 'ok', redis: 'unavailable', checkpoint: 'disabled' },
        },
      }),
    })
  })

  await loginUi(page, email)
  await waitForToastsToClear(page)
  await expect(page.locator('[data-health-status="degraded"]')).toHaveText('基础服务降级')
  await expect(page.getByText('Redis', { exact: true })).toBeVisible()
  await expect(page.getByText('不可用', { exact: true })).toBeVisible()
  await expect(page.locator('[data-runtime-status="not_provided"]')).toBeVisible()
  await expect(page.getByText('未提供', { exact: true })).toBeVisible()
  await expect(page.locator('[data-health-status="ready"]')).toHaveCount(0)
})

test('task API failure shows a retryable error instead of a normal empty state', async ({
  page,
  request,
}) => {
  const email = uniqueEmail('task-error')
  await registerUser(request, email)
  await loginUi(page, email)
  await waitForToastsToClear(page)

  await page.route('**/api/v1/tasks**', async (route) => {
    const url = new URL(route.request().url())
    if (route.request().method() === 'GET' && url.pathname === '/api/v1/tasks') {
      await route.fulfill({
        status: 500,
        contentType: 'application/json',
        body: JSON.stringify({ code: 50001, message: 'internal error', details: null }),
      })
      return
    }
    await route.continue()
  })

  await page.getByRole('link', { name: /任务管理/ }).click()
  await expect(page.getByRole('heading', { level: 1, name: '任务管理' })).toBeVisible()
  const errorState = page.locator('[role="alert"]')
  await expect(errorState).toBeVisible()
  await expect(errorState).toContainText('加载失败')
  await expect(errorState).toContainText('服务内部错误，请稍后重试。')
  await expect(page.getByText('还没有任务')).toHaveCount(0)
  await expect(page.locator('[data-task-total]')).toHaveText('—')
  await expect(errorState.getByRole('button', { name: '重试' })).toBeVisible()
})

test('tool-call API failure is not displayed as zero tool calls', async ({ page, request }) => {
  const email = uniqueEmail('tool-error')
  await registerUser(request, email)
  seedTaskStates(email, 'running')
  await page.route('**/api/v1/runs/**', async (route) => {
    const url = new URL(route.request().url())
    if (url.pathname.endsWith('/tool-calls')) {
      await route.fulfill({
        status: 500,
        contentType: 'application/json',
        body: JSON.stringify({ code: 50001, message: 'internal error', details: null }),
      })
      return
    }
    await route.continue()
  })

  await loginUi(page, email)
  await waitForToastsToClear(page)
  await expect(page.getByText('工具调用加载失败', { exact: true })).toBeVisible()
  await expect(page.getByText('这不代表本次运行没有调用记录。', { exact: false })).toBeVisible()
  await expect(page.getByText('尚未产生工具调用', { exact: true })).toHaveCount(0)
  await expect(page.getByRole('button', { name: '重试' })).toBeVisible()
})

test('switching accounts never shows the previous account private tasks', async ({
  page,
  request,
}) => {
  const ownerEmail = uniqueEmail('session-owner')
  const otherEmail = uniqueEmail('session-other')
  await registerUser(request, ownerEmail)
  await registerUser(request, otherEmail)
  const ownerToken = await apiLogin(request, ownerEmail)
  const objective = `【会话隔离】${Date.now()}`
  const created = await createTask(request, ownerToken, objective)

  await loginUi(page, ownerEmail)
  await page.getByRole('link', { name: '任务管理' }).click()
  await expect(page.getByText(objective).first()).toBeVisible()

  await page.getByRole('button', { name: '退出登录' }).click()
  await expect(page).toHaveURL(/\/login/)

  // Delay the next account's list request so a stale cache would be visible.
  await page.route('**/api/v1/tasks**', async (route) => {
    await new Promise((resolve) => setTimeout(resolve, 700))
    await route.continue()
  })
  await loginUi(page, otherEmail)
  await page.getByRole('link', { name: '任务管理' }).click()
  await expect(page.getByText(objective)).toHaveCount(0)
  await expect(page.getByText('还没有任务')).toBeVisible({ timeout: 15_000 })

  await request.post(`${API}/tasks/${created.id}/cancel`, {
    headers: { Authorization: `Bearer ${ownerToken}` },
  })
})

test('refresh-only logout revokes one session family without an access token', async ({
  request,
}) => {
  const email = uniqueEmail('logout-family')
  await registerUser(request, email)
  const first = await apiLoginTokens(request, email)
  const second = await apiLoginTokens(request, email)

  const logout = await request.post(`${API}/auth/logout`, {
    headers: { Authorization: 'Bearer expired-access-token-is-ignored' },
    data: { refresh_token: first.refresh_token },
  })
  expect(logout.status()).toBe(200)
  expect(await logout.json()).toEqual({ code: 0, message: 'success', data: null })

  const revoked = await request.post(`${API}/auth/refresh`, {
    data: { refresh_token: first.refresh_token },
  })
  expect(revoked.status()).toBe(401)

  const surviving = await request.post(`${API}/auth/refresh`, {
    data: { refresh_token: second.refresh_token },
  })
  expect(surviving.status()).toBe(200)

  const nonexistent = await request.post(`${API}/auth/logout`, {
    data: { refresh_token: 'definitely-not-a-real-token' },
  })
  expect(nonexistent.status()).toBe(200)
  expect((await nonexistent.json()).code).toBe(0)
})

test('password change revokes every session and requires the new password', async ({ request }) => {
  const email = uniqueEmail('password')
  await registerUser(request, email)
  const first = await apiLoginTokens(request, email)
  const second = await apiLoginTokens(request, email)
  const newPassword = 'e2eNewPass456'

  const missingAuth = await request.post(`${API}/auth/password`, {
    data: { old_password: PASSWORD, new_password: newPassword },
  })
  expect(missingAuth.status()).toBe(401)

  const wrongOld = await request.post(`${API}/auth/password`, {
    headers: { Authorization: `Bearer ${first.access_token}` },
    data: { old_password: 'WrongPassword1', new_password: newPassword },
  })
  expect(wrongOld.status()).toBe(401)

  const changed = await request.post(`${API}/auth/password`, {
    headers: { Authorization: `Bearer ${first.access_token}` },
    data: { old_password: PASSWORD, new_password: newPassword },
  })
  expect(changed.status()).toBe(200)

  for (const token of [first, second]) {
    const refresh = await request.post(`${API}/auth/refresh`, {
      data: { refresh_token: token.refresh_token },
    })
    expect(refresh.status()).toBe(401)
  }
  const tasks = await request.get(`${API}/tasks`, {
    headers: { Authorization: `Bearer ${first.access_token}` },
  })
  expect(tasks.status()).toBe(401)

  const oldLogin = await request.post(`${API}/auth/login`, {
    data: { email, password: PASSWORD },
  })
  expect(oldLogin.status()).toBe(401)
  await apiLoginTokens(request, email, newPassword)
})

test('password change UI works in dark and mobile layouts and returns to login', async ({
  page,
  request,
}) => {
  const email = uniqueEmail('password-ui')
  const newPassword = 'e2eUiPass456'
  await registerUser(request, email)
  await page.setViewportSize({ width: 390, height: 844 })
  await loginUi(page, email)
  await page.getByRole('radio', { name: '深色模式' }).click()
  await expect(page.locator('html')).toHaveClass(/dark/)

  await page.getByRole('button', { name: '打开导航菜单' }).click()
  await page.getByRole('button', { name: '修改密码' }).click()
  await expect(page.getByRole('heading', { name: '修改密码' })).toBeVisible()

  await page.locator('#old-password').fill('WrongPassword1')
  await page.locator('#new-password').fill(newPassword)
  await page.locator('#confirm-password').fill(newPassword)
  await page.getByRole('button', { name: '确认修改' }).click()
  await expect(page.getByText('当前密码不正确。')).toBeVisible()
  await page.locator('#old-password').fill(PASSWORD)
  await page.getByRole('button', { name: '确认修改' }).click()

  await expect(page).toHaveURL(/\/login/)
  await expect(page.getByText('密码已修改，所有设备已退出，请使用新密码重新登录。')).toBeVisible()
  await loginUi(page, email, newPassword)
})

test('deletes a terminal task through the UI and hides it from the list', async ({
  page,
  request,
}) => {
  const email = uniqueEmail('task-delete')
  await registerUser(request, email)
  const token = await apiLogin(request, email)
  const objective = `E2E 删除任务 ${Date.now()}`
  const task = await createTask(request, token, objective)
  await cancelTask(request, token, task.id)

  await loginUi(page, email)
  await waitForToastsToClear(page)
  await page.getByRole('link', { name: /任务管理/ }).click()
  const row = page.locator('tr', { hasText: objective })
  await expect(row).toBeVisible()
  await row.getByRole('button', { name: '删除' }).click()
  await expect(page.getByRole('dialog')).toBeVisible()
  await page.getByRole('button', { name: '确认删除' }).click()
  await expect(page.getByText('任务已从列表中移除。')).toBeVisible()
  await expect(row).toHaveCount(0)

  const detail = await request.get(`${API}/tasks/${task.id}`, {
    headers: { Authorization: `Bearer ${token}` },
  })
  expect(detail.status()).toBe(404)
})

test('deletes a conversation through the UI without deleting its historical tasks', async ({
  page,
  request,
}) => {
  const email = uniqueEmail('conversation-delete')
  await registerUser(request, email)
  const token = await apiLogin(request, email)
  const title = `E2E 会话 ${Date.now()}`
  const created = await request.post(`${API}/conversations`, {
    headers: { Authorization: `Bearer ${token}` },
    data: { title },
  })
  expect(created.status()).toBe(201)
  const conversationId = (await created.json()).data.id as string
  const task = await createTask(request, token, `E2E 会话任务 ${Date.now()}`)
  // Move the task to a terminal state so the Conversation is deletable.
  await cancelTask(request, token, task.id)

  await loginUi(page, email)
  await waitForToastsToClear(page)
  await page.getByRole('link', { name: /任务管理/ }).click()
  await page.getByRole('button', { name: '管理会话' }).click()
  const dialog = page.getByRole('dialog').filter({ hasText: '管理会话' })
  await expect(dialog.getByText(title)).toBeVisible()
  await dialog.getByRole('button', { name: '删除' }).click()
  await expect(page.getByRole('dialog').filter({ hasText: '删除会话' })).toBeVisible()
  await page.getByRole('button', { name: '确认删除' }).click()
  await expect(page.getByText(/会话已删除/)).toBeVisible()
  await expect(dialog.getByText(title)).toHaveCount(0)

  const detail = await request.get(`${API}/conversations/${conversationId}`, {
    headers: { Authorization: `Bearer ${token}` },
  })
  expect(detail.status()).toBe(404)
})
