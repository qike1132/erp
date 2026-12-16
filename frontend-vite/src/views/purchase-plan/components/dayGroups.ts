// sku_date_index（键为「客户|产品」）→ 日期 → 客户分组 SKU 明细的共享派生。
//
// 设计取舍：PC 端 PurchasePlanBoard 与移动端 MPurchasePlanView 的当日明细共用
// 同一份口径（客户分组、组内/组间按数量降序），抽成纯函数避免两份实现漂移。
//
// 2026-12-07：后端索引改为**逐条**下发明细（原先按日期合并同客户同产品同日的多行），
// 并带上 detail_id / shipped_qty 供行内编辑与状态守卫使用。本文件相应改为逐条透传，
// **不再二次合并** —— 合并会让 detail_id 无从还原，点「编辑」改错行。
import type { PlanDayCustomerGroup, SkuDateItem } from './types'

/** 当日明细的扁平条目（客户 × 产品 × 数量 × 状态）；模块内部中间层，不对外导出 */
interface DaySkuItem {
  customer: string
  product: string
  qty: number
  status: string
  factory?: string
  detail_id?: number
  plan_date?: string
  produced_qty?: number
  shipped_qty?: number
  remark?: string
}

/** 把「客户|产品 → 条目列表」反转成「日期 → 扁平条目列表」 */
function buildItemsByDate(
  skuDateIndex: Record<string, SkuDateItem[]> | undefined,
): Map<string, DaySkuItem[]> {
  const map = new Map<string, DaySkuItem[]>()
  for (const [key, entries] of Object.entries(skuDateIndex ?? {})) {
    const sep = key.indexOf('|')
    const customer = sep < 0 ? key : key.slice(0, sep)
    const product = sep < 0 ? '' : key.slice(sep + 1)
    for (const e of entries) {
      const item: DaySkuItem = {
        customer, product, qty: e.qty, status: e.status, factory: e.factory,
        detail_id: e.detail_id, plan_date: e.date,
        produced_qty: e.produced_qty, shipped_qty: e.shipped_qty,
        remark: e.remark,
      }
      const list = map.get(e.date)
      if (list) list.push(item)
      else map.set(e.date, [item])
    }
  }
  return map
}

/**
 * 按客户分组：同一客户在该日的多条产品明细归到一组，组内与组间均按数量降序。
 * 不做「产品行数预算」截断 —— 明细本来就该完整展示（PC 右栏与移动端展开共用）。
 * 组内每条保留自身 qty（不累加），编辑弹窗靠它预填。
 */
export function buildGroupsByDate(
  skuDateIndex: Record<string, SkuDateItem[]> | undefined,
): Map<string, PlanDayCustomerGroup[]> {
  const out = new Map<string, PlanDayCustomerGroup[]>()
  for (const [date, items] of buildItemsByDate(skuDateIndex)) {
    const byCustomer = new Map<string, PlanDayCustomerGroup>()
    for (const it of items) {
      let g = byCustomer.get(it.customer)
      if (!g) {
        g = { customer: it.customer, qty: 0, products: [] }
        byCustomer.set(it.customer, g)
      }
      g.qty += it.qty
      g.products.push({
        product: it.product, qty: it.qty, status: it.status, factory: it.factory,
        detail_id: it.detail_id, plan_date: it.plan_date, customer: it.customer,
        produced_qty: it.produced_qty, shipped_qty: it.shipped_qty,
        remark: it.remark,
      })
    }
    const list = [...byCustomer.values()]
    for (const g of list) g.products.sort((a, b) => b.qty - a.qty)
    list.sort((a, b) => b.qty - a.qty)
    out.set(date, list)
  }
  return out
}
