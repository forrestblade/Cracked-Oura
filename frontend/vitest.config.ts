import { defineConfig, mergeConfig } from 'vitest/config'
import viteConfig from './vite.config'

// Unit tests for the dashboard's plain TypeScript helpers (no DOM, no React).
// Reuses vite.config.ts so the `@/` alias resolves the same way as in the app.
export default mergeConfig(viteConfig, defineConfig({
  test: {
    include: ['tests/**/*.test.ts'],
    environment: 'node',
  },
}))
