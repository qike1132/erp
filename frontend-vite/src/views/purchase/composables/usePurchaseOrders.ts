import { ref, computed, reactive, watch, onScopeDispose, type Ref } from 'vue'
import { useQuery, useQueryClient, keepPreviousData } from '@tanstack/vue-query'
import { purchaseApi } from '@/api'
import { showToast } from '@/composables/useToast'
import { getErrorMessage } from '@/types/errors'
import type { ApiResponse, PurchaseOrder } from '@/types'

/** Vue Query 缓存 key */
export const PURCHASE_ORDERS_QUERY_KEY = 'purchase-orders-list'

export function usePurchaseOrders(options?: {
  refetchInterval?: () => number | false
  enabled?: Ref<boolean>
}) {
  const queryClient = useQueryClient()
  const page = ref(1)
  const selectedIds = ref<number[]>([])

  const { data, isLoading, isFetching, isError, refetch } = useQuery({
    queryKey: [PURCHASE_ORDERS_QUERY_KEY, () => page.value],
    queryFn: async () => {
      try {
        return await purchaseApi.orders({ page: page.value, per_page: 15, status: 'pending,confirmed' })
      } catch (err) {
        showToast(getErrorMessage(err, '加载采购订单失败'), 'error')
        throw err
      }
    },
    // 每次显示都取数：持久化快照 + staleTime 会让刷新/切回本页时沿用旧列表
    // （客户订单删除后采购列表延迟约 30s 才更新）。
    staleTime: 0,
    gcTime: 60_000,
    refetchOnMount: 'always',
    refetchOnWindowFocus: true,
    placeholderData: keepPreviousData,
    retry: false,
    refetchInterval: options?.refetchInterval,
    enabled: () => options?.enabled?.value ?? true,
  })

  // 前端加载超时兜底：后端异常导致 query 长时间停在"加载中"时，20s 后强制转错误态。
  // 注意 immediate: true —— 首次加载时 isLoading 在 setup 即 true，否则定时器不会启动（安全网失效）。
  const loadingTimedOut = ref(false)
  let loadingTimer: ReturnType<typeof setTimeout> | null = null
  watch([isLoading, isError], () => {
    if (loadingTimer) {
      clearTimeout(loadingTimer)
      loadingTimer = null
    }
    loadingTimedOut.value = false
    if (isLoading.value && !isError.value) {
      loadingTimer = setTimeout(() => {
        loadingTimedOut.value = true
      }, 20_000)
    }
  }, { immediate: true })
  onScopeDispose(() => {
    if (loadingTimer) clearTimeout(loadingTimer)
  })
  const loadError = computed(() => isError.value || loadingTimedOut.value)

  async function retry() {
    loadingTimedOut.value = false
    await queryClient.invalidateQueries({ queryKey: [PURCHASE_ORDERS_QUERY_KEY] })
  }

  const orders = computed<PurchaseOrder[]>(() => data.value?.orders ?? [])
  const total = computed(() => data.value?.total ?? 0)
  const pages = computed(() => data.value?.pages ?? 1)

  // P3-17: 当前页加载完成后，若存在下一页则静默预取（staleTime 30s 避免重复请求）。
  // 预取失败不弹 toast（后台行为）；用户翻页时若缓存有 error 则 Vue Query 自动 refetch。
  watch(data, (resp) => {
    if (resp && page.value < (resp.pages ?? 1)) {
      const nextPage = page.value + 1
      queryClient.prefetchQuery({
        queryKey: [PURCHASE_ORDERS_QUERY_KEY, nextPage],
        queryFn: () => purchaseApi.orders({ page: nextPage, per_page: 15, status: 'pending,confirmed' }),
        staleTime: 30_000,
      })
    }
  })

  const allSelected = computed(() => orders.value.length > 0 && selectedIds.value.length >= orders.value.length)

  function load() {
    return queryClient.invalidateQueries({ queryKey: [PURCHASE_ORDERS_QUERY_KEY] })
  }

  async function refresh() {
    loadingTimedOut.value = false
    await refetch()
  }

  function toggleSelection(id: number) {
    const idx = selectedIds.value.indexOf(id)
    if (idx >= 0) selectedIds.value.splice(idx, 1)
    else selectedIds.value.push(id)
  }

  function toggleAll(checked: boolean) {
    if (checked) selectedIds.value = orders.value.map((o) => o.id)
    else selectedIds.value = []
  }

  function clearSelection() {
    selectedIds.value = []
  }

  async function completeOrder(orderId: number, spareRate?: number) {
    const res = (await purchaseApi.completeOrder(orderId, spareRate)) as ApiResponse
    if (res.success) {
      // 完成后该单离开 pending,confirmed 列表但仍留在 selectedIds 里 → 汇总请求
      // 会带着它（order_ids 回显集合），触发服务端状态冲突 409（2026-11-27 跨层
      // 评审 High 的入口）。完成即从选中集合剪枝，与批量完成路径同口径。
      const idx = selectedIds.value.indexOf(orderId)
      if (idx >= 0) selectedIds.value.splice(idx, 1)
      await load()
      return true
    }
    throw new Error(res.message || '操作失败')
  }

  async function batchComplete(spareRate?: number) {
    const res = await purchaseApi.batchComplete([...selectedIds.value], spareRate)
    if (res.success) {
      // 只保留失败单的选中：成功单已离开 pending 列表，失败单仍可重试。
      const failed = new Set(res.failed_ids ?? [])
      selectedIds.value = selectedIds.value.filter(id => failed.has(id))
      await load()
      return {
        completed: res.completed ?? 0,
        failed_ids: res.failed_ids ?? [],
        errors: res.errors ?? [],
      }
    }
    throw new Error((res as { message?: string }).message || '批量完成失败')
  }

  return reactive({
    orders,
    loading: isLoading,
    fetching: isFetching,
    error: loadError,
    retry,
    page,
    pages,
    total,
    selectedIds,
    allSelected,
    load,
    refresh,
    toggleSelection,
    toggleAll,
    clearSelection,
    completeOrder,
    batchComplete,
  })
}
