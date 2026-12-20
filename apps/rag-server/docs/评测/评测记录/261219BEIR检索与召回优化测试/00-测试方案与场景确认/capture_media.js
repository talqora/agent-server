// 261219BEIR检索与召回优化测试 · 真实浏览器截图 + 连续录屏
// 用法: node capture_media.js <record_dir>
// 说明: 依赖本机 npx 缓存里的 playwright(1.65.1) + ms-playwright chromium。
//       监控页会通过本地评测 API 创建一个只用向量缓存(不调用外部模型 API)的
//       hybrid_title_docagg run, 实时轮询到 completed, 再依次打开 archive 渲染的报告页。
const fs = require('fs');
const path = require('path');
const { chromium } = require('/Users/jaytu/.npm/_npx/41b79885fbdb2a18/node_modules/playwright');

(async () => {
  const recordDir = process.argv[2];
  if (!recordDir) throw new Error('missing record dir');
  const shotsDir = path.join(recordDir, 'screenshots');
  const videosDir = path.join(recordDir, 'videos');
  const tmpVideo = '/tmp/rag261219opt/video-tmp';
  for (const d of [shotsDir, videosDir, tmpVideo]) fs.mkdirSync(d, { recursive: true });
  const base = 'http://localhost:8765';
  const payload = encodeURIComponent(JSON.stringify({
    datasetId: 3,
    adapter: 'sandbox_baseline',
    trials: 1,
    options: { mode: 'hybrid', include_title: true, max_chunks_per_doc: 1, query_rewrite_mode: 'off' },
  }));
  const browser = await chromium.launch({ headless: true });
  const context = await browser.newContext({
    viewport: { width: 1440, height: 900 },
    recordVideo: { dir: tmpVideo, size: { width: 1440, height: 900 } },
  });
  const page = await context.newPage();
  const errors = [];
  page.on('pageerror', (e) => errors.push(String(e)));
  const shot = async (name) => {
    await page.screenshot({ path: path.join(shotsDir, name) });
    console.log('shot', name);
  };
  const scrollToText = async (selector, text) => {
    await page.evaluate(([sel, txt]) => {
      const nodes = [...document.querySelectorAll(sel)];
      const el = nodes.find((n) => (n.textContent || '').includes(txt));
      if (el) el.scrollIntoView({ block: 'start' });
    }, [selector, text]);
    await page.waitForTimeout(500);
  };

  // 1) 实时监控:真实创建 run → 轮询进度 → completed
  await page.goto(`${base}/monitor.html?payload=${payload}`, { waitUntil: 'load' });
  await page.waitForTimeout(600);
  await page.click('#start');
  await page.waitForFunction(() => document.getElementById('runId').textContent.startsWith('#'), { timeout: 15000 });
  const demoRunId = (await page.textContent('#runId')).trim();
  await page.waitForTimeout(1400);
  await shot('08-monitor-running.png');
  await page.waitForFunction(() => document.getElementById('status').textContent === 'completed', { timeout: 90000 });
  await page.waitForTimeout(900);
  await shot('09-monitor-completed.png');
  const demoNdcg = await page.textContent('#ndcg');

  // 2) 总览/模型清单/总体表/配对对比
  await page.goto(`${base}/index.html`, { waitUntil: 'load' });
  await page.waitForTimeout(500);
  await shot('00-overview-config.png');
  await scrollToText('h2', '官方 BEIR Runs 总表');
  await shot('01-runs-and-comparisons.png');

  // 3) 最佳 run #46 详情
  await page.goto(`${base}/run_46.html`, { waitUntil: 'load' });
  await page.waitForTimeout(500);
  await shot('02-run46-detail.png');
  await scrollToText('h2', '归因 / 降级 / Token');
  await shot('03-run46-attribution-tokens.png');

  // 4) 逐题证据链(代表案例)
  await page.goto(`${base}/cases.html`, { waitUntil: 'load' });
  await page.waitForTimeout(400);
  await page.goto(`${base}/case_rerank_qwen3_best_1278.html`, { waitUntil: 'load' });
  await page.waitForTimeout(500);
  await shot('04-case1278-evidence.png');
  await page.goto(`${base}/case_production_hybrid_title_doc1_324.html`, { waitUntil: 'load' });
  await page.waitForTimeout(500);
  await shot('05-case324-production.png');

  // 5) 中文 golden v0 / 欠费事故 / 归档文件
  await page.goto(`${base}/zh.html`, { waitUntil: 'load' });
  await page.waitForTimeout(500);
  await shot('06-zh-golden-v0.png');
  await page.goto(`${base}/incident.html`, { waitUntil: 'load' });
  await page.waitForTimeout(500);
  await shot('07-incident-quota.png');
  await page.goto(`${base}/archive.html`, { waitUntil: 'load' });
  await page.waitForTimeout(500);
  await shot('10-archive-files.png');

  await context.close();
  await browser.close();
  const files = fs.readdirSync(tmpVideo).filter((f) => f.endsWith('.webm')).sort();
  if (!files.length) throw new Error('no video produced');
  const srcVideo = path.join(tmpVideo, files[files.length - 1]);
  const destVideo = path.join(videosDir, '01-batch-run-and-report-review.webm');
  fs.copyFileSync(srcVideo, destVideo);
  console.log(JSON.stringify({ demoRunId, demoNdcg, video: destVideo, errors }, null, 2));
})().catch((e) => { console.error('CAPTURE_FAILED', e); process.exit(1); });
