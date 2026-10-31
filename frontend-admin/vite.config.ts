import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

export default defineConfig({
  plugins: [vue()],
  server: {
    port: 5173,
    // 允许经 frp 用公网 IP 访问（否则 Vite 会拦截非 localhost Host）
    allowedHosts: true,
    proxy: {
      '/admin-api': {
        target: 'http://127.0.0.1:18092',
        changeOrigin: true,
      },
      // Same-origin proxy to kg-svc (avoids CORS during local dev)
      '/kg-svc': {
        target: 'http://127.0.0.1:18020',
        changeOrigin: true,
        rewrite: (path) => path.replace(/^\/kg-svc/, ''),
      },
      // Same-origin proxy to core-svc video API (:18081)
      '/core-svc': {
        target: 'http://127.0.0.1:18081',
        changeOrigin: true,
        rewrite: (path) => path.replace(/^\/core-svc/, ''),
      },
    },
  },
})
