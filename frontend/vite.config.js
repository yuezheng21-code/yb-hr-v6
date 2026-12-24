import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import { VitePWA } from 'vite-plugin-pwa';

export default defineConfig({
  plugins: [
    react(),
    VitePWA({
      registerType: 'autoUpdate',
      includeAssets: ['shenyi-mark.svg', 'apple-touch-icon.png'],
      // Installed from the browser it opens like an app: own icon, own window, no address bar,
      // and long-press shortcuts to the screens used most on site.
      manifest: {
        id: '/apps',
        name: '神益实业 · Shenyi Industries',
        short_name: '神益实业',
        description: '打卡、作业、现场派工、实时看板与人事管理',
        theme_color: '#1c2430',
        background_color: '#f6f5f2',
        display: 'standalone',
        display_override: ['standalone', 'minimal-ui'],
        orientation: 'any',
        scope: '/',
        start_url: '/apps?source=app',
        lang: 'zh-CN',
        categories: ['business', 'productivity'],
        icons: [
          { src: '/icon-192.png', sizes: '192x192', type: 'image/png', purpose: 'any' },
          { src: '/icon-512.png', sizes: '512x512', type: 'image/png', purpose: 'any' },
          { src: '/icon-maskable-512.png', sizes: '512x512', type: 'image/png', purpose: 'maskable' },
          { src: '/shenyi-mark.svg', sizes: 'any', type: 'image/svg+xml', purpose: 'any' },
        ],
        shortcuts: [
          { name: '我的作业 / 打卡', short_name: '打卡', url: '/my-jobs?source=app', icons: [{ src: '/icon-192.png', sizes: '192x192' }] },
          { name: '现场平板', short_name: '现场平板', url: '/site-tablet?source=app', icons: [{ src: '/icon-192.png', sizes: '192x192' }] },
          { name: '实时作业看板', short_name: '看板', url: '/live-board?source=app', icons: [{ src: '/icon-192.png', sizes: '192x192' }] },
          { name: '应用中心', short_name: '应用', url: '/apps?source=app', icons: [{ src: '/icon-192.png', sizes: '192x192' }] },
        ],
      },
      workbox: {
        globPatterns: ['**/*.{js,css,html,ico,png,svg,woff2,webmanifest}'],
        // 培训游戏 (public/lrd, about 3.6 MB with its 3D model): opened online from /training-game, never part of the
        // offline app shell
        // the Chinese and Arabic fonts are about 5 MB in 100 pieces: a page loads the few it needs (kept below, see 'fonts-v1')
        globIgnores: ['lrd/**', 'assets/noto-sans-*.woff2'],
        // The offline app shell includes the reviewed four-language catalog. Keep the cap explicit so a
        // translated workflow is still precached; 3 MiB remains a hard build-time ceiling for the main chunk.
        maximumFileSizeToCacheInBytes: 3 * 1024 * 1024,
        // the app shell opens offline; API calls and server pages are never answered with it
        navigateFallback: '/index.html',
        navigateFallbackDenylist: [/^\/api\//, /^\/health/, /^\/docs/, /^\/static\//, /^\/lrd\//],
        runtimeCaching: [
          {
            // Evidence and site scope must never fall back to another session's cached cases.
            urlPattern: /\/api\/v1\/clock\/cases(?:[/?]|$)/,
            handler: 'NetworkOnly',
          },
          {
            // 打卡更正: a request, its state and the punch to void are read from the server or not at all — an old
            // list after 「已保存」 makes a worker file the same request again, and a punch already voided is no
            // punch to pick.
            urlPattern: /\/api\/v1\/clock\/corrections(?:[/?]|$)/,
            handler: 'NetworkOnly',
          },
          {
            // 自动化中心: the answers are per account and say no-store (routers/automation.py); they are never kept on
            // the device, so nothing of them is left after the session ends without a logout.
            urlPattern: /\/api\/v1\/automation(?:[/?]|$)/,
            handler: 'NetworkOnly',
          },
          // 仓库扫码作业: who may enter which WMS today, and the one-time sign-on link, are never kept by the service
          // worker (both answers say Cache-Control: no-store): offline they fail instead of answering yesterday's list or
          // a used link. Workbox takes the first matching rule, so these come before the generic /api/v1/ rule.
          {
            urlPattern: /\/api\/v1\/wms-links\/mine(?:[?#]|$)/,
            handler: 'NetworkOnly',
          },
          {
            urlPattern: /\/api\/v1\/wms\/instances\/[^/]+\/launch(?:[?#]|$)/,
            handler: 'NetworkOnly',
            method: 'POST',
          },
          {
            urlPattern: /\/api\/v1\/wms\/instances\/[^/]+\/launch(?:[?#]|$)/,
            handler: 'NetworkOnly',
          },
          {
            // Cache all API GET requests with network-first strategy (fresh data preferred,
            // falls back to cache when offline). Mutations (POST/PUT/DELETE) are never cached.
            urlPattern: /\/api\/v1\//,
            handler: 'NetworkFirst',
            options: {
              cacheName: 'api-cache-v1',
              expiration: { maxEntries: 200, maxAgeSeconds: 5 * 60 },
              networkTimeoutSeconds: 8,
              cacheableResponse: { statuses: [0, 200] },
            },
          },
          {
            // the pieces of our own fonts a page has used — cache-first (hashed names, they never change)
            urlPattern: /\/assets\/noto-sans-[^/]+\.woff2$/,
            handler: 'CacheFirst',
            options: {
              cacheName: 'fonts-v1',
              expiration: { maxEntries: 150, maxAgeSeconds: 365 * 24 * 60 * 60 },
              cacheableResponse: { statuses: [0, 200] },
            },
          },
        ],
      },
    }),
  ],
  server: {
    port: 5173,
    proxy: {
      '/api': {
        target: 'http://localhost:8000',
        changeOrigin: true,
      },
      '/health': {
        target: 'http://localhost:8000',
        changeOrigin: true,
      },
    },
  },
  build: {
    outDir: 'dist',
    sourcemap: false,
    rollupOptions: {
      output: {
        // The checked-in UI catalogues (src/i18n/*.json, about 1 MB, most of it the German office pages) go into a
        // chunk of their own: still loaded at start and precached for offline use, but the main chunk stays well
        // under the 3 MiB precache ceiling (workbox.maximumFileSizeToCacheInBytes above).
        manualChunks(id) {
          if (/[\\/]src[\\/]i18n[\\/][^\\/]+\.json$/.test(id)) return 'i18n';
          if (/[\\/]node_modules[\\/](react|react-dom|react-router|react-router-dom|scheduler)[\\/]/.test(id)) return 'react-vendor';
          if (/[\\/]node_modules[\\/]lucide-react[\\/]/.test(id)) return 'icons';
          return undefined;
        },
      },
    },
  },
});
