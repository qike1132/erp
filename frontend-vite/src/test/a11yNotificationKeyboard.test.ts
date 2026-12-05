/**
 * F3 回归：通知列表项的键盘可达性（2026-12-04 审核）。
 *
 * 背景：内容主区原为裸 `<div @click>`，键盘用户 Tab 不到、Enter 无效，
 * 读屏也不报它是可操作元素。现补 role="button" + tabindex="0" +
 * Enter/Space 键处理。
 *
 * 这是**行为测试**（挂载组件、派发真实键盘事件），不是读源码正则 ——
 * 后者在改个类名时就会假红，而逻辑写错时仍可能绿。
 *
 * 变异锚点：删掉 @keydown.enter 绑定，第 1 个用例必须变红。
 */
import { describe, it, expect } from 'vitest'
import { mount } from '@vue/test-utils'
import NotificationListItem from '@/views/notifications/components/NotificationListItem.vue'

function makeItem(over: Record<string, unknown> = {}) {
  return {
    id: 1,
    title: '订单已备货',
    content: '纯文本内容',
    is_read: false,
    created_at: '2026-12-04T10:00:00Z',
    _parsed: null,
    ...over,
  } as never
}

function mountItem(item = makeItem()) {
  return mount(NotificationListItem, {
    props: { item, selectedIds: new Set<number>() },
    global: {
      stubs: {
        // 图标组件与真实 DOM 语义无关，避免引入 fontawesome 全局注册
        FontAwesomeIcon: true,
      },
    },
  })
}

describe('NotificationListItem 键盘可达性（F3）', () => {
  it('内容区暴露 button 角色与 tabindex，可用 Tab 聚焦', () => {
    const wrapper = mountItem()
    const body = wrapper.find('.nc-item-body')

    expect(body.exists()).toBe(true)
    expect(body.attributes('role')).toBe('button')
    expect(body.attributes('tabindex')).toBe('0')
    // 可访问名必须是「这条通知」的语义，而不是空
    expect(body.attributes('aria-label')).toContain('订单已备货')
  })

  it('Enter 键触发 clickItem（与鼠标点击等价）', async () => {
    const wrapper = mountItem()
    const body = wrapper.find('.nc-item-body')

    await body.trigger('keydown', { key: 'Enter' })

    const emitted = wrapper.emitted('clickItem')
    expect(emitted, 'Enter 未触发 clickItem —— 键盘用户无法打开通知').toBeTruthy()
    expect(emitted![0]).toHaveLength(1)
  })

  it('Space 键同样触发 clickItem', async () => {
    const wrapper = mountItem()
    const body = wrapper.find('.nc-item-body')

    await body.trigger('keydown', { key: ' ' })

    expect(wrapper.emitted('clickItem')).toBeTruthy()
  })

  it('鼠标点击仍触发（不能因为加键盘支持而破坏原行为）', async () => {
    const wrapper = mountItem()
    await wrapper.find('.nc-item-body').trigger('click')
    expect(wrapper.emitted('clickItem')).toBeTruthy()
  })
})
