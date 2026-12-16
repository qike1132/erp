/**
 * 当日明细的 detail_id 透传（2026-12-07）。
 *
 * 背景：行内编辑/删除要凭 detail_id 定位唯一一条 purchase_plan_details。
 * `sku_date_index` 改为逐条下发后，`buildGroupsByDate` 必须把 detail_id / shipped_qty
 * 原样带到 `PlanDayCustomerGroup.products[]`，否则前端拿不到可编辑的行标识。
 *
 * 口径提醒：`shipped_qty` 是状态守卫判据（出货量，StockOut 口径）；
 * `status` 是既有「已出清」标签（生产量，DailyProductionRecord 口径）。两者不同源，
 * 按钮置灰必须看 shipped_qty，不能看 status。
 */
import { describe, it, expect } from 'vitest'
import { buildGroupsByDate } from '@/views/purchase-plan/components/dayGroups'
import type { SkuDateItem } from '@/views/purchase-plan/components/types'

function item(over: Partial<SkuDateItem> = {}): SkuDateItem {
  return {
    detail_id: 1,
    date: '2026-12-08',
    day: 8,
    weekday: '二',
    qty: 100,
    customer: '客户甲',
    status: 'pending',
    produced_qty: 0,
    shipped_qty: 0,
    ...over,
  }
}

describe('buildGroupsByDate 透传 detail_id', () => {
  it('每条产品行都带 detail_id', () => {
    const idx = { '客户甲|产品A': [item({ detail_id: 11 }), item({ detail_id: 12 })] }
    const groups = buildGroupsByDate(idx)
    const products = groups.get('2026-12-08')?.[0]?.products ?? []

    expect(products.map(p => p.detail_id)).toEqual([11, 12])
  })

  it('同客户同产品同日的两条明细不被合并', () => {
    // 后端已改为逐条下发；这里钉住前端不会二次合并
    const idx = { '客户甲|产品A': [item({ detail_id: 21, qty: 100 }), item({ detail_id: 22, qty: 50 })] }
    const products = buildGroupsByDate(idx).get('2026-12-08')?.[0]?.products ?? []

    expect(products).toHaveLength(2)
    expect(products.map(p => p.detail_id).sort()).toEqual([21, 22])
  })

  it('透传 shipped_qty 与 produced_qty', () => {
    const idx = { '客户甲|产品A': [item({ detail_id: 31, shipped_qty: 60, produced_qty: 100 })] }
    const p = buildGroupsByDate(idx).get('2026-12-08')?.[0]?.products[0]

    expect(p?.shipped_qty).toBe(60)
    expect(p?.produced_qty).toBe(100)
  })

  it('透传 remark（H-01：编辑弹窗预填原备注）', () => {
    const idx = { '客户甲|产品A': [item({ detail_id: 32, remark: '来源订单:PO-001；加急' })] }
    const p = buildGroupsByDate(idx).get('2026-12-08')?.[0]?.products[0]

    expect(p?.remark).toBe('来源订单:PO-001；加急')
  })

  it('qty 口径保持为该明细行自己的数量（不再累加）', () => {
    // 原实现按日期累加 qty；逐条后每行应保留自身数量，否则编辑弹窗预填会错
    const idx = { '客户甲|产品A': [item({ detail_id: 41, qty: 100 }), item({ detail_id: 42, qty: 50 })] }
    const products = buildGroupsByDate(idx).get('2026-12-08')?.[0]?.products ?? []
    const byId = Object.fromEntries(products.map(p => [p.detail_id, p.qty]))

    expect(byId[41]).toBe(100)
    expect(byId[42]).toBe(50)
  })

  it('客户分组与组内排序口径不变（按数量降序）', () => {
    const idx = {
      '客户甲|产品A': [item({ detail_id: 51, qty: 100 })],
      '客户甲|产品B': [item({ detail_id: 52, qty: 300 })],
      '客户乙|产品C': [item({ detail_id: 53, customer: '客户乙', qty: 500 })],
    }
    const groups = buildGroupsByDate(idx).get('2026-12-08') ?? []

    expect(groups.map(g => g.customer)).toEqual(['客户乙', '客户甲'])
    expect(groups[1]?.products.map(p => p.product)).toEqual(['产品B', '产品A'])
    // 客户组总量仍为组内各明细之和
    expect(groups[1]?.qty).toBe(400)
  })
})
