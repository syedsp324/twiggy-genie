import {defineConfig} from 'vite';
import react from '@vitejs/plugin-react';

// Builds straight into server/web, which FastAPI serves at "/".
export default defineConfig({
  plugins: [react()],
  base: '/',
  build: {outDir: '../server/web', emptyOutDir: true},
  server: {
    proxy: {'/api': 'http://127.0.0.1:8787'},
  },
});
