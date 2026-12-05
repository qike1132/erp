/**
 * 错误响应体语义（2026-12-03 第二轮治理 C6）。
 *
 * ## 现状（2026-12-05 审计核实）
 *
 * 后端**当前只发扁平结构**：`{ success: false, detail, code, status_code,
 * request_id, timestamp }` —— `main.py:413-431` 的 `AppError` handler 与
 * `deps.py:401`/`431` 的权限 403 都是这个形状。
 *
 * 统一结构 `{ success: false, error: { code, message, request_id, timestamp, extra } }`
 * （`AppError` / `http_error` / `make_error_response`）**生产调用点为 0**
 * （全仓 grep 只命中 `exceptions.py` 内部）。
 *
 * ## 本测试锁什么
 *
 * `extractErrorBody` 对**两种形状**都给出正确文案与错误码。
 * unified 分支是**为 `http_error` 预留的前向兼容**，不是当前生效的契约 ——
 * 所以本测试自造 unified body，它证明的是「函数能处理该形状」，
 * **不证明「后端会发该形状」**。
 *
 * ⚠️ 别把本测试的绿当成「后端契约已统一」：后端真启用 `http_error` 时，
 * 全仓 14 处仍手写 `data.detail` 的调用点会静默退化，而本测试仍绿
 * （M-15，2026-12-05 审计）。
 */
import { describe, it, expect } from 'vitest'
import { extractErrorBody } from '@/api/errorBody'

describe('extractErrorBody', () => {
  it('统一结构：取 error.message / error.code / request_id', () => {
    const body = {
      success: false,
      error: {
        code: 'BUSINESS_ERROR',
        message: '库存不足',
        request_id: 'req-1',
        timestamp: '2026-12-03T10:00:00',
        extra: { product_id: 7 },
      },
    }
    expect(extractErrorBody(body)).toEqual({
      message: '库存不足',
      code: 'BUSINESS_ERROR',
      requestId: 'req-1',
      statusCode: undefined,
      extra: { product_id: 7 },
    })
  })

  it('扁平结构：取 detail / code / request_id / status_code', () => {
    const body = {
      success: false,
      detail: '请求参数验证失败',
      status_code: 422,
      code: 'VALIDATION_ERROR',
      request_id: 'req-2',
    }
    expect(extractErrorBody(body)).toEqual({
      message: '请求参数验证失败',
      code: 'VALIDATION_ERROR',
      requestId: 'req-2',
      statusCode: 422,
      extra: undefined,
    })
  })

  it('detail 为对象（统一结构被塞进 detail）时取 message', () => {
    const body = { detail: { code: 'X', message: '嵌套消息' } }
    expect(extractErrorBody(body).message).toBe('嵌套消息')
  })

  it('无法识别时返回空对象，不抛异常', () => {
    expect(extractErrorBody(null)).toEqual({})
    expect(extractErrorBody(undefined)).toEqual({})
    expect(extractErrorBody('plain string')).toEqual({})
    expect(extractErrorBody({})).toEqual({})
  })

  it('非字符串 message 不被当作文案', () => {
    expect(extractErrorBody({ error: { message: 123 } }).message).toBeUndefined()
  })
})
