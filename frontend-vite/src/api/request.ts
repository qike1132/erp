import axios from 'axios'
import type {
  AxiosAdapter,
  AxiosError,
  AxiosInstance,
  AxiosRequestConfig,
  AxiosResponse,
  InternalAxiosRequestConfig,
} from 'axios'
import { devLog } from '@/utils/devLog'
import { extractErrorBody } from './errorBody'

// TODO(技术栈优化): 本模块可考虑用原生 fetch 替代 axios 以减小打包体积。
// 当前深度依赖 axios 特性（请求/响应拦截器、isAxiosError 类型守卫、retry 退避逻辑），
// 直接替换风险较高，暂保留。
// 替换时需重写：CSRF token 注入、401 跳转/403 提示、文件上传(multipart)、
// 文件下载(blob/arraybuffer)、502/503/504 重试退避。

let isRedirecting401 = false

// 2026-12-04 代码审核 F7：403 提示按「端点 + 文案」各自去重（原为全局单布尔窗口，
// 窗口内其他端点的 403 全被吞掉 → 用户零感知）。键 → 上次提示时间戳。
const _shown403At = new Map<string, number>()
const _403_TOAST_WINDOW_MS = 3000

// CSRF Token 内存缓存：优先从缓存读取，避免 document.cookie 被 XSS 窃取
// 首次请求时从响应头 x-csrf-token 获取并缓存，后续请求直接使用
let _csrfCache: string | null = null

// 401 刷新令牌单飞：并发多个 401 共享同一个 refresh 请求，避免重复刷新
let _refreshPromise: Promise<boolean | 'rate_limited' | 'transient'> | null = null

/** 清空 CSRF 缓存（注销时调用） */
export function clearCsrfCache(): void {
  _csrfCache = null
}

/**
 * PC 端（Cookie 认证）从 Cookie 读取 CSRF token。
 * 后端 CSRF 中间件只对 Bearer 请求在响应头设置 X-CSRF-Token；
 * PC 端登录是 Cookie 认证（无 Bearer），因此响应头中没有 X-CSRF-Token，
 * 必须从 Cookie 兜底读取。
 */
function getCsrfFromCookie(): string {
  const match = document.cookie.match(/(?:^|;\s*)fastapi_csrf_token=([^;]*)/)
  return match ? decodeURIComponent(match[1] ?? '') : ''
}

const axiosInstance: AxiosInstance = axios.create({
  baseURL: import.meta.env.VITE_API_BASE_URL || '/api/v1',
  timeout: 15000,
  withCredentials: true,
})

/**
 * F10（2026-12-04 审核）：把 axios 实例声明成「已解包」的 HTTP 客户端。
 *
 * 响应拦截器（下方）在**运行时**已经把 `AxiosResponse` 拆成 `response.data`，
 * 但实例类型仍是 AxiosInstance —— 于是每个封装函数都得写 `as Promise<T>` 把
 * 类型骗回来（原先 8 处），axios 的泛型链被彻底打断，改一个返回值类型
 * 全链路都不会报错。
 *
 * 这里用一份显式接口描述「运行时真实行为」：方法返回的是**解包后的业务数据**。
 * 拦截器仍然挂在原始 axiosInstance 上（需要 AxiosInstance 的类型）。
 * 这是一次性、集中在一处的类型断言（`as unknown as HttpClient`），
 * 换来调用侧 0 处断言。
 */
export interface HttpClient {
  <T = unknown>(config: InternalAxiosRequestConfig): Promise<T>
  get<T = unknown>(url: string, config?: AxiosRequestConfig): Promise<T>
  post<T = unknown>(url: string, data?: unknown, config?: AxiosRequestConfig): Promise<T>
  put<T = unknown>(url: string, data?: unknown, config?: AxiosRequestConfig): Promise<T>
  patch<T = unknown>(url: string, data?: unknown, config?: AxiosRequestConfig): Promise<T>
  delete<T = unknown>(url: string, config?: AxiosRequestConfig): Promise<T>
  /** 实例默认配置（测试用 adapter 注入；生产代码不直接改它）。 */
  defaults: AxiosRequestConfig & { adapter?: AxiosAdapter }
}

const service: HttpClient = axiosInstance as unknown as HttpClient

/** 带扩展标记的请求配置（用于 401 刷新重放控制） */
type RetryableAxiosConfig = InternalAxiosRequestConfig & {
  _retried?: boolean
  _skipAuthRefresh?: boolean
}

/** 刷新被限流后的冷却截止时间：冷却期内直接复用结论，不再往同一个桶里加计数 */
let _refreshBlockedUntil = 0

/**
 * 尝试用 refresh_token 刷新 access_token（单飞）。
 * Web 端：后端用 refresh_token cookie 校验并自动回写新 access_token cookie。
 *
 * 返回值：
 * - true：刷新成功，可重放原请求；
 * - false：会话确实失效（应登出）；
 * - 'rate_limited' / 'transient'：限流或后端重启/网关抖动一类的瞬态故障，
 *   **不得登出**，由调用方按「稍后重试」处理。
 */
async function refreshAccessToken(): Promise<boolean | 'rate_limited' | 'transient'> {
  if (Date.now() < _refreshBlockedUntil) return 'rate_limited'
  if (!_refreshPromise) {
    _refreshPromise = (async () => {
      try {
        await service.post('/auth/refresh', {}, {
          _skipAuthRefresh: true,
        } as RetryableAxiosConfig)
        return true
      } catch (e) {
        const status = axios.isAxiosError(e) ? e.response?.status : undefined
        if (status === 429) {
          // 刷新端点有 IP 级限流：误伤时不能把在线用户踢下线
          _refreshBlockedUntil = Date.now() + 10_000
          return 'rate_limited'
        }
        // 无响应 / 5xx 是后端重启、网关抖动一类的瞬态故障，同样不能当成会话失效，
        // 否则一次发布就会把所有在线用户集体登出
        if (status === undefined || status >= 500) return 'transient'
        return false
      } finally {
        _refreshPromise = null
      }
    })()
  }
  return _refreshPromise
}

axiosInstance.interceptors.request.use((config: InternalAxiosRequestConfig) => {
  const method = config.method?.toLowerCase()
  if (method && ['post', 'put', 'delete', 'patch'].includes(method)) {
    // PC 端登录是 Cookie 认证（无 Bearer），后端不会在响应头设置 X-CSRF-Token，
    // 需从 Cookie 兜底读取，否则首次 POST 请求会 403
    const csrfToken = _csrfCache || getCsrfFromCookie()
    if (csrfToken) {
      config.headers['X-CSRF-Token'] = csrfToken
    }
  }
  if (import.meta.env.DEV) {
    devLog(`[API] ${method?.toUpperCase()} ${config.baseURL}${config.url}`)
  }
  return config
})

axiosInstance.interceptors.response.use(
  (response: AxiosResponse) => {
    const csrfFromHeader = response.headers['x-csrf-token']
    if (csrfFromHeader) {
      _csrfCache = csrfFromHeader as string
    }
    return response.data
  },
  async (error: AxiosError) => {
    if (error.response?.status === 401) {
      const config = error.config as RetryableAxiosConfig | undefined
      const isLoginRequest = config?.url?.includes('/auth/login') ?? false
      // 首次 401：用 refresh_token 刷新 access_token 后重放原请求（登录接口除外）
      if (config && !config._retried && !config._skipAuthRefresh && !isLoginRequest) {
        config._retried = true
        const refreshed = await refreshAccessToken()
        if (refreshed === true) {
          try {
            // 原 signal 可能已被路由切换 abort；重放不应继承，否则刷新成功也会立刻取消
            config.signal = new AbortController().signal
            return await service(config)
          } catch {
            // 重放仍失败：继续走登出逻辑
          }
        }
        if (refreshed === 'rate_limited' || refreshed === 'transient') {
          // 限流/瞬态故障 ≠ 会话失效：保持登录态，打标记后交给调用方按「稍后重试」处理
          ;(error as AxiosError & { __authRefreshDeferred?: boolean }).__authRefreshDeferred = true
          return Promise.reject(error)
        }
      }
      if (!isRedirecting401) {
        isRedirecting401 = true
        window.dispatchEvent(new CustomEvent('auth:expired'))
        setTimeout(() => { isRedirecting401 = false }, 2000)
      }
    }
    if (error.response?.status === 403) {
      // 两种错误体（统一 {error:{message}} / 扁平 {detail}）统一走提取函数；
      // 直接读 data.detail 会让 AppError 体系的 403 退化成默认文案。
      const detail = extractErrorBody(error.response?.data).message || '权限不足'
      console.warn('[API 403]', detail)
      // M-38（2026-11-21 审计）：请求级静默豁免——轮询/预取类调用方在 config
      // 声明 silent403，避免每 30s 一次的权限弹窗风暴（3s 去重窗只防并发不防周期）。
      const cfg = error.config as (typeof error.config & { silent403?: boolean }) | undefined
      if (cfg?.silent403) return Promise.reject(error)
      // 2026-12-04 代码审核 F7：原实现是一个**全局** 3 秒布尔窗口
      // （isShowing403）——窗口内所有其他端点的 403 只进 console.warn，用户
      // 零感知（典型：页面并发拉 5 个接口，只有第一个 403 会提示，其余静默）。
      // 现改为按「端点 + 文案」维度各自去重：同一端点 3 秒内只提示一次（防抖），
      // 不同端点互不吞没。
      const dedupeKey = `${error.config?.method ?? ''} ${error.config?.url ?? ''}|${detail}`
      const now = Date.now()
      const lastShown = _shown403At.get(dedupeKey) ?? 0
      if (now - lastShown >= _403_TOAST_WINDOW_MS) {
        _shown403At.set(dedupeKey, now)
        try {
          const { toast } = await import('@/composables/useToast')
          toast.warning(detail, { duration: 3000 })
        } catch { /* composable 不可用时静默降级 */ }
        // 顺带清理过期键，避免长时间运行后 Map 无限增长（端点数是有限集）
        if (_shown403At.size > 200) {
          for (const [k, at] of _shown403At) {
            if (now - at > _403_TOAST_WINDOW_MS) _shown403At.delete(k)
          }
        }
      }
    }
    return Promise.reject(error)
  },
)

// 下载/导出不再走通用重试：大文件 15s 超时会被当成可重试错误重放（A-M29）。
// 业务 GET 的重试由各 API 层按需处理，这里不再保留未使用的通用重试器。

// GET 请求去重：同一 url+params 的并发 GET 共享同一个 Promise，避免重复网络请求。
const _inflightGet = new Map<string, Promise<unknown>>()

// 路由切换时取消上一路由的未完成 GET，避免旧响应回填新页面
const _pendingControllers = new Set<AbortController>()

// 2026-12-04 审核 F1：去重键必须区分「谁持有这次请求的取消权」。
// 旧实现只用 url+params+#rc，忽略 options.signal —— A 组件带 signal 调用、
// B 组件同参数不带 signal 时会命中同一条目，B 拿到 A 的 Promise；A 一旦 abort
// （路由切换/组件卸载），B 的请求被连带取消，表现为「B 莫名失败或卡加载」。
//
// 用 WeakMap 给每个 AbortSignal 分配稳定 id：同一 signal 的多次调用仍能去重
// （同一组件重复调用同一接口是常见且安全场景），不同 signal 各自单飞。
const _signalIds = new WeakMap<AbortSignal, number>()
let _nextSignalId = 0

function _signalKey(signal?: AbortSignal): string {
  if (!signal) return 'nosig'
  let id = _signalIds.get(signal)
  if (id === undefined) {
    id = ++_nextSignalId
    _signalIds.set(signal, id)
  }
  return `sig:${id}`
}

export function createTrackedController(): AbortController {
  const controller = new AbortController()
  _pendingControllers.add(controller)
  return controller
}

export function abortPendingRequests(): void {
  for (const controller of _pendingControllers) controller.abort()
  _pendingControllers.clear()
  // 取消会以 CanceledError reject 并清空去重表；这里主动清一次，避免在
  // finally 回调执行前，同 key 的并发 GET 复用已取消的 promise。
  _inflightGet.clear()
}

export function isCanceledError(error: unknown): boolean {
  return axios.isCancel(error) || (error as { code?: string } | null)?.code === 'ERR_CANCELED'
}

/**
 * 路由切换取消的请求**必须正常 settle**（reject 一个 CanceledError）。
 *
 * H8（评审）：旧实现返回永不 settle 的 Promise，调用方的 await 永久挂起 ——
 * Vue Query 的 queryFn 因此不会 reject，旧查询的 fetchStatus 永远停在 fetching，
 * 慢请求下「切走再切回」会一直显示加载中，刷新缓存也不能自愈。
 *
 * 展示层若不想把取消当失败提示，用 isCanceledError(error) 过滤即可；
 * 这比让整条链路悬空安全得多。
 *
 * 2026-12-04 审核 F2：H8 修好后本函数已退化为**恒等函数**，名字里的
 * 「silence」是历史遗留（保留名字是为了不改 20+ 处调用点与既有测试）。
 * 行为以本 docstring 为准：**不吞取消，原样透传**。若看到别处注释说它
 * 「返回永不 settle 的 Promise」，那条注释是旧的、错的。
 */
export function _silenceCanceled<T>(promise: Promise<T>): Promise<T> {
  return promise
}

function _dedupeKey(
  url: string,
  params?: Record<string, unknown>,
  routeCancel = true,
  signal?: AbortSignal,
  silent403 = false,
): string {
  // 四个维度共同决定「能否共享同一条在途 Promise」：
  // - routeCancel：决定是否注册到 _pendingControllers（会被 abortPendingRequests 取消），
  //   两种生命周期不能共用条目（P2-72）；
  // - signal：决定「谁能取消这次请求」，不同持有者的 signal 必须各自单飞
  //   （F1：否则 A abort 会连带取消 B）。
  // - silent403：决定「403 是否弹窗」，见下面 C-2 注释。
  //
  // C-2（OCR 评审，2026-12-06）：加 silent403 维度。
  // 它现在是有**运行时后果**的请求级开关（拦截器读 error.config.silent403），
  // 而去重命中会在透传之前直接 return 已有 Promise —— 同 URL 的「要静默」与
  // 「不要静默」并发调用会共享一条 in-flight Promise，静默标记由**先到者**决定：
  //   · 先到者带 silent403 → 后到者（想要弹窗）被静默，用户零感知；
  //   · 先到者不带 → 后到者（30s 轮询）仍弹「权限不足」，H-03 修的病复发。
  // 当前生产只有 unreadCount 一个调用方（恒带 silent403），故是修复引入的新耦合面
  // 而非现存 bug；加维度即消除。代价：同 URL 的静默/非静默请求不再共享 Promise
  // （多一次网络往返），仅影响声明了 silent403 的端点。
  return `${url}?${params ? JSON.stringify(params) : ''}#rc:${routeCancel}#s403:${silent403 ? 1 : 0}#${_signalKey(signal)}`
}

export function get<T>(
  url: string,
  params?: Record<string, unknown>,
  options?: { signal?: AbortSignal; routeCancel?: boolean; silent403?: boolean },
): Promise<T> {
  const routeCancel = options?.routeCancel !== false
  // C-2：silent403 参与去重键 —— 同 URL 的静默/非静默请求不得共享 in-flight Promise
  const key = _dedupeKey(url, params, routeCancel, options?.signal, options?.silent403 === true)
  const existing = _inflightGet.get(key)
  // 去重表按 unknown 存（不同调用方 T 不同），命中时按调用方声明的 T 返回
  if (existing) return existing as Promise<T>
  // 读接口快速失败：单次请求（axios 15s 超时即抛错），不做网络重试。
  // 叠加重试会让 UI 的"加载中"最长挂约 48s；失败后由前端错误态 + 重试按钮兜底。
  // routeCancel=false：请求归「长生命周期缓存/单飞」所有（Vue Query 查询、store 预取），
  // 不属于任何路由。这类请求不注册到 _pendingControllers，因此不会在导航时被取消；
  // **仍保留 GET 去重**——这正是逐端点绕开 service.get() 会丢掉的东西。
  const controller = routeCancel ? createTrackedController() : new AbortController()
  // 评审 [Medium]：监听器必须在请求结束时摘掉。`{ once: true }` 只在 **abort 发生**
  // 时移除；请求正常结束后监听器和它闭包（持有 controller 与 axios 请求对象）
  // 会一直挂在调用方的长生命周期 signal 上（轮询/预取场景跑几天就是上千个）。
  const onCallerAbort = () => controller.abort()
  if (options?.signal) {
    if (options.signal.aborted) controller.abort()
    else options.signal.addEventListener('abort', onCallerAbort, { once: true })
  }
  // H-03（2026-12-05 审计）：`silent403` 必须透传给 axios config。
  // 原实现只在类型声明里出现、从未被读取 —— 拦截器（:188）读的
  // `error.config.silent403` 因此恒为 undefined，M-38 声称的「请求级静默豁免」
  // 从未生效。后果：`notificationApi.unreadCount()`（唯一声明 silent403 的调用方，
  // 由 30s 轮询驱动、NotificationBell 常驻挂载）在无通知权限的用户上
  // **每 30 秒弹一次「权限不足」**（3s 去重窗只防并发不防周期）。
  const raw = service.get<T>(url, {
    params,
    signal: controller.signal,
    ...(options?.silent403 ? { silent403: true } : {}),
  } as Parameters<typeof service.get>[1])
  const p = _silenceCanceled(raw)
  _inflightGet.set(key, p)
  // finally 会派生一个与原 Promise 同状态的新 Promise；若原请求失败（403/401/网络错误），
  // 必须 catch 这个派生 Promise，否则每次失败 GET 都会产生一次未处理的 Promise 拒绝（Uncaught (in promise) AxiosError）
  raw.finally(() => {
    // L-20（2026-11-21 审计）：先判再删——原实现无条件 delete(key)。若本请求结束时
    // 同 key 已发起新请求（旧响应后到场景），会把**新请求**的去重条目误删，
    // 之后第三个请求就不再命中去重、发出重复 GET。只在表里还是自己时才删。
    if (_inflightGet.get(key) === p) _inflightGet.delete(key)
    if (routeCancel) _pendingControllers.delete(controller)
    // 评审 [Medium]：请求结束（成功/失败/取消）都摘掉调用方 signal 上的监听，
    // 避免长生命周期 signal（轮询/预取）累积闭包。
    options?.signal?.removeEventListener('abort', onCallerAbort)
  }).catch(() => { /* 错误已由调用方处理 */ })
  return p
}

/** 写重试**仅在被调用方显式声明幂等时**生效；命中的网关错误码 */
const WRITE_RETRY_CODES = [502, 503, 504]

/** 幂等写重试一次的退避（毫秒）。非幂等写不重试，因此不需要读响应头的 Retry-After */
const WRITE_RETRY_DELAY_MS = 800

/**
 * 写操作重试。
 *
 * ⚠️ 默认**不重试**（`retryable` 必须显式为 true 才重试一次）。
 *
 * 原实现对**所有** POST/PUT/DELETE 在 502/503/504 时无条件重放一次，这是对
 * **非幂等**操作的盲重试：nginx 在「后端已提交、响应途中断连」时正会返回 502，
 * 于是重放 `POST /orders`、`/deduct-stock` 就是
 * **重复下单 / 重复扣减**；DELETE 重放还会因二次为 404 而报
 * "删除失败"，但数据其实已删（假失败）。
 *
 * 为什么不能靠"是否收到响应"来判定：浏览器侧**无法区分**「请求根本没送达」与
 * 「已送达并处理、但响应在回程丢失」——任何 HTTP 响应（含 502）或超时都可能属于后者。
 * 因此只有**调用方明确知道该操作幂等**时才允许重试（例如带幂等键、或纯覆盖写）。
 */
async function executeWriteWithRetry<T>(
  fn: () => Promise<T>,
  retryable: boolean,
): Promise<T> {
  try {
    return await fn()
  } catch (error: unknown) {
    if (
      retryable
      && axios.isAxiosError(error) && error.response
      && WRITE_RETRY_CODES.includes(error.response.status)
    ) {
      await new Promise((resolve) => setTimeout(resolve, WRITE_RETRY_DELAY_MS))
      return fn() // 仅重试一次
    }
    throw error
  }
}

export function post<T>(
  url: string,
  data?: unknown,
  opts?: { retryable?: boolean; headers?: Record<string, string>; timeout?: number },
): Promise<T> {
  return executeWriteWithRetry(
    () => service.post(url, data, {
      headers: opts?.headers,
      // 长任务（Excel 校验/建单）必须由调用方放宽：默认 15s 会把「后端仍在处理」
      // 判成失败，调用方再清暂存/重试就会与真实结果错位。
      // 用 !== undefined 而不是真值判断：axios 里 timeout:0 表示「不限时」，
      // 调用方显式传 0 时不能被静默改回 15s 默认值。
      ...(opts?.timeout !== undefined ? { timeout: opts.timeout } : {}),
    }),
    opts?.retryable === true,
  )
}

export function put<T>(url: string, data?: unknown, opts?: { retryable?: boolean }): Promise<T> {
  return executeWriteWithRetry(() => service.put<T>(url, data), opts?.retryable === true)
}

export function del<T>(url: string, opts?: { retryable?: boolean }): Promise<T> {
  return executeWriteWithRetry(() => service.delete<T>(url), opts?.retryable === true)
}

/**
 * 文件上传。
 * timeout 可覆盖全局 15s（Excel 解析 + 写暂存通常远超 15s，导入场景需显式放宽）。
 */
export function upload<T>(url: string, formData: FormData, headers?: Record<string, string>, timeout?: number): Promise<T> {
  // 与 post 同口径：timeout:0 == 不限时，不能被真值判断改回默认 15s
  return service.post(url, formData, {
    headers,
    ...(timeout !== undefined ? { timeout } : {}),
  })
}

/** POST 请求下载文件（用于需要 POST body 的文件下载场景） */
export async function postDownload(url: string, data: unknown, filename: string): Promise<void> {
  // 响应拦截器返回 response.data，因此 res 已是 Blob（responseType: 'blob'）
  const blob = await service.post<Blob>(url, data, { responseType: 'blob', timeout: 10 * 60 * 1000 })
  const link = document.createElement('a')
  link.href = URL.createObjectURL(blob)
  link.download = filename
  link.click()
  link.remove()
  setTimeout(() => URL.revokeObjectURL(link.href), 10000)
}

export function download(url: string, filename: string, params?: Record<string, unknown>): Promise<void> {
  // 导出/下载独立长超时且不重试：15s 全局超时会把大文件下载判成 ECONNABORTED，
  // 再重放 2 次（A-M29）。
  return service.get(url, { responseType: 'blob', params, timeout: 10 * 60 * 1000 }).then((blob: unknown) => {
    try {
      const link = document.createElement('a')
      link.href = URL.createObjectURL(blob as Blob)
      link.download = filename
      link.click()
      link.remove()
      setTimeout(() => URL.revokeObjectURL(link.href), 10000)
    } catch (e) {
      console.error('Download failed:', e)
      throw e
    }
  })
}

/**
 * 解析静态资源 URL（相对路径 → 完整 URL）
 *
 * 优先级（自上而下）：
 * 1. 已是 http/https 绝对路径 → 原样返回（直连对象存储等场景）
 * 2. 显式配置 VITE_STATIC_ORIGIN → 使用该域名
 * 3. 浏览器环境 → 同源 /static，由 Vite proxy / nginx 反代转发到后端
 *    - Dev (Vite dev server) → vite.config.ts 的 /static proxy
 *    - Preview (Vite preview) → vite.config.ts 的 preview.proxy
 *    - Production (nginx) → 反代 /static/ → http://127.0.0.1:5002/static/
 *    优点：始终同源，无 CORS / 跨域 cookie 问题
 * 4. SSR → 返回原路径
 */
export function resolveStaticUrl(url: string | null | undefined): string {
  if (!url) return ''
  if (url.startsWith('http') || url.startsWith('//')) return url

  // 1) 显式配置的静态资源专用域名
  const explicit = import.meta.env.VITE_STATIC_ORIGIN
  if (explicit) return explicit + url

  // 2) 浏览器环境：走同源 /static（由反向代理转发到后端）
  if (typeof window !== 'undefined') {
    return `${window.location.origin}${url}`
  }

  // 3) SSR / 测试环境兜底
  return url
}

/**
 * M-37（2026-11-21 审计）：401 刷新被限流/瞬态失败时拦截器打的标记——
 * 会话仍有效，调用方应按「稍后重试」处理而不是渲染错误态/登出。
 * 下沉到共享层：此前全站只有 useDashboardStats 一个消费方，其余列表页
 * 一律当普通失败渲染。
 */
export function isAuthRefreshDeferred(e: unknown): boolean {
  return Boolean((e as { __authRefreshDeferred?: boolean } | null)?.__authRefreshDeferred)
}

export default service
