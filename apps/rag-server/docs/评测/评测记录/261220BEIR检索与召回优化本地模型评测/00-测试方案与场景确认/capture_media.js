// 261220 BEIR 本地模型对比评测 · 真实浏览器截图 + 连续录屏
// 用法: node capture_media.js <record_dir>
// 依赖本机 Playwright 缓存 + Chromium；监控页通过本地 API 代理创建/轮询真实本地模型 run，
// 随后连续浏览由真实归档渲染的总览/差距/模型/run 详情/逐题证据/归档页。
const fs = require('fs');
const path = require('path');
const { chromium } = require('/Users/jaytu/.npm/_npx/41b79885fbdb2a18/node_modules/playwright');

(async () => {
  const recordDir = process.argv[2];
  if (!recordDir) throw new Error('missing record dir');
  const shotsDir = path.join(recordDir, 'screenshots');
  const videosDir = path.join(recordDir, 'videos');
  const tmpVideo = '/tmp/rag261220opt/video-tmp';
  for (const d of [shotsDir, videosDir, tmpVideo]) fs.mkdirSync(d, { recursive: true });
  const base = 'http://127.0.0.1:8765';
  const meta = JSON.parse(fs.readFileSync('/tmp/rag261220opt/pages/meta.json', 'utf8'));
  const casePage = (meta.casePages || [])[0];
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

  // 1) 实时监控：真实创建并轮询本地模型 run（local_hybrid_title_docagg；缓存热；不计入官方 18 run）
  await page.goto(`${base}/monitor.html`, { waitUntil: 'load' });
  await page.waitForTimeout(500);
  await page.click('#start');
  await page.waitForFunction(() => document.getElementById('runId').textContent.startsWith('#'), { timeout: 20000 });
  const demoRunId = (await page.textContent('#runId')).trim();
  await page.waitForTimeout(900);
  await shot('12-monitor-running.png');
  await page.waitForFunction(() => document.getElementById('status').textContent === 'completed', { timeout: 180000 });
  await page.waitForTimeout(700);
  await shot('13-monitor-completed.png');
  const demoNdcg = await page.textContent('#ndcg');

  // 2) 总览/对比/本地 runs
  await page.goto(`${base}/index.html`, { waitUntil: 'load' });
  await page.waitForTimeout(500);
  await shot('00-overview-config.png');
  await scrollToText('h2', '本地模型 vs API 模型');
  await shot('01-local-vs-api-summary.png');
  await scrollToText('h2', '本地模型 Runs 总表');
  await shot('02-local-runs.png');

  // 3) 差距汇总与延迟
  await page.goto(`${base}/gap.html`, { waitUntil: 'load' });
  await page.waitForTimeout(500);
  await shot('03-gap-quality-summary.png');
  await scrollToText('h2', '延迟与 token 对照');
  await shot('04-latency-tokens.png');

  // 4) 模型/配置/严格性
  await page.goto(`${base}/models.html`, { waitUntil: 'load' });
  await page.waitForTimeout(500);
  await shot('05-models-config.png');

  // 5) 最佳本地 run 详情
  await page.goto(`${base}/run_${meta.bestLocalRunId}.html`, { waitUntil: 'load' });
  await page.waitForTimeout(500);
  await shot('06-best-local-run.png');
  await scrollToText('h2', '切片');
  await shot('07-best-local-run-slices.png');

  // 6) 逐题证据链（代表案例，含退化/提升对照）
  await page.goto(`${base}/cases.html`, { waitUntil: 'load' });
  await page.waitForTimeout(400);
  await shot('08-cases-index.png');
  if (casePage) {
    await page.goto(`${base}/${casePage}`, { waitUntil: 'load' });
    await page.waitForTimeout(500);
    await shot('09-case-evidence.png');
  }

  // 7) 配对对比明细与归档
  await page.goto(`${base}/comparisons.html`, { waitUntil: 'load' });
  await page.waitForTimeout(500);
  await shot('10-comparisons-detail.png');
  await page.goto(`${base}/archive.html`, { waitUntil: 'load' });
  await page.waitForTimeout(500);
  await shot('11-archive-files.png');

  await context.close();
  await browser.close();
  const files = fs.readdirSync(tmpVideo).filter((f) => f.endsWith('.webm')).sort();
  if (!files.length) throw new Error('no video produced');
  const srcVideo = path.join(tmpVideo, files[files.length - 1]);
  const destVideo = path.join(videosDir, '01-local-model-batch-and-report-review.webm');
  fs.copyFileSync(srcVideo, destVideo);
  console.log(JSON.stringify({ demoRunId, demoNdcg, casePage, video: destVideo, errors }, null, 2));
})().catch((e) => { console.error('CAPTURE_FAILED', e); process.exit(1); });
