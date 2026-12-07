/**
 * 明细行编辑/删除入口的挂载测试（2026-12-07）。
 *
 * 钉住效果图确认的四条交互：
 *  1. 无 production_plan_manage 权限 → 操作列**整列不渲染**（不是置灰）
 *  2. 已出清（shipped_qty >= qty）→ 按钮 disabled + 锁标
 *  3. 部分出货 → 按钮可点（owner 明确「部分出货允许删」）
 *  4. 出货量降级（shipped_degraded）→ 全部禁用，避免把「查询挂了」当成「没出货」
 *
 * 判据用 shipped_qty（出货量）而非 status（生产量）—— 两套口径，
 * 按 status 判会出现「标签说已出清、按钮却可点」的矛盾。
 */
import { describe, it, expect } from 'vitest'
import { mount } from '@vue/test-utils'
import PlanDayDetail from '@/views/purchase-plan/components/PlanDayDetail.vue'
import type { PlanDayCustomerGroup } from '@/views/purchase-plan/components/types'

function group(over: Partial<PlanDayCustomerGroup['products'][number]> = {}, customer = '客户甲'): PlanDayCustomerGroup {
  return {
    customer,
    qty: 100,
    products: [{
      product: '产品A', qty: 100, status: 'pending',
      detail_id: 11, plan_date: '2026-12-08', produced_qty: 0, shipped_qty: 0,
      ...over,
    }],
  }
}

function mountDetail(props: Record<string, unknown> = {}) {
  return mount(PlanDayDetail, {
    props: {
      title: '12月8日 明细',
      groups: [group()],
      totalQty: 100,
      customerCount: 1,
      productCount: 1,
      canManage: true,
      shippedDegraded: false,
      ...props,
    },
  })
}

describe('PlanDayDetail 编辑/删除入口', () => {
  it('有权限且未出货 → 渲染可点的编辑与删除按钮', () => {
    const w = mountDetail()
    const btns = w.findAll('.sp-row-act')

    expect(btns).toHaveLength(2)
    expect(btns.every(b => !(b.element as HTMLButtonElement).disabled)).toBe(true)
  })

  it('无权限 → 操作列整列不渲染（不是置灰）', () => {
    const w = mountDetail({ canManage: false })

    expect(w.findAll('.sp-row-act')).toHaveLength(0)
  })

  it('已出清 → 按钮 disabled 并显示锁标', () => {
    const w = mountDetail({ groups: [group({ qty: 100, shipped_qty: 100, status: 'completed' })] })
    const btns = w.findAll('.sp-row-act')

    expect(btns).toHaveLength(2)
    expect(btns.every(b => (b.element as HTMLButtonElement).disabled)).toBe(true)
    expect(w.find('.sp-lock-tag').exists()).toBe(true)
  })

  it('部分出货 → 按钮仍可点（部分出货允许改删）', () => {
    const w = mountDetail({ groups: [group({ qty: 100, shipped_qty: 40, status: 'partial' })] })
    const btns = w.findAll('.sp-row-act')

    expect(btns.every(b => !(b.element as HTMLButtonElement).disabled)).toBe(true)
    expect(w.find('.sp-lock-tag').exists()).toBe(false)
  })

  it('出货量降级 → 全部按钮禁用（不能把查询失败当成没出货）', () => {
    const w = mountDetail({ shippedDegraded: true })
    const btns = w.findAll('.sp-row-act')

    expect(btns).toHaveLength(2)
    expect(btns.every(b => (b.element as HTMLButtonElement).disabled)).toBe(true)
  })

  it('出货量降级 → 锁标不谎称「已出清」（该行可能根本没出货）', () => {
    const w = mountDetail({ shippedDegraded: true, groups: [group({ qty: 100, shipped_qty: 0 })] })
    const tag = w.find('.sp-lock-tag')

    expect(tag.exists()).toBe(true)
    expect(tag.text()).not.toContain('已出清')
    expect(tag.text()).toContain('暂不可操作')
  })

  it('未降级且已出清 → 锁标才显示「已出清」', () => {
    const w = mountDetail({ groups: [group({ qty: 100, shipped_qty: 100, status: 'completed' })] })

    expect(w.find('.sp-lock-tag').text()).toContain('已出清')
  })

  it('判据是 shipped_qty 而非 status：生产量满但没出货 → 仍可编辑', () => {
    // status=completed 来自生产量；出货量为 0 时该行其实还能改
    const w = mountDetail({ groups: [group({ qty: 100, shipped_qty: 0, status: 'completed' })] })
    const btns = w.findAll('.sp-row-act')

    expect(btns.every(b => !(b.element as HTMLButtonElement).disabled)).toBe(true)
  })

  it('点编辑 → 抛出带 detail_id 的 edit 事件', async () => {
    const w = mountDetail()
    const btns = w.findAll('.sp-row-act')
    expect(btns).toHaveLength(2)
    await btns[0]!.trigger('click')

    expect(w.emitted('edit')).toBeTruthy()
    expect(w.emitted('edit')?.[0]?.[0]).toMatchObject({ detail_id: 11, qty: 100 })
  })

  it('点删除 → 抛出带 detail_id 的 delete 事件', async () => {
    const w = mountDetail()
    const btns = w.findAll('.sp-row-act')
    expect(btns).toHaveLength(2)
    await btns[1]!.trigger('click')

    expect(w.emitted('delete')).toBeTruthy()
    expect(w.emitted('delete')?.[0]?.[0]).toMatchObject({ detail_id: 11 })
  })

  it('缺 detail_id 的行不渲染操作按钮（老数据兜底，不给出点不动的入口）', () => {
    const g = group({ detail_id: undefined })
    const w = mountDetail({ groups: [g] })

    expect(w.findAll('.sp-row-act')).toHaveLength(0)
  })
})
