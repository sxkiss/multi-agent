/**
 * P1-5：Markdown 代码块语法高亮 + 复制按钮
 *
 * 设计要点：
 * - 封装 marked 的 renderer.code：按 language 走 hljs.highlight（auto detection 兜底
 *   highlightAuto），输出统一结构：
 *     <div class="code-block">
 *       <div class="code-header"><span class="code-lang">语言</span>
 *         <button class="code-copy" data-code="...">复制</button></div>
 *       <pre><code class="hljs language-xx">...</code></pre>
 *     </div>
 * - 复制按钮不带任何内联事件（XSS 面），点击行为由 App.vue mounted 时挂载的
 *   document 级事件委托统一处理（见 registerCodeCopyHandler）。
 * - data-code 存原始代码文本；sanitize 白名单需放行 button/span/div 的
 *   class 与 data-code 属性（不允许 on* / href / src）。
 * - 必须过 sanitizeHtml；标记文案「复制」「已复制」在 sanitize 时以
 *   <span class="code-copy-text"> 保留（button 文本由委托 handler 动态改写，
 *   但 SSR/首帧 markup 里也直接带上默认文案）。
 */
import hljs from 'highlight.js/lib/core'
import javascript from 'highlight.js/lib/languages/javascript'
import typescript from 'highlight.js/lib/languages/typescript'
import python from 'highlight.js/lib/languages/python'
import bash from 'highlight.js/lib/languages/bash'
import json from 'highlight.js/lib/languages/json'
import xml from 'highlight.js/lib/languages/xml'
import css from 'highlight.js/lib/languages/css'
import sql from 'highlight.js/lib/languages/sql'
import java from 'highlight.js/lib/languages/java'
import go from 'highlight.js/lib/languages/go'
import rust from 'highlight.js/lib/languages/rust'
import yaml from 'highlight.js/lib/languages/yaml'
import markdown from 'highlight.js/lib/languages/markdown'
import shell from 'highlight.js/lib/languages/shell'
import diff from 'highlight.js/lib/languages/diff'
import ini from 'highlight.js/lib/languages/ini'
import dockerfile from 'highlight.js/lib/languages/dockerfile'
import makefile from 'highlight.js/lib/languages/makefile'
import c from 'highlight.js/lib/languages/c'
import cpp from 'highlight.js/lib/languages/cpp'
import csharp from 'highlight.js/lib/languages/csharp'
import php from 'highlight.js/lib/languages/php'
import ruby from 'highlight.js/lib/languages/ruby'

// 按需注册（core 入口不自带语言，控制 bundle 体积）
const LANGS = {
  javascript, typescript, python, bash, json, xml, css, sql, java, go, rust,
  yaml, markdown, shell, diff, ini, dockerfile, makefile, c, cpp, csharp, php, ruby
}
for (const [name, def] of Object.entries(LANGS)) hljs.registerLanguage(name, def)

// 常见别名归一化（marked 传进来的 language 是围栏标记原文）
const ALIASES = {
  js: 'javascript', ts: 'typescript', py: 'python', sh: 'bash', zsh: 'bash',
  html: 'xml', vue: 'xml', yml: 'yaml', md: 'markdown', 'c++': 'cpp',
  'c#': 'csharp', cs: 'csharp', rb: 'ruby', golang: 'go', rs: 'rust',
  dockerfile: 'dockerfile', 'docker-compose': 'yaml', text: '', plaintext: '', txt: ''
}

function escapeHtml(s) {
  return String(s)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;')
}

/**
 * 生成带 header（语言标签 + 复制按钮）的代码块 HTML
 * @param {string} code 原始代码文本
 * @param {string} language 围栏语言标识（可为空）
 * @returns {string} HTML 字符串（调用方负责过 sanitizeHtml）
 */
export function renderCodeBlock(code, language) {
  const raw = String(code ?? '')
  let lang = String(language || '').trim().toLowerCase()
  if (lang in ALIASES) lang = ALIASES[lang]

  let highlighted = ''
  let shownLang = lang
  if (lang && hljs.getLanguage(lang)) {
    try {
      highlighted = hljs.highlight(raw, { language: lang, ignoreIllegals: true }).value
    } catch { highlighted = '' }
  }
  if (!highlighted) {
    // 无语言标识或未注册语言：auto detection 兜底
    try {
      const auto = hljs.highlightAuto(raw)
      highlighted = auto.value
      if (!lang && auto.language) shownLang = auto.language
    } catch { highlighted = '' }
  }
  if (!highlighted) highlighted = escapeHtml(raw)

  const label = shownLang || 'text'
  // data-code 存原始代码；属性值 HTML 转义，sanitize 后仍保持语义
  const dataCode = escapeHtml(raw)
  return (
    `<div class="code-block">` +
    `<div class="code-header">` +
    `<span class="code-lang">${escapeHtml(label)}</span>` +
    `<button type="button" class="code-copy" data-code="${dataCode}">复制</button>` +
    `</div>` +
    `<pre><code class="hljs${lang ? ' language-' + escapeHtml(lang) : ''}">${highlighted}</code></pre>` +
    `</div>`
  )
}

/**
 * 配置 marked 使用高亮 renderer（幂等；在 main.js 里调用一次，
 * 所有走 window.marked.parse 的组件自动生效）。
 * @param {object} marked marked 实例
 */
export function configureMarked(marked) {
  if (!marked || marked.__codeHighlightConfigured) return
  marked.__codeHighlightConfigured = true
  marked.use({
    renderer: {
      code(code, infostring) {
        // marked v5+ 签名可能是 (code, infostring) 或 ({ text, lang })
        const text = typeof code === 'string' ? code : (code && (code.text ?? code.raw ?? ''))
        const info = typeof code === 'string' ? infostring : (code && code.lang) || ''
        return renderCodeBlock(text, info)
      }
    }
  })
}

/**
 * document 级事件委托：处理 .code-copy 点击复制。
 * 在 App.vue mounted 时挂载一次；重复调用安全（幂等）。
 */
export function registerCodeCopyHandler() {
  if (typeof document === 'undefined') return
  if (document.__codeCopyHandlerRegistered) return
  document.__codeCopyHandlerRegistered = true
  document.addEventListener('click', (e) => {
    const btn = e.target && e.target.closest ? e.target.closest('.code-copy') : null
    if (!btn) return
    const code = btn.getAttribute('data-code') || ''
    const label = btn.querySelector('.code-copy-text')
    const fallbackCopy = () => {
      try {
        const ta = document.createElement('textarea')
        ta.value = code
        ta.style.position = 'fixed'
        ta.style.opacity = '0'
        document.body.appendChild(ta)
        ta.select()
        document.execCommand('copy')
        document.body.removeChild(ta)
      } catch { /* 忽略 */ }
      flashCopied(btn, label)
    }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(code).then(() => flashCopied(btn, label)).catch(fallbackCopy)
    } else {
      fallbackCopy()
    }
  })
}

/** 按钮文字临时变「已复制」1.5 秒后还原 */
function flashCopied(btn, labelEl) {
  const original = '复制'
  const setText = (t) => {
    if (labelEl) labelEl.textContent = t
    else btn.textContent = t
  }
  setText('已复制')
  btn.classList.add('copied')
  setTimeout(() => {
    setText(original)
    btn.classList.remove('copied')
  }, 1500)
}

export default { renderCodeBlock, registerCodeCopyHandler }
