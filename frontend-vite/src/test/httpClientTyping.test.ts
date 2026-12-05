/**
 * F10 回归：请求层的「解包后类型」必须由 HttpClient 接口声明（2026-12-04 审核）。
 *
 * 背景：响应拦截器运行时返回 `response.data`，但实例类型是 AxiosInstance，
 * 于是每个封装函数都写 `as Promise<T>` 把类型骗回来 —— 全模块 8 处断言，
 * axios 泛型链断裂，改返回类型全链路不报错。
 *
 * 修法：把实例声明成 `HttpClient`（方法返回解包后的业务数据），断言收敛到
 * 唯一一处 `as unknown as HttpClient`。
 *
 * 本测试守两件事：
 * 1. 封装函数必须用泛型参数（`service.get<T>(...)`），不得回退到 `as Promise<T>`；
 * 2. 断言只允许出现在两处有明确理由的位置（去重表的 unknown 收窄、实例类型声明）。
 *
 * 变异锚点：把 `service.get<T>(url, ...)` 改回 `service.get(url, ...) as Promise<T>`，
 * 第 1 组必须变红。
 */
import { describe, it, expect } from 'vitest'
import { readFileSync } from 'node:fs'
import { join, resolve } from 'node:path'

const SRC = resolve(import.meta.dirname, '..')
const REQUEST_TS = readFileSync(join(SRC, 'api/request.ts'), 'utf8')
const AUTH_TS = readFileSync(join(SRC, 'api/auth.ts'), 'utf8')

/** 去掉注释行，避免把说明文字当成代码统计。 */
function codeLines(source: string): string[] {
  return source
    .split('\n')
    .filter((line) => {
      const t = line.trim()
      return !(t.startsWith('//') || t.startsWith('*') || t.startsWith('/*'))
    })
}

describe('request.ts 的 HTTP 封装类型', () => {
  it('封装函数用泛型参数调用，不再 as Promise<T>', () => {
    const offenders = codeLines(REQUEST_TS).filter((l) => /as Promise<T>/.test(l))
    // 唯一允许：去重表按 unknown 存，命中时按调用方声明的 T 收窄
    const allowed = offenders.filter((l) => /existing as Promise<T>/.test(l))
    expect(offenders.length - allowed.length, `多余的类型断言：\n${offenders.join('\n')}`).toBe(0)
  })

  it('泛型参数确实传给了 service', () => {
    expect(REQUEST_TS).toMatch(/service\.get<T>\(/)
    expect(REQUEST_TS).toMatch(/service\.put<T>\(/)
    expect(REQUEST_TS).toMatch(/service\.delete<T>\(/)
    expect(REQUEST_TS).toMatch(/service\.post<Blob>\(/)
  })

  it('HttpClient 接口声明了「返回解包数据」的语义', () => {
    expect(REQUEST_TS).toMatch(/export interface HttpClient/)
    // 断言收敛到唯一一处
    const asserts = codeLines(REQUEST_TS).filter((l) => /as unknown as HttpClient/.test(l))
    expect(asserts).toHaveLength(1)
  })

  it('auth.ts 不再用 as Promise 兜住单例调用', () => {
    expect(AUTH_TS).not.toMatch(/as Promise<UserInfo>/)
    expect(AUTH_TS).toMatch(/service\.get<UserInfo>\(/)
  })
})
