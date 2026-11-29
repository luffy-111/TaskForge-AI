import { describe, expect, it } from 'vitest'
import { findRun, latestRun, sortRuns } from '@/lib/runSelection'
import type { RunListItem } from '@/types/api'

function run(id: string, runNumber: number): RunListItem {
  return {
    id,
    run_number: runNumber,
    status: 'completed',
    retry_count: 0,
    replan_count: 0,
    started_at: '2026-11-29T06:00:00Z',
    completed_at: '2026-11-29T06:01:00Z',
  }
}

describe('run selection', () => {
  it('sorts by run_number rather than relying on response order', () => {
    const sorted = sortRuns([run('b', 2), run('a', 1)])
    expect(sorted.map((item) => item.run_number)).toEqual([1, 2])
  })

  it('selects the highest run_number as latest, not the first item', () => {
    const item = latestRun([run('a', 1), run('c', 3), run('b', 2)])
    expect(item?.id).toBe('c')
  })

  it('returns null when there are no runs', () => {
    expect(latestRun([])).toBeNull()
  })

  it('finds a requested historical run and handles missing ids', () => {
    const runs = [run('a', 1), run('b', 2)]
    expect(findRun(runs, 'a')?.run_number).toBe(1)
    expect(findRun(runs, 'missing')).toBeNull()
    expect(findRun(runs, null)).toBeNull()
  })
})
