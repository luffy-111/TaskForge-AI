/**
 * 可见性感知的轮询器：页面隐藏时暂停，恢复可见时立即刷新并重新计时。
 * 不累积定时器；start/stop 可重复调用。
 */
export interface VisibilityPoller {
  start: () => void
  stop: () => void
  isRunning: () => boolean
}

export function createVisibilityPoller(
  task: () => void | Promise<void>,
  intervalMs: number,
): VisibilityPoller {
  let timer: ReturnType<typeof setInterval> | null = null
  let started = false

  function clearTimer(): void {
    if (timer !== null) {
      clearInterval(timer)
      timer = null
    }
  }

  function schedule(): void {
    clearTimer()
    timer = setInterval(() => {
      void task()
    }, intervalMs)
  }

  function isHidden(): boolean {
    return typeof document !== 'undefined' && document.hidden
  }

  function onVisibilityChange(): void {
    if (isHidden()) {
      clearTimer()
      return
    }
    void task()
    schedule()
  }

  function start(): void {
    if (started || typeof window === 'undefined') {
      return
    }
    started = true
    document.addEventListener('visibilitychange', onVisibilityChange)
    if (!isHidden()) {
      void task()
      schedule()
    }
  }

  function stop(): void {
    if (!started) {
      return
    }
    started = false
    clearTimer()
    if (typeof document !== 'undefined') {
      document.removeEventListener('visibilitychange', onVisibilityChange)
    }
  }

  return { start, stop, isRunning: () => started }
}
