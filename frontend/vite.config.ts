import { defineConfig, loadEnv } from 'vite'
import tailwindcss from '@tailwindcss/vite'

export default defineConfig(({ mode }) => {
  const settings = loadEnv(mode, '.', 'DOCUMIND_DEV_')
  return {
    plugins: [tailwindcss()],
    server: {
      port: 5173,
      strictPort: true,
      proxy: { '/api': settings.DOCUMIND_DEV_API_URL || 'http://127.0.0.1:8004' },
    },
  }
})
