import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import { resolve } from 'node:path';

// Serve two static React entry points through FastAPI. Keep the staff entry
// at /admin.js, where the existing server-side authorization guard applies.
export default defineConfig({
  plugins: [react()],
  server: {
    proxy: Object.fromEntries(['/api', '/auth'].map(path => [path, 'http://127.0.0.1:8000'])),
  },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    sourcemap: false,
    cssCodeSplit: false,
    assetsInlineLimit: 0,
    rollupOptions: {
      input: { customer: resolve(import.meta.dirname, 'index.html'), admin: resolve(import.meta.dirname, 'admin.html') },
      output: {
        entryFileNames: chunk => chunk.name === 'admin' ? 'admin.js' : 'app.js',
        chunkFileNames: 'assets/[name]-[hash].js',
        assetFileNames: asset => {
          const name = asset.names?.[0] ?? asset.name ?? '';
          if (name.endsWith('.css')) return 'styles.css';
          if (name.endsWith('.woff2')) return 'fonts/[name][extname]';
          return 'assets/[name]-[hash][extname]';
        },
      },
    },
  },
});
