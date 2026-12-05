/**
 * B1 回归：成品库存备注单元格按写权限渲染（2026-12-04 审核）。
 *
 * 背景：后端 `PUT /finished-stock/remark` 已从
 * `stockin_manage | stock_view | finished_stock_view`（后两个是只读导航码）
 * 收敛为 `stockin_manage | finished_stock_remark_manage`。
 * 前端若仍对所有用户渲染可点入口，只读用户点下去必定 403（假入口）。
 *
 * 变异锚点：把 `canEdit` 改成恒 true，第 2 个用例必须变红。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount } from '@vue/test-utils'

const permissions = new Set<string>()

vi.mock('@/stores/auth', () => ({
  useAuthStore: () => ({
    hasAnyPermission: (codes: string[]) => codes.some((c) => permissions.has(c)),
  }),
}))

let RemarkCell: typeof import('@/views/finished-stock/FinishedStockRemarkCell.vue').default

beforeEach(async () => {
  permissions.clear()
  RemarkCell = (await import('@/views/finished-stock/FinishedStockRemarkCell.vue')).default
})

function mountCell() {
  return mount(RemarkCell, {
    props: { remark: '已存备注', editing: false, saving: false },
  })
}

describe('FinishedStockRemarkCell 权限渲染（B1）', () => {
  it('有 stockin_manage 时可编辑（渲染按钮）', () => {
    permissions.add('stockin_manage')
    const w = mountCell()
    expect(w.find('.fr-view').exists()).toBe(true)
    expect(w.find('.fr-readonly').exists()).toBe(false)
  })

  it('只有只读导航码时渲染只读文本，不给出可点入口', () => {
    permissions.add('stock_view')
    permissions.add('finished_stock_view')
    const w = mountCell()
    expect(w.find('.fr-readonly').exists()).toBe(true)
    expect(w.find('.fr-view').exists()).toBe(false)
    expect(w.text()).toContain('已存备注')
  })

  it('有独立备注写权限码时可编辑', () => {
    permissions.add('finished_stock_remark_manage')
    const w = mountCell()
    expect(w.find('.fr-view').exists()).toBe(true)
  })

  it('完全无权限时也只读（fail-closed）', () => {
    const w = mountCell()
    expect(w.find('.fr-readonly').exists()).toBe(true)
  })
})
