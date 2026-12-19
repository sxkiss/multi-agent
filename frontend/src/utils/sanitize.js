/**
 * 统一 HTML 消毒（XSS 白名单过滤）
 *
 * 背景（P0-2 修复）：此前 MessageItem.vue 与 ChatMain.vue 各自维护一份 sanitizeHTML，
 * 行为不一致 —— ChatMain 版允许任意 https 图片直出且无 /api/files/raw 改写，
 * MessageItem 版有 makeSafeUrl 改写但仅组件内可见。两份实现漂移是 XSS 风险源。
 *
 * 本文件以 MessageItem 版白名单为唯一基准，两组件均 import 此处实现。
 *
 * 安全策略：
 * - 标签白名单：仅 Markdown 常见产物标签，其余（script/iframe/svg/style 等）整体剔除
 * - 属性白名单：仅白名单标签上的白名单属性，on* 事件属性天然被剔除
 * - URL 校验：拒绝协议相对 URL（//evil.com）与 javascript:/vbscript: 等危险协议
 * - 图片改写：站内相对/绝对路径图片自动改写为不带凭证的干净 URL
 *   /api/files/raw?path=...（P0-3：JWT 不再拼进 URL，避免泄漏进
 *   浏览器历史/服务器日志/Referer）；鉴权由 MessageItem 渲染后的
 *   「懒签名」机制（POST /api/files/sign 换短时效签名 URL）或后端
 *   ?token= 兼容路径兜底
 * - 外链图默认拒绝；仅在 opts.allowExternalImages 显式开启且协议为 http/https 时放行
 */

const ALLOWED_TAGS = [
  'p', 'br', 'strong', 'em', 'u', 's', 'code', 'pre', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6',
  'ul', 'ol', 'li', 'blockquote', 'a', 'img', 'table', 'thead', 'tbody', 'tr', 'th', 'td',
  'span', 'div', 'hr', 'button'
]

const ALLOWED_ATTRS = {
  a: ['href', 'title', 'target'],
  img: ['src', 'alt', 'title', 'width', 'height'],
  code: ['class'],
  pre: ['class'],
  span: ['class'],
  div: ['class'],
  // P1-5 代码块复制按钮：仅放行 type/class/data-code，绝不放行 on*/href/src
  button: ['type', 'class', 'data-code']
}

/**
 * 懒签名（P0-3）：对渲染后的站内图片 POST /api/files/sign 换短时效签名 URL。
 * img 无法带 Authorization 头，渲染时 src 是不带凭证的干净 URL；
 * mounted 后异步签名并替换 src，失败保持原样由后端兼容逻辑兜底。
 * @param {HTMLImageElement} img 图片元素
 * @param {Map<string,string>} [cache] path->signedUrl 缓存，避免重复请求
 */
export async function signImageUrl(img, cache = new Map()) {
  try {
    const src = img.getAttribute('src') || ''
    if (!src.startsWith('/api/files/raw?path=')) return
    const path = decodeURIComponent(src.split('path=')[1].split('&')[0])
    if (cache.has(path)) { img.src = cache.get(path); return }
    const token = (() => {
      try { return window.localStorage.getItem('bt_agent_token') || '' } catch (e) { return '' }
    })()
    const r = await fetch('/api/files/sign', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${token}` },
      body: JSON.stringify({ path })
    })
    const res = await r.json()
    const url = res?.data?.url
    if (url) { cache.set(path, url); img.src = url }
  } catch { /* 签名失败保持原 src，由后端 ?token= 兼容路径兜底 */ }
}

/** 从 localStorage 读取 JWT（img 标签无法带 Authorization 头，走 ?token= 查询参数） */
function getFileToken() {
  try {
    return window.localStorage.getItem('bt_agent_token') || ''
  } catch (e) {
    return ''
  }
}

/**
 * URL 安全化：返回空字符串表示拒绝该 URL（属性将被丢弃）
 * @param {string} raw 原始属性值
 * @param {boolean} isImg 是否为 img src
 * @param {object} opts { allowExternalImages: boolean }
 */
function makeSafeUrl(raw, isImg, opts) {
  const s = String(raw || '').trim()
  if (!s) return ''
  // 危险协议：javascript: / vbscript: / data:text/html 等 —— 白名单外协议一律拒绝
  if (/^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(s) && !/^(https?|mailto):/i.test(s)) {
    // 图片允许 base64 data:image/*，但 svg 可内嵌脚本，单独拒绝
    if (isImg && /^data:image\//i.test(s) && !/^data:image\/svg/i.test(s)) return s
    return ''
  }
  // 协议相对 URL（//evil.com）：浏览器会按当前协议解析，等同外链，一律拒绝
  if (s.startsWith('//')) return ''
  if (/^https?:\/\//i.test(s)) {
    // 外链图：默认拒绝，显式开启 opts.allowExternalImages 且非危险协议时放行
    if (isImg && !opts.allowExternalImages) return ''
    return s
  }
  if (/^mailto:/i.test(s)) return s
  if (s.startsWith('#')) return s
  // 图片：站内文件路径（相对/绝对）→ 经 /api/files/raw 端点提供。
  // P0-3：不再把 JWT 拼进 URL（泄漏面），鉴权由 MessageItem 渲染后
  // 的懒签名机制（POST /api/files/sign 换短时效签名 URL）替换 src；
  // 未签名时由后端 ?token= 兼容路径或 401 兜底。
  if (isImg) {
    return '/api/files/raw?path=' + encodeURIComponent(s)
  }
  // 非图片链接：仅允许站内相对/绝对路径
  if (s.startsWith('/') || s.startsWith('./')) return s
  return ''
}

/**
 * 统一 HTML 消毒入口
 * @param {string} html 待消毒的 HTML 字符串（通常是 marked.parse 的产物）
 * @param {object} [opts] 可选配置
 * @param {boolean} [opts.allowExternalImages=false] 是否允许外链 http/https 图片直出
 *   （开启后仍拒绝 javascript: 等危险协议与 data:image/svg+xml）
 * @returns {string} 消毒后的 HTML
 */
export function sanitizeHtml(html, opts = {}) {
  const options = { allowExternalImages: false, ...opts }
  if (typeof html !== 'string') return ''
  try {
    const doc = new DOMParser().parseFromString(html, 'text/html')
    function clean(node) {
      if (node.nodeType === Node.TEXT_NODE) return node.cloneNode(true)
      if (node.nodeType === Node.ELEMENT_NODE) {
        const el = node
        const tag = el.tagName.toLowerCase()
        if (!ALLOWED_TAGS.includes(tag)) return null
        // img 的 src 是安全关键属性：src 被拒绝时整张图剔除，不留空壳 <img>（避免占位误导）
        if (tag === 'img' && el.getAttribute('src')) {
          const safeSrc = makeSafeUrl(el.getAttribute('src'), true, options)
          if (!safeSrc) return null
        }
        const newEl = document.createElement(tag)
        const attrs = ALLOWED_ATTRS[tag] || []
        for (const attr of Array.from(el.attributes)) {
          if (attrs.includes(attr.name)) {
            if (attr.name === 'href' || attr.name === 'src') {
              const safe = makeSafeUrl(attr.value, attr.name === 'src', options)
              if (safe) newEl.setAttribute(attr.name, safe)
            } else {
              newEl.setAttribute(attr.name, attr.value)
            }
          }
        }
        for (const child of Array.from(el.childNodes)) {
          const cleanChild = clean(child)
          if (cleanChild) newEl.appendChild(cleanChild)
        }
        return newEl
      }
      return null
    }
    const out = document.createElement('div')
    for (const child of Array.from(doc.body.childNodes)) {
      const cleaned = clean(child)
      if (cleaned) out.appendChild(cleaned)
    }
    return out.innerHTML
  } catch {
    // 消毒器自身异常时兜底：绝不回传原始未消毒 HTML
    return ''
  }
}

export default sanitizeHtml
