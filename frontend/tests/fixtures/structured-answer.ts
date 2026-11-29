export const STRUCTURED_ANSWER = {
  stage: '03-c-verified',
  objective: '计算 (128 * 36) + 579',
  verification: {
    status: 'passed',
    summary: 'calculator 返回 5187，计算正确。',
    unmet_criteria: [],
    answer_basis: ['calculator 的真实持久化结果为 5187。'],
    evidence: [{ kind: 'tool_result', id: '11111111-1111-4111-8111-111111111111' }],
    checks: [
      { code: 'all_steps_terminal', passed: true, message: '所有步骤已终态' },
      { code: 'tool_evidence_complete', passed: true, message: '工具证据完整' },
    ],
    note: '语义验证是受限模型基于持久化证据的判断，不是形式化正确性证明。',
  },
  acceptance_criteria: ['最终回答必须包含 5187'],
  completed_steps: [
    {
      id: 'calculate_expression',
      step_uuid: '22222222-2222-4222-8222-222222222222',
      name: '计算算术表达式',
      status: 'completed',
      tool_name: 'calculator',
      output: {
        tool_call_id: '33333333-3333-4333-8333-333333333333',
        outcome: 'succeeded',
        attempt_number: 1,
        data: { value: 5187, display: '5187', expression: '(128 * 36) + 579' },
      },
    },
  ],
  tool_results: [
    {
      tool_call_id: '33333333-3333-4333-8333-333333333333',
      tool_name: 'calculator',
      outcome: 'succeeded',
      attempt_number: 1,
      data: { value: 5187 },
    },
  ],
}

export const STRUCTURED_RAW = JSON.stringify(STRUCTURED_ANSWER)
