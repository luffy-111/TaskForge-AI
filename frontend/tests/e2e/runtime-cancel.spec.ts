import { expect, test, type APIRequestContext, type Page } from '@playwright/test'
import { screenshotPath } from './screenshot'

const RUNTIME_API = process.env.E2E_RUNTIME_API_URL ?? 'http://127.0.0.1:8101/api/v1'
const PASSWORD = 'e2ePass123'
const CANCEL_OBJECTIVE = '运行中取消验收：真实 Runtime 到达阻塞点后由用户取消。'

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
}

interface PageData<T> {
  items: T[]
}

function uniqueEmail(prefix: string): string {
  return `${prefix}.${Date.now()}.${Math.random().toString(36).slice(2, 8)}@example.com`
}

async function ensureUser(
  request: APIRequestContext,
  prefix: string,
): Promise<{ email: string; headers: Record<string, string> }> {
  const email = uniqueEmail(prefix)
  const registered = await request.post(`${RUNTIME_API}/auth/register`, {
    data: { email, password: PASSWORD, nickname: `E2E ${prefix}` },
  })
  expect(registered.status()).toBe(201)
  const login = await request.post(`${RUNTIME_API}/auth/login`, {
    data: { email, password: PASSWORD },
  })
  expect(login.status()).toBe(200)
  const body = (await login.json()) as Envelope<{ access_token: string }>
  return { email, headers: { Authorization: `Bearer ${body.data.access_token}` } }
}

async function loginUi(page: Page, email: string): Promise<void> {
  await page.goto('/login')
  await page.getByLabel('邮箱').fill(email)
  await page.getByLabel('密码', { exact: true }).fill(PASSWORD)
  await page.locator('button[type=submit]').click()
  await expect(page).toHaveURL(/\/$/)
  await expect(page.getByRole('heading', { level: 1, name: '任务工作台' })).toBeVisible()
}

async function task(request: APIRequestContext, headers: Record<string, string>, id: string) {
  const response = await request.get(`${RUNTIME_API}/tasks/${id}`, { headers })
  expect(response.status()).toBe(200)
  return ((await response.json()) as Envelope<TaskData>).data
}

async function runs(request: APIRequestContext, headers: Record<string, string>, id: string) {
  const response = await request.get(`${RUNTIME_API}/tasks/${id}/runs`, { headers })
  expect(response.status()).toBe(200)
  return ((await response.json()) as Envelope<PageData<RunData>>).data.items
}

test('running Task is cancelled from the browser and late execution cannot succeed', async ({
  page,
  request,
}) => {
  test.setTimeout(180_000)
  const owner = await ensureUser(request, 'running-cancel')
  await loginUi(page, owner.email)

  await page.getByRole('link', { name: /任务管理/ }).click()
  await expect(page.getByRole('heading', { level: 1, name: '任务管理' })).toBeVisible()
  await page.getByRole('button', { name: '新建任务' }).first().click()
  await page.getByLabel('任务目标').fill(CANCEL_OBJECTIVE)
  await page.getByRole('button', { name: '创建任务' }).click()
  await expect(page.getByText('任务已创建并进入队列。')).toBeVisible()

  await expect
    .poll(
      async () => {
        const response = await request.get(`${RUNTIME_API}/tasks?page=1&page_size=100`, {
          headers: owner.headers,
        })
        const body = (await response.json()) as Envelope<PageData<TaskData & { objective: string }>>
        return body.data.items.find((item) => item.objective === CANCEL_OBJECTIVE)?.id ?? null
      },
      { timeout: 30_000, intervals: [300] },
    )
    .not.toBeNull()
  const listResponse = await request.get(`${RUNTIME_API}/tasks?page=1&page_size=100`, {
    headers: owner.headers,
  })
  const listBody = (await listResponse.json()) as Envelope<
    PageData<TaskData & { objective: string }>
  >
  const taskId = listBody.data.items.find((item) => item.objective === CANCEL_OBJECTIVE)!.id

  await expect
    .poll(async () => (await task(request, owner.headers, taskId)).status, {
      timeout: 60_000,
      intervals: [300],
    })
    .toBe('running')
  const runList = await runs(request, owner.headers, taskId)
  expect(runList).toHaveLength(1)
  expect(runList[0]!.status).toBe('running')

  await page.getByText(CANCEL_OBJECTIVE).first().click()
  await expect(page.locator('[data-task-detail]')).toBeVisible()
  await expect(page.locator('[data-sse-status]')).toHaveAttribute('data-sse-status', 'live', {
    timeout: 30_000,
  })
  await expect(page.getByText('执行中').first()).toBeVisible()
  await expect(
    page.locator('[data-realtime-events] [data-event-name="task_started"]').first(),
  ).toBeVisible({ timeout: 30_000 })

  await page.getByRole('button', { name: '取消任务' }).click()
  await expect(page.getByRole('dialog')).toBeVisible()
  await page.getByRole('button', { name: '确认取消' }).click()
  await expect(page.getByText('任务已取消。')).toBeVisible()

  await expect
    .poll(async () => (await task(request, owner.headers, taskId)).status, {
      timeout: 30_000,
      intervals: [300],
    })
    .toBe('cancelled')
  await expect
    .poll(
      async () => {
        const list = await runs(request, owner.headers, taskId)
        return list[0]?.status
      },
      { timeout: 30_000, intervals: [300] },
    )
    .toBe('cancelled')

  const cancelled = await task(request, owner.headers, taskId)
  expect(cancelled.final_answer).toBeNull()
  await expect(page.getByText('已取消').first()).toBeVisible({ timeout: 30_000 })
  await expect(page.getByText('执行已结束，已停止实时连接')).toBeVisible({ timeout: 30_000 })

  // The blocked planning await was cancelled; the Run must not later become
  // completed even though the provider task is released by cancellation.
  await page.waitForTimeout(1_500)
  const after = await task(request, owner.headers, taskId)
  expect(after.status).toBe('cancelled')
  expect(after.final_answer).toBeNull()
  expect((await runs(request, owner.headers, taskId))[0]?.status).toBe('cancelled')

  // Slot release smoke: a fresh normal task reaches a real terminal state.
  const next = await request.post(`${RUNTIME_API}/tasks`, {
    headers: { ...owner.headers, 'Idempotency-Key': crypto.randomUUID() },
    data: { objective: '使用 calculator 计算 20+22，并给出最终结果。' },
  })
  expect(next.status()).toBe(201)
  const nextId = ((await next.json()) as Envelope<TaskData>).data.id
  await expect
    .poll(async () => (await task(request, owner.headers, nextId)).status, {
      timeout: 90_000,
      intervals: [500],
    })
    .toBe('completed')

  await page.screenshot({
    path: screenshotPath('04-d-2-running-cancelled-light.png'),
    fullPage: true,
  })
})
