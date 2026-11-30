import { expect, test, type APIRequestContext, type Page } from '@playwright/test'
import { screenshotPath } from './screenshot'

const RUNTIME_API = process.env.E2E_RUNTIME_API_URL ?? 'http://127.0.0.1:8101/api/v1'
const PASSWORD = 'e2ePass123'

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
  token_usage: { total_tokens: number } | null
}

interface StepData {
  id: string
  logical_id: string
  status: string
  step_index: number
}

interface CallData {
  id: string
  tool_name: string
  status: string
}

interface ResultData {
  tool_call_id: string
  attempt_number: number
  outcome: string
  output: Record<string, unknown> | null
}

interface MessageData {
  id: string
  role: string
  content: string
  content_type: string
}

interface PageData<T> {
  items: T[]
  total: number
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

async function createTask(
  request: APIRequestContext,
  headers: Record<string, string>,
  objective: string,
  conversationId?: string,
): Promise<string> {
  const response = await request.post(`${RUNTIME_API}/tasks`, {
    headers: { ...headers, 'Idempotency-Key': crypto.randomUUID() },
    data: conversationId ? { objective, conversation_id: conversationId } : { objective },
  })
  expect(response.status()).toBe(201)
  return ((await response.json()) as Envelope<TaskData>).data.id
}

async function waitTask(
  request: APIRequestContext,
  headers: Record<string, string>,
  taskId: string,
  statuses: string[],
): Promise<TaskData> {
  let task: TaskData | null = null
  await expect
    .poll(
      async () => {
        const response = await request.get(`${RUNTIME_API}/tasks/${taskId}`, { headers })
        expect(response.status()).toBe(200)
        task = ((await response.json()) as Envelope<TaskData>).data
        return task.status
      },
      { timeout: 90_000, intervals: [300] },
    )
    .toMatch(new RegExp(`^(${statuses.join('|')})$`))
  return task!
}

async function loginUi(page: Page, email: string): Promise<void> {
  await page.goto('/login')
  await page.getByLabel('邮箱').fill(email)
  await page.getByLabel('密码', { exact: true }).fill(PASSWORD)
  await page.locator('button[type=submit]').click()
  await expect(page).toHaveURL(/\/$/)
  await expect(page.getByRole('heading', { level: 1, name: '任务工作台' })).toBeVisible()
}

async function forceLight(page: Page): Promise<void> {
  const light = page.getByRole('radio', { name: '浅色模式' })
  if (await light.count()) {
    await light.click()
  }
}

test('multi-step DAG with two tools executes in deterministic order and finalizes', async ({
  page,
  request,
}) => {
  test.setTimeout(120_000)
  const owner = await ensureUser(request, 'capstone-dag')
  const objective = '多步骤综合验收：执行 calculator 与 get_current_time 的多步骤计划。'
  const taskId = await createTask(request, owner.headers, objective)
  const task = await waitTask(request, owner.headers, taskId, ['completed'])
  expect(task.final_answer).not.toBeNull()

  const runsBody = (await (
    await request.get(`${RUNTIME_API}/tasks/${taskId}/runs`, {
      headers: owner.headers,
    })
  ).json()) as Envelope<PageData<RunData>>
  expect(runsBody.data.total).toBe(1)
  const run = runsBody.data.items[0]
  expect(run.status).toBe('completed')
  const runDetail = (await (
    await request.get(`${RUNTIME_API}/runs/${run.id}`, { headers: owner.headers })
  ).json()) as Envelope<RunData>
  expect(runDetail.data.token_usage?.total_tokens).toBe(300)

  const stepsBody = (await (
    await request.get(`${RUNTIME_API}/runs/${run.id}/steps?page=1&page_size=100`, {
      headers: owner.headers,
    })
  ).json()) as Envelope<PageData<StepData>>
  const steps = stepsBody.data.items
  expect(steps.map((step) => step.logical_id)).toEqual(['calc_a', 'calc_b', 'calc_c', 'summary'])
  expect(steps.map((step) => step.step_index)).toEqual([0, 1, 2, 3])
  expect(steps.every((step) => step.status === 'completed')).toBe(true)

  const callsBody = (await (
    await request.get(`${RUNTIME_API}/runs/${run.id}/tool-calls?page=1&page_size=100`, {
      headers: owner.headers,
    })
  ).json()) as Envelope<PageData<CallData>>
  const calls = callsBody.data.items
  expect(calls.map((call) => call.tool_name)).toEqual(['calculator', 'calculator', 'calculator'])
  expect(calls.every((call) => call.status === 'completed')).toBe(true)

  const results: ResultData[] = []
  for (const call of calls) {
    const body = (await (
      await request.get(`${RUNTIME_API}/runs/${run.id}/tool-results?page=1&page_size=100`, {
        headers: owner.headers,
      })
    ).json()) as Envelope<PageData<ResultData>>
    results.push(...body.data.items.filter((item) => item.tool_call_id === call.id))
  }
  expect(results).toHaveLength(3)
  expect(results.map((item) => item.outcome)).toEqual(['succeeded', 'succeeded', 'succeeded'])
  expect(results.map((item) => item.output?.value)).toEqual([2, 4, 6])

  expect(task.final_answer).toContain('calc_c')
  expect(task.final_answer).toContain('summary')
  expect(task.final_answer).toContain('"value": 6')

  await loginUi(page, owner.email)
  await page.getByRole('link', { name: /任务管理/ }).click()
  await page.getByText(objective).first().click()
  await expect(page.locator('[data-task-detail]')).toBeVisible()
  await expect(page.locator('[data-final-answer="present"]')).toBeVisible()
  await expect(page.getByText('计算 C').first()).toBeVisible()
  await forceLight(page)
  await expect(page.locator('[data-final-answer="present"]')).toBeVisible()
  await page.screenshot({ path: screenshotPath('04-d-2-multi-step-dag-light.png'), fullPage: true })
})

test('conversation task writes USER and deterministic ASSISTANT messages', async ({
  page,
  request,
}) => {
  test.setTimeout(120_000)
  const owner = await ensureUser(request, 'capstone-message')
  const conversation = await request.post(`${RUNTIME_API}/conversations`, {
    headers: owner.headers,
    data: { title: '多工具最终消息验收' },
  })
  expect(conversation.status()).toBe(201)
  const conversationId = ((await conversation.json()) as Envelope<{ id: string }>).data.id

  const objective = '使用 calculator 计算 (128 * 36) + 579，并给出最终结果。'
  const taskId = await createTask(request, owner.headers, objective, conversationId)
  const task = await waitTask(request, owner.headers, taskId, ['completed'])

  const messagesBody = (await (
    await request.get(
      `${RUNTIME_API}/conversations/${conversationId}/messages?page=1&page_size=50`,
      {
        headers: owner.headers,
      },
    )
  ).json()) as Envelope<PageData<MessageData>>
  const messages = messagesBody.data.items
  expect(messages.map((message) => message.role)).toEqual(['user', 'assistant'])
  expect(messages[0]?.content).toBe(objective)
  expect(messages[0]?.content_type).toBe('text')
  expect(messages[1]?.content).toBe(task.final_answer)
  expect(messages[1]?.content_type).toBe('markdown')

  const again = (await (
    await request.get(
      `${RUNTIME_API}/conversations/${conversationId}/messages?page=1&page_size=50`,
      {
        headers: owner.headers,
      },
    )
  ).json()) as Envelope<PageData<MessageData>>
  expect(again.data.items.map((message) => message.id)).toEqual(
    messages.map((message) => message.id),
  )

  await loginUi(page, owner.email)
  await page.getByRole('link', { name: /任务管理/ }).click()
  await page.getByText(objective).first().click()
  await expect(page.locator('[data-final-answer="present"]')).toBeVisible()
  await expect(page.locator('[data-final-answer-result]')).toBeVisible()
  await forceLight(page)
  await expect(page.locator('[data-final-answer="present"]')).toBeVisible()
  await page.screenshot({
    path: screenshotPath('04-d-2-assistant-message-light.png'),
    fullPage: true,
  })
})
