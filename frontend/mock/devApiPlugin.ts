/**
 * 仅用于本地界面预览的 Vite 开发服务器中间件。
 *
 * 该文件只被 vite.config.ts 在 `--mode mock` 时加载，不参与客户端模块图，
 * 因此不会进入生产 bundle。真实数据路径始终由后端 API 提供。
 */
import type { IncomingMessage, ServerResponse } from 'node:http'
import type { Plugin } from 'vite'

interface MockTask {
  id: string
  objective: string
  status: 'pending' | 'running' | 'waiting_approval' | 'completed' | 'failed' | 'cancelled'
  total_tokens: number
  created_at: string
  completed_at: string | null
}

const NOW = Date.now()

function iso(offsetMinutes: number): string {
  return new Date(NOW - offsetMinutes * 60_000).toISOString()
}

const tasks: MockTask[] = [
  {
    id: '11111111-1111-4111-8111-111111111111',
    objective: '整理本周 AI Agent 行业动态，输出带来源链接的中文摘要。',
    status: 'running',
    total_tokens: 0,
    created_at: iso(4),
    completed_at: null,
  },
  {
    id: '22222222-2222-4222-8222-222222222222',
    objective: '对比三种向量数据库在中文检索场景下的取舍，形成选型建议。',
    status: 'waiting_approval',
    total_tokens: 0,
    created_at: iso(32),
    completed_at: null,
  },
  {
    id: '33333333-3333-4333-8333-333333333333',
    objective: '检查测试环境依赖版本，汇总与锁定文件的差异。',
    status: 'completed',
    total_tokens: 0,
    created_at: iso(180),
    completed_at: iso(164),
  },
  {
    id: '44444444-4444-4444-8444-444444444444',
    objective: '为任务执行器补充失败重试与超时处理的说明文档。',
    status: 'failed',
    total_tokens: 0,
    created_at: iso(320),
    completed_at: iso(301),
  },
  {
    id: '55555555-5555-4555-8555-555555555555',
    objective: '生成一份面向面试官的项目架构讲解提纲。',
    status: 'pending',
    total_tokens: 0,
    created_at: iso(18),
    completed_at: null,
  },
  {
    id: '66666666-6666-4666-8666-666666666666',
    objective: '梳理可观测性指标，草拟日志与事件字段规范。',
    status: 'cancelled',
    total_tokens: 0,
    created_at: iso(1440),
    completed_at: iso(1400),
  },
  {
    id: '77777777-7777-4777-8777-777777777777',
    objective: '编写 PostgreSQL 迁移回滚演练步骤。',
    status: 'completed',
    total_tokens: 0,
    created_at: iso(2880),
    completed_at: iso(2800),
  },
  {
    id: '88888888-8888-4888-8888-888888888888',
    objective: '调研 SSE 断线重连的最佳实践并整理成清单。',
    status: 'running',
    total_tokens: 0,
    created_at: iso(9),
    completed_at: null,
  },
]

const RUN_RUNNING = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'
const RUN_WAITING = 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb'
const RUN_COMPLETED = 'eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee'
const RUN_FAILED = 'ffffffff-ffff-4fff-8fff-ffffffffffff'

const runs = [
  {
    id: RUN_RUNNING,
    task_id: tasks[0]!.id,
    run_number: 1,
    status: 'running',
    retry_count: 0,
    replan_count: 0,
    started_at: iso(3),
    completed_at: null,
    token_usage: { prompt_tokens: 820, completion_tokens: 410, total_tokens: 1230 },
  },
  {
    id: RUN_WAITING,
    task_id: tasks[1]!.id,
    run_number: 1,
    status: 'waiting_approval',
    retry_count: 0,
    replan_count: 0,
    started_at: iso(30),
    completed_at: null,
    token_usage: { prompt_tokens: 640, completion_tokens: 220, total_tokens: 860 },
  },
  {
    id: RUN_COMPLETED,
    task_id: tasks[2]!.id,
    run_number: 1,
    status: 'completed',
    retry_count: 0,
    replan_count: 1,
    started_at: iso(180),
    completed_at: iso(164),
    token_usage: { prompt_tokens: 120, completion_tokens: 30, total_tokens: 150 },
  },
  {
    id: RUN_FAILED,
    task_id: tasks[3]!.id,
    run_number: 1,
    status: 'failed',
    retry_count: 1,
    replan_count: 0,
    started_at: iso(320),
    completed_at: iso(301),
    token_usage: null,
  },
]

const steps = [
  {
    id: 'step-1',
    run_id: RUN_RUNNING,
    logical_id: 'logical-1',
    plan_version: 1,
    step_index: 0,
    step_type: 'reasoning',
    name: '拆解任务目标',
    description: '生成执行计划',
    status: 'completed',
    attempt_count: 1,
    error_message: null,
    started_at: iso(3),
    completed_at: iso(3),
  },
  {
    id: 'step-2',
    run_id: RUN_RUNNING,
    logical_id: 'logical-2',
    plan_version: 1,
    step_index: 1,
    step_type: 'tool',
    name: '检索行业动态',
    description: '调用 calculator 工具',
    status: 'running',
    attempt_count: 1,
    error_message: null,
    started_at: iso(2),
    completed_at: null,
  },
  {
    id: 'step-3',
    run_id: RUN_WAITING,
    logical_id: 'logical-3',
    plan_version: 1,
    step_index: 0,
    step_type: 'reasoning',
    name: '评估高风险操作',
    description: '等待人工审批后继续',
    status: 'completed',
    attempt_count: 1,
    error_message: null,
    started_at: iso(30),
    completed_at: iso(29),
  },
  {
    id: 'step-4',
    run_id: RUN_COMPLETED,
    logical_id: 'calc_v1',
    plan_version: 1,
    step_index: 0,
    step_type: 'tool',
    name: '计算表达式（计划 v1）',
    description: '首次计划中的计算步骤',
    status: 'completed',
    attempt_count: 1,
    error_message: null,
    started_at: iso(178),
    completed_at: iso(176),
  },
  {
    id: 'step-5',
    run_id: RUN_COMPLETED,
    logical_id: 'calc_v2',
    plan_version: 2,
    step_index: 0,
    step_type: 'tool',
    name: '重新规划后的计算步骤',
    description: '重规划版本保留历史步骤',
    status: 'completed',
    attempt_count: 1,
    error_message: null,
    started_at: iso(170),
    completed_at: iso(168),
  },
  {
    id: 'step-6',
    run_id: RUN_FAILED,
    logical_id: 'logical-6',
    plan_version: 1,
    step_index: 0,
    step_type: 'tool',
    name: '执行失败的工具步骤',
    description: '用于预览失败状态',
    status: 'failed',
    attempt_count: 2,
    error_message: '工具执行超时',
    started_at: iso(319),
    completed_at: iso(311),
  },
]

const toolCalls = [
  {
    id: 'call-1',
    run_id: RUN_RUNNING,
    tool_name: 'calculator',
    tool_version: '1.0.0',
    logical_call_id: 'logical-call-1',
    status: 'completed',
    risk_level: 'low',
    requires_approval: false,
    retry_count: 0,
    input: { expression: '(128 * 36) + 579' },
    started_at: iso(2),
    completed_at: iso(1),
  },
  {
    id: 'call-2',
    run_id: RUN_RUNNING,
    tool_name: 'calculator',
    tool_version: '1.0.0',
    logical_call_id: 'logical-call-2',
    status: 'running',
    risk_level: 'low',
    requires_approval: false,
    retry_count: 0,
    input: { expression: '2592 + 579' },
    started_at: iso(1),
    completed_at: null,
  },
  {
    id: 'call-3',
    run_id: RUN_WAITING,
    tool_name: 'calculator',
    tool_version: '1.0.0',
    logical_call_id: 'logical-call-3',
    status: 'pending',
    risk_level: 'high',
    requires_approval: true,
    retry_count: 0,
    input: { expression: '1+1' },
    started_at: null,
    completed_at: null,
  },
  {
    id: 'call-4',
    run_id: RUN_COMPLETED,
    tool_name: 'calculator',
    tool_version: '1.0.0',
    logical_call_id: 'logical-call-4',
    status: 'completed',
    risk_level: 'low',
    requires_approval: false,
    retry_count: 1,
    input: { expression: '(128 * 36) + 579' },
    started_at: iso(178),
    completed_at: iso(176),
  },
  {
    id: 'call-5',
    run_id: RUN_FAILED,
    tool_name: 'calculator',
    tool_version: '1.0.0',
    logical_call_id: 'logical-call-5',
    status: 'failed',
    risk_level: 'low',
    requires_approval: false,
    retry_count: 1,
    input: { expression: '1/0' },
    started_at: iso(319),
    completed_at: iso(311),
  },
]

const toolResults = [
  {
    id: 'result-1',
    tool_call_id: 'call-1',
    attempt_number: 1,
    outcome: 'succeeded',
    output: {
      expression: '(128 * 36) + 579',
      value: 5187,
      value_type: 'int',
      display: '5187',
      precision: 'exact_integer',
    },
    error_type: null,
    error_message: null,
    execution_time_ms: 4,
    created_at: iso(1),
  },
  {
    id: 'result-2',
    tool_call_id: 'call-4',
    attempt_number: 1,
    outcome: 'failed',
    output: null,
    error_type: 'tool_timeout',
    error_message: '第 1 次尝试超时',
    execution_time_ms: 60000,
    created_at: iso(177),
  },
  {
    id: 'result-4',
    tool_call_id: 'call-4',
    attempt_number: 2,
    outcome: 'succeeded',
    output: {
      expression: '(128 * 36) + 579',
      value: 5187,
      value_type: 'int',
      display: '5187',
      precision: 'exact_integer',
    },
    error_type: null,
    error_message: null,
    execution_time_ms: 5,
    created_at: iso(176),
  },
  {
    id: 'result-3',
    tool_call_id: 'call-5',
    attempt_number: 1,
    outcome: 'failed',
    output: null,
    error_type: 'tool_timeout',
    error_message: '工具执行超时',
    execution_time_ms: 60000,
    created_at: iso(311),
  },
]

function envelope(data: unknown): string {
  return JSON.stringify({ code: 0, message: 'ok', data })
}

function failure(status: number, code: number, message: string): { status: number; body: string } {
  return { status, body: JSON.stringify({ code, message, details: null }) }
}

function paginate<T>(items: T[], page: number, pageSize: number): unknown {
  const total = items.length
  const start = (page - 1) * pageSize
  return {
    items: items.slice(start, start + pageSize),
    total,
    page,
    page_size: pageSize,
    total_pages: Math.max(1, Math.ceil(total / pageSize)),
  }
}

async function readJson(req: IncomingMessage): Promise<Record<string, unknown>> {
  const chunks: Buffer[] = []
  for await (const chunk of req) {
    chunks.push(chunk as Buffer)
  }
  if (chunks.length === 0) {
    return {}
  }
  try {
    return JSON.parse(Buffer.concat(chunks).toString('utf8')) as Record<string, unknown>
  } catch {
    return {}
  }
}

function send(res: ServerResponse, status: number, body: string): void {
  res.statusCode = status
  res.setHeader('Content-Type', 'application/json; charset=utf-8')
  res.end(body)
}

function approvalItems() {
  return [
    {
      id: 'cccccccc-cccc-4ccc-8ccc-cccccccccccc',
      task_id: tasks[1]!.id,
      title: '写入工作区文件',
      description: '工具请求写入 /workspace/summary.md',
      risk_level: 'high',
      request_data: { path: '/workspace/summary.md' },
      status: 'pending',
      expires_at: iso(-20),
      created_at: iso(20),
    },
    {
      id: 'dddddddd-dddd-4ddd-8ddd-dddddddddddd',
      task_id: tasks[0]!.id,
      title: '执行 shell 命令',
      description: '工具请求执行只读检查命令',
      risk_level: 'medium',
      request_data: { command: 'ls -la' },
      status: 'pending',
      expires_at: iso(-30),
      created_at: iso(30),
    },
  ]
}

export function devMockPlugin(): Plugin {
  return {
    name: 'taskforge-dev-mock',
    apply: 'serve',
    configureServer(server) {
      server.middlewares.use(async (req, res, next) => {
        const url = new URL(req.url ?? '/', 'http://localhost')
        const path = url.pathname

        if (path === '/health/ready') {
          send(
            res,
            200,
            envelope({
              status: 'ready',
              checks: { postgres: 'ok', redis: 'ok', checkpoint: 'ok' },
            }),
          )
          return
        }
        if (!path.startsWith('/api/v1/')) {
          next()
          return
        }

        const method = req.method ?? 'GET'
        const page = Math.max(1, Number(url.searchParams.get('page') ?? '1'))
        const pageSize = Math.min(
          100,
          Math.max(1, Number(url.searchParams.get('page_size') ?? '20')),
        )

        if (path === '/api/v1/auth/login' && method === 'POST') {
          const body = await readJson(req)
          const email = typeof body.email === 'string' ? body.email : 'preview@taskforge.dev'
          send(
            res,
            200,
            envelope({
              access_token: 'mock-access-token',
              refresh_token: 'mock-refresh-token',
              token_type: 'Bearer',
              expires_in: 900,
              user: {
                id: '99999999-9999-4999-8999-999999999999',
                email,
                nickname: '预览用户',
                created_at: iso(10000),
              },
            }),
          )
          return
        }
        if (path === '/api/v1/auth/register' && method === 'POST') {
          const body = await readJson(req)
          send(
            res,
            201,
            envelope({
              id: '99999999-9999-4999-8999-999999999999',
              email: typeof body.email === 'string' ? body.email : 'preview@taskforge.dev',
              nickname: typeof body.nickname === 'string' ? body.nickname : null,
              created_at: iso(0),
            }),
          )
          return
        }
        if (path === '/api/v1/auth/refresh' && method === 'POST') {
          send(
            res,
            200,
            envelope({
              access_token: 'mock-access-token-2',
              refresh_token: 'mock-refresh-token-2',
              token_type: 'Bearer',
              expires_in: 900,
            }),
          )
          return
        }
        if (path === '/api/v1/auth/logout' && method === 'POST') {
          send(res, 200, envelope(null))
          return
        }

        if (path === '/api/v1/tasks' && method === 'GET') {
          const status = url.searchParams.get('status')
          const items = status ? tasks.filter((task) => task.status === status) : tasks
          send(res, 200, envelope(paginate(items, page, pageSize)))
          return
        }
        if (path === '/api/v1/tasks' && method === 'POST') {
          const body = await readJson(req)
          const objective = typeof body.objective === 'string' ? body.objective : '未命名任务'
          const task: MockTask = {
            id: crypto.randomUUID(),
            objective,
            status: 'pending',
            total_tokens: 0,
            created_at: new Date().toISOString(),
            completed_at: null,
          }
          tasks.unshift(task)
          send(res, 201, envelope(task))
          return
        }

        const taskMatch = path.match(/^\/api\/v1\/tasks\/([^/]+)$/)
        if (taskMatch && method === 'GET') {
          const task = tasks.find((item) => item.id === taskMatch[1])
          if (!task) {
            const error = failure(404, 40401, 'not found')
            send(res, error.status, error.body)
            return
          }
          send(
            res,
            200,
            envelope({
              ...task,
              final_answer:
                task.status === 'completed'
                  ? '# 最终回答\\n\\n预览任务的确定性最终回答：**5187**。\\n\\n```json\\n{"value": 5187}\\n```'
                  : null,
              total_cost: null,
              cost_status: 'unknown',
              started_at: task.status === 'pending' ? null : task.created_at,
            }),
          )
          return
        }
        const cancelMatch = path.match(/^\/api\/v1\/tasks\/([^/]+)\/cancel$/)
        if (cancelMatch && method === 'POST') {
          const task = tasks.find((item) => item.id === cancelMatch[1])
          if (!task) {
            const error = failure(404, 40401, 'not found')
            send(res, error.status, error.body)
            return
          }
          if (!['pending', 'running', 'waiting_approval'].includes(task.status)) {
            const error = failure(409, 40902, 'invalid state')
            send(res, error.status, error.body)
            return
          }
          task.status = 'cancelled'
          task.completed_at = new Date().toISOString()
          send(res, 200, envelope({ id: task.id, status: task.status }))
          return
        }
        const runsMatch = path.match(/^\/api\/v1\/tasks\/([^/]+)\/runs$/)
        if (runsMatch && method === 'GET') {
          const items = runs.filter((run) => run.task_id === runsMatch[1])
          send(res, 200, envelope(paginate(items, page, pageSize)))
          return
        }

        const runMatch = path.match(/^\/api\/v1\/runs\/([^/]+)$/)
        if (runMatch && method === 'GET') {
          const run = runs.find((item) => item.id === runMatch[1])
          if (!run) {
            const error = failure(404, 40401, 'not found')
            send(res, error.status, error.body)
            return
          }
          send(res, 200, envelope(run))
          return
        }
        const stepsMatch = path.match(/^\/api\/v1\/runs\/([^/]+)\/steps$/)
        if (stepsMatch && method === 'GET') {
          const items = steps.filter((step) => step.run_id === stepsMatch[1])
          send(res, 200, envelope(paginate(items, page, pageSize)))
          return
        }
        const toolCallsMatch = path.match(/^\/api\/v1\/runs\/([^/]+)\/tool-calls$/)
        if (toolCallsMatch && method === 'GET') {
          const items = toolCalls.filter((call) => call.run_id === toolCallsMatch[1])
          send(res, 200, envelope(paginate(items, page, pageSize)))
          return
        }
        const toolResultsMatch = path.match(/^\/api\/v1\/runs\/([^/]+)\/tool-results$/)
        if (toolResultsMatch && method === 'GET') {
          const callIds = new Set(
            toolCalls.filter((call) => call.run_id === toolResultsMatch[1]).map((call) => call.id),
          )
          const toolCallId = url.searchParams.get('tool_call_id')
          const items = toolResults.filter(
            (result) =>
              callIds.has(result.tool_call_id) &&
              (toolCallId === null || result.tool_call_id === toolCallId),
          )
          send(res, 200, envelope(paginate(items, page, pageSize)))
          return
        }

        if (path === '/api/v1/approvals' && method === 'GET') {
          send(res, 200, envelope(paginate(approvalItems(), page, pageSize)))
          return
        }

        const approvalMatch = path.match(/^\/api\/v1\/approvals\/([^/]+)$/)
        if (approvalMatch && method === 'GET') {
          const found = approvalItems().find((item) => item.id === approvalMatch[1])
          if (!found) {
            const error = failure(404, 40401, 'not found')
            send(res, error.status, error.body)
            return
          }
          send(res, 200, envelope({ ...found, decided_at: null, decision_reason: null }))
          return
        }

        next()
      })
    },
  }
}
