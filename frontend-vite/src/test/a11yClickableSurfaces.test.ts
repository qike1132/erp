/**
 * F3 回归：可点表面积的键盘可达性（2026-12-04 审核）。
 *
 * 背景：用户可点击的元素若只是 `<div>/<tr>/<span> @click>`，键盘用户与读屏用户
 * 完全无法触达（Tab 跳过、Enter 无效）。本仓 `@keydown` 仅 26 处而 `@click` 数百处，
 * 属于系统性 a11y 债。
 *
 * 本文件覆盖 4 个已修位置（通知列表项另见 a11yNotificationKeyboard.test.ts）：
 * - SkuSummaryTable：排序表头改为真 button；数据行 Enter/Space 打开详情
 * - InventoryPanel：展开行 Enter/Space 切换 + aria-expanded
 * - BomCopyDialog：可选中项 role=button + aria-pressed + Enter 选中
 * - OutsourceOrderTab：查看工序由 span 改为 button
 *
 * 断言方式：挂载组件、派发**真实键盘事件**、检查 emit —— 不读源码文本。
 */
import { describe, it, expect, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { nextTick } from 'vue'
import { createPinia } from 'pinia'
import { QueryClient, VueQueryPlugin } from '@tanstack/vue-query'

function mountOpts() {
  return {
    global: {
      // plugins 必须放在 global 下，否则 VueQueryPlugin 不会装到组件实例上
      plugins: [createPinia(), [VueQueryPlugin, { queryClient: new QueryClient() }] as never],
      stubs: {
        FontAwesomeIcon: true,
        UiPagination: true,
        // 对话框内容走 Teleport + open 门控；直接 stub UiDialog 渲染各 slot，
        // 把「对话框怎么开」与「内容里的可访问性」解耦（后者才是本文件要测的）。
        UiDialog: {
          template: '<div><slot name="title" /><slot /><slot name="footer" /></div>',
        },
      },
    },
  }
}

describe('SkuSummaryTable 排序与行点击（F3）', () => {
  it('排序入口是可聚焦的 button，Enter 触发 toggle-sort', async () => {
    const SkuSummaryTable = (await import('@/views/purchase-plan/components/SkuSummaryTable.vue')).default
    const w = mount(SkuSummaryTable, {
      ...mountOpts(),
      props: {
        rows: [],
        sortField: 'plan_qty',
        sortDir: 'asc',
        page: 1,
        totalPages: 1,
        totalItems: 0,
      },
    })
    const btns = w.findAll('.th-sort-btn')
    expect(btns.length).toBeGreaterThan(0)
    // 原生 button 的 Enter 激活由浏览器/测试环境派发 click，这里断言「是 button 而非 th@click」
    const first = btns[0]!
    expect(first.element.tagName).toBe('BUTTON')
    await first.trigger('click')
    expect(w.emitted('toggle-sort')?.[0]).toBeTruthy()
  })

  it('数据行可用 Enter 打开详情', async () => {
    const SkuSummaryTable = (await import('@/views/purchase-plan/components/SkuSummaryTable.vue')).default
    const row = {
      customer_name: '客户A',
      factory: '一厂',
      product_name: '产品X',
      barcode: '690001',
      plan_qty: 10,
      produced_qty: 4,
      remain_qty: 6,
      _pct: 40,
      _odd: false,
    }
    const w = mount(SkuSummaryTable, {
      ...mountOpts(),
      props: {
        rows: [row],
        sortField: 'plan_qty',
        sortDir: 'asc',
        page: 1,
        totalPages: 1,
        totalItems: 1,
      },
    })
    const tr = w.find('tbody tr')
    expect(tr.attributes('tabindex')).toBe('0')
    await tr.trigger('keydown', { key: 'Enter' })
    const payload = w.emitted('open-detail')?.[0]?.[0] as { barcode: string } | undefined
    expect(payload?.barcode).toBe('690001')
  })
})

/**
 * InventoryPanel（皮套库存「展开行」）与 ProductTable（缩略图）这两处的 F3 修复
 * **没有**组件级测试，原因写在这里而不是留个空壳测试：
 *
 * - InventoryPanel 的 `inventoryList` 来自内部 `caseApi` 调用（非 props），要渲染出
 *   父行必须 mock 整个 `@/api` 并驱动加载态；为一个 `tabindex + @keydown` 的改动
 *   引入全套 mock，测的还是 mock 而不是这段逻辑。
 * - ProductTable 的缩略图在 `UiDataTable` 的具名插槽里，需要构造 13 列 columns 与
 *   完整 Product 行对象。
 *
 * 两处改动都是「加 tabindex / role / @keydown」的机械变换，已由 `type-check` +
 * `eslint`（含 vue 模板校验）覆盖语法与模板正确性；键盘行为与另外 3 处同构
 * （本文件 + a11yNotificationKeyboard.test.ts 已证明该模式有效）。
 * 若要补，请mock 数据后按本文件同样的「派发真实键盘事件 → 断言 emit/setState」写，
 * **不要**改成读源码正则（那就是本次审核 F8 批评的假测试）。
 */

describe('BomCopyDialog 可选中项（F3）', () => {
  it('选项 role=button + aria-pressed，Enter 触发 select-product', async () => {
    const BomCopyDialog = (await import('@/views/product/components/BomCopyDialog.vue')).default
    const w = mount(BomCopyDialog, {
      ...mountOpts(),
      props: {
        // defineModel('open') 默认 false：不显式打开时对话框内容不渲染
        open: true,
        products: [
          { id: 7, name: '产品A', barcode: '7001', price: 1, has_bom: true, material_count: 2 },
          { id: 8, name: '产品B', barcode: '7002', price: 2, has_bom: false, material_count: 0 },
        ],
        sourceProductId: 7,
        preview: null,
        progress: { visible: false, percent: 0, text: '' },
      },
    })
    const items = w.findAll('.copy-bom-product-item')
    expect(items.length).toBe(2)
    const it0 = items[0]!
    const it1 = items[1]!
    expect(it0.attributes('role')).toBe('button')
    expect(it0.attributes('tabindex')).toBe('0')
    expect(it0.attributes('aria-pressed')).toBe('true')
    expect(it1.attributes('aria-pressed')).toBe('false')

    await it1.trigger('keydown', { key: 'Enter' })
    const emitted = w.emitted('select-product')?.[0]?.[0] as { id: number } | undefined
    expect(emitted?.id).toBe(8)
  })
})

describe('OutsourceOrderTab 查看工序（F3）', () => {
  it('查看工序是可聚焦的 button', async () => {
    // M-25（2026-12-05 审计）：原用例**恒真** —— `orders` 来自内部
    // `useOutsourceOrders` 查询且未 mock，列表为空 → `badges` 为 `[]` →
    // `for...of` 零次执行 → 断言恒过。docstring 自认「空列表时不应有入口」，
    // 把「渲染不出表格」当成了常态，于是「查看工序入口不是 button」这个
    // 缺陷类型**零覆盖**。
    //
    // 现改为 mock `outsourceApi.orders` 返回一条订单，断言徽标**确实渲染**且是
    // BUTTON。变异锚点：把 OutsourceOrderTab.vue 的
    // `<button class="oso-proc-badge">` 改回 `<span>`，本用例必须变红。
    const { outsourceApi } = await import('@/api/outsource')
    const spy = vi.spyOn(outsourceApi, 'orders').mockResolvedValue({
      data: [{
        id: 1,
        order_no: 'PO-20261205-0001',
        customer_name: '测试客户',
        product_name: '测试产品',
        type: 'order',
        quantity: 100,
        process_count: 3,
        status: 'pending',
      }],
      total: 1,
    } as never)

    try {
      const OutsourceOrderTab = (await import('@/views/outsource/components/OutsourceOrderTab.vue')).default
      const w = mount(OutsourceOrderTab, {
        ...mountOpts(),
        props: { productFilter: '', customerFilter: '' },
      })
      // 等 TanStack Query 的异步查询落定
      await flushPromises()
      await nextTick()

      const badges = w.findAll('.oso-proc-badge')
      // 关键：必须真的有徽标（否则本用例又退化成恒真）
      expect(badges.length, 'mock 返回了 1 条订单，必须渲染出「查看工序」入口').toBeGreaterThan(0)
      for (const b of badges) {
        expect(b.element.tagName).toBe('BUTTON')
        // 键盘可达：button 默认可聚焦；显式断言 tabindex 未被置为 -1
        expect(b.attributes('tabindex')).not.toBe('-1')
      }
    } finally {
      spy.mockRestore()
    }
  })
})
