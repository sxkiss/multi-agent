/** 单元测试：覆盖主要路径与边界 */
// @vitest-environment jsdom
import { describe, it, expect, vi } from 'vitest'
import { getTimeAgo } from '../src/utils/time.js'
import { buildExportFilename } from '../src/utils/export.js'
import { copyTextToClipboard } from '../src/utils/clipboard.js'

describe('getTimeAgo', () => {
  it('空值返回空字符串', () => {
    expect(getTimeAgo('')).toBe('')
    expect(getTimeAgo(null)).toBe('')
  })

  it('60 秒内返回「刚刚」', () => {
    const now = new Date()
    expect(getTimeAgo(now.toISOString())).toBe('刚刚')
  })

  it('1 小时内返回「N分钟前」', () => {
    const t = new Date(Date.now() - 5 * 60 * 1000).toISOString()
    expect(getTimeAgo(t)).toBe('5分钟前')
  })

  it('1 天内返回「N小时前」', () => {
    const t = new Date(Date.now() - 3 * 3600 * 1000).toISOString()
    expect(getTimeAgo(t)).toBe('3小时前')
  })

  it('一周内返回「N天前」，更早返回「M月D日」', () => {
    const t2 = new Date(Date.now() - 2 * 86400 * 1000).toISOString()
    expect(getTimeAgo(t2)).toBe('2天前')
    const t8 = new Date(Date.now() - 8 * 86400 * 1000)
    expect(getTimeAgo(t8.toISOString())).toBe(`${t8.getMonth() + 1}月${t8.getDate()}日`)
  })
})

describe('buildExportFilename', () => {
  it('非法字符替换为下划线', () => {
    expect(buildExportFilename('abc/def ghi')).toBe('abc_def_ghi')
  })

  it('合法字符保持原样', () => {
    expect(buildExportFilename('sess-01_abc.9')).toBe('sess-01_abc.9')
  })

  it('超长截断到 60 字符', () => {
    const out = buildExportFilename('y'.repeat(100))
    expect(out).toHaveLength(60)
  })
})

describe('copyTextToClipboard', () => {
  it('优先走 navigator.clipboard.writeText', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    const orig = navigator.clipboard
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true })
    await copyTextToClipboard('hello')
    expect(writeText).toHaveBeenCalledWith('hello')
    Object.defineProperty(navigator, 'clipboard', { value: orig, configurable: true })
  })

  it('clipboard API 写入失败时向上抛出错误', async () => {
    Object.defineProperty(navigator, 'clipboard', {
      value: { writeText: vi.fn().mockRejectedValue(new Error('denied')) },
      configurable: true,
    })
    await expect(copyTextToClipboard('x')).rejects.toThrow('denied')
    // 还原为 undefined 形态避免污染后续用例
    Object.defineProperty(navigator, 'clipboard', { value: undefined, configurable: true })
  })
})
