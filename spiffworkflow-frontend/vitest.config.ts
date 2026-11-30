import { defineConfig } from 'vitest/config';

// https://vitejs.dev/config/
export default defineConfig({
  test: {
    include: ['./src/**/*.test.ts', './src/**/*.test.tsx'],
    setupFiles: ['test/vitest.setup.ts'],
    globals: true,
    environment: 'jsdom',
    server: {
      deps: {
        // Let Vite process the CSS imports in these packages.
        inline: ['@uiw/react-md-editor', '@uiw/react-markdown-preview'],
      },
    },
    env: {
      TZ: 'UTC',
    },
  },
});
