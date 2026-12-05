/**
 * F6 回归：patternRoom 必须是「模块级单例」而不是伪响应式 Pinia store（2026-12-04 审核）。
 *
 * 背景：该 store 的全部缓存都是普通变量（`groupedCache` / `patternMakersCache`），
 * 返回对象只有函数 —— 没有任何响应式状态。用 `defineStore` 承载带来两个实际危害：
 *
 * 1. 看着像响应式：调用方以为写缓存会触发视图更新，实际不会；
 * 2. 与 `stores/auth.ts` 形成循环依赖：auth 顶层静态 import 它取 `clear()`，
 *    它又在 `prefetch()` 里 `await import('@/stores/auth')` 拿权限——靠动态 import
 *    掩盖，谁改成静态 import 就在模块初始化期炸。
 *
 * 本测试锁三件事：
 * 1. 不 import pinia（不再有 `defineStore`）；
 * 2. `usePatternRoomStore()` 多次调用返回**同一个**实例（单例语义）；
 * 3. 对外 API 面保持（3 个 composable + 登出清理依赖这 8 个成员）。
 *
 * 变异锚点：把 `usePatternRoomStore` 改回每次 `createPatternRoomStore()`，
 * 第 2 组必须变红。
 */
import { describe, it, expect, vi } from 'vitest'
import { readFileSync } from 'node:fs'
import { join, resolve } from 'node:path'

const SRC = resolve(import.meta.dirname, '..')
const STORE_PATH = join(SRC, 'stores/patternRoom.ts')

vi.mock('@/api/patternRoom', () => ({
  patternRoomApi: { getGroupedList: vi.fn() },
}))
vi.mock('@/api/patternMaker', () => ({
  patternMakerApi: { list: vi.fn() },
}))
vi.mock('@/stores/auth', () => ({
  useAuthStore: () => ({ hasAnyPermission: () => false, hasPermission: () => false }),
}))

import { usePatternRoomStore } from '@/stores/patternRoom'

describe('patternRoom store 的形态', () => {
  it('源码不再依赖 pinia（无 defineStore）', () => {
    const source = readFileSync(STORE_PATH, 'utf8')
    const code = source
      .split('\n')
      .filter((line) => !line.trim().startsWith('*') && !line.trim().startsWith('//'))
      .join('\n')
    expect(code).not.toMatch(/from 'pinia'/)
    expect(code).not.toMatch(/\bdefineStore\(/)
  })

  it('usePatternRoomStore 返回同一个实例（单例）', () => {
    const a = usePatternRoomStore()
    const b = usePatternRoomStore()
    expect(a).toBe(b)
  })

  it('对外 API 面保持（8 个成员齐全）', () => {
    const store = usePatternRoomStore() as unknown as Record<string, unknown>
    for (const key of [
      'getGroupedSnapshot', 'fetchGrouped', 'invalidateGrouped',
      'getMakersSnapshot', 'fetchMakers', 'invalidateMakers',
      'prefetch', 'clear',
    ]) {
      expect(typeof store[key], `缺少 ${key}`).toBe('function')
    }
  })

  it('clear() 可重复调用且不清掉实例本身', () => {
    const store = usePatternRoomStore()
    store.clear()
    store.clear()
    expect(usePatternRoomStore()).toBe(store)
  })
})
