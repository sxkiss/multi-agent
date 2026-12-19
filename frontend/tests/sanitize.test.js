// @vitest-environment jsdom
/**
 * 统一 sanitizer（P0-2）单元测试
 * 覆盖：XSS 用例（script / onerror / javascript: href / svg onload / iframe）
 *       功能用例（合法 markdown 产物保留、图片 URL 改写为 /api/files/raw）
 *
 * 注：sanitizeHtml 依赖 DOMParser/document/Node/localStorage，需 jsdom 环境。
 */
import { describe, it, expect, beforeEach } from 'vitest'
import { sanitizeHtml } from '../src/utils/sanitize.js'

describe('sanitizeHtml - XSS 防护', () => {
  beforeEach(() => {
    window.localStorage.clear()
  })

  it('剔除 <script> 标签（含内容整体移除）', () => {
    const out = sanitizeHtml('<p>hello</p><script>alert(1)</script>')
    expect(out).not.toContain('script')
    expect(out).not.toContain('alert')
    expect(out).toContain('hello')
  })

  it('剔除 onerror 等事件属性', () => {
    const out = sanitizeHtml('<img src="/a.png" onerror="alert(1)">')
    expect(out).not.toContain('onerror')
    expect(out).not.toContain('alert')
  })

  it('剔除 onclick 等事件属性', () => {
    const out = sanitizeHtml('<div onclick="steal()" class="ok">text</div>')
    expect(out).not.toContain('onclick')
    expect(out).toContain('class="ok"')
  })

  it('拒绝 javascript: href', () => {
    const out = sanitizeHtml('<a href="javascript:alert(1)">click</a>')
    expect(out).not.toContain('javascript:')
    expect(out).toContain('click')
  })

  it('拒绝大小写混淆与编码混淆的 javascript: href', () => {
    const out1 = sanitizeHtml('<a href="JaVaScRiPt:alert(1)">x</a>')
    const out2 = sanitizeHtml('<a href="java\tscript:alert(1)">x</a>')
    expect(out1).not.toContain('alert')
    expect(out2).not.toContain('alert')
  })

  it('剔除 <svg onload> 整体（svg 不在白名单）', () => {
    const out = sanitizeHtml('<svg onload="alert(1)"><circle r="1"></circle></svg>')
    expect(out).not.toContain('svg')
    expect(out).not.toContain('onload')
    expect(out).not.toContain('alert')
  })

  it('剔除 <iframe> 标签', () => {
    const out = sanitizeHtml('<iframe src="https://evil.com"></iframe><p>safe</p>')
    expect(out).not.toContain('iframe')
    expect(out).not.toContain('evil.com')
    expect(out).toContain('safe')
  })

  it('剔除 <style>/<form>/<object> 等非白名单标签', () => {
    const out = sanitizeHtml('<style>body{}</style><form action="/x"></form><object data="/y"></object><p>keep</p>')
    expect(out).not.toContain('style')
    expect(out).not.toContain('form')
    expect(out).not.toContain('object')
    expect(out).toContain('keep')
  })

  it('拒绝协议相对 URL（//evil.com）', () => {
    const out = sanitizeHtml('<img src="//evil.com/x.png"><a href="//evil.com">l</a>')
    expect(out).not.toContain('//evil.com')
  })

  it('拒绝 data:image/svg+xml（可内嵌脚本）', () => {
    const out = sanitizeHtml('<img src="data:image/svg+xml;base64,PHN2Zz4=">')
    expect(out).not.toContain('svg')
  })

  it('白名单外标签上的属性一律剔除（即使标签合法）', () => {
    const out = sanitizeHtml('<p data-x="1" title="t">p</p>')
    expect(out).not.toContain('data-x')
  })

  it('非字符串输入返回空串（不回传原始内容）', () => {
    expect(sanitizeHtml(null)).toBe('')
    expect(sanitizeHtml(undefined)).toBe('')
    expect(sanitizeHtml(123)).toBe('')
  })
})

describe('sanitizeHtml - 合法 markdown 产物保留', () => {
  it('保留标题/列表/加粗/代码等白名单结构', () => {
    const md = '<h1>T</h1><ul><li><strong>b</strong></li><li><em>i</em></li></ul><pre><code class="language-js">var a=1</code></pre>'
    const out = sanitizeHtml(md)
    expect(out).toContain('<h1>T</h1>')
    expect(out).toContain('<ul>')
    expect(out).toContain('<strong>b</strong>')
    expect(out).toContain('<em>i</em>')
    expect(out).toContain('<code class="language-js">')
  })

  it('保留表格结构', () => {
    const md = '<table><thead><tr><th>h</th></tr></thead><tbody><tr><td>c</td></tr></tbody></table>'
    const out = sanitizeHtml(md)
    expect(out).toContain('<table>')
    expect(out).toContain('<th>h</th>')
    expect(out).toContain('<td>c</td>')
  })

  it('保留安全的站内链接与锚点', () => {
    const out = sanitizeHtml('<a href="/home" title="首页" target="_blank">go</a><a href="#sec">anchor</a>')
    expect(out).toContain('href="/home"')
    expect(out).toContain('href="#sec"')
  })

  it('保留 http/https 外链 href（非图片）', () => {
    const out = sanitizeHtml('<a href="https://example.com">site</a>')
    expect(out).toContain('href="https://example.com"')
  })

  it('保留 mailto: 链接', () => {
    const out = sanitizeHtml('<a href="mailto:a@b.com">mail</a>')
    expect(out).toContain('mailto:a@b.com')
  })
})

describe('sanitizeHtml - 图片 URL 改写', () => {
  beforeEach(() => {
    window.localStorage.clear()
  })

  it('站内路径图片改写为 /api/files/raw?path=...', () => {
    const out = sanitizeHtml('<img src="/uploads/a.png" alt="图">')
    expect(out).toContain('/api/files/raw?path=')
    expect(out).toContain(encodeURIComponent('/uploads/a.png'))
    expect(out).toContain('alt="图"')
  })

  it('站内路径图片 URL 不携带 token（P0-3：鉴权走懒签名/后端兼容）', () => {
    window.localStorage.setItem('bt_agent_token', 'jwt-token-123')
    const out = sanitizeHtml('<img src="/uploads/a.png">')
    expect(out).toContain('/api/files/raw?path=')
    expect(out).not.toContain('token=')
  })

  it('默认拒绝外链 https 图片', () => {
    const out = sanitizeHtml('<img src="https://cdn.example.com/a.png">')
    expect(out).not.toContain('cdn.example.com')
    expect(out).not.toContain('<img')
  })

  it('显式 allowExternalImages 时放行 https 图片且仍拒绝危险协议', () => {
    const ok = sanitizeHtml('<img src="https://cdn.example.com/a.png">', { allowExternalImages: true })
    expect(ok).toContain('https://cdn.example.com/a.png')

    const bad = sanitizeHtml('<img src="javascript:alert(1)">', { allowExternalImages: true })
    expect(bad).not.toContain('javascript:')
  })

  it('保留 data:image/*（非 svg）图片', () => {
    const out = sanitizeHtml('<img src="data:image/png;base64,iVBOR">')
    expect(out).toContain('data:image/png;base64,iVBOR')
  })
})

// P1-5：代码块复制按钮白名单
describe('P1-5 code-block copy button whitelist', () => {
  const codeBlockHtml = '<div class="code-block"><div class="code-header"><span class="code-lang">python</span><button type="button" class="code-copy" data-code="print(1)">复制</button></div><pre><code class="hljs language-python">print(1)</code></pre></div>'

  it('复制按钮与 data-code 属性保留', () => {
    const out = sanitizeHtml(codeBlockHtml)
    expect(out).toContain('<button')
    expect(out).toContain('data-code="print(1)"')
    expect(out).toContain('class="code-copy"')
    expect(out).toContain('class="hljs language-python"')
  })

  it('button 上的 on* 属性被剥离', () => {
    const evil = codeBlockHtml.replace('<button type="button"', '<button type="button" onclick="alert(1)" onerror="alert(2)"')
    const out = sanitizeHtml(evil)
    expect(out).not.toContain('onclick')
    expect(out).not.toContain('onerror')
    expect(out).toContain('<button')
  })

  it('button 上的 href/src/javascript: 被剥离', () => {
    const evil = codeBlockHtml.replace('<button type="button"', '<button type="button" href="javascript:alert(1)" src="x"')
    const out = sanitizeHtml(evil)
    expect(out).not.toContain('javascript:')
    expect(out).not.toContain('src="x"')
  })

  it('button 之外标签上的 data-code 仍被剥离（未列入白名单）', () => {
    const evil = '<div data-code="evil" class="x">t</div>'
    const out = sanitizeHtml(evil)
    expect(out).not.toContain('data-code="evil"')
  })
})
