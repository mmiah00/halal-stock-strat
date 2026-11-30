// Copies the single-file build over live/dashboard_template.html, which build_dashboard.py reads.
import { copyFileSync, readFileSync } from 'node:fs';
import { resolve, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const built = resolve(here, '../dist/index.html');
const target = resolve(here, '../../live/dashboard_template.html');

if (!readFileSync(built, 'utf8').includes('/*__DASHBOARD_DATA__*/')) {
  throw new Error('data placeholder missing from the build - build_dashboard.py would bake in nothing');
}
copyFileSync(built, target);
console.log(`installed ${target}`);
