import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createVisibilityPoller } from '@/lib/poller'

function setHidden(hidden: boolean): void {
  Object.defineProperty(document, 'hidden', {
    configurable: true,
    value: hidden,
  })
}

beforeEach(() => {
  vi.useFakeTimers()
  setHidden(false)
})

afterEach(() => {
  vi.useRealTimers()
})

describe('visibility-aware poller', () => {
  it('does not start duplicate timers and stops cleanly', async () => {
    const task = vi.fn()
    const poller = createVisibilityPoller(task, 1000)
    poller.start()
    poller.start()
    expect(task).toHaveBeenCalledTimes(1)

    await vi.advanceTimersByTimeAsync(3000)
    expect(task).toHaveBeenCalledTimes(4)

    poller.stop()
    await vi.advanceTimersByTimeAsync(3000)
    expect(task).toHaveBeenCalledTimes(4)
  })

  it('pauses while the document is hidden and refreshes when visible again', async () => {
    const task = vi.fn()
    const poller = createVisibilityPoller(task, 1000)
    poller.start()
    expect(task).toHaveBeenCalledTimes(1)

    setHidden(true)
    document.dispatchEvent(new Event('visibilitychange'))
    await vi.advanceTimersByTimeAsync(3000)
    expect(task).toHaveBeenCalledTimes(1)

    setHidden(false)
    document.dispatchEvent(new Event('visibilitychange'))
    expect(task).toHaveBeenCalledTimes(2)
    await vi.advanceTimersByTimeAsync(1000)
    expect(task).toHaveBeenCalledTimes(3)
    poller.stop()
  })
})
