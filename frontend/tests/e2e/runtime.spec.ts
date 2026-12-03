import { expect, test, type APIRequestContext } from '@playwright/test'
import { screenshotDir } from './screenshot'

const RUNTIME_API = process.env.E2E_RUNTIME_API_URL ?? 'http://127.0.0.1:8101/api/v1'
const PASSWORD = 'e2ePass123'
const SCREENSHOT_DIR = screenshotDir()

function uniqueEmail(): string {
  return `runtime.${Date.now()}.${Math.random().toString(36).slice(2, 8)}@example.com`
}

async function register(request: APIRequestContext, email: string): Promise<void> {
  const response = await request.post(`${RUNTIME_API}/auth/register`, {
    data: { email, password: PASSWORD, nickname: 'Runtime 验收用户' },
  })
  expect(response.status()).toBe(201)
}

async function login(request: APIRequestContext, email: string): Promise<string> {
  const response = await request.post(`${RUNTIME_API}/auth/login`, {
    data: { email, password: PASSWORD },
  })
  expect(response.status()).toBe(200)
  const body = await response.json()
  return body.data.access_token as string
}

test('real Runtime + FakeProvider executes calculator and the UI shows persisted evidence', async ({
  page,
  request,
}) => {
  // 1. Real user, task and Run via the public API on the runtime-enabled backend.
  const email = uniqueEmail()
  await register(request, email)
  const token = await login(request, email)
  const auth = { Authorization: `Bearer ${token}` }

  const created = await request.post(`${RUNTIME_API}/tasks`, {
    headers: { ...auth, 'Idempotency-Key': crypto.randomUUID() },
    data: { objective: '使用 calculator 计算 (128 * 36) + 579，并给出最终结果。' },
  })
  expect(created.status()).toBe(201)
  const taskId = (await created.json()).data.id as string

  // 2. The real coordinator claims the Run, the real graph plans, the real
  //    calculator executes, the real verifier passes and finalization commits.
  await expect
    .poll(
      async () => {
        const response = await request.get(`${RUNTIME_API}/tasks/${taskId}`, { headers: auth })
        const body = await response.json()
        return body.data.status as string
      },
      { timeout: 90_000, intervals: [1000] },
    )
    .toBe('completed')

  const taskBody = await (
    await request.get(`${RUNTIME_API}/tasks/${taskId}`, { headers: auth })
  ).json()
  expect(taskBody.data.status).toBe('completed')
  expect(taskBody.data.final_answer).toContain('5187')
  expect(taskBody.data.started_at).toBeTruthy()
  expect(taskBody.data.completed_at).toBeTruthy()

  // 3. Persisted Run, step, tool call, tool result and public Token Usage.
  const runsBody = await (
    await request.get(`${RUNTIME_API}/tasks/${taskId}/runs`, { headers: auth })
  ).json()
  expect(runsBody.data.total).toBe(1)
  const run = runsBody.data.items[0]
  expect(run.status).toBe('completed')

  const runBody = await (
    await request.get(`${RUNTIME_API}/runs/${run.id}`, { headers: auth })
  ).json()
  expect(runBody.data.task_id).toBe(taskId)
  expect(runBody.data.token_usage).not.toBeNull()
  expect(runBody.data.token_usage.total_tokens).toBeGreaterThan(0)

  const stepsBody = await (
    await request.get(`${RUNTIME_API}/runs/${run.id}/steps`, { headers: auth })
  ).json()
  expect(stepsBody.data.total).toBeGreaterThan(0)
  expect(stepsBody.data.items.some((step: { status: string }) => step.status === 'completed')).toBe(
    true,
  )
  expect(
    stepsBody.data.items.some((step: { step_type: string }) => step.step_type === 'tool'),
  ).toBe(true)

  const callsBody = await (
    await request.get(`${RUNTIME_API}/runs/${run.id}/tool-calls`, { headers: auth })
  ).json()
  expect(callsBody.data.total).toBeGreaterThan(0)
  const call = callsBody.data.items[0]
  expect(call.tool_name).toBe('calculator')
  expect(call.status).toBe('completed')
  expect(call.input.expression).toContain('128 * 36')

  const resultsBody = await (
    await request.get(`${RUNTIME_API}/runs/${run.id}/tool-results`, { headers: auth })
  ).json()
  expect(resultsBody.data.total).toBeGreaterThan(0)
  const result = resultsBody.data.items[0]
  expect(result.tool_call_id).toBe(call.id)
  expect(result.outcome).toBe('succeeded')
  expect(result.output.value).toBe(5187)

  // 4. The same persisted evidence is rendered by the real frontend through REST.
  const pageErrors: string[] = []
  page.on('pageerror', (error) => pageErrors.push(error.message))

  await page.goto('/login')
  await page.getByLabel('邮箱').fill(email)
  await page.getByLabel('密码', { exact: true }).fill(PASSWORD)
  await page.locator('button[type=submit]').click()
  await expect(page).toHaveURL(/\/$/)
  await expect(page.getByRole('heading', { level: 1, name: '任务工作台' })).toBeVisible()

  await page.getByRole('link', { name: /任务管理/ }).click()
  await expect(page.getByRole('heading', { level: 1, name: '任务管理' })).toBeVisible()
  await page.getByRole('link', { name: '查看详情' }).first().click()
  await expect(page.getByRole('heading', { level: 1, name: '任务详情' })).toBeVisible()
  await expect(page.locator('[data-task-detail]')).toContainText('已完成')
  await expect(page.locator('[data-step-status="completed"]').first()).toBeVisible()
  await expect(page.locator('[data-tool-call-id]').first()).toContainText('calculator')
  const runtimeToolCard = page.locator('[data-tool-call-id]').first()
  await expect(runtimeToolCard.locator('[data-json-body]')).toHaveCount(0)
  await runtimeToolCard.locator('[data-json-toggle]', { hasText: '输出' }).last().click()
  await expect(runtimeToolCard).toContainText('5187')
  await expect(page.locator('[data-token="total_tokens"]')).not.toHaveAttribute(
    'data-token-value',
    'unknown',
  )
  await expect(page.locator('[data-final-answer="present"]')).toContainText('5187')

  await page.getByRole('radio', { name: '浅色模式' }).click()
  await page.screenshot({
    path: `${SCREENSHOT_DIR}/runtime-execution-light.png`,
    fullPage: true,
    animations: 'disabled',
  })

  expect(pageErrors).toEqual([])
})
