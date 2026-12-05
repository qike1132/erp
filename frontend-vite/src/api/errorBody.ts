/**
 * 后端错误响应体的统一类型与提取（2026-12-03 第二轮治理 C6）。
 *
 * ## 现状（2026-12-05 审计核实，勿再按旧描述理解）
 *
 * 后端**当前只发扁平结构**：
 * ```json
 * { "success": false, "detail": "...", "code": "...", "status_code": 422,
 *   "request_id": "...", "timestamp": "..." }
 * ```
 * 依据：`main.py:413-431` 的 `AppError` handler 返回 `content={"success": False,
 * "detail": exc.message, ...}`（`detail` 是**字符串**）；权限 403（`deps.py:401`/`431`）
 * 是 `raise HTTPException(403, detail='权限不足')`，同样扁平。
 *
 * 统一结构 `{ "error": { "message": ... } }`（`AppError` / `http_error` /
 * `make_error_response`，见 `fastapi_app/core/exceptions.py:82-102`）**生产调用点为 0**
 * —— `grep -rn "make_error_response\|http_error("` 全仓命中 5 处，全部在
 * `exceptions.py` 内部（定义 + docstring 示例），`http_error` / `app_error_to_http`
 * 的生产调用点同样是 0。
 *
 * ## 所以 unified 分支是什么
 *
 * 是**为 `http_error` 预留的前向兼容**，不是当前生效的契约。
 * `extractErrorBody` 保留双形状兼容是有意的：后端哪天真的启用 `http_error`
 * （它现成可用），前端无需改动即可正确显示。
 *
 * ⚠️ **但不要据此以为「后端契约已统一」**：本文件 docstring 与
 * `src/test/errorBody.test.ts` 的头部注释曾把 unified 结构写成既成事实
 * （M-15，2026-12-05 审计）—— 测试自造 unified body 所以永远绿，而全仓 14 处
 * 仍手写 `as { response?: { data?: { detail?: string } } }` 的调用点会在后端
 * 真的切过去时**静默退化**（共享层 `types/errors.ts:55` 的 `getErrorMessage`
 * 被移动端 2 个页面使用，最先受影响）。测试给的是虚假的安全感。
 *
 * 展示层此前只读 `data.detail`，遇到 unified 会退化成默认文案。本模块提供唯一的
 * 提取入口；新增错误处理一律走 `extractErrorBody`，不要再手写 `as { detail?: string }`。
 * （该规矩当前只落实了 1 处（403 拦截器），其余 14 处待迁移 —— 见 M-15 后续项。）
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
