import { fileURLToPath } from 'node:url';
import { defineConfig, loadEnv } from 'vite';

// 与 PyCharm 直接运行入口共用根目录的端口配置，代理保持在本机。
export default defineConfig(({ mode }) => {
  const root = fileURLToPath(new URL('..', import.meta.url));
  const { MINIDEERFLOW_PORT } = loadEnv(mode, root, 'MINIDEERFLOW_PORT');
  const backend = `http://127.0.0.1:${MINIDEERFLOW_PORT || '8000'}`;
  return {
    server: {
      host: '127.0.0.1',
      port: 5173,
      strictPort: true,
      proxy: { '/health': backend, '/api': backend },
    },
  };
});
