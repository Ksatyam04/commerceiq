import { fileURLToPath } from 'node:url';
import { defineConfig } from 'vite';

export default defineConfig({
  build: {
    lib: {
      entry: fileURLToPath(new URL('./src/index.ts', import.meta.url)),
      formats: ['es'],
      fileName: 'commerceiq-components',
      cssFileName: 'commerceiq-components',
    },
    rollupOptions: { external: ['react', 'react/jsx-runtime'] },
  },
});
