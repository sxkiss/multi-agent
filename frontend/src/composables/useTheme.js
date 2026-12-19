/* ============================================================
 * useTheme — 主题切换 composable（模块级单例）
 * 替代 enhance.js 的 DOM hack：App.vue 头部按钮调用 toggleTheme，
 * watchEffect 同步 <html data-theme> 与 localStorage('bt-theme')。
 * ============================================================ */
import { ref, watchEffect } from 'vue'

const THEME_KEY = 'bt-theme'

function readSavedTheme() {
  try {
    return localStorage.getItem(THEME_KEY) === 'dark' ? 'dark' : 'light'
  } catch (e) {
    return 'light'
  }
}

const theme = ref(readSavedTheme())

let installed = false

export function useTheme() {
  if (!installed) {
    installed = true
    watchEffect(() => {
      const t = theme.value
      document.documentElement.setAttribute('data-theme', t)
      try {
        localStorage.setItem(THEME_KEY, t)
      } catch (e) {
        /* 忽略隐私模式写入失败 */
      }
      const meta = document.querySelector('meta[name="theme-color"]')
      if (meta) meta.setAttribute('content', t === 'dark' ? '#0f1115' : '#07c160')
    })
  }
  return { theme, toggleTheme }
}

export function toggleTheme() {
  theme.value = theme.value === 'dark' ? 'light' : 'dark'
}
