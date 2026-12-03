/**
 * 后端错误响应体的统一类型与提取（2026-12-03 第二轮治理 C6）。
 *
 * 后端存在两种错误体，必须同时兼容：
 *
 * 1. 统一结构（`AppError` / `http_error` / `make_error_response`，见
 *    `fastapi_app/core/exceptions.py:82-102`）：
 *    ```json
 *    { "success": false,
 *      "error": { "code": "...", "message": "...", "request_id": "...",
 *                 "timestamp": "...", "extra": { ... } } }
 *    ```
 * 2. 扁平结构（422 校验失败 / 通用 500 handler，见 `fastapi_app/main.py:488-510`）：
 *    ```json
 *    { "success": false, "detail": "...", "status_code": 422,
 *      "code": "VALIDATION_ERROR", "request_id": "...", "timestamp": "..." }
 *    ```
 *
 * 展示层此前只读 `data.detail`，遇到第 1 种会退化成默认文案。本模块提供唯一的
 * 提取入口；新增错误处理一律走 `extractErrorBody`，不要再手写 `as { detail?: string }`。
 */

export interface UnifiedErrorDetail {
  code?: string
  message?: string
  request_id?: string
  timestamp?: string
  extra?: unknown
}

/** 统一结构错误体 */
export interface UnifiedErrorBody {
  success?: false
  error: UnifiedErrorDetail
}

/** 扁平结构错误体（422 / 通用异常 handler） */
export interface FlatErrorBody {
  success?: false
  detail?: string | UnifiedErrorDetail
  status_code?: number
  code?: string
  request_id?: string
  timestamp?: string
}

export type ApiErrorBody = UnifiedErrorBody | FlatErrorBody

export interface ExtractedError {
  message?: string
  code?: string
  requestId?: string
  statusCode?: number
  extra?: unknown
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === 'object' ? (value as Record<string, unknown>) : null
}

function asString(value: unknown): string | undefined {
  return typeof value === 'string' && value.length > 0 ? value : undefined
}

/**
 * 从任意响应体里提取文案 / 错误码 / request_id。
 * 识别不了就返回空对象——调用方自行决定默认文案，**不抛异常**。
 */
export function extractErrorBody(body: unknown): ExtractedError {
  const root = asRecord(body)
  if (!root) return {}

  const unified = asRecord(root.error)
  if (unified) {
    return {
      message: asString(unified.message),
      code: asString(unified.code),
      requestId: asString(unified.request_id),
      statusCode: typeof root.status_code === 'number' ? root.status_code : undefined,
      extra: unified.extra,
    }
  }

  // 扁平结构：detail 可能是字符串，也可能被塞成统一结构的对象
  const detail = root.detail
  const detailRecord = asRecord(detail)
  return {
    message: detailRecord ? asString(detailRecord.message) : asString(detail),
    code: asString(root.code),
    requestId: asString(root.request_id),
    statusCode: typeof root.status_code === 'number' ? root.status_code : undefined,
    extra: undefined,
  }
}
