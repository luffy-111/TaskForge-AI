import { mkdirSync } from 'node:fs'
import { resolve } from 'node:path'
import { expect, test, type APIRequestContext, type Page } from '@playwright/test'

const RUNTIME_API = process.env.E2E_RUNTIME_API_URL ?? 'http://127.0.0.1:8101/api/v1'
const PASSWORD = 'e2ePass123'
const SCREENSHOT_DIR = resolve('../docs/screenshots/04-c-3')

mkdirSync(SCREENSHOT_DIR, { recursive: true })

const APPROVAL_OBJECTIVE =
  '请使用需要人工审批的受控工具 test_approval_tool 处理值 approved-test-value，并给出最终结果。'
const SLOW_OBJECTIVE = '慢速实时验收：使用 calculator 计算 (128 * 36) + 579，并给出最终结果。'

interface Envelope<T> {
  data: T
}

interface TaskData {
  id: string
  status: string
  final_answer: string | null
}

interface RunData {
  id: string
  status: string
  task_id: string
}

interface ApprovalData {
  id: string
  task_id: string
  status: string
  title: string
  risk_level: string
  request_data: Record<string, unknown>
  decision_reason: string | null
}

interface PageData<T> {
  items: T[]
  total: number
  total_pages: number
}

interface StepData {
  id: string
  logical_id: string
  status: string
}

interface CallData {
  id: string
  tool_name: string
  status: string
}

interface ResultData {
  tool_call_id: string
  outcome: string
  output: unknown
  error_type: string | null
}

interface CapturedRequest {
  url: string
  headers: Record<string, string>
}

function uniqueEmail(prefix: string): string {
  return `${prefix}.${Date.now()}.${Math.random().toString(36).slice(2, 8)}@example.com`
}

function authHeaders(token: string): Record<string, string> {
  return { Authorization: `Bearer ${token}` }
}

async function register(
  request: APIRequestContext,
  email: string,
  nickname: string,
): Promise<void> {
  const response = await request.post(`${RUNTIME_API}/auth/register`, {
    data: { email, password: PASSWORD, nickname },
  })
  expect(response.status()).toBe(201)
}

async function login(request: APIRequestContext, email: string): Promise<string> {
  const response = await request.post(`${RUNTIME_API}/auth/login`, {
    data: { email, password: PASSWORD },
  })
  expect(response.status()).toBe(200)
  const body = (await response.json()) as Envelope<{ access_token: string }>
  return body.data.access_token
}

async function ensureUser(
  request: APIRequestContext,
  prefix: string,
): Promise<{ email: string; headers: Record<string, string> }> {
  const email = uniqueEmail(prefix)
  await register(request, email, `E2E ${prefix}`)
  const token = await login(request, email)
  return { email, headers: authHeaders(token) }
}

async function createTask(
  request: APIRequestContext,
  headers: Record<string, string>,
  objective: string,
): Promise<string> {
  const response = await request.post(`${RUNTIME_API}/tasks`, {
    headers: { ...headers, 'Idempotency-Key': crypto.randomUUID() },
    data: { objective },
  })
  expect(response.status()).toBe(201)
  const body = (await response.json()) as Envelope<TaskData>
  return body.data.id
}

async function getTask(
  request: APIRequestContext,
  headers: Record<string, string>,
  taskId: string,
): Promise<TaskData> {
  const response = await request.get(`${RUNTIME_API}/tasks/${taskId}`, { headers })
  expect(response.status()).toBe(200)
  return ((await response.json()) as Envelope<TaskData>).data
}

async function waitTask(
  request: APIRequestContext,
  headers: Record<string, string>,
  taskId: string,
  statuses: string[],
  timeout = 90_000,
): Promise<TaskData> {
  const deadline = Date.now() + timeout
  let last = 'unknown'
  while (Date.now() < deadline) {
    const task = await getTask(request, headers, taskId)
    last = task.status
    if (statuses.includes(task.status)) {
      return task
    }
    await new Promise((resolveDelay) => setTimeout(resolveDelay, 300))
  }
  throw new Error(`task ${taskId} did not reach ${statuses.join(', ')}; last=${last}`)
}

async function listTaskRuns(
  request: APIRequestContext,
  headers: Record<string, string>,
  taskId: string,
): Promise<PageData<RunData>> {
  const response = await request.get(`${RUNTIME_API}/tasks/${taskId}/runs`, { headers })
  expect(response.status()).toBe(200)
  return ((await response.json()) as Envelope<PageData<RunData>>).data
}

async function findApproval(
  request: APIRequestContext,
  headers: Record<string, string>,
  taskId: string,
): Promise<ApprovalData | null> {
  for (let page = 1; page <= 10; page += 1) {
    const response = await request.get(`${RUNTIME_API}/approvals`, {
      headers,
      params: { status: 'pending', page, page_size: 100 },
    })
    expect(response.status()).toBe(200)
    const data = ((await response.json()) as Envelope<PageData<ApprovalData>>).data
    const found = data.items.find((item) => item.task_id === taskId)
    if (found) {
      return found
    }
    if (page >= data.total_pages) {
      break
    }
  }
  return null
}

async function getApproval(
  request: APIRequestContext,
  headers: Record<string, string>,
  approvalId: string,
): Promise<ApprovalData> {
  const response = await request.get(`${RUNTIME_API}/approvals/${approvalId}`, { headers })
  expect(response.status()).toBe(200)
  return ((await response.json()) as Envelope<ApprovalData>).data
}

async function loginToTask(page: Page, email: string, taskId: string): Promise<void> {
  await page.goto(`/tasks/${taskId}`, { waitUntil: 'domcontentloaded' })
  await page.waitForURL((url) => url.pathname === '/login')
  await page.getByLabel('邮箱').fill(email)
  await page.getByLabel('密码', { exact: true }).fill(PASSWORD)
  await page.locator('button[type=submit]').click()
  await expect(page).toHaveURL(new RegExp(`/tasks/${taskId}$`))
}

function captureStreamRequests(page: Page): CapturedRequest[] {
  const captured: CapturedRequest[] = []
  page.on('request', (request) => {
    if (request.url().includes('/stream')) {
      captured.push({ url: request.url(), headers: request.headers() })
    }
  })
  return captured
}

function assertStreamRequestIsSafe(captured: CapturedRequest, token: string): void {
  expect(captured.url).toContain('/runs/')
  expect(captured.url).toContain('/stream')
  expect(captured.url).not.toContain(token)
  expect(captured.url).not.toContain('access_token')
  expect(captured.headers.authorization).toMatch(/^Bearer /)
  expect(captured.headers.accept).toContain('text/event-stream')
}

async function forceLight(page: Page): Promise<void> {
  const light = page.getByRole('radio', { name: '浅色模式' })
  if (await light.count()) {
    await light.click()
  }
}

/**
 * Full-page captures with fixed sidebars/headers are only faithful at the top
 * scroll position. Reset the scroll and let transient toasts clear first so the
 * screenshot shows the persisted page instead of a mid-scroll overlay.
 */
async function capturePage(page: Page, name: string): Promise<void> {
  await page.evaluate(() => window.scrollTo(0, 0))
  await page
    .locator('[data-sonner-toast]')
    .first()
    .waitFor({ state: 'detached', timeout: 5_000 })
    .catch(() => undefined)
  await page.waitForTimeout(250)
  await page.screenshot({
    path: `${SCREENSHOT_DIR}/${name}`,
    fullPage: true,
    animations: 'disabled',
  })
}

/** Dialog screenshots stay viewport-sized: the modal is already centered. */
async function captureViewport(page: Page, name: string): Promise<void> {
  await page.waitForTimeout(250)
  await page.screenshot({
    path: `${SCREENSHOT_DIR}/${name}`,
    animations: 'disabled',
  })
}

test.describe('real SSE + human approval', () => {
  test('live SSE, real reconnect with Last-Event-ID, approve and resume to completion', async ({
    page,
    request,
  }) => {
    test.setTimeout(180_000)
    const owner = await ensureUser(request, 'approval-owner')
    const taskId = await createTask(request, owner.headers, APPROVAL_OBJECTIVE)
    await waitTask(request, owner.headers, taskId, ['waiting_approval'])
    const approval = await findApproval(request, owner.headers, taskId)
    expect(approval).not.toBeNull()
    expect(approval?.status).toBe('pending')
    expect(approval?.risk_level).toBe('medium')
    expect(approval?.request_data.tool_name).toBe('test_approval_tool')

    const runs = await listTaskRuns(request, owner.headers, taskId)
    expect(runs.total).toBe(1)
    const runId = runs.items[0].id
    expect(runs.items[0].status).toBe('waiting_approval')

    // Cross-user and anonymous SSE access must be denied before any stream.
    const other = await ensureUser(request, 'approval-other')
    const denied = await request.get(`${RUNTIME_API}/runs/${runId}/stream`, {
      headers: other.headers,
      timeout: 10_000,
    })
    expect(denied.status()).toBe(404)
    const anonymous = await request.get(`${RUNTIME_API}/runs/${runId}/stream`, { timeout: 10_000 })
    expect([401, 403]).toContain(anonymous.status())

    const streamRequests = captureStreamRequests(page)
    const pageErrors: string[] = []
    page.on('pageerror', (error) => pageErrors.push(error.message))

    await loginToTask(page, owner.email, taskId)
    await expect(page.locator('[data-sse-status]')).toHaveAttribute('data-sse-status', 'live', {
      timeout: 30_000,
    })
    await expect(page.locator('[data-task-approval]')).toContainText('test_approval_tool')
    await expect
      .poll(
        async () =>
          Number(
            (await page.locator('[data-sse-status]').getAttribute('data-sse-last-event-id')) ?? 0,
          ),
        { timeout: 30_000 },
      )
      .toBeGreaterThan(0)

    expect(streamRequests.length).toBeGreaterThan(0)
    assertStreamRequestIsSafe(streamRequests[0], owner.headers.Authorization.replace('Bearer ', ''))

    // Public realtime events are rendered from the actual stream, with a
    // follow toggle and no duplicated ids.
    await expect(page.locator('[data-realtime-events]')).toBeVisible()
    const renderedEventIds = await page
      .locator('[data-realtime-events] [data-event-id]')
      .evaluateAll((nodes) => nodes.map((node) => node.getAttribute('data-event-id')))
    expect(renderedEventIds.length).toBeGreaterThan(0)
    expect(new Set(renderedEventIds).size).toBe(renderedEventIds.length)
    await page.locator('[data-follow-toggle]').click()
    await expect(page.locator('[data-realtime-events]')).toHaveAttribute('data-follow', 'off')
    await page.locator('[data-follow-toggle]').click()
    await expect(page.locator('[data-realtime-events]')).toHaveAttribute('data-follow', 'on')

    await forceLight(page)
    await capturePage(page, 'waiting-approval-light.png')

    // Approval center: real pending list and detail.
    await page.getByRole('link', { name: /人工审批/ }).click()
    await expect(page).toHaveURL(/\/approvals$/)
    await expect(page.locator('[data-approvals-page]')).toBeVisible()
    const approvalRow = page.locator(`[data-approval-id="${approval?.id}"]`)
    await expect(approvalRow).toBeVisible()
    await capturePage(page, 'approvals-list-light.png')
    await approvalRow.click()
    await expect(page.getByRole('dialog')).toContainText('公开请求内容')
    await captureViewport(page, 'approval-detail-light.png')
    await page.getByRole('dialog').getByRole('button', { name: '关闭', exact: true }).click()

    // Return to the task through SPA history so the in-memory token survives.
    await page.goBack()
    await expect(page).toHaveURL(new RegExp(`/tasks/${taskId}$`))
    await expect(page.locator('[data-sse-status]')).toHaveAttribute('data-sse-status', 'live', {
      timeout: 30_000,
    })

    // Real server-side connection close (`: connection_expired`): the client must
    // reconnect with Last-Event-ID and restore the live stream.
    const beforeReconnect = streamRequests.length
    await expect
      .poll(async () => page.locator('[data-sse-status]').getAttribute('data-sse-status'), {
        timeout: 30_000,
      })
      .toMatch(/reconnecting|unavailable/)
    await capturePage(page, 'realtime-reconnecting-light.png')
    await expect(page.locator('[data-sse-status]')).toHaveAttribute('data-sse-status', 'live', {
      timeout: 60_000,
    })
    const reconnectRequest = streamRequests
      .slice(beforeReconnect)
      .find((request) => Boolean(request.headers['last-event-id']))
    expect(reconnectRequest).toBeTruthy()
    expect(Number(reconnectRequest?.headers['last-event-id'])).toBeGreaterThan(0)

    // Replayed events must not duplicate steps or tool calls in the DOM.
    const stepIds = await page
      .locator('[data-step-id]')
      .evaluateAll((nodes) => nodes.map((node) => node.getAttribute('data-step-id')))
    expect(stepIds.length).toBeGreaterThan(0)
    expect(new Set(stepIds).size).toBe(stepIds.length)
    const callIds = await page
      .locator('[data-tool-call-id]')
      .evaluateAll((nodes) => nodes.map((node) => node.getAttribute('data-tool-call-id')))
    expect(callIds.length).toBeGreaterThan(0)
    expect(new Set(callIds).size).toBe(callIds.length)

    // Human approval through the UI; no automatic decision.
    await page.locator('[data-task-approval]').getByRole('button', { name: '批准' }).click()
    await expect(page.getByText('确认批准该工具调用？')).toBeVisible()
    await captureViewport(page, 'approval-confirm-light.png')
    await page.getByRole('dialog').getByRole('button', { name: '确认批准' }).click()

    await expect
      .poll(async () => (await getApproval(request, owner.headers, approval!.id)).status, {
        timeout: 30_000,
      })
      .toBe('approved')
    const completed = await waitTask(request, owner.headers, taskId, ['completed'], 90_000)
    expect(completed.final_answer).toContain('approved-test-value')
    expect(completed.final_answer).toContain('executed')

    await expect(page.locator('[data-task-detail]')).toContainText('已完成', { timeout: 30_000 })
    await expect(page.locator('[data-final-answer="present"]')).toContainText('approved-test-value')
    await expect(page.locator('[data-final-answer-json]')).toHaveCount(1)
    await expect(page.locator('[data-sse-status]')).toHaveAttribute('data-sse-status', 'ended', {
      timeout: 30_000,
    })
    await page.locator('[data-final-answer-structured] summary').click()
    await capturePage(page, 'final-answer-structured-light.png')

    // Persisted execution evidence and approval decision.
    const finalRuns = await listTaskRuns(request, owner.headers, taskId)
    expect(finalRuns.items[0].status).toBe('completed')
    const stepsResponse = await request.get(`${RUNTIME_API}/runs/${runId}/steps?page_size=100`, {
      headers: owner.headers,
    })
    const steps = ((await stepsResponse.json()) as Envelope<PageData<StepData>>).data
    expect(steps.items.every((step) => step.status === 'completed')).toBe(true)
    const callsResponse = await request.get(
      `${RUNTIME_API}/runs/${runId}/tool-calls?page_size=100`,
      { headers: owner.headers },
    )
    const calls = ((await callsResponse.json()) as Envelope<PageData<CallData>>).data
    expect(calls.items.some((call) => call.tool_name === 'test_approval_tool')).toBe(true)
    expect(calls.items.every((call) => call.status === 'completed')).toBe(true)
    const resultsResponse = await request.get(
      `${RUNTIME_API}/runs/${runId}/tool-results?page_size=100`,
      { headers: owner.headers },
    )
    const results = ((await resultsResponse.json()) as Envelope<PageData<ResultData>>).data
    expect(results.items.some((result) => result.outcome === 'succeeded')).toBe(true)
    expect((await getApproval(request, owner.headers, approval!.id)).status).toBe('approved')

    await forceLight(page)
    await capturePage(page, 'approval-resumed-light.png')
    await page.getByRole('radio', { name: '深色模式' }).click()
    await capturePage(page, 'task-detail-dark.png')
    await page.setViewportSize({ width: 390, height: 900 })
    await capturePage(page, 'task-detail-mobile.png')
    await page.setViewportSize({ width: 1440, height: 1000 })

    expect(pageErrors).toEqual([])
  })

  test('real approval rejection follows the real Runtime outcome and is shown honestly', async ({
    page,
    request,
  }) => {
    test.setTimeout(180_000)
    const owner = await ensureUser(request, 'approval-reject')
    const taskId = await createTask(request, owner.headers, APPROVAL_OBJECTIVE)
    await waitTask(request, owner.headers, taskId, ['waiting_approval'])
    const approval = await findApproval(request, owner.headers, taskId)
    expect(approval).not.toBeNull()
    const runs = await listTaskRuns(request, owner.headers, taskId)
    const runId = runs.items[0].id

    await loginToTask(page, owner.email, taskId)
    await expect(page.locator('[data-task-approval]')).toContainText('test_approval_tool')
    await page.locator('[data-task-approval]').getByRole('button', { name: '拒绝' }).click()
    await expect(page.getByText('确认拒绝该工具调用？')).toBeVisible()
    await page.getByLabel('决策备注（可选）').fill('e2e reject')
    await captureViewport(page, 'approval-reject-confirm-light.png')
    await page.getByRole('dialog').getByRole('button', { name: '确认拒绝' }).click()

    await expect
      .poll(async () => (await getApproval(request, owner.headers, approval!.id)).status, {
        timeout: 30_000,
      })
      .toBe('rejected')
    const failed = await waitTask(request, owner.headers, taskId, ['failed'], 90_000)
    expect(failed.final_answer).toBeNull()
    await expect(page.locator('[data-task-detail]')).toContainText('执行失败', { timeout: 30_000 })
    await expect(page.locator('[data-final-answer="absent"]')).toBeVisible()
    await capturePage(page, 'approval-rejected-light.png')

    const finalRuns = await listTaskRuns(request, owner.headers, taskId)
    expect(finalRuns.items[0].status).toBe('failed')
    const callsResponse = await request.get(
      `${RUNTIME_API}/runs/${runId}/tool-calls?page_size=100`,
      { headers: owner.headers },
    )
    const calls = ((await callsResponse.json()) as Envelope<PageData<CallData>>).data
    expect(calls.items[0]?.status).toBe('failed')
    const resultsResponse = await request.get(
      `${RUNTIME_API}/runs/${runId}/tool-results?page_size=100`,
      { headers: owner.headers },
    )
    const results = ((await resultsResponse.json()) as Envelope<PageData<ResultData>>).data
    expect(results.items[0]?.outcome).toBe('failed')
    expect(results.items[0]?.error_type).toBe('approval_rejected')
    expect(results.items.some((result) => result.outcome === 'succeeded')).toBe(false)

    // The rejected decision is visible in the approval center, not invented.
    await page.getByRole('link', { name: /人工审批/ }).click()
    await page.getByRole('tab', { name: '已拒绝' }).click()
    const rejectedRow = page.locator(`[data-approval-id="${approval!.id}"]`)
    await expect(rejectedRow).toHaveAttribute('data-approval-status', 'rejected')
    await capturePage(page, 'approvals-rejected-light.png')
    await rejectedRow.click()
    await expect(page.getByRole('dialog')).toContainText('审批详情')
    await expect(page.getByRole('dialog')).toContainText('e2e reject')
  })

  test('real SSE shows a running task and ends at the terminal event', async ({
    page,
    request,
  }) => {
    test.setTimeout(120_000)
    const owner = await ensureUser(request, 'sse-live')
    await page.goto('/login')
    await page.getByLabel('邮箱').fill(owner.email)
    await page.getByLabel('密码', { exact: true }).fill(PASSWORD)
    await page.locator('button[type=submit]').click()
    await expect(page).toHaveURL(/\/$/)

    const taskId = await createTask(request, owner.headers, SLOW_OBJECTIVE)
    const streamRequests = captureStreamRequests(page)
    const pageErrors: string[] = []
    page.on('pageerror', (error) => pageErrors.push(error.message))

    await page.getByRole('link', { name: /任务管理/ }).click()
    await expect(page.getByRole('heading', { level: 1, name: '任务管理' })).toBeVisible()
    const taskRow = page.locator('tr', { hasText: '慢速实时验收' }).first()
    await expect(taskRow).toBeVisible({ timeout: 20_000 })
    await taskRow.getByRole('link', { name: '查看详情' }).click()
    await expect(page).toHaveURL(new RegExp(`/tasks/${taskId}$`))

    await expect(page.locator('[data-sse-status]')).toHaveAttribute('data-sse-status', 'live', {
      timeout: 30_000,
    })
    await expect(page.locator('[data-task-detail]')).toContainText('执行中')
    await capturePage(page, 'realtime-running-light.png')

    await waitTask(request, owner.headers, taskId, ['completed'], 60_000)
    await expect(page.locator('[data-task-detail]')).toContainText('已完成', { timeout: 30_000 })
    await expect(page.locator('[data-final-answer="present"]')).toContainText('5187')
    await expect(page.locator('[data-sse-status]')).toHaveAttribute('data-sse-status', 'ended', {
      timeout: 30_000,
    })

    expect(streamRequests.length).toBeGreaterThan(0)
    assertStreamRequestIsSafe(streamRequests[0], owner.headers.Authorization.replace('Bearer ', ''))
    expect(pageErrors).toEqual([])
  })
})
