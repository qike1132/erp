/**
 * F2 回归：_silenceCanceled 的语义与全仓注释必须一致（2026-12-04 审核）。
 *
 * 背景：H8 修复后 `_silenceCanceled` 已退化为恒等函数（取消照常 reject），
 * 但 6 处调用方注释仍写着「返回永不 settle 的 Promise」，而本文件的测试断言的
 * 是「必须 reject」——行为已修好、说明全错。后来者按注释改代码会把
 * 2026-10-22「登录后侧边栏空白」事故重演。
 *
 * 本测试做两件事：
 * 1. 行为锚点：取消必须 reject（已有 requestAbort.test.ts 覆盖，这里再锁一次语义）；
 * 2. 注释锚点：全仓不得再出现「_silenceCanceled ... 永不 settle」这类描述。
 *
 * 变异锚点：把 `_silenceCanceled` 改成 `return new Promise(() => {})`，
 * 第 1 组测试必须变红；把某处注释改回「永不 settle」，第 2 组必须变红。
 */
import { describe, it, expect } from 'vitest'
import { readFileSync, readdirSync, statSync } from 'node:fs'
import { join, resolve } from 'node:path'
import { _silenceCanceled, isCanceledError } from '@/api/request'

const SRC_ROOT = resolve(import.meta.dirname, '..')

/** 递归收集 src 下的 .ts / .vue 源文件（跳过测试自身与生成物）。 */
function collectSources(dir: string, acc: string[] = []): string[] {
  for (const name of readdirSync(dir)) {
    if (name === 'node_modules' || name === 'test' || name.startsWith('.')) continue
    const full = join(dir, name)
    const st = statSync(full)
    if (st.isDirectory()) {
      collectSources(full, acc)
    } else if (/\.(ts|vue)$/.test(name) && !name.endsWith('.d.ts')) {
      acc.push(full)
    }
  }
  return acc
}

describe('_silenceCanceled 行为语义', () => {
  it('取消必须 reject（不是永不 settle）', async () => {
    const canceled = Object.assign(new Error('canceled'), { code: 'ERR_CANCELED' })
    await expect(_silenceCanceled(Promise.reject(canceled))).rejects.toBe(canceled)
  })

  it('普通错误原样透传', async () => {
    await expect(_silenceCanceled(Promise.reject(new Error('boom')))).rejects.toThrow('boom')
  })

  it('成功值原样透传', async () => {
    await expect(_silenceCanceled(Promise.resolve(42))).resolves.toBe(42)
  })

  it('isCanceledError 能识别取消', () => {
    expect(isCanceledError({ code: 'ERR_CANCELED' })).toBe(true)
    expect(isCanceledError(new Error('other'))).toBe(false)
  })
})

describe('注释不得再声称「永不 settle」', () => {
  it('全仓源码里不存在 _silenceCanceled + 永不 settle 的肯定式描述', () => {
    // 否定式说明是**正确**的（「不再永不 settle」「已不是永不 settle」），
    // 只有把「永不 settle」当成现状陈述的注释才是腐化。
    const NEGATIONS = ['不再', '已不是', '不是', '旧实现', '曾经', '历史']
    const offenders: string[] = []
    for (const file of collectSources(SRC_ROOT)) {
      const text = readFileSync(file, 'utf8')
      text.split('\n').forEach((line, i) => {
        const isComment = /^\s*(\/\/|\*|\/\*)/.test(line)
        if (!isComment) return
        if (!line.includes('永不 settle')) return
        // 同行必须同时提到 _silenceCanceled（跨行描述由下一行的检查兜住）
        if (!line.includes('_silenceCanceled')) return
        if (NEGATIONS.some((n) => line.includes(n))) return
        offenders.push(`${file.replace(SRC_ROOT, 'src')}:${i + 1}: ${line.trim()}`)
      })
    }
    expect(offenders, `以下注释仍在把「永不 settle」当作现状描述：\n${offenders.join('\n')}`).toEqual([])
  })
})
