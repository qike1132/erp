/**
 * dev server 绑定守卫（2026-12-02 审计 infra H-01）。
 *
 * package.json 的 `--host 0.0.0.0` 会覆盖 vite.config.ts 的 M10 回环默认，
 * 把 dev server 与 /api 代理暴露给局域网（本机即生产主机）。
 * 本测试锁住「只由 vite.config.ts 决定 host」这一契约。
 */
import { describe, it, expect } from 'vitest'
import { readFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '../..')

describe('dev server binding', () => {
  it('npm run dev 不再硬编码 --host 0.0.0.0，保留 5173 默认端口', () => {
    const pkg = JSON.parse(readFileSync(resolve(ROOT, 'package.json'), 'utf8')) as {
      scripts: Record<string, string>
    }
    const dev = pkg.scripts.dev

    expect(dev).toContain('vite')
    expect(dev).toContain('--port 5173')
    expect(dev).not.toContain('--host')
    expect(dev).not.toContain('0.0.0.0')
  })

  it('vite.config.ts 默认回环 + Host 白名单，不能是 allowedHosts: true', () => {
    const vite = readFileSync(resolve(ROOT, 'vite.config.ts'), 'utf8')

    expect(vite).toMatch(/VITE_DEV_HOST\s*\|\|\s*'127\.0\.0\.1'/)
    expect(vite).toMatch(/allowedHosts:\s*devAllowedHosts/)
    expect(vite).not.toMatch(/^\s*allowedHosts:\s*true\s*[,}]/m)
  })
})
