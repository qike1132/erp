/**
 * 移动端库存页（MStockView）基础守卫（2026-12-01 评审收口）。
 *
 * 回归背景：组件拆分瘦身时曾丢失 onMounted 首屏加载调用——进 /stock 永久
 * 卡骨架屏，直到用户手动搜索或下拉刷新才发首次请求；因当时没有本文件的
 * 挂载级测试而未被门禁拦截（新鲜上下文评审 High 项）。
 *
 * 锁三件事：
 * 1. 挂载即发首次库存请求并渲染表格（High 回归，修复前本条必红）；
 * 2. 客户 chips 初始高亮「全部」，点具体客户重查时带 customer、点「全部」不带；
 * 3. 加载失败只显示错误横幅，不与空态同屏。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'

const mocks = vi.hoisted(() => ({
  push: vi.fn(),
  inventory: vi.fn(),
  showToast: vi.fn(),
  getErrorStatus: vi.fn(() => 500),
  isCanceledError: vi.fn(() => false),
}))

vi.mock('vue-router', () => ({
  useRouter: () => ({ push: mocks.push }),
}))

vi.mock('@/api', () => ({
  stockApi: { inventory: mocks.inventory },
}))

vi.mock('@/composables/useToast', () => ({
  showToast: mocks.showToast,
}))

vi.mock('@/types/errors', () => ({
  getErrorStatus: mocks.getErrorStatus,
}))

vi.mock('@/api/request', () => ({
  isCanceledError: mocks.isCanceledError,
}))

import MStockView from '@/mobile/views/stock/MStockView.vue'
import type { InventoryItem } from '@/types'

function row(partial: Partial<InventoryItem>): InventoryItem {
  return {
    product_id: 1,
    product_name: '测试产品',
    customer: '测试客户',
    total_stockin: 0,
    total_stockout: 0,
    total_deducted: 0,
    inventory_balance: 10,
    ...partial,
  }
}

function okResponse() {
  return {
    data: [row({ product_id: 1 }), row({ product_id: 2, product_name: '另一个产品' })],
    total_items: 2,
    total_order_quantity: 100,
    total_stockin_quantity: 200,
    all_customers: ['测试客户'],
  }
}

describe('MStockView 基础守卫', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mocks.inventory.mockResolvedValue(okResponse())
  })

  it('挂载即发首次库存请求并渲染表格（High 回归：缺 onMounted 曾永久卡骨架屏）', async () => {
    const wrapper = mount(MStockView)
    expect(mocks.inventory).toHaveBeenCalledTimes(1)
    await flushPromises()

    expect(mocks.inventory.mock.calls[0]![0]).toMatchObject({
      page: 1,
      per_page: 20,
      customer: undefined, // 初始「全部」不传 customer
      product: undefined,
    })
    expect(wrapper.find('.m-table').exists()).toBe(true)
    expect(wrapper.findAll('.m-tr')).toHaveLength(2)
    // 三格汇总落地
    expect(wrapper.text()).toContain('订单数量')
  })

  it('客户 chips 初始高亮「全部」；点具体客户重查带 customer，点回「全部」不带', async () => {
    const wrapper = mount(MStockView)
    await flushPromises()

    const chips = wrapper.findAll('.m-custchips .m-chip')
    expect(chips.map((c) => c.text())).toEqual(['全部', '测试客户'])
    expect(chips[0]!.classes()).toContain('m-chip-on')

    await chips[1]!.trigger('click')
    await flushPromises()
    expect(mocks.inventory).toHaveBeenCalledTimes(2)
    expect(mocks.inventory.mock.calls[1]![0]).toMatchObject({ customer: '测试客户' })

    await chips[0]!.trigger('click')
    await flushPromises()
    expect(mocks.inventory).toHaveBeenCalledTimes(3)
    expect(mocks.inventory.mock.calls[2]![0]).toMatchObject({ customer: undefined })
  })

  it('加载失败只显示错误横幅，不与空态同屏；403 时无重试按钮', async () => {
    mocks.inventory.mockRejectedValue(new Error('boom'))
    mocks.getErrorStatus.mockReturnValue(403)

    const wrapper = mount(MStockView)
    await flushPromises()

    expect(wrapper.find('.m-error-banner').exists()).toBe(true)
    expect(wrapper.text()).toContain('无查看权限，请联系管理员')
    expect(wrapper.find('.m-error-retry').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('暂无库存数据')
    expect(wrapper.find('.m-table').exists()).toBe(false)
  })
})
