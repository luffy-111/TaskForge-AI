const dateTimeFormatter = new Intl.DateTimeFormat('zh-CN', {
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
  hour: '2-digit',
  minute: '2-digit',
  hour12: false,
})

const dateTimeSecondsFormatter = new Intl.DateTimeFormat('zh-CN', {
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
  hour: '2-digit',
  minute: '2-digit',
  second: '2-digit',
  hour12: false,
})

export function formatDateTime(value: string | null | undefined): string {
  if (!value) {
    return '—'
  }
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) {
    return '—'
  }
  return dateTimeFormatter.format(date)
}

/** 执行步骤等需要秒级可读性时使用；仍不宣称毫秒精度。 */
export function formatDateTimeSeconds(value: string | null | undefined): string {
  if (!value) {
    return '—'
  }
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) {
    return '—'
  }
  return dateTimeSecondsFormatter.format(date)
}

export function formatNumber(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return '—'
  }
  return new Intl.NumberFormat('zh-CN').format(value)
}

function trimDecimal(value: number): string {
  return value.toFixed(1).replace(/\.0$/, '')
}

function formatSeconds(totalSeconds: number, precise: boolean): string {
  const value = precise ? Math.round(totalSeconds * 10) / 10 : Math.round(totalSeconds)
  if (value < 60) {
    return precise ? `${trimDecimal(value)} 秒` : `${value} 秒`
  }
  const minutes = Math.floor(value / 60)
  const seconds = Math.round((value - minutes * 60) * 10) / 10
  if (minutes < 60) {
    if (seconds === 0) {
      return `${minutes} 分`
    }
    return `${minutes} 分 ${precise ? trimDecimal(seconds) : Math.round(seconds)} 秒`
  }
  const hours = Math.floor(minutes / 60)
  const remainingMinutes = minutes % 60
  if (hours < 24) {
    return remainingMinutes > 0 ? `${hours} 小时 ${remainingMinutes} 分` : `${hours} 小时`
  }
  const days = Math.floor(hours / 24)
  const remainingHours = hours % 24
  return remainingHours > 0 ? `${days} 天 ${remainingHours} 小时` : `${days} 天`
}

/**
 * 统一耗时格式化。
 *
 * - `precise=true` 表示毫秒是真实测量值，可展示 ms / 一位小数秒。
 * - `precise=false` 表示来源时间戳只有秒级精度，绝不虚构毫秒。
 * - 缺失/非法/负数显示 `—`；真实 0 保留 0 的语义。
 */
export function formatDurationMs(milliseconds: number | null | undefined, precise = true): string {
  if (milliseconds === null || milliseconds === undefined || !Number.isFinite(milliseconds)) {
    return '—'
  }
  if (milliseconds < 0) {
    return '—'
  }
  const rounded = Math.round(milliseconds)
  if (rounded === 0) {
    return precise ? '0 ms' : '0 秒'
  }
  if (!precise) {
    if (rounded < 1000) {
      return '不足 1 秒'
    }
    return formatSeconds(Math.round(rounded / 1000), false)
  }
  if (rounded < 1000) {
    return `${rounded} ms`
  }
  return formatSeconds(rounded / 1000, true)
}

/** 时间戳是否带小数秒；没有小数秒时只能诚实展示秒级精度。 */
export function hasSubSecondPrecision(value: string | null | undefined): boolean {
  return typeof value === 'string' && /\.\d+/.test(value)
}

export function durationBetween(
  startedAt: string | null | undefined,
  completedAt: string | null | undefined,
): string {
  if (!startedAt || !completedAt) {
    return '—'
  }
  const start = new Date(startedAt).getTime()
  const end = new Date(completedAt).getTime()
  if (Number.isNaN(start) || Number.isNaN(end) || end < start) {
    return '—'
  }
  const precise = hasSubSecondPrecision(startedAt) && hasSubSecondPrecision(completedAt)
  return formatDurationMs(end - start, precise)
}

/** Task 列表只有 created/completed，不能把它称为执行耗时。 */
export function taskLifetime(createdAt: string, completedAt: string | null): string | null {
  if (!completedAt) {
    return null
  }
  const start = new Date(createdAt).getTime()
  const end = new Date(completedAt).getTime()
  if (Number.isNaN(start) || Number.isNaN(end) || end < start) {
    return null
  }
  const precise = hasSubSecondPrecision(createdAt) && hasSubSecondPrecision(completedAt)
  return formatDurationMs(end - start, precise)
}

export function formatTokenTotal(value: number | null | undefined): string {
  if (value === null || value === undefined) {
    return '—'
  }
  return formatNumber(value)
}

export function truncate(text: string, max = 160): string {
  return text.length > max ? `${text.slice(0, max)}…` : text
}
