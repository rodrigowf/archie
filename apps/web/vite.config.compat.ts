/**
 * Compat build for Safari 12 / iOS 12 (iPad mini 2): base '/compat/', dist-compat/, legacy
 * (SystemJS) chunks only, usage-based core-js polyfills (spec 13 §1.4, §2).
 */
import fs from 'node:fs';
import path from 'node:path';
import legacy from '@vitejs/plugin-legacy';
import type { Plugin } from 'vite';
import { defineConfig, mergeConfig } from 'vite';
import { sharedConfig } from './vite.shared.ts';

const base = process.env.FN_BASE ?? '/compat/';

/**
 * Strip `crossorigin` from the generated script/link tags.
 *
 * Vite emits `<script crossorigin …>` on its asset tags. Per spec that still sends credentials
 * for a *same-origin* URL, but **Safari 12 does not** — it omits cookies on those requests. When
 * the iPad authenticates to Archie's public door by cookie rather than by client certificate
 * (see docs/infrastructure/public-access.md), every `/compat/assets/*` fetch therefore arrives
 * unauthenticated and is refused: the HTML loads, the JavaScript 401s, and the app renders blank.
 *
 * This build exists only for Safari 12 / iOS 12, which is also the only browser with the bug, so
 * the attribute buys nothing here and costs the whole app. The main build keeps it.
 */
function stripCrossorigin(): Plugin {
  let outDir = 'dist-compat';
  return {
    name: 'archie-strip-crossorigin',
    configResolved(config) {
      outDir = config.build.outDir;
    },
    // closeBundle, not transformIndexHtml: @vitejs/plugin-legacy injects its own
    // <script crossorigin> tags after any transformIndexHtml hook we could register,
    // so the only reliable point is once everything has been written.
    closeBundle() {
      const file = path.resolve(outDir, 'index.html');
      if (!fs.existsSync(file)) return;
      const before = fs.readFileSync(file, 'utf8');
      const after = before.replace(/\s+crossorigin(=["'][^"']*["'])?/g, '');
      if (after !== before) fs.writeFileSync(file, after);
    },
  };
}

export default defineConfig(
  mergeConfig(sharedConfig('compat', base), {
    publicDir: 'public-compat',
    plugins: [
      stripCrossorigin(),
      legacy({
        targets: ['safari >= 12', 'ios_saf >= 12'],
        renderModernChunks: false,
        modernPolyfills: false,
        polyfills: true,
      }),
    ],
    build: {
      outDir: process.env.FN_OUT ?? 'dist-compat',
      emptyOutDir: true,
      // The CSS minifier must not re-introduce syntax Safari 12 lacks (e.g. folding
      // top/right/bottom/left into `inset`). The bundle scanner re-checks the output.
      cssTarget: ['safari12', 'ios12'],
      minify: 'terser',
      manifest: true, // read by scripts/check-budgets.mjs
      sourcemap: 'hidden', // the scanner maps findings back to source modules
    },
  }),
);
