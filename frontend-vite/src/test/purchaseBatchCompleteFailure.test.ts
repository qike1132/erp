/**
 * 采购批量完成：部分失败必须可见、失败单保留选中（2026-12-02 审计 H-1）。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { effectScope } from 'vue'

const apiMocks = vi.hoisted(() => ({
  batchComplete: vi.fn(),
  orders: vi.fn(),
}))
const toastMocks = vi.hoisted(() => ({ showToast: vi.fn() }))

vi.mock('@/api', () => ({
  purchaseApi: {
    orders: apiMocks.orders,
    batchComplete: apiMocks.batchComplete,
    completeOrder: vi.fn(),
  },
}))

vi.mock('@/composables/useToast', () => ({
  showToast: toastMocks.showToast,
  toast: { info: vi.fn(), success: vi.fn(), error: vi.fn(), warning: vi.fn() },
}))

vi.mock('@/composables/useExport', async () => {
  const { ref: r } = await import('vue')
  return { useExport: () => ({ exporting: r(false), runExport: vi.fn() }) }
})

vi.mock('@tanstack/vue-query', async () => {
  const { ref: r } = await import('vue')
  return {
    useQuery: () => ({
      data: r({ orders: [], total: 0, pages: 1, current_page: 1 }),
      isLoading: r(false),
      isFetching: r(false),
      isError: r(false),
      refetch: vi.fn(),
    }),
    useQueryClient: () => ({ invalidateQueries: vi.fn(), prefetchQuery: vi.fn() }),
    keepPreviousData: (value: unknown) => value,
  }
})

import { usePurchaseOrders } from '@/views/purchase/composables/usePurchaseOrders'
import { usePurchaseActions } from '@/views/purchase/composables/usePurchaseActions'

describe('purchase batch complete partial failure', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    apiMocks.orders.mockResolvedValue({ orders: [], total: 0, pages: 1, current_page: 1 })
  })

  it('usePurchaseOrders keeps only failed ids selected and returns completed/errors/failed_ids', async () => {
    apiMocks.batchComplete.mockResolvedValue({
      success: true,
      completed: 1,
      failed_ids: [2],
      errors: ['订单PO-2状态不允许完成'],
    })
    const scope = effectScope()
    const orders = scope.run(() => usePurchaseOrders())!
    orders.selectedIds = [1, 2, 3]

    const result = await orders.batchComplete()

    expect(result).toEqual({
      completed: 1,
      failed_ids: [2],
      errors: ['订单PO-2状态不允许完成'],
    })
    expect(orders.selectedIds).toEqual([2])
    scope.stop()
  })

  it('handleBatchComplete shows an error toast instead of claiming all succeeded', async () => {
    const batchComplete = vi.fn().mockResolvedValue({
      completed: 1,
      failed_ids: [2],
      errors: ['订单PO-2状态不允许完成'],
    })
    const actions = usePurchaseActions({
      purchaseOrders: { batchComplete, selectedIds: [1, 2] } as never,
      completed: {} as never,
      summary: { lossRateTouched: false, lossRate: 0 } as never,
      confirm: { confirm: vi.fn().mockResolvedValue(true) } as never,
      queryClient: { invalidateQueries: vi.fn() } as never,
    })

    await actions.handleBatchComplete()

    expect(toastMocks.showToast).toHaveBeenCalledWith(
      expect.stringContaining('失败：订单PO-2状态不允许完成'),
      'error',
    )
    expect(toastMocks.showToast).not.toHaveBeenCalledWith(
      expect.stringContaining('成功完成 2 个订单'),
      'success',
    )
  })

  it('handleBatchComplete surfaces backend error text on rejection', async () => {
    // axios 形状：message 是英文原文，用户可读文案在 response.data.detail。
    // 旧实现直接取 (err as Error).message，会显示英文而通不过本断言。
    const axiosError = Object.assign(new Error('Request failed with status code 500'), {
      response: { status: 500, data: { detail: '后端错误' } },
    })
    const batchComplete = vi.fn().mockRejectedValue(axiosError)
    const actions = usePurchaseActions({
      purchaseOrders: { batchComplete, selectedIds: [1] } as never,
      completed: {} as never,
      summary: { lossRateTouched: false, lossRate: 0 } as never,
      confirm: { confirm: vi.fn().mockResolvedValue(true) } as never,
      queryClient: { invalidateQueries: vi.fn() } as never,
    })

    await actions.handleBatchComplete()

    expect(toastMocks.showToast).toHaveBeenCalledWith(
      expect.stringContaining('后端错误'),
      'error',
    )
  })
})
