/**
 * 移动端回货计划页（MPurchasePlanView）V-C「月历总览 + 当日详情」守卫。
 *
 * 设计真源：docs/ui-mockups/mobile-purchase-plan-redesign-20261201/index.html
 * 的 V-C 手机框（2026-12 样本：5日 10,200/100%、18日 11,500/68%、
 * 27日 26,562/42%，样本「今天」=12月15日；默认选中今天或最近排产日）。
 *
 * 锁住的状态语义（沿用上一轮修复后的分支顺序：loading 且无数据→骨架；
 * isPlaceholderData（keepPreviousData 窗口期）→骨架；isError→仅错误横幅；
 * 无数据→空态；有数据→KPI+月历+详情）：
 * a. 有数据 → 紧凑 KPI + 月历（件数「万」简写、今天环、峰标）+ 默认选中最近排产日详情；
 * a2. 今天有排产时默认选中今天；
 * b. 点选另一排产日 → 详情卡切换；
 * c. 空月（rows 空且非错误）→ 空态，无月历无详情；
 * d. isError → 仅错误横幅，无空态无月历；
 * e. loading 且无数据 → 骨架屏；
 * f. 降级标记 → 显示对应降级横幅；
 * g. keepPreviousData 窗口期（isPlaceholderData）→ 骨架，不渲染旧月数字/假空态；
 * h. 同距取早（今天 15 日，14 日与 16 日同距 → 选 14 日）；
 * i. 切月后新数据到达 → 按新月份重选默认日；
 * j. 切工厂 → 按过滤后数据重选默认日；
 * k. 刷新（rows 更新）→ 不重置用户点选；
 * l. 不足千件的排产日显示精确原值（不显示「0.0万」）；
 * m. isError 且有残留 rows → 仍只显示错误横幅；
 * n. 切工厂时手动点选仍存在的日子 → 回到默认选中（锁 watch([y,m,factory])）；
 * o. 点击客户行展开当日 SKU 明细（名称+数量，按客户分组），再点收起；
 * p. 切换选中日后展开状态重置；
 * q. 工厂筛选后 SKU 明细只含该厂（sku_date_index 按 skuSummary 工厂过滤）；
 * r. 点「上个月」→ 月份回退（prev 接线）；
 * s. 空态下切月：文案随月份更新，切到有数据的月恢复月历（月份切换在空态/错误态/骨架态均可用）。
 *
 * mock 说明：状态用 reactive 代理暴露给测试（mount 之后改状态可传播）；
 * 普通对象会让 computed 首次求值后永不失效，后续「刷新保持点选」类断言会恒绿假测试。
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { nextTick } from 'vue'
import { mount, type VueWrapper, type DOMWrapper } from '@vue/test-utils'
import type { FactoryDayAgg, Row, SkuDateItem, SkuRow } from '@/views/purchase-plan/components/types'

interface MockState {
  rows: Row[]
  isLoading: boolean
  isError: boolean
  isPlaceholderData: boolean
  inventoryDegraded: boolean
  fifoDegraded: boolean
  skuSummary: SkuRow[]
  skuDateIndex: Record<string, SkuDateItem[]>
}

const mocks = vi.hoisted(() => ({
  state: {
    rows: [] as unknown[],
    isLoading: false,
    isError: false,
    isPlaceholderData: false,
    inventoryDegraded: false,
    fifoDegraded: false,
    skuSummary: [] as unknown[],
    skuDateIndex: {} as Record<string, unknown[]>,
  },
  refetch: vi.fn(),
}))

// 数据层 mock：组件只消费 usePurchasePlanData 返回的 refs/computed。
// MPlanDayDetail 还从该模块导入 WDS 做星期兜底，mock 必须一并提供。
vi.mock('@/views/purchase-plan/composables/usePurchasePlanData', async () => {
  const { computed, reactive, ref } = await import('vue')
  const state = reactive(mocks.state)
  return {
    WDS: ['日', '一', '二', '三', '四', '五', '六'],
    __state: state,
    usePurchasePlanData: () => ({
      d: ref(undefined),
      isLoading: computed(() => state.isLoading),
      isFetching: computed(() => false),
      isError: computed(() => state.isError),
      isPlaceholderData: computed(() => state.isPlaceholderData),
      refetch: mocks.refetch,
      rows: computed(() => state.rows as Row[]),
      skuSummary: computed(() => state.skuSummary as SkuRow[]),
      skuDateIndex: computed(() => state.skuDateIndex as Record<string, SkuDateItem[]>),
      customers: computed(() => []),
      inventoryDegraded: computed(() => state.inventoryDegraded),
      fifoDegraded: computed(() => state.fifoDegraded),
    }),
  }
})

import * as planData from '@/views/purchase-plan/composables/usePurchasePlanData'
import MPurchasePlanView from '@/mobile/views/purchase-plan/MPurchasePlanView.vue'

/** 响应式状态代理（mount 后修改会传播到组件） */
const state = (planData as unknown as { __state: MockState }).__state

function makeRow(partial: Partial<Row> = {}): Row {
  return {
    date: '2026-12-27',
    _dayNum: 27,
    _weekday: '日',
    customerCount: 1,
    planCount: 1,
    totalQty: 26562,
    _isPeak: true,
    _producedCount: 0,
    _pendingCount: 1,
    _producedPct: 42,
    customerNames: ['金富丽'],
    _fullDate: '2026-12-27',
    ...partial,
  }
}

/** 设计稿样本：2026-12 · 48,262 件 · 3 个排产日 · 2 客户 · 峰值 27 日 26,562 件 */
const SAMPLE: Row[] = [
  makeRow({
    date: '2026-12-05', _dayNum: 5, _weekday: '六', totalQty: 10200,
    _producedPct: 100, _producedCount: 1, _pendingCount: 0, _isPeak: false,
    customerNames: ['恒辉家居（东莞）有限公司'],
  }),
  makeRow({
    date: '2026-12-18', _dayNum: 18, _weekday: '五', totalQty: 11500,
    _producedPct: 68, _pendingCount: 2, _isPeak: false, customerCount: 2,
    customerNames: ['恒辉家居（东莞）有限公司', '金富丽'],
  }),
  makeRow(),
]

function factoryAgg(qty: number, pct: number, custNames: string[]): FactoryDayAgg {
  return {
    qty,
    produced: Math.round((qty * pct) / 100),
    pct,
    custN: custNames.length,
    prodN: 1,
    rowN: 1,
    completedN: pct === 100 ? 1 : 0,
    pendingN: pct === 100 ? 0 : 1,
    custNames,
  }
}

function makeSkuRow(customer: string, product: string, factory?: string): SkuRow {
  return {
    barcode: '—',
    product_name: product,
    plan_qty: 0,
    produced_qty: 0,
    remain_qty: 0,
    customer_name: customer,
    factory,
    _pct: 0,
    _odd: false,
  }
}

function skuItem(date: string, customer: string, qty: number, status = 'pending', factory?: string): SkuDateItem {
  return { date, day: Number(date.slice(8)), weekday: '', qty, customer, status, factory }
}

function setState(next: Partial<MockState>) {
  state.rows = next.rows ?? []
  state.isLoading = next.isLoading ?? false
  state.isError = next.isError ?? false
  state.isPlaceholderData = next.isPlaceholderData ?? false
  state.inventoryDegraded = next.inventoryDegraded ?? false
  state.fifoDegraded = next.fifoDegraded ?? false
  state.skuSummary = next.skuSummary ?? []
  state.skuDateIndex = next.skuDateIndex ?? {}
}

/** 找到某日号的排产日格（月历里只有排产日是可点击 button） */
function planCell(wrapper: VueWrapper, day: number): DOMWrapper<Element> {
  const cell = wrapper.findAll('button.vc-cell.is-plan')
    .find(c => c.find('.vc-day').text() === String(day))
  if (!cell) throw new Error(`缺少 ${day} 日排产格`)
  return cell
}

/** 让 watcher 与渲染各 flush 一轮 */
async function flush() {
  await nextTick()
  await nextTick()
}

describe('MPurchasePlanView V-C 月历 + 当日详情', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    // 固定「今天」= 2026-12-15（与设计稿样本一致），让默认选中日可断言
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(new Date(2026, 11, 15, 10, 0, 0))
    setState({})
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it('a. 有数据 → 紧凑 KPI + 月历（万简写/今天环/峰标）+ 默认选中最近排产日详情', () => {
    setState({ rows: SAMPLE })
    const wrapper = mount(MPurchasePlanView)

    // 紧凑 KPI：本月 48,262 件、件数加权已产 60%、meta 一行
    expect(wrapper.find('.m-kpi-slim').exists()).toBe(true)
    expect(wrapper.find('.ks-hero').text()).toContain('48,262')
    expect(wrapper.find('.ks-right').text()).toContain('60%')
    expect(wrapper.find('.ks-meta').text())
      .toContain('3 个排产日 · 2 客户 · 峰值 27日 26,562 件')

    // 7×5 月历：周一开头表头 + 35 格（2026-12-01 是周二，1 个前导空格）
    expect(wrapper.findAll('.vc-weekdays span').map(w => w.text()))
      .toEqual(['一', '二', '三', '四', '五', '六', '日'])
    expect(wrapper.findAll('.vc-grid > *')).toHaveLength(35)

    // 排产日显示「万」简写；27 日带「峰」标
    expect(planCell(wrapper, 5).find('.vc-qty').text()).toBe('1.0万')
    expect(planCell(wrapper, 18).find('.vc-qty').text()).toBe('1.2万')
    expect(planCell(wrapper, 27).find('.vc-qty').text()).toBe('2.7万')
    expect(planCell(wrapper, 27).find('.vc-peak').text()).toBe('峰')
    expect(planCell(wrapper, 27).classes()).toContain('is-peak')
    // 无障碍：整格是操作，aria-label 需带日期 / 件数 / 进度；选中态需 aria-pressed
    expect(planCell(wrapper, 18).attributes('aria-label')).toContain('12月18日 周五')
    expect(planCell(wrapper, 18).attributes('aria-label')).toContain('11,500件')
    expect(planCell(wrapper, 18).attributes('aria-pressed')).toBe('true')
    expect(planCell(wrapper, 5).attributes('aria-pressed')).toBe('false')

    // 今天（15 日，无排产）主色环
    expect(wrapper.find('.vc-cell.is-today').find('.vc-day').text()).toBe('15')

    // 默认选中：今天无排产 → 距今天最近的 18 日
    expect(planCell(wrapper, 18).classes()).toContain('is-selected')
    expect(wrapper.find('.vc-detail-date').text()).toBe('12月18日 · 周五')
    expect(wrapper.find('.vc-detail-qty').text()).toContain('11,500')
    expect(wrapper.find('.vc-detail-cust').text()).toContain('恒辉家居（东莞）有限公司')
    expect(wrapper.find('.vc-detail-cust').text()).toContain('金富丽')
    expect(wrapper.find('.vc-detail-prog').text()).toContain('已产 68%')
    expect(wrapper.find('.m-fill').attributes('style')).toContain('width: 68%')
    // 临期标记（18 日距 15 日 3 天，与 PC dayMarkFor 同口径）
    expect(wrapper.find('.vc-detail .m-mark').text()).toBe('临期 3天')
    // 无 SKU 索引时客户行不可展开（不渲染 toggle）
    expect(wrapper.find('.vc-cust-toggle').exists()).toBe(false)
    // 月份选择已融合进月历卡头：顶部不再有独立月份行；
    // 本夹具 rows 无 factories（生产上 rows 非空恒有工厂桶）→ chips 仅「全部」→ 吸顶条整条不渲染
    expect(wrapper.find('.vc-card .m-month-label').exists()).toBe(true)
    expect(wrapper.find('.m-topbar').exists()).toBe(false)
    expect(wrapper.find('.m-plan').classes()).toContain('m-plan--no-topbar')
  })

  it('a2. 今天有排产时默认选中今天', () => {
    setState({
      rows: [
        makeRow({
          date: '2026-12-15', _dayNum: 15, _weekday: '二', totalQty: 5000,
          _producedPct: 40, _pendingCount: 2, _isPeak: false, customerNames: ['客户A'],
        }),
        ...SAMPLE,
      ],
    })
    const wrapper = mount(MPurchasePlanView)

    expect(planCell(wrapper, 15).classes()).toContain('is-selected')
    expect(planCell(wrapper, 15).classes()).toContain('is-today')
    expect(wrapper.find('.vc-detail-date').text()).toBe('12月15日 · 周二')
  })

  it('b. 点选另一排产日 → 详情卡切换', async () => {
    setState({ rows: SAMPLE })
    const wrapper = mount(MPurchasePlanView)

    await planCell(wrapper, 5).trigger('click')

    expect(planCell(wrapper, 5).classes()).toContain('is-selected')
    expect(planCell(wrapper, 18).classes()).not.toContain('is-selected')
    expect(wrapper.find('.vc-detail-date').text()).toBe('12月5日 · 周六')
    expect(wrapper.find('.vc-detail-qty').text()).toContain('10,200')
    expect(wrapper.find('.vc-detail-prog').text()).toContain('已产 100%')
    expect(wrapper.find('.vc-detail .m-mark').text()).toBe('✓ 完成')
  })

  it('c. 空月 → 空态提示，无月历无详情', () => {
    setState({ rows: [] })
    const wrapper = mount(MPurchasePlanView)

    expect(wrapper.find('.m-empty').exists()).toBe(true)
    expect(wrapper.text()).toContain('2026年12月暂无排产')
    expect(wrapper.find('.vc-card').exists()).toBe(false)
    expect(wrapper.find('.vc-detail').exists()).toBe(false)
    expect(wrapper.find('.m-kpi-slim').exists()).toBe(false)
    // 空态保留月份切换（空月不是死路）
    expect(wrapper.find('button[aria-label="上个月"]').exists()).toBe(true)
    expect(wrapper.find('button[aria-label="下个月"]').exists()).toBe(true)
  })

  it('d. isError → 仅错误横幅，无空态无月历', () => {
    setState({ rows: [], isError: true })
    const wrapper = mount(MPurchasePlanView)

    expect(wrapper.find('.m-error-banner').exists()).toBe(true)
    expect(wrapper.text()).toContain('回货计划加载失败')
    expect(wrapper.find('.m-empty').exists()).toBe(false)
    expect(wrapper.find('.vc-card').exists()).toBe(false)
    expect(wrapper.find('.m-skeleton').exists()).toBe(false)
    // 错误态保留月份切换（可切到其它月绕过出错的月份）
    expect(wrapper.find('button[aria-label="下个月"]').exists()).toBe(true)
  })

  it('e. loading 且无数据 → 骨架屏，无空态', () => {
    setState({ rows: [], isLoading: true })
    const wrapper = mount(MPurchasePlanView)

    expect(wrapper.findAll('.m-skeleton')).toHaveLength(4)
    expect(wrapper.find('.m-empty').exists()).toBe(false)
    expect(wrapper.find('.vc-card').exists()).toBe(false)
    // 骨架态保留月份切换（加载中也知道在加载哪个月、可连续切月）
    expect(wrapper.find('button[aria-label="上个月"]').exists()).toBe(true)
    expect(wrapper.find('button[aria-label="下个月"]').exists()).toBe(true)
    expect(wrapper.find('.m-month-label').text()).toBe('2026年12月')
  })

  it('f. 降级标记 → 显示对应降级横幅', () => {
    setState({ rows: SAMPLE, inventoryDegraded: true, fifoDegraded: true })
    const wrapper = mount(MPurchasePlanView)

    const banners = wrapper.findAll('.m-degraded')
    expect(banners).toHaveLength(2)
    expect(banners[0]!.text()).toContain('库存数据获取超时')
    expect(banners[1]!.text()).toContain('生产进度分配失败')
  })

  it('g. keepPreviousData 窗口期（isPlaceholderData）→ 骨架，不渲染旧月数字/假空态', () => {
    // 切月后新数据未到：rows 仍是旧月数据，isPlaceholderData=true
    setState({ rows: SAMPLE, isPlaceholderData: true })
    const wrapper = mount(MPurchasePlanView)

    expect(wrapper.findAll('.m-skeleton')).toHaveLength(4)
    expect(wrapper.find('.m-kpi-slim').exists()).toBe(false)
    expect(wrapper.find('.vc-card').exists()).toBe(false)
    expect(wrapper.find('.m-empty').exists()).toBe(false)
  })

  it('h. 同距取早：今天 15 日，14 日与 16 日同距 → 选 14 日', () => {
    // 故意把 16 日放前面：若「同距取早」子句缺失（先到先得），会错误选中 16 日
    setState({
      rows: [
        makeRow({ date: '2026-12-16', _dayNum: 16, _weekday: '三', totalQty: 6000, _producedPct: 0, _isPeak: false, customerNames: ['客户B'] }),
        makeRow({ date: '2026-12-14', _dayNum: 14, _weekday: '一', totalQty: 5000, _producedPct: 0, _isPeak: false, customerNames: ['客户A'] }),
      ],
    })
    const wrapper = mount(MPurchasePlanView)

    expect(planCell(wrapper, 14).classes()).toContain('is-selected')
    expect(planCell(wrapper, 16).classes()).not.toContain('is-selected')
    expect(wrapper.find('.vc-detail-date').text()).toBe('12月14日 · 周一')
  })

  it('i. 切月后新数据到达 → 按新月份重选默认日', async () => {
    setState({ rows: SAMPLE })
    const wrapper = mount(MPurchasePlanView)
    expect(wrapper.find('.m-month-label').text()).toBe('2026年12月')

    await wrapper.find('button[aria-label="下个月"]').trigger('click')
    await nextTick()

    // 新月份数据到达（2027-01-10，距今天 26 天，为当月唯一排产日）
    setState({
      rows: [makeRow({ date: '2027-01-10', _dayNum: 10, _weekday: '日', totalQty: 8000, _producedPct: 50, _isPeak: false, customerNames: ['客户X'] })],
    })
    await flush()

    expect(wrapper.find('.m-month-label').text()).toBe('2027年1月')
    expect(planCell(wrapper, 10).classes()).toContain('is-selected')
    expect(wrapper.find('.vc-detail-date').text()).toBe('1月10日 · 周日')
    expect(wrapper.find('.vc-detail-qty').text()).toContain('8,000')
  })

  it('j. 切工厂 → 按过滤后数据重选默认日', async () => {
    // 东莞只有 18 日；湖北只有 5 日（初始默认选中 18 日）
    setState({
      rows: [
        makeRow({
          date: '2026-12-18', _dayNum: 18, _weekday: '五', totalQty: 11500,
          _producedPct: 68, customerNames: ['客户A'],
          factories: { '东莞': factoryAgg(11500, 68, ['客户A']) },
        }),
        makeRow({
          date: '2026-12-05', _dayNum: 5, _weekday: '六', totalQty: 10200,
          _producedPct: 100, _producedCount: 1, _pendingCount: 0, _isPeak: false,
          customerNames: ['客户B'],
          factories: { '湖北': factoryAgg(10200, 100, ['客户B']) },
        }),
      ],
    })
    const wrapper = mount(MPurchasePlanView)
    expect(planCell(wrapper, 18).classes()).toContain('is-selected')

    const hbChip = wrapper.findAll('button.m-chip').find(b => b.text() === '湖北')
    if (!hbChip) throw new Error('缺少「湖北」工厂 chip')
    await hbChip.trigger('click')
    await flush()

    // 湖北过滤后只剩 5 日 → 重选 5 日，详情件数为湖北口径
    expect(planCell(wrapper, 5).classes()).toContain('is-selected')
    expect(wrapper.findAll('button.vc-cell.is-plan').some(c => c.find('.vc-day').text() === '18')).toBe(false)
    expect(wrapper.find('.vc-detail-date').text()).toBe('12月5日 · 周六')
    expect(wrapper.find('.vc-detail-qty').text()).toContain('10,200')
    expect(wrapper.find('.vc-detail-cust').text()).toContain('客户B')

    // 生产形态（rows 非空 → 有工厂桶 → 吸顶条与月历同屏）：月份只在卡头、不在顶栏
    expect(wrapper.find('.m-topbar').exists()).toBe(true)
    expect(wrapper.find('.m-topbar .m-month-label').exists()).toBe(false)
    expect(wrapper.find('.vc-card .m-month-label').exists()).toBe(true)
  })

  it('n. 切工厂时手动点选仍存在的日子 → 回到默认选中（锁 watch([y,m,factory])）', async () => {
    // 两个工厂都含 18 日与 5 日：切工厂后手动选中的 5 日依然存在，
    // 只有 watch([y,m,factory]) 会把它重置回默认（18 日）；若删掉该 watcher，
    // watch(rows) 因成员判断不会重选，本用例必红。
    setState({
      rows: [
        makeRow({
          date: '2026-12-18', _dayNum: 18, _weekday: '五', totalQty: 11500,
          _producedPct: 68, customerNames: ['客户A'],
          factories: {
            '东莞': factoryAgg(6000, 70, ['客户A']),
            '湖北': factoryAgg(5500, 66, ['客户A']),
          },
        }),
        makeRow({
          date: '2026-12-05', _dayNum: 5, _weekday: '六', totalQty: 10200,
          _producedPct: 100, _producedCount: 1, _pendingCount: 0, _isPeak: false,
          customerNames: ['客户B'],
          factories: {
            '东莞': factoryAgg(5200, 100, ['客户B']),
            '湖北': factoryAgg(5000, 100, ['客户B']),
          },
        }),
      ],
    })
    const wrapper = mount(MPurchasePlanView)
    expect(planCell(wrapper, 18).classes()).toContain('is-selected')

    // 手动点选 5 日
    await planCell(wrapper, 5).trigger('click')
    expect(planCell(wrapper, 5).classes()).toContain('is-selected')

    // 切到湖北：5 日仍存在，但默认选中应重置回 18 日
    const hbChip = wrapper.findAll('button.m-chip').find(b => b.text() === '湖北')
    if (!hbChip) throw new Error('缺少「湖北」工厂 chip')
    await hbChip.trigger('click')
    await flush()

    expect(planCell(wrapper, 18).classes()).toContain('is-selected')
    expect(planCell(wrapper, 5).classes()).not.toContain('is-selected')
    expect(wrapper.find('.vc-detail-date').text()).toBe('12月18日 · 周五')
    expect(wrapper.find('.vc-detail-qty').text()).toContain('5,500')
  })

  it('k. 刷新（rows 更新）→ 不重置用户点选', async () => {
    setState({ rows: SAMPLE })
    const wrapper = mount(MPurchasePlanView)

    await planCell(wrapper, 5).trigger('click')
    expect(planCell(wrapper, 5).classes()).toContain('is-selected')

    // 下拉刷新：同月新数据到达（5 日件数变化，排产日集合不变）
    setState({
      rows: SAMPLE.map(r => (r.date === '2026-12-05' ? { ...r, totalQty: 9999 } : r)),
    })
    await flush()

    expect(planCell(wrapper, 5).classes()).toContain('is-selected')
    expect(wrapper.find('.vc-detail-date').text()).toBe('12月5日 · 周六')
    expect(wrapper.find('.vc-detail-qty').text()).toContain('9,999')
  })

  it('l. 不足千件的排产日显示精确原值，不显示「0.0万」', () => {
    setState({
      rows: [makeRow({ date: '2026-12-10', _dayNum: 10, _weekday: '四', totalQty: 480, _producedPct: 0, _isPeak: false, customerNames: ['客户Z'] })],
    })
    const wrapper = mount(MPurchasePlanView)

    expect(planCell(wrapper, 10).find('.vc-qty').text()).toBe('480件')
    expect(planCell(wrapper, 10).attributes('aria-label')).toContain('480件')
  })

  it('m. isError 且有残留 rows → 仍只显示错误横幅', () => {
    setState({ rows: SAMPLE, isError: true })
    const wrapper = mount(MPurchasePlanView)

    expect(wrapper.find('.m-error-banner').exists()).toBe(true)
    expect(wrapper.find('.m-kpi-slim').exists()).toBe(false)
    expect(wrapper.find('.vc-card').exists()).toBe(false)
    expect(wrapper.find('.m-empty').exists()).toBe(false)
  })

  it('o. 点击客户行展开当日 SKU 明细（名称+数量，按客户分组），再点收起', async () => {
    setState({
      rows: SAMPLE,
      skuSummary: [
        makeSkuRow('恒辉家居（东莞）有限公司', '产品A'),
        makeSkuRow('恒辉家居（东莞）有限公司', '产品C'),
        makeSkuRow('金富丽', '产品B'),
      ],
      // 插入顺序故意与期望排序相反：金富丽在前、恒辉两产品按数量升序——
      // 若 dayGroups 的组内/组间排序被删掉，输出顺序即插入序，本用例变红
      skuDateIndex: {
        '金富丽|产品B': [skuItem('2026-12-18', '金富丽', 3500)],
        '恒辉家居（东莞）有限公司|产品A': [skuItem('2026-12-18', '恒辉家居（东莞）有限公司', 5000)],
        '恒辉家居（东莞）有限公司|产品C': [skuItem('2026-12-18', '恒辉家居（东莞）有限公司', 8000)],
      },
    })
    const wrapper = mount(MPurchasePlanView)

    // 默认收起：客户摘要可见，SKU 列表不可见
    const toggle = wrapper.find('.vc-cust-toggle')
    expect(toggle.exists()).toBe(true)
    expect(toggle.attributes('aria-expanded')).toBe('false')
    expect(toggle.text()).toContain('2 家客户')
    expect(wrapper.find('.vc-sku-list').exists()).toBe(false)

    await toggle.trigger('click')
    expect(toggle.attributes('aria-expanded')).toBe('true')
    const rows = wrapper.findAll('.vc-sku-row')
    expect(rows).toHaveLength(3)
    // 组间按客户合计降序（恒辉 13,000 先于金富丽 3,500），组内按数量降序（产品C > 产品A）
    expect(rows.map(r => r.find('.vc-sku-name').text())).toEqual(['产品C', '产品A', '产品B'])
    expect(rows.map(r => r.find('.vc-sku-qty').text())).toEqual(['8,000', '5,000', '3,500'])
    expect(wrapper.findAll('.vc-sku-cust').map(n => n.text())[0]).toContain('恒辉家居（东莞）有限公司')

    // 再点收起
    await toggle.trigger('click')
    expect(wrapper.find('.vc-sku-list').exists()).toBe(false)
  })

  it('p. 切换选中日后展开状态重置', async () => {
    setState({
      rows: SAMPLE,
      skuSummary: [makeSkuRow('恒辉家居（东莞）有限公司', '产品A')],
      skuDateIndex: {
        '恒辉家居（东莞）有限公司|产品A': [
          skuItem('2026-12-05', '恒辉家居（东莞）有限公司', 10200, 'completed'),
          skuItem('2026-12-18', '恒辉家居（东莞）有限公司', 8000),
        ],
      },
    })
    const wrapper = mount(MPurchasePlanView)

    await wrapper.find('.vc-cust-toggle').trigger('click')
    expect(wrapper.find('.vc-sku-list').exists()).toBe(true)

    await planCell(wrapper, 5).trigger('click')
    expect(wrapper.find('.vc-sku-list').exists()).toBe(false)
    expect(wrapper.find('.vc-cust-toggle').attributes('aria-expanded')).toBe('false')
  })

  it('q. 工厂筛选后 SKU 明细只含该厂', async () => {
    setState({
      rows: [
        makeRow({
          date: '2026-12-18', _dayNum: 18, _weekday: '五', totalQty: 11500,
          _producedPct: 68, customerNames: ['客户A'],
          factories: {
            '东莞': factoryAgg(6000, 70, ['客户A']),
            '湖北': factoryAgg(5500, 66, ['客户B']),
          },
        }),
      ],
      skuSummary: [makeSkuRow('客户A', '东莞产品', '东莞'), makeSkuRow('客户B', '湖北产品', '湖北')],
      skuDateIndex: {
        '客户A|东莞产品': [skuItem('2026-12-18', '客户A', 6000, 'pending', '东莞')],
        '客户B|湖北产品': [skuItem('2026-12-18', '客户B', 5500, 'pending', '湖北')],
      },
    })
    const wrapper = mount(MPurchasePlanView)

    await wrapper.find('.vc-cust-toggle').trigger('click')
    expect(wrapper.findAll('.vc-sku-name').map(n => n.text())).toEqual(['东莞产品', '湖北产品'])

    const hbChip = wrapper.findAll('button.m-chip').find(b => b.text() === '湖北')
    if (!hbChip) throw new Error('缺少「湖北」工厂 chip')
    await hbChip.trigger('click')
    await flush()

    expect(wrapper.findAll('.vc-sku-name').map(n => n.text())).toEqual(['湖北产品'])
  })

  it('r. 点「上个月」→ 月份回退（prev 接线）', async () => {
    setState({ rows: SAMPLE })
    const wrapper = mount(MPurchasePlanView)
    expect(wrapper.find('.m-month-label').text()).toBe('2026年12月')

    await wrapper.find('button[aria-label="上个月"]').trigger('click')
    await nextTick()

    expect(wrapper.find('.m-month-label').text()).toBe('2026年11月')
  })

  it('s. 空态下切月：文案随月份更新，切到有数据的月恢复月历', async () => {
    setState({ rows: [] })
    const wrapper = mount(MPurchasePlanView)
    expect(wrapper.text()).toContain('2026年12月暂无排产')

    await wrapper.find('button[aria-label="下个月"]').trigger('click')
    await nextTick()
    expect(wrapper.text()).toContain('2027年1月暂无排产')

    // 该月数据到达 → 渲染 KPI + 月历
    setState({
      rows: [makeRow({ date: '2027-01-10', _dayNum: 10, _weekday: '日', totalQty: 8000, _producedPct: 50, _isPeak: false, customerNames: ['客户X'] })],
    })
    await flush()

    expect(wrapper.find('.vc-card').exists()).toBe(true)
    expect(planCell(wrapper, 10).classes()).toContain('is-selected')
  })
})
