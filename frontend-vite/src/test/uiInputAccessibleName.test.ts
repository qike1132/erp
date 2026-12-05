/**
 * F4 回归：UiInput / UiSelect 不得再用 placeholder 当可访问名（2026-12-04 审核）。
 *
 * 背景：`UiInput.vue` 原来是 `:aria-label="label || placeholder"`——
 * 输入后 placeholder 消失，读屏就只剩空名；而实际调用点的 placeholder 常常是
 * **示例值**（「例如：小熊毛绒玩具」）而不是字段名，读屏念出来是错的。
 *
 * 修复口径：`label` 是唯一可访问名来源；不给 label 就是「没有名字」，不再假装有。
 * 代价是每个调用点都必须显式给 label —— 本测试守住这条契约，防止回退。
 *
 * 为什么是源码契约检查而不是挂载断言：
 * 这是**跨全部调用点**的用法约束（谁忘了传 label），挂载只能覆盖有测试的那几个组件；
 * 本仓尚未引入 eslint-plugin-vuejs-accessibility，先用这条守卫占位。
 * 一旦接入该 ESLint 插件，应删除本文件并改用 `vuejs-accessibility/*` 规则。
 *
 * 变异锚点：把 UiInput 改回 `label || placeholder`，第 1 组测试必须变红；
 * 把任一调用点的 label 删掉，第 2 组必须变红。
 */
import { describe, it, expect } from 'vitest'
import { readFileSync, readdirSync, statSync } from 'node:fs'
import { join, resolve, relative } from 'node:path'

const SRC_ROOT = resolve(import.meta.dirname, '..')

function collectVue(dir: string, acc: string[] = []): string[] {
  for (const name of readdirSync(dir)) {
    if (name === 'node_modules' || name.startsWith('.')) continue
    const full = join(dir, name)
    if (statSync(full).isDirectory()) collectVue(full, acc)
    else if (name.endsWith('.vue')) acc.push(full)
  }
  return acc
}

/** 取出 `<UiInput ... />` / `<UiSelect ... />` 标签的完整文本（容忍属性值里的 `>`）。 */
function extractTags(source: string): { tag: string; line: number }[] {
  const out: { tag: string; line: number }[] = []
  const re = /<Ui(?:Input|Select)\b/g
  let m: RegExpExecArray | null
  while ((m = re.exec(source)) !== null) {
    // 从标签起点向后扫描，按 `/>` 或 `>` 收尾（跳过引号内的内容）
    let i = m.index + m[0].length
    let quote: string | null = null
    while (i < source.length) {
      const ch = source[i]
      if (quote) {
        if (ch === quote) quote = null
      } else if (ch === '"' || ch === "'") {
        quote = ch
      } else if (ch === '>') {
        break
      }
      i++
    }
    const line = source.slice(0, m.index).split('\n').length
    out.push({ tag: source.slice(m.index, i + 1), line })
  }
  return out
}

describe('UiInput / UiSelect 组件本身', () => {
  it('aria-label 只认 label，不再回退 placeholder', () => {
    const uiInput = readFileSync(join(SRC_ROOT, 'components/ui/UiInput.vue'), 'utf8')
    expect(uiInput).not.toMatch(/aria-label="label \|\| placeholder"/)
    expect(uiInput).toMatch(/:aria-label="label"/)

    const uiSelect = readFileSync(join(SRC_ROOT, 'components/ui/UiSelect.vue'), 'utf8')
    expect(uiSelect).not.toMatch(/aria-label="label \|\| placeholder"/)
    expect(uiSelect).toMatch(/:aria-label="label"/)
  })
})

describe('所有调用点都给了可访问名', () => {
  it('不存在既没有 label 也没有 aria-label 的 UiInput / UiSelect', () => {
    const offenders: string[] = []
    for (const file of collectVue(SRC_ROOT)) {
      if (file.includes(`${join('src', 'test')}`)) continue
      const source = readFileSync(file, 'utf8')
      for (const { tag, line } of extractTags(source)) {
        const hasLabel = /\blabel[=\s]|:label=/.test(tag)
        const hasAria = /aria-label/.test(tag)
        if (!hasLabel && !hasAria) {
          offenders.push(`${relative(SRC_ROOT, file)}:${line}: ${tag.replace(/\s+/g, ' ').slice(0, 90)}`)
        }
      }
    }
    expect(offenders, `以下调用点缺可访问名（label / aria-label）：\n${offenders.join('\n')}`).toEqual([])
  })
})
