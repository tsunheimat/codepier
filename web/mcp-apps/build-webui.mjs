import { build } from 'esbuild';
import { rename, rm } from 'node:fs/promises';

// 1. Tiny synchronous boot script for zero-FOUC Light/Dark/System theme & locale.
await build({
  entryPoints: ['../src/theme-init.ts'],
  bundle: true,
  format: 'iife',
  platform: 'browser',
  target: 'es2022',
  minify: true,
  legalComments: 'none',
  outfile: '../theme-init.js',
});

// 2. Main Preact + TypeScript application bundle -> ../core/bundle.js & ../app.css
await build({
  entryPoints: ['../src/main.tsx'],
  bundle: true,
  format: 'iife',
  platform: 'browser',
  target: 'es2022',
  jsx: 'automatic',
  jsxImportSource: 'preact',
  minify: true,
  legalComments: 'eof',
  nodePaths: ['./node_modules'],
  outfile: '../core/bundle.js',
});

// esbuild emits ../core/bundle.css next to outfile; promote it to ../app.css.
await rm('../app.css', { force: true });
await rename('../core/bundle.css', '../app.css');
