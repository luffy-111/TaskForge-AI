import type { RunListItem } from '@/types/api'

/** 后端按 run_number 升序返回；这里仍做确定性排序，避免依赖偶然顺序。 */
export function sortRuns(runs: RunListItem[]): RunListItem[] {
  return runs.slice().sort((left, right) => {
    if (left.run_number !== right.run_number) {
      return left.run_number - right.run_number
    }
    return left.id.localeCompare(right.id)
  })
}

/** 最新 Run = run_number 最大者，而不是列表第一项。 */
export function latestRun(runs: RunListItem[]): RunListItem | null {
  return sortRuns(runs).at(-1) ?? null
}

export function findRun(runs: RunListItem[], runId: string | null): RunListItem | null {
  if (!runId) {
    return null
  }
  return runs.find((run) => run.id === runId) ?? null
}
