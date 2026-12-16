/**
 * 明细编辑 / 删除确认弹窗（2026-12-07，效果图确认后）。
 *
 * 交互契约（与 docs/ui-mockups/purchase-plan-detail-edit.html 一致）：
 *  - 编辑：日期限主单月份内、数量不低于已出货量；保存成功关弹窗并抛 saved；
 *          失败（400/409/网络）**不关弹窗、草稿保留**，错误显示在顶部
 *  - 删除：必须手输「删除」才可点确认；成功抛 deleted
 *  - 取消：抛 update:open(false)，不发任何请求
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import PlanDetailEditDialog from '@/views/purchase-plan/components/PlanDetailEditDialog.vue'
import PlanDetailDeleteDialog from '@/views/purchase-plan/components/PlanDetailDeleteDialog.vue'
import { planApi } from '@/api'

vi.mock('@/api', () => ({
  planApi: { updateDetail: vi.fn(), deleteDetail: vi.fn() },
}))

const ROW = {
  product: '产品A', qty: 100, status: 'partial',
  detail_id: 11, plan_date: '2026-12-08', produced_qty: 100, shipped_qty: 40,
  remark: '来源订单:PO-001；加急',
}

function mountEdit(over: Record<string, unknown> = {}) {
  return mount(PlanDetailEditDialog, {
    props: { open: true, row: ROW, planMonth: '2026-12', customer: '客户甲', ...over },
    global: { stubs: { UiDialog: { template: '<div><slot name="title" /><slot /><slot name="footer" /></div>' } } },
  })
}

function mountDelete(over: Record<string, unknown> = {}) {
  return mount(PlanDetailDeleteDialog, {
    props: { open: true, row: ROW, customer: '客户甲', ...over },
    global: { stubs: { UiDialog: { template: '<div><slot name="title" /><slot /><slot name="footer" /></div>' } } },
  })
}

beforeEach(() => { vi.clearAllMocks() })

describe('编辑弹窗', () => {
  it('预填当前日期与数量', () => {
    const w = mountEdit()
    expect((w.find('[data-test=date]').element as HTMLInputElement).value).toBe('2026-12-08')
    expect((w.find('[data-test=qty]').element as HTMLInputElement).value).toBe('100')
  })

  it('预填当前备注（H-01：不清空既有备注）', () => {
    const w = mountEdit()
    expect((w.find('[data-test=remark]').element as HTMLTextAreaElement).value)
      .toBe('来源订单:PO-001；加急')
  })

  it('只改数量保存：payload 必须带原备注，不得以空串覆盖', async () => {
    vi.mocked(planApi.updateDetail).mockResolvedValue({} as never)
    const w = mountEdit()
    await w.find('[data-test=qty]').setValue('200')
    await w.find('[data-test=save]').trigger('click')
    await flushPromises()

    expect(planApi.updateDetail).toHaveBeenCalledWith(11, expect.objectContaining({
      quantity: 200,
      remark: '来源订单:PO-001；加急',
    }))
  })

  it('行数据缺 remark 字段且用户未改备注：payload 不带 remark（避免清空存量备注）', async () => {
    vi.mocked(planApi.updateDetail).mockResolvedValue({} as never)
    const w = mountEdit({ row: { ...ROW, remark: undefined } })
    await w.find('[data-test=qty]').setValue('200')
    await w.find('[data-test=save]').trigger('click')
    await flushPromises()

    const call = vi.mocked(planApi.updateDetail).mock.calls[0]
    expect(call).toBeDefined()
    const payload = call![1] as Record<string, unknown>
    expect(payload).not.toHaveProperty('remark')
  })

  it('用户主动修改备注：payload 带新备注', async () => {
    vi.mocked(planApi.updateDetail).mockResolvedValue({} as never)
    const w = mountEdit()
    await w.find('[data-test=remark]').setValue('新备注')
    await w.find('[data-test=save]').trigger('click')
    await flushPromises()

    expect(planApi.updateDetail).toHaveBeenCalledWith(11, expect.objectContaining({
      remark: '新备注',
    }))
  })

  it('日期输入框限制在主单月份内', () => {
    const w = mountEdit()
    const el = w.find('[data-test=date]').element as HTMLInputElement
    expect(el.min).toBe('2026-12-01')
    expect(el.max).toBe('2026-12-31')
  })

  it('数量低于已出货量 → 显示红字且保存被拦，不发请求', async () => {
    const w = mountEdit()
    await w.find('[data-test=qty]').setValue('20')
    await w.find('[data-test=save]').trigger('click')
    await flushPromises()

    expect(w.find('[data-test=qty-err]').exists()).toBe(true)
    expect(planApi.updateDetail).not.toHaveBeenCalled()
  })

  it('跨月日期 → 显示红字且不发请求', async () => {
    const w = mountEdit()
    await w.find('[data-test=date]').setValue('2026-11-30')
    await w.find('[data-test=save]').trigger('click')
    await flushPromises()

    expect(w.find('[data-test=date-err]').exists()).toBe(true)
    expect(planApi.updateDetail).not.toHaveBeenCalled()
  })

  it('合法输入 → 调 updateDetail 并抛 saved', async () => {
    vi.mocked(planApi.updateDetail).mockResolvedValue({} as never)
    const w = mountEdit()
    await w.find('[data-test=qty]').setValue('200')
    await w.find('[data-test=save]').trigger('click')
    await flushPromises()

    expect(planApi.updateDetail).toHaveBeenCalledWith(11, expect.objectContaining({ quantity: 200 }))
    expect(w.emitted('saved')).toBeTruthy()
  })

  it('后端 409 → 错误可见、弹窗不自动保存成功', async () => {
    vi.mocked(planApi.updateDetail).mockRejectedValue(
      Object.assign(new Error('该行已出货 100 件，已出清'), { status: 409 }),
    )
    const w = mountEdit()
    await w.find('[data-test=qty]').setValue('200')
    await w.find('[data-test=save]').trigger('click')
    await flushPromises()

    expect(w.emitted('saved')).toBeFalsy()
    expect(w.find('[data-test=err]').text()).toContain('已出清')
  })

  it('后端 400 → 草稿保留（输入值不丢）', async () => {
    vi.mocked(planApi.updateDetail).mockRejectedValue(
      Object.assign(new Error('数量不能低于已出货的 60 件'), { status: 400 }),
    )
    const w = mountEdit()
    await w.find('[data-test=qty]').setValue('200')
    await w.find('[data-test=save]').trigger('click')
    await flushPromises()

    expect((w.find('[data-test=qty]').element as HTMLInputElement).value).toBe('200')
    expect(w.find('[data-test=err]').exists()).toBe(true)
  })

  it('取消 → 抛 update:open(false)，不发请求', async () => {
    const w = mountEdit()
    await w.find('[data-test=cancel]').trigger('click')

    expect(w.emitted('update:open')![0]).toEqual([false])
    expect(planApi.updateDetail).not.toHaveBeenCalled()
  })

  it('保存中禁用按钮（防连点重复提交）', async () => {
    let resolve!: (v: unknown) => void
    vi.mocked(planApi.updateDetail).mockReturnValue(new Promise(r => { resolve = r }) as never)
    const w = mountEdit()
    await w.find('[data-test=qty]').setValue('200')
    await w.find('[data-test=save]').trigger('click')

    expect((w.find('[data-test=save]').element as HTMLButtonElement).disabled).toBe(true)
    resolve({})
    await flushPromises()
  })
})

describe('删除确认弹窗', () => {
  it('初始确认按钮禁用', () => {
    const w = mountDelete()
    expect((w.find('[data-test=confirm]').element as HTMLButtonElement).disabled).toBe(true)
  })

  it('输入非「删除」→ 仍禁用', async () => {
    const w = mountDelete()
    await w.find('[data-test=input]').setValue('删')

    expect((w.find('[data-test=confirm]').element as HTMLButtonElement).disabled).toBe(true)
  })

  it('输入「删除」→ 可点', async () => {
    const w = mountDelete()
    await w.find('[data-test=input]').setValue('删除')

    expect((w.find('[data-test=confirm]').element as HTMLButtonElement).disabled).toBe(false)
  })

  it('确认 → 调 deleteDetail 并抛 deleted', async () => {
    vi.mocked(planApi.deleteDetail).mockResolvedValue({} as never)
    const w = mountDelete()
    await w.find('[data-test=input]').setValue('删除')
    await w.find('[data-test=confirm]').trigger('click')
    await flushPromises()

    expect(planApi.deleteDetail).toHaveBeenCalledWith(11)
    expect(w.emitted('deleted')).toBeTruthy()
  })

  it('部分出货时明示出货会改分配', () => {
    const w = mountDelete()
    expect(w.text()).toContain('改分配')
  })

  it('未出货时不提改分配（避免无谓警告）', () => {
    const w = mountDelete({ row: { ...ROW, shipped_qty: 0 } })
    expect(w.text()).not.toContain('改分配')
  })

  it('后端 409 → 不抛 deleted，错误可见', async () => {
    vi.mocked(planApi.deleteDetail).mockRejectedValue(
      Object.assign(new Error('该行已出货 100 件，已出清'), { status: 409 }),
    )
    const w = mountDelete()
    await w.find('[data-test=input]').setValue('删除')
    await w.find('[data-test=confirm]').trigger('click')
    await flushPromises()

    expect(w.emitted('deleted')).toBeFalsy()
    expect(w.find('[data-test=err]').text()).toContain('已出清')
  })

  it('取消 → 抛 update:open(false)，不发请求', async () => {
    const w = mountDelete()
    await w.find('[data-test=cancel]').trigger('click')

    expect(w.emitted('update:open')![0]).toEqual([false])
    expect(planApi.deleteDetail).not.toHaveBeenCalled()
  })
})
