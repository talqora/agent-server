// 对本地生成的 archive/report.html 截取结果报告截图（真实数据渲染）
import { execSync } from 'node:child_process';
import { createRequire } from 'node:module';
import path from 'node:path';
import fs from 'node:fs';
import { fileURLToPath } from 'node:url';

const require = createRequire(import.meta.url);
const root = execSync('npm root -g').toString().trim();
const { chromium } = require(path.join(root, '@playwright/cli/node_modules/playwright'));
const __dirname = path.dirname(fileURLToPath(import.meta.url));
const RECORD_DIR = path.resolve(__dirname, '..');
const reportPath = path.join(RECORD_DIR, 'archive', 'report.html');
const shotDir = path.join(RECORD_DIR, 'screenshots');
fs.mkdirSync(shotDir, { recursive: true });
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

(async () => {
  const browser = await chromium.launch({ headless: true });
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 960 }, locale: 'zh-CN' });
  const page = await ctx.newPage();
  await page.goto('file://' + reportPath, { waitUntil: 'load' });
  await sleep(600);
  const sections = [
    ['overview', '00-report-overview.png'],
    ['models', '00-report-models.png'],
    ['by-category', '00-report-by-category.png'],
    ['by-axis', '00-report-by-axis.png'],
    ['cases', '00-report-cases.png'],
    ['failures', '00-report-failures.png'],
  ];
  for (const [id, filename] of sections) {
    const loc = page.locator(`#${id}`);
    if (await loc.count()) {
      await loc.screenshot({ path: path.join(shotDir, filename) });
      console.log('shot', filename);
    }
  }
  await browser.close();
})().catch((e) => { console.error(e); process.exit(1); });
