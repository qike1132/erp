/**
 * 移动端 /dashboard 图标首页 + /overview 概览页守卫（2026-12-01）
 *
 * 拍板形态：Large Title + 通栏「概览」入口卡；注销收在点击头像呼出的
 * 账户操作表（iOS Action Sheet）里，不再作为首页平铺入口。
 *
 * 锁七件事：
 * 1. DashboardMobile 首屏渲染通栏入口卡（概览/库存/采购计划，非超管按导航白名单过滤），
 *    无概览业务卡片，注销不在首页平铺入口中；
 * 2. 点「概览」跳 /overview，「库存」「采购计划」跳 /stock、/purchase-plan；
 * 3. 点头像呼出账户操作表，取消 / 遮罩 / Escape 均可关闭；
 * 4. 操作表「退出登录」调用 authApi.logout → authStore.logout → router.replace('/login')，
 *    带 N-30 防重入守卫（连点不并发两个 /auth/logout），且接口失败同样清本地态；
 * 5. OverviewMobile 渲染原概览内容（标题、Hero、业务/生产/仓储卡片）并支持返回 /dashboard。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'

const mocks = vi.hoisted(() => ({
  push: vi.fn(),
  replace: vi.fn(),
  apiLogout: vi.fn(),
  storeLogout: vi.fn(),
  mobileDashboard: vi.fn(),
  user: { username: 'admin', is_super: true } as { username: string; is_super: boolean } | null,
  navSections: [] as { items: { path: string }[] }[],
}))

vi.mock('vue-router', () => ({
  useRouter: () => ({ push: mocks.push, replace: mocks.replace }),
}))

vi.mock('@/api', () => ({
  authApi: { logout: mocks.apiLogout },
  dashboardApi: { mobile: mocks.mobileDashboard },
}))

vi.mock('@/stores/auth', () => ({
  useAuthStore: () => ({
    user: mocks.user,
    logout: mocks.storeLogout,
    filteredNavSections: mocks.navSections,
  }),
}))

import DashboardMobile from '@/mobile/views/dashboard/DashboardMobile.vue'
import OverviewMobile from '@/mobile/views/overview/OverviewMobile.vue'

describe('DashboardMobile 图标首页', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mocks.user = { username: 'admin', is_super: true }
    mocks.navSections = []
    mocks.apiLogout.mockResolvedValue(undefined)
  })

  it('首屏渲染通栏入口卡（超管=概览/库存/采购计划），不含概览业务卡片，注销不在首页平铺入口中', () => {
    const wrapper = mount(DashboardMobile)

    const entries = wrapper.find('[data-testid="mobile-hub-entries"]')
    expect(entries.exists()).toBe(true)
    const cards = entries.findAll('button.m-hub-entry')
    expect(cards).toHaveLength(3)
    expect(cards.map((c) => c.attributes('data-hub-key'))).toEqual(['overview', 'stock', 'plan'])

    // 确认不再渲染旧概览 Hero 卡或业务/生产/仓储分组卡片
    expect(wrapper.find('.m-hero').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('今日总产值')
    expect(wrapper.text()).not.toContain('皮套仓储')

    // 注销已收进账户操作表：默认关闭态，不是首页平铺入口
    expect(wrapper.find('.m-sheet').classes()).not.toContain('m-sheet-open')
  })

  it('非超管仅渲染导航白名单内的入口卡（无 /purchase-plan 权限时采购计划入口隐藏）', () => {
    mocks.user = { username: 'op', is_super: false }
    mocks.navSections = [{ items: [{ path: '/stock' }] }]

    const wrapper = mount(DashboardMobile)
    const keys = wrapper.findAll('button.m-hub-entry').map((c) => c.attributes('data-hub-key'))
    expect(keys).toEqual(['overview', 'stock'])
  })

  it('点击「概览」入口卡跳转 /overview', async () => {
    const wrapper = mount(DashboardMobile)
    await wrapper.find('[data-hub-key="overview"]').trigger('click')
    expect(mocks.push).toHaveBeenCalledTimes(1)
    expect(mocks.push).toHaveBeenCalledWith('/overview')
  })

  it('点击「库存」「采购计划」入口卡跳转对应路由', async () => {
    const wrapper = mount(DashboardMobile)
    await wrapper.find('[data-hub-key="stock"]').trigger('click')
    expect(mocks.push).toHaveBeenCalledWith('/stock')
    await wrapper.find('[data-hub-key="plan"]').trigger('click')
    expect(mocks.push).toHaveBeenCalledWith('/purchase-plan')
  })

  it('点击头像呼出账户操作表，取消可关闭', async () => {
    const wrapper = mount(DashboardMobile)
    const avatar = wrapper.find('.m-hub-avatar-btn')

    await avatar.trigger('click')
    expect(wrapper.find('.m-sheet').classes()).toContain('m-sheet-open')
    expect(avatar.attributes('aria-expanded')).toBe('true')

    await wrapper.find('.m-sheet-item--bold').trigger('click')
    expect(wrapper.find('.m-sheet').classes()).not.toContain('m-sheet-open')
    expect(avatar.attributes('aria-expanded')).toBe('false')
  })

  it('Escape 可关闭账户操作表', async () => {
    const wrapper = mount(DashboardMobile)
    await wrapper.find('.m-hub-avatar-btn').trigger('click')
    expect(wrapper.find('.m-sheet').classes()).toContain('m-sheet-open')

    await wrapper.find('.m-sheet').trigger('keydown', { key: 'Escape' })
    expect(wrapper.find('.m-sheet').classes()).not.toContain('m-sheet-open')
  })

  it('操作表「退出登录」正常登出：调 authApi.logout、清本地态并 replace 到 /login', async () => {
    const wrapper = mount(DashboardMobile)
    await wrapper.find('.m-hub-avatar-btn').trigger('click')
    await wrapper.find('[data-hub-key="logout"]').trigger('click')
    await flushPromises()

    expect(mocks.apiLogout).toHaveBeenCalledTimes(1)
    expect(mocks.storeLogout).toHaveBeenCalledTimes(1)
    expect(mocks.replace).toHaveBeenCalledWith('/login')
  })

  it('N-30 防重入守卫：连点两次「退出登录」不并发两个 /auth/logout', async () => {
    let release!: () => void
    mocks.apiLogout.mockImplementation(
      () => new Promise<void>((resolve) => { release = resolve }),
    )

    const wrapper = mount(DashboardMobile)
    await wrapper.find('.m-hub-avatar-btn').trigger('click')
    const btn = wrapper.find('[data-hub-key="logout"]')

    await btn.trigger('click')
    await btn.trigger('click')

    expect(mocks.apiLogout).toHaveBeenCalledTimes(1)
    expect(btn.attributes('disabled')).toBeDefined()
    expect(btn.text()).toBe('退出中…')

    release()
    await flushPromises()

    expect(mocks.storeLogout).toHaveBeenCalledTimes(1)
    expect(mocks.replace).toHaveBeenCalledTimes(1)
    expect(mocks.replace).toHaveBeenCalledWith('/login')
    expect(btn.attributes('disabled')).toBeUndefined()
  })

  it('注销接口失败时依然清本地态并跳转 /login', async () => {
    mocks.apiLogout.mockRejectedValue(new Error('network error'))

    const wrapper = mount(DashboardMobile)
    await wrapper.find('.m-hub-avatar-btn').trigger('click')
    await wrapper.find('[data-hub-key="logout"]').trigger('click')
    await flushPromises()

    expect(mocks.storeLogout).toHaveBeenCalledTimes(1)
    expect(mocks.replace).toHaveBeenCalledWith('/login')
  })
})

describe('OverviewMobile 概览页搬迁守卫', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mocks.mobileDashboard.mockResolvedValue({
      orders: { daily_qty: 12, total_qty: 340, total_amount: 56000 },
      stock: { today_quantity: 8, today_amount: 4200, month_quantity: 90, month_amount: 48000, total_amount: 120000 },
      production: { total_value: 9800, departments: [{ name: '车缝部', daily_output: 100, output_value: 9800 }] },
      warehouse: { in_qty: 50, in_amount: 1500, out_qty: 30, out_amount: 900 },
    })
  })

  it('渲染原概览内容（Hero、业务/生产/仓储卡片），无头部形态', async () => {
    const wrapper = mount(OverviewMobile)
    await flushPromises()

    expect(wrapper.find('.m-hero').exists()).toBe(true)
    expect(wrapper.text()).toContain('今日订单')
    expect(wrapper.text()).toContain('今日总产值')
    expect(wrapper.text()).toContain('累计订单')
    expect(wrapper.text()).toContain('业务')
    expect(wrapper.text()).toContain('生产')
    expect(wrapper.text()).toContain('仓储')
    expect(wrapper.text()).toContain('车缝部')

    // 无头部统一形态（2026-12-01）：不再有大标题与返回按钮（返回走浏览器右缘右滑）
    expect(wrapper.find('h1.m-title').exists()).toBe(false)
    expect(wrapper.find('.m-back-btn').exists()).toBe(false)
    // 下拉刷新指示器保留（fixed 于视口顶部）
    expect(wrapper.find('.m-pull').exists()).toBe(true)
  })
})
