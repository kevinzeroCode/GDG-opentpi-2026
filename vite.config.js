import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// 開發伺服器的 proxy 與正式環境 nginx.conf 保持一致：
// 只轉發前端實際需要的路徑。第三方金鑰（Dify、FinMind）一律留在後端，
// 不可透過 VITE_ 變數或 proxy header 注入瀏覽器可見的位置。
export default defineConfig({
  plugins: [react()],
  server: {
    host: true,
    port: 5173,
    watch: {
      usePolling: true,
    },
    proxy: {
      '/gnews': {
        target: 'https://news.google.com',
        changeOrigin: true,
        rewrite: (path) => path.replace(/^\/gnews\/?/, '/rss/search'),
      },
      '/api': {
        target: 'http://localhost:8000',
        changeOrigin: true,
      },
    },
  },
})
