/**
 * F1 回归：GET 去重键必须区分 signal 持有者（2026-12-04 审核）。
 *
 * 背景：`_dedupeKey` 原先只用 `url+params+#rc`，忽略 `options.signal`。
 * A 组件带 signal 调用、B 组件同参数不带 signal 时会命中同一条目，
 * B 拿到 A 的 Promise；A 一旦 abort（路由切换/组件卸载），B 的请求被连带取消
 * ——B 侧表现为「莫名失败」或「加载中卡死」。
 *
 * 本测试锁三件事：
 * 1. 不同 signal 的两次同参 GET **不得**共享 Promise；
 * 2. 同一个 signal 的两次同参 GET **可以**共享（正常去重收益不能丢）；
 * 3. 都不带 signal 时仍去重（原有行为不能回退）。
 *
 * 变异锚点：把 `_dedupeKey` 的 `_signalKey(signal)` 段删掉，第 1 组必须变红。
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'

// 用可控的假 axios 实例替换真实网络层：只关心「底层被调用了几次」。
const getSpy = vi.fn()

vi.mock('axios', async () => {
  const actual = await vi.importActual<typeof import('axios')>('axios')
  const instance = {
    get: (...args: unknown[]) => getSpy(...args),
    post: vi.fn(),
    put: vi.fn(),
    delete: vi.fn(),
    patch: vi.fn(),
    interceptors: {
      request: { use: vi.fn() },
      response: { use: vi.fn() },
    },
  }
  return {
    ...actual,
    default: { ...actual.default, create: () => instance, isCancel: actual.default.isCancel },
  }
})

let requestModule: typeof import('@/api/request')

beforeEach(async () => {
  getSpy.mockReset()
  // 每次拿到干净模块（_inflightGet / _signalIds 是模块级状态）
  vi.resetModules()
  requestModule = await import('@/api/request')
})

afterEach(() => {
  requestModule.abortPendingRequests()
})

function deferred<T>() {
  let resolve!: (v: T) => void
  let reject!: (e: unknown) => void
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej })
  return { promise, resolve, reject }
}

describe('GET 去重与 signal 的关系', () => {
  it('不同 signal 的同参 GET 必须各自发起（不共享 Promise）', async () => {
    const a = deferred<unknown>()
    const b = deferred<unknown>()
    getSpy.mockReturnValueOnce(a.promise).mockReturnValueOnce(b.promise)

    const sigA = new AbortController()
    const sigB = new AbortController()

    const p1 = requestModule.get('/same', { x: 1 }, { signal: sigA.signal })
    const p2 = requestModule.get('/same', { x: 1 }, { signal: sigB.signal })

    // 关键断言：底层必须被调用两次，而不是复用第一个 Promise
    expect(getSpy).toHaveBeenCalledTimes(2)
    expect(p1).not.toBe(p2)

    a.resolve('A')
    b.resolve('B')
    await expect(p1).resolves.toBe('A')
    await expect(p2).resolves.toBe('B')
  })

  it('A 的 signal abort 不得连带取消 B 的请求', async () => {
    const a = deferred<unknown>()
    const b = deferred<unknown>()
    getSpy.mockReturnValueOnce(a.promise).mockReturnValueOnce(b.promise)

    const sigA = new AbortController()
    const sigB = new AbortController()

    const p1 = requestModule.get('/same', { x: 2 }, { signal: sigA.signal })
    const p2 = requestModule.get('/same', { x: 2 }, { signal: sigB.signal })

    sigA.abort() // 只取消 A
    a.reject(Object.assign(new Error('canceled'), { code: 'ERR_CANCELED' }))
    await expect(p1).rejects.toMatchObject({ code: 'ERR_CANCELED' })

    // B 仍能正常完成
    b.resolve('B-ok')
    await expect(p2).resolves.toBe('B-ok')
  })

  it('同一个 signal 的同参 GET 仍要去重（收益不能丢）', async () => {
    const d = deferred<unknown>()
    getSpy.mockReturnValue(d.promise)
    const sig = new AbortController()

    const p1 = requestModule.get('/same', { x: 3 }, { signal: sig.signal })
    const p2 = requestModule.get('/same', { x: 3 }, { signal: sig.signal })

    expect(getSpy).toHaveBeenCalledTimes(1)
    expect(p1).toBe(p2)

    d.resolve('ok')
    await expect(p1).resolves.toBe('ok')
  })

  it('都不带 signal 时仍然去重（原有行为不回退）', async () => {
    const d = deferred<unknown>()
    getSpy.mockReturnValue(d.promise)

    const p1 = requestModule.get('/same', { x: 4 })
    const p2 = requestModule.get('/same', { x: 4 })

    expect(getSpy).toHaveBeenCalledTimes(1)
    expect(p1).toBe(p2)

    d.resolve('ok')
    await expect(p1).resolves.toBe('ok')
  })

  it('带 signal 与不带 signal 的同参 GET 不得共享', async () => {
    const a = deferred<unknown>()
    const b = deferred<unknown>()
    getSpy.mockReturnValueOnce(a.promise).mockReturnValueOnce(b.promise)
    const sig = new AbortController()

    const p1 = requestModule.get('/same', { x: 5 }, { signal: sig.signal })
    const p2 = requestModule.get('/same', { x: 5 })

    expect(getSpy).toHaveBeenCalledTimes(2)
    expect(p1).not.toBe(p2)

    a.resolve('A'); b.resolve('B')
    await expect(p1).resolves.toBe('A')
    await expect(p2).resolves.toBe('B')
  })
})
