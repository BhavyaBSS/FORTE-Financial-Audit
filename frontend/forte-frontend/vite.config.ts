import { defineConfig, loadEnv } from 'vite';
import react from '@vitejs/plugin-react';

// base './' keeps the static build portable: FastAPI can serve dist/ from any path.
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), '');
  return {
    base: './',
    plugins: [react()],
    server: {
      port: 5173,
      // In dev with VITE_USE_MOCK=false the app calls relative /api URLs; forward them to the FORTE backend.
      proxy: { '/api': env.VITE_DEV_PROXY || 'http://localhost:8000' },
    },
  };
});
