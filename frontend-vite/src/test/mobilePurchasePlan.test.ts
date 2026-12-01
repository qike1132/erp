/**
 * 移动端采购计划页（MPurchasePlanView）模板分支守卫（2026-12-01）。
 *
 * 回归背景：空态条件写反 —— 空态分支是 `v-else-if="!isError"`，加载完成且
 * 无错误时无条件命中空态；`MPlanDayList` 排在 `v-else`，只有 isError 才渲染。
 * 结果：接口成功、信息条有数据（rows 非空），页面却永远显示「暂无排产」，
 * 日期列表在成功路径上不可达。
 *
 * 锁四件事（正确语义：loading 且无数据→骨架；isError→只显示错误横幅；
 * 无数据→空态；有数据→日期列表）：
 * a. 有 rows → 渲染日期列表（日期数字/件数），且不出现「暂无排产」；
 * b. rows 为空且非错误 → 显示「暂无排产」空态；
 * c. isError → 只显示「采购计划加载失败」横幅，不出现空态、不出现列表；
 * d. loading 且无数据 → 骨架屏，不出现空态。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount } from '@vue/test-utils'
import type { Row } from '@/views/purchase-plan/components/types'

const mocks = vi.hoisted(() => ({
  state: {
    rows: [] as Row[],
    isLoading: false,
    isError: false,
  },
  refetch: vi.fn(),
}))

// 数据层 mock：组件只消费 usePurchasePlanData 返回的 refs/computed；
// MPlanDayList 还从该模块导入 WDS 做星期兜底，mock 必须一并提供。
vi.mock('@/views/purchase-plan/composables/usePurchasePlanData', async () => {
  const { computed, ref } = await import('vue')
  return {
    WDS: ['日', '一', '二', '三', '四', '五', '六'],
    usePurchasePlanData: () => ({
      d: ref(undefined),
      isLoading: computed(() => mocks.state.isLoading),
      isFetching: computed(() => false),
      isError: computed(() => mocks.state.isError),
      refetch: mocks.refetch,
      rows: computed(() => mocks.state.rows),
      skuSummary: computed(() => []),
      skuDateIndex: computed(() => ({})),
      customers: computed(() => []),
      inventoryDegraded: computed(() => false),
      fifoDegraded: computed(() => false),
    }),
  }
})

import MPurchasePlanView from '@/mobile/views/purchase-plan/MPurchasePlanView.vue'

function makeRow(partial: Partial<Row> = {}): Row {
  return {
    date: '2026-12-27',
    _dayNum: 27,
    _weekday: '六',
    customerCount: 2,
    planCount: 3,
    totalQty: 26562,
    _isPeak: true,
    _producedCount: 0,
    _pendingCount: 3,
    _producedPct: 0,
    customerNames: ['客户A', '客户B'],
    _fullDate: '2026-12-27',
    ...partial,
  }
}

function setState(next: { rows?: Row[]; isLoading?: boolean; isError?: boolean }) {
  mocks.state.rows = next.rows ?? []
  mocks.state.isLoading = next.isLoading ?? false
  mocks.state.isError = next.isError ?? false
}

describe('MPurchasePlanView 模板分支', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    setState({})
  })

  it('a. 有排产数据时渲染日期列表，且不出现「暂无排产」空态', () => {
    setState({ rows: [makeRow()] })
    const wrapper = mount(MPurchasePlanView)

    // 信息条与日期列表同屏：rows 有数据就不该落到空态
    expect(wrapper.find('.m-info').exists()).toBe(true)
    expect(wrapper.findAll('.m-day')).toHaveLength(1)
    expect(wrapper.find('.m-day-num').text()).toBe('27')
    expect(wrapper.find('.m-day-qty').text()).toContain('26,562')
    expect(wrapper.text()).not.toContain('暂无排产')
    expect(wrapper.find('.m-empty').exists()).toBe(false)
  })

  it('b. rows 为空且非错误时显示「暂无排产」空态', () => {
    setState({ rows: [] })
    const wrapper = mount(MPurchasePlanView)

    expect(wrapper.find('.m-empty').exists()).toBe(true)
    expect(wrapper.text()).toContain('暂无排产')
    expect(wrapper.findAll('.m-day')).toHaveLength(0)
  })

  it('c. isError 时只显示错误横幅，不出现空态、不出现列表', () => {
    setState({ rows: [], isError: true })
    const wrapper = mount(MPurchasePlanView)

    expect(wrapper.find('.m-error-banner').exists()).toBe(true)
    expect(wrapper.text()).toContain('采购计划加载失败')
    expect(wrapper.find('.m-empty').exists()).toBe(false)
    expect(wrapper.find('.m-day-list').exists()).toBe(false)
  })

  it('d. loading 且无数据时显示骨架屏，不出现空态', () => {
    setState({ rows: [], isLoading: true })
    const wrapper = mount(MPurchasePlanView)

    expect(wrapper.findAll('.m-skeleton')).toHaveLength(4)
    expect(wrapper.find('.m-empty').exists()).toBe(false)
  })
})
