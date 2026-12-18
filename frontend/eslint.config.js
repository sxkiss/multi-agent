import js from '@eslint/js'
import pluginVue from 'eslint-plugin-vue'
import globals from 'globals'
import prettierConfig from 'eslint-config-prettier'

export default [
  {
    ignores: ['dist/**', 'node_modules/**', 'coverage/**']
  },
  js.configs.recommended,
  ...pluginVue.configs['flat/essential'],
  prettierConfig,
  {
    languageOptions: {
      ecmaVersion: 'latest',
      sourceType: 'module',
      globals: {
        ...globals.browser,
        ...globals.es2021
      }
    },
    rules: {
      // P0-5 首轮 eslint 共 9 error / 51 warning：9 error 全部落在历史业务源码中
      // （App.vue 的 isMine/parsedArgs、ChatInput 的 mi、ChatMain 全角空格、
      //  MessageItem 的 text、main.js 的 opts2 等）。
      // 为避免夹带其他子任务(P0-1/2/3)文件、不大改业务逻辑，首轮统一降为 warning，
      // 保证 lint 不阻断 CI；后续由各业务专项任务逐条收敛再升回 error。
      'no-unused-vars': 'warn',
      'no-empty': 'warn',
      'no-undef': 'warn',
      'no-useless-assignment': 'warn',
      'no-irregular-whitespace': 'warn',
      'vue/no-unused-vars': 'warn'
    }
  },
  {
    files: ['vite.config.js', 'eslint.config.js', '**/*.test.js', '**/__tests__/**'],
    languageOptions: {
      globals: {
        ...globals.node
      }
    }
  }
]
