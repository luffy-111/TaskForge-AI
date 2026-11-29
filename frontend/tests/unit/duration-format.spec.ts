import { describe, expect, it } from 'vitest'
import {
  durationBetween,
  formatDateTimeSeconds,
  formatDurationMs,
  hasSubSecondPrecision,
  taskLifetime,
} from '@/lib/format'

describe('duration formatting', () => {
  it('shows real millisecond values without fabricating precision', () => {
    expect(formatDurationMs(3)).toBe('3 ms')
    expect(formatDurationMs(999)).toBe('999 ms')
    expect(formatDurationMs(1200)).toBe('1.2 秒')
    expect(formatDurationMs(65_000)).toBe('1 分 5 秒')
    expect(formatDurationMs(3_600_000)).toBe('1 小时')
    expect(formatDurationMs(90_000_000)).toBe('1 天 1 小时')
  })

  it('preserves a true zero and handles missing/invalid values', () => {
    expect(formatDurationMs(0)).toBe('0 ms')
    expect(formatDurationMs(0, false)).toBe('0 秒')
    expect(formatDurationMs(null)).toBe('—')
    expect(formatDurationMs(undefined)).toBe('—')
    expect(formatDurationMs(-1)).toBe('—')
    expect(formatDurationMs(Number.NaN)).toBe('—')
  })

  it('does not invent milliseconds for coarse second-only timestamps', () => {
    expect(formatDurationMs(500, false)).toBe('不足 1 秒')
    expect(formatDurationMs(1500, false)).toBe('2 秒')
    expect(formatDurationMs(65_000, false)).toBe('1 分 5 秒')
  })

  it('detects timestamp precision and keeps it consistent', () => {
    expect(hasSubSecondPrecision('2026-11-29T06:00:00.123Z')).toBe(true)
    expect(hasSubSecondPrecision('2026-11-29T06:00:00Z')).toBe(false)
    expect(durationBetween('2026-11-29T06:00:00.100Z', '2026-11-29T06:00:00.103Z')).toBe('3 ms')
    expect(durationBetween('2026-11-29T06:00:00Z', '2026-11-29T06:00:02Z')).toBe('2 秒')
    expect(durationBetween('2026-11-29T06:00:03Z', '2026-11-29T06:00:02Z')).toBe('—')
    expect(durationBetween(null, '2026-11-29T06:00:02Z')).toBe('—')
    expect(taskLifetime('2026-11-29T06:00:00Z', '2026-11-29T06:01:00Z')).toBe('1 分')
  })

  it('formats timestamps with seconds for execution records', () => {
    expect(formatDateTimeSeconds('2026-11-29T06:05:09Z')).toMatch(/2026\/11\/29.*09/)
    expect(formatDateTimeSeconds(null)).toBe('—')
    expect(formatDateTimeSeconds('not-a-date')).toBe('—')
  })
})
