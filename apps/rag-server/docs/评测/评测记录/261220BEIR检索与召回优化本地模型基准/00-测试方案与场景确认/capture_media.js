// 261220 BEIR 检索与召回优化本地模型基准 · 真实浏览器截图 + 连续录屏
// 用法: node capture_media.js <record_dir>
const fs = require('fs');
const path = require('path');
const crypto = require('crypto');
const { chromium } = require('/Users/jaytu/.npm/_npx/41b79885fbdb2a18/node_modules/playwright');

(async () => {
  const recordDir = process.argv[2];
  if (!recordDir) throw new Error('missing record dir');
  const shotsDir = path.join(recordDir, 'screenshots');
  const videosDir = path.join(recordDir, 'videos');
  const tmpVideo = '/tmp/rag261220bench/video-tmp';
  for (const d of [shotsDir, videosDir, tmpVideo]) fs.mkdirSync(d, { recursive: true });
  const base = 'http://127.0.0.1:8765';
  const meta = JSON.parse(fs.readFileSync('/tmp/rag261220bench/pages/meta.json', 'utf8'));
  const casePage = (meta.casePages || [])[0];
  const browser = await chromium.launch({ headless: true });
  const context = await browser.newContext({
    viewport: { width: 1440, height: 900 },
    recordVideo: { dir: tmpVideo, size: { width: 1440, height: 900 } },
  });
  const page = await context.newPage();
  page.setDefaultTimeout(420000);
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
    await page.waitForTimeout(450);
  };
  const startedAt = Date.now();

  // 1) 实时监控：真实创建并轮询 B0 演示 run（复用 KB/rerank 缓存；不计入正式 run）
  await page.goto(`${base}/monitor.html`, { waitUntil: 'load' });
  await page.waitForTimeout(500);
  await shot('00-monitor-idle.png');
  await page.click('#start');
  await page.waitForFunction(() => document.getElementById('runId').textContent.startsWith('#'), null, { timeout: 60000 });
  const demoRunId = (await page.textContent('#runId')).trim();
  await page.waitForTimeout(800);
  await shot('01-monitor-running.png');
  await page.waitForFunction(() => document.getElementById('status').textContent === 'completed', null, { timeout: 420000 });
  await page.waitForTimeout(700);
  await shot('02-monitor-completed.png');
  const demoNdcg = await page.textContent('#ndcg');

  // 2) 报告页：总览/对比/run 总表
  await page.goto(`${base}/index.html`, { waitUntil: 'load' });
  await page.waitForTimeout(450);
  await shot('03-overview-top.png');
  await scrollToText('h2', '相对 B0 同题配对对比');
  await shot('04-comparisons.png');
  await scrollToText('h2', '正式 Runs 总表');
  await shot('05-runs-table.png');

  // 3) 漏斗/rerank/多样性/打包 + 失败归因
  await page.goto(`${base}/funnel.html`, { waitUntil: 'load' });
  await page.waitForTimeout(450);
  await shot('06-funnel-diversity-packing.png');
  await scrollToText('h2', '失败归因');
  await shot('07-failure-attribution.png');

  // 4) 切分质量
  await page.goto(`${base}/chunks.html`, { waitUntil: 'load' });
  await page.waitForTimeout(450);
  await shot('08-chunk-quality.png');

  // 5) Query 改写与 Q3 诊断
  await page.goto(`${base}/rewrite.html`, { waitUntil: 'load' });
  await page.waitForTimeout(450);
  await shot('09-rewrite-main-and-diagnostic.png');

  // 6) P0-INGEST 真实摄取门禁
  await page.goto(`${base}/ingest.html`, { waitUntil: 'load' });
  await page.waitForTimeout(450);
  await shot('10-ingest-parity.png');

  // 7) 模型/严格性/延迟基准 + 数据集金标
  await page.goto(`${base}/models.html`, { waitUntil: 'load' });
  await page.waitForTimeout(450);
  await shot('11-models-strict-audit.png');

  // 8) 逐题证据链（代表案例）
  await page.goto(`${base}/cases.html`, { waitUntil: 'load' });
  await page.waitForTimeout(400);
  await shot('12-cases-index.png');
  if (casePage) {
    await page.goto(`${base}/${casePage}`, { waitUntil: 'load' });
    await page.waitForTimeout(450);
    await shot('13-case-evidence.png');
  }
  // 9) 最佳/基线 run 详情与归档
  await page.goto(`${base}/run_${meta.bestRunId}.html`, { waitUntil: 'load' });
  await page.waitForTimeout(450);
  await shot('14-best-run-detail.png');
  await page.goto(`${base}/run_${meta.b0RunId}.html`, { waitUntil: 'load' });
  await page.waitForTimeout(450);
  await shot('15-b0-run-detail.png');
  await page.goto(`${base}/archive.html`, { waitUntil: 'load' });
  await page.waitForTimeout(450);
  await shot('16-archive-files.png');

  await context.close();
  await browser.close();
  const durationSeconds = Math.round((Date.now() - startedAt) / 100) / 10;
  const files = fs.readdirSync(tmpVideo).filter((f) => f.endsWith('.webm')).sort();
  if (!files.length) throw new Error('no video produced');
  const srcVideo = path.join(tmpVideo, files[files.length - 1]);
  const destVideo = path.join(videosDir, '01-benchmark-run-and-report-review.webm');
  fs.copyFileSync(srcVideo, destVideo);
  const buf = fs.readFileSync(destVideo);
  const sha256 = crypto.createHash('sha256').update(buf).digest('hex');
  fs.writeFileSync('/tmp/rag261220bench/video-capture-result.json', JSON.stringify({
    demoRunId, demoNdcg, casePage, durationSeconds, bytes: buf.length, sha256, video: destVideo, errors,
  }, null, 2));
  console.log(JSON.stringify({ demoRunId, demoNdcg, casePage, durationSeconds, bytes: buf.length, sha256, errors }, null, 2));
})().catch((e) => { console.error('CAPTURE_FAILED', e); process.exit(1); });
