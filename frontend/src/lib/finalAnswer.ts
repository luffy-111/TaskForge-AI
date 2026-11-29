/**
 * 真实 Runtime 的 final_answer 是 Finalize 节点生成的确定性 JSON。
 * 本模块只做只读解析与类型收敛，不改变原文、不补造字段、不改写语义。
 */

export interface VerificationCheck {
  code: string
  passed: boolean
  message: string
}

export interface VerificationEvidence {
  kind: string
  id: string
}

export interface StructuredVerification {
  status: string
  summary: string
  unmetCriteria: string[]
  answerBasis: string[]
  checks: VerificationCheck[]
  evidence: VerificationEvidence[]
  note: string | null
}

export interface StructuredStep {
  id: string | null
  name: string | null
  status: string | null
  toolName: string | null
  output: unknown
}

export interface StructuredToolResult {
  toolName: string | null
  outcome: string | null
  attemptNumber: number | null
  data: unknown
}

export interface StructuredFinalAnswer {
  stage: string | null
  objective: string | null
  verification: StructuredVerification
  acceptanceCriteria: string[]
  completedSteps: StructuredStep[]
  toolResults: StructuredToolResult[]
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}

function text(value: unknown): string | null {
  return typeof value === 'string' && value.trim() ? value.trim() : null
}

function stringList(value: unknown): string[] {
  if (!Array.isArray(value)) {
    return []
  }
  return value.map((item) => text(item)).filter((item): item is string => item !== null)
}

function checks(value: unknown): VerificationCheck[] {
  if (!Array.isArray(value)) {
    return []
  }
  const result: VerificationCheck[] = []
  for (const item of value) {
    if (!isRecord(item)) {
      continue
    }
    const code = text(item.code)
    const message = text(item.message)
    if (code === null || typeof item.passed !== 'boolean') {
      continue
    }
    result.push({ code, passed: item.passed, message: message ?? '' })
  }
  return result
}

function evidence(value: unknown): VerificationEvidence[] {
  if (!Array.isArray(value)) {
    return []
  }
  const result: VerificationEvidence[] = []
  for (const item of value) {
    if (!isRecord(item)) {
      continue
    }
    const kind = text(item.kind)
    const id = text(item.id)
    if (kind !== null && id !== null) {
      result.push({ kind, id })
    }
  }
  return result
}

function steps(value: unknown): StructuredStep[] {
  if (!Array.isArray(value)) {
    return []
  }
  const result: StructuredStep[] = []
  for (const item of value) {
    if (!isRecord(item)) {
      continue
    }
    result.push({
      id: text(item.id) ?? text(item.step_uuid),
      name: text(item.name),
      status: text(item.status),
      toolName: text(item.tool_name),
      output: item.output ?? null,
    })
  }
  return result
}

function toolResults(value: unknown): StructuredToolResult[] {
  if (!Array.isArray(value)) {
    return []
  }
  const result: StructuredToolResult[] = []
  for (const item of value) {
    if (!isRecord(item)) {
      continue
    }
    const attempt = item.attempt_number
    result.push({
      toolName: text(item.tool_name),
      outcome: text(item.outcome),
      attemptNumber: typeof attempt === 'number' && Number.isFinite(attempt) ? attempt : null,
      data: item.data ?? item.output ?? null,
    })
  }
  return result
}

/**
 * 识别已知的结构化回答 Schema；非法 JSON 或未知结构返回 null，
 * 调用方应回退到原有的安全 Markdown / 纯文本渲染。
 */
export function parseFinalAnswer(raw: string | null | undefined): StructuredFinalAnswer | null {
  if (typeof raw !== 'string' || !raw.trim()) {
    return null
  }
  let parsed: unknown
  try {
    parsed = JSON.parse(raw)
  } catch {
    return null
  }
  if (!isRecord(parsed)) {
    return null
  }
  const rawVerification = parsed.verification
  if (!isRecord(rawVerification)) {
    return null
  }
  const status = text(rawVerification.status)
  const summary = text(rawVerification.summary)
  if (status === null && summary === null) {
    return null
  }

  return {
    stage: text(parsed.stage),
    objective: text(parsed.objective),
    verification: {
      status: status ?? 'unknown',
      summary: summary ?? '',
      unmetCriteria: stringList(rawVerification.unmet_criteria),
      answerBasis: stringList(rawVerification.answer_basis),
      checks: checks(rawVerification.checks),
      evidence: evidence(rawVerification.evidence),
      note: text(rawVerification.note),
    },
    acceptanceCriteria: stringList(parsed.acceptance_criteria),
    completedSteps: steps(parsed.completed_steps),
    toolResults: toolResults(parsed.tool_results),
  }
}

const VERIFICATION_STATUS_LABELS: Record<string, string> = {
  passed: '验证通过',
  target_achieved: '验证通过',
  failed: '验证未通过',
  verification_failed: '验证未通过',
  blocked: '执行受阻',
  inconsistent_data: '执行受阻',
  incomplete: '尚未完成',
  deadline_exhausted: '执行超时',
  budget_exhausted: '预算耗尽',
  unknown: '验证状态未知',
}

export function verificationStatusLabel(status: string): string {
  return VERIFICATION_STATUS_LABELS[status] ?? status
}

export function verificationTone(status: string): 'success' | 'destructive' | 'warning' {
  if (status === 'passed' || status === 'target_achieved') {
    return 'success'
  }
  if (status === 'failed' || status === 'verification_failed') {
    return 'destructive'
  }
  return 'warning'
}

export function passedCheckCount(items: VerificationCheck[]): number {
  return items.filter((item) => item.passed).length
}
