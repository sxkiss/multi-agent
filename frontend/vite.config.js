import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import { resolve } from 'path'

export default defineConfig({
  plugins: [vue()],
  base: '/static/',
  publicDir: 'public',
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    copyPublicDir: true,
    rollupOptions: {
      input: {
        index: resolve(__dirname, 'index.html')
      },
      output: {
        // 稳定文件名（不带 hash）：根目录 index.html 引用 /static/assets/index.[ext]
        // 不再硬编码 hash 文件名，build 后经 package.json build script 的 cp 步骤自动同步，引用永不失配
        entryFileNames: 'assets/[name].js',
        chunkFileNames: 'assets/[name].js',
        assetFileNames: 'assets/[name][extname]'
      }
    }
  },
  server: {
    port: 5173,
    proxy: {
      '/plugin': 'http://127.0.0.1:9876',
      '/api': 'http://127.0.0.1:9876',
      '/sse_panel': {
        target: 'http://127.0.0.1:9876',
        ws: true
      }
    }
  }
})
