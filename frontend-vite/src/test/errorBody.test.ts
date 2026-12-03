/**
 * 错误响应体语义（2026-12-03 第二轮治理 C6）。
 *
 * 后端有**两种**错误体：
 *   1. 统一结构（AppError / http_error / make_error_response）：
 *      `{ success: false, error: { code, message, request_id, timestamp, extra } }`
 *   2. 扁平结构（422 validation / 通用 500 handler）：
 *      `{ success: false, detail, status_code, code, request_id, timestamp }`
 *
 * 此前前端只读 `data.detail`，遇到第 1 种会退化成默认文案。这里锁住统一的
 * 提取函数对两种形状都给出正确文案与错误码。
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
