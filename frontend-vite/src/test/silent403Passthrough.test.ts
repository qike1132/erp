/**
 * H-03 回归：`silent403` 必须真正透传到 axios config（2026-12-05 审计）。
 *
 * 背景
 * ----
 * `get()` 的 `options.silent403` 原先**只在类型声明里出现、从未被读取** ——
 * `service.get<T>(url, { params, signal })` 只透传 `params`+`signal`，`silent403`
 * 被丢弃；拦截器（request.ts:188）读的 `error.config.silent403` 因此**恒为 undefined**。
 * M-38 声称的「请求级静默豁免」从未生效。
 *
 * 后果：`notificationApi.unreadCount()`（唯一声明 `silent403: true` 的调用方，
 * 由 `useNotifications.ts` 的 30s `setInterval` 驱动、`NotificationBell` 常驻挂载）
 * 在无通知权限的用户上**每 30 秒弹一次「权限不足」**
 * （`_403_TOAST_WINDOW_MS = 3000` < 30000ms 轮询周期，去重窗完全挡不住）。
 *
 * 为什么现有测试没抓到
 * --------------------
 * `globalDataRouteCancel.test.ts` 用 `vi.mock('@/api/request')` 把 `get` **整个换掉**，
 * 只断言「传给 mock 的 options 对象长什么样」——对「options 有没有落到 axios」零覆盖。
 * 这是 AGENTS.md 铁律 3 说的「mock 存在性断言」。
 *
 * 本测试的手法
 * ------------
 * 照 `getDedupeSignal.test.ts` 的做法：只 mock `axios` 的传输层，`request.ts` 的
 * 去重/透传逻辑全真。断言落在**底层 axios 实例收到的 config**上。
 *
 * 变异锚点
 * --------
 * 把 `get()` 里的 `...(options?.silent403 ? { silent403: true } : {})` 删掉，
 * 本测试必须变红。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'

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
  getSpy.mockResolvedValue({ data: { ok: true } })
  vi.resetModules()
  requestModule = await import('@/api/request')
})

/** 取底层 axios get 收到的第 2 个参数（config）。 */
function lastAxiosConfig(): Record<string, unknown> {
  const call = getSpy.mock.calls.at(-1)
  expect(call, '底层 axios.get 未被调用').toBeDefined()
  return (call?.[1] ?? {}) as Record<string, unknown>
}

describe('silent403 透传到 axios config（H-03）', () => {
  it('声明 silent403 时，底层 axios config 必须带 silent403: true', async () => {
    await requestModule.get('/notifications/unread-count', undefined, { silent403: true })

    const cfg = lastAxiosConfig()
    expect(cfg.silent403).toBe(true)
  })

  it('未声明 silent403 时，底层 config 不得带该键（不污染普通请求）', async () => {
    await requestModule.get('/orders')

    const cfg = lastAxiosConfig()
    expect('silent403' in cfg).toBe(false)
  })

  it('silent403: false 显式声明时同样不注入（只认 true）', async () => {
    await requestModule.get('/orders', undefined, { silent403: false })

    const cfg = lastAxiosConfig()
    expect('silent403' in cfg).toBe(false)
  })

  it('silent403 与 params/signal 同时存在时三者都保留', async () => {
    const controller = new AbortController()
    await requestModule.get(
      '/notifications/unread-count',
      { page: 2 },
      { silent403: true, signal: controller.signal, routeCancel: false },
    )

    const cfg = lastAxiosConfig()
    expect(cfg.params).toEqual({ page: 2 })
    expect(cfg.signal).toBeInstanceOf(AbortSignal)
    expect(cfg.silent403).toBe(true)
  })

  it('拦截器读的是 error.config.silent403 —— 键名必须完全一致', async () => {
    // 护栏：若有人把透传键改名（如 silent_403），拦截器会读不到、静默失效。
    const src = await import('node:fs').then(fs =>
      fs.readFileSync('src/api/request.ts', 'utf8'),
    )
    const interceptorReads = src.includes('cfg?.silent403')
    const getPasses = /\.\.\.\(options\?\.silent403 \? \{ silent403: true \} : \{\}\)/.test(src)
    expect(interceptorReads, '拦截器必须读 cfg?.silent403').toBe(true)
    expect(getPasses, 'get() 必须透传同名键 silent403').toBe(true)
  })
})

describe('真实调用方：unreadCount 的 silent403 生效（H-03 端到端）', () => {
  it('notificationApi.unreadCount() 的 silent403 必须落到 axios config', async () => {
    const { notificationApi } = await import('@/api/notification')
    await notificationApi.unreadCount()

    const cfg = lastAxiosConfig()
    expect(cfg.silent403, 'unreadCount 的 30s 轮询必须静默 403').toBe(true)
  })

  it('notificationApi.list() 不声明 silent403（只有 unreadCount 需要）', async () => {
    const { notificationApi } = await import('@/api/notification')
    await notificationApi.list({ page: 1 })

    const cfg = lastAxiosConfig()
    expect('silent403' in cfg).toBe(false)
  })
})
