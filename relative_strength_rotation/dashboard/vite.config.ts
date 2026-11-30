import { defineConfig, type Plugin } from 'vite';
import react from '@vitejs/plugin-react';
import { viteSingleFile } from 'vite-plugin-singlefile';

// index.html carries a `/*__DASHBOARD_DATA__*/` placeholder that build_dashboard.py fills with the
// real data (a JS object literal, so NaN values are fine). In dev there's no Python step, so swap
// the placeholder for `undefined` and let the app fall back to src/sampleData.ts.
const devPlaceholder = (): Plugin => ({
  name: 'dev-data-placeholder',
  apply: 'serve',
  transformIndexHtml: (html) => html.replace('/*__DASHBOARD_DATA__*/', 'undefined'),
});

export default defineConfig({
  plugins: [react(), viteSingleFile(), devPlaceholder()],
  build: { target: 'es2020' },
});
