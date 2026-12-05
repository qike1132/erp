import { get, post } from './request'

/** 通知类型字面量（与后端 to_dict 对齐） */
export interface Notification {
  id: number
  user_id: number
  type: string
  title: string
  content: string | null
  related_order_id: number | null
  is_read: boolean
  created_at: string | null
}

/** 通知列表响应（对应 GET /notifications 返回结构） */
export interface NotificationListResponse {
  total: number
  page: number
  page_size: number
  data: Notification[]
}

/** 列表查询参数 */
export interface NotificationListParams {
  page?: number
  page_size?: number
  only_unread?: boolean
  [key: string]: unknown
}

/** 通知类型映射（前端维护，后端 type 字段对应用户可读名称） */
export const NOTIFICATION_TYPE_MAP: Record<string, string> = {
  new_order: '新订单',
  order_updated: '订单更新',
}

/** 所有通知类型选项（用于筛选下拉） */
export const NOTIFICATION_TYPE_OPTIONS = Object.entries(NOTIFICATION_TYPE_MAP).map(([value, label]) => ({
  value,
  label,
}))

/** 根据 type 获取可读名称 */
export function getNotificationTypeLabel(type: string): string {
  return NOTIFICATION_TYPE_MAP[type] || type
}

export const notificationApi = {
  // 通知中心跨路由存活（不是任何路由的从属数据）：必须 routeCancel:false，
  // 否则切路由 abort 会让本次请求以 CanceledError 失败，
  // notificationMemoryCache 的 inflight 条目按错误路径清理（多一次失败往返）。
  // 2026-12-04 审核 F2：_silenceCanceled 已是恒等函数（不再「永不 settle」），
  // 但「切页即丢本次通知数据」不变，故仍保持 routeCancel:false。
  // M-38（2026-11-21 审计）：30s 轮询声明 silent403——权限不符时不再每 30s 弹一次
  // 「权限不足」（403 风暴残留面）；未读数静默降级，不打扰用户。
  unreadCount: () => get<{ count: number }>('/notifications/unread-count', undefined, { routeCancel: false, silent403: true }),
  list: (params?: NotificationListParams) => get<NotificationListResponse>('/notifications', params, { routeCancel: false }),
  markAsRead: (id: number) => post<{ success: boolean; message: string }>(`/notifications/${id}/read`),
  /**
   * 批量标记已读（逐条调用，带并发控制）。
   *
   * M8（2026-10-26）：返回**逐条**结果。原实现把 `Promise.allSettled` 折叠成
   * `{ success: markedCount > 0 }`，永不 reject——调用方 await 后无条件清空选择
   * 并提示「已标记 N 条」，实际可能只成功 1 条甚至全部失败。
   */
  markBatchAsRead: async (ids: number[]): Promise<{
    success: boolean
    marked_count: number
    failed_count: number
    failed_ids: number[]
  }> => {
    let markedCount = 0
    const failedIds: number[] = []
    const CONCURRENCY = 5
    for (let i = 0; i < ids.length; i += CONCURRENCY) {
      const batch = ids.slice(i, i + CONCURRENCY)
      const results = await Promise.allSettled(
        batch.map((id) =>
          post<{ success: boolean; message: string }>(`/notifications/${id}/read`)
        )
      )
      results.forEach((r, idx) => {
        if (r.status === 'fulfilled' && r.value?.success) {
          markedCount += 1
        } else {
          failedIds.push(batch[idx]!)
        }
      })
    }
    return {
      success: failedIds.length === 0 && markedCount > 0,
      marked_count: markedCount,
      failed_count: failedIds.length,
      failed_ids: failedIds,
    }
  },
  markAllAsRead: () => post<{ success: boolean; marked_count: number }>('/notifications/read-all'),
}
