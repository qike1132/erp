/**
 * 移动端可交互元素的键盘可达性（2026-10-30 审计 A-M39）
 *
 * 2026-12-01：MListItem 随「我的」页一并删除；本守卫覆盖新版 /dashboard
 * 图标首页——通栏入口卡、头像按钮与账户操作表项全部采用原生
 * <button type="button"> 且具备无障碍标签，外接键盘与读屏用户可 Tab
 * 聚焦并按 Enter / Space 触发。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount } from '@vue/test-utils'

const mocks = vi.hoisted(() => ({
  pushMock: vi.fn(),
  replaceMock: vi.fn(),
  apiLogoutMock: vi.fn(),
  storeLogoutMock: vi.fn(),
}))

vi.mock('vue-router', () => ({
  useRouter: () => ({ push: mocks.pushMock, replace: mocks.replaceMock }),
}))

vi.mock('@/api', () => ({
  authApi: { logout: mocks.apiLogoutMock },
}))

vi.mock('@/stores/auth', () => ({
  useAuthStore: () => ({
    user: { username: 'tester', is_super: false },
    logout: mocks.storeLogoutMock,
    filteredNavSections: [{ items: [{ path: '/stock' }, { path: '/purchase-plan' }] }],
  }),
}))

import DashboardMobile from '@/mobile/views/dashboard/DashboardMobile.vue'

describe('DashboardMobile 键盘可达', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mocks.apiLogoutMock.mockResolvedValue(undefined)
  })

  it('通栏入口卡与头像按钮均为原生 button 且带 aria-label', () => {
    const wrapper = mount(DashboardMobile)

    const entry = wrapper.find('.m-hub-entry')
    expect(entry.exists()).toBe(true)
    expect(entry.element.tagName).toBe('BUTTON')
    expect(entry.attributes('type')).toBe('button')
    expect(entry.attributes('aria-label')).toBeTruthy()

    const avatar = wrapper.find('.m-hub-avatar-btn')
    expect(avatar.element.tagName).toBe('BUTTON')
    expect(avatar.attributes('type')).toBe('button')
    expect(avatar.attributes('aria-label')).toBeTruthy()
    expect(avatar.attributes('aria-haspopup')).toBe('dialog')
  })

  it('账户操作表项（退出登录/取消）均为原生 button 且文本可读', () => {
    const wrapper = mount(DashboardMobile)
    const items = wrapper.findAll('.m-sheet-item')
    expect(items.length).toBeGreaterThanOrEqual(2)

    for (const item of items) {
      expect(item.element.tagName).toBe('BUTTON')
      expect(item.attributes('type')).toBe('button')
      expect(item.text().length).toBeGreaterThan(0)
    }
  })
})
