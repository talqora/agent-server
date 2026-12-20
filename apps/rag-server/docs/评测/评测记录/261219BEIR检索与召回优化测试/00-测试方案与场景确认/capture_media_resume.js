// 261219BEIR检索与召回优化测试 · 充值后续跑媒体（真实浏览器截图 + 连续录屏）
// 用法: node capture_media_resume.js <record_dir>
// 监控页通过本地评测 API 创建一个真实 BEIR rerank 配置复跑验证 run（同 #89 spec，qwen3-rerank top40），
// 轮询至 completed 后，依次浏览更新后的报告页（网格/中文 dense+rerank/生产 rerank/延迟SLO/事故/归档）。
const fs = require('fs');
const path = require('path');
const { chromium } = require('/Users/jaytu/.npm/_npx/41b79885fbdb2a18/node_modules/playwright');

(async () => {
  const recordDir = process.argv[2];
  if (!recordDir) throw new Error('missing record dir');
  const shotsDir = path.join(recordDir, 'screenshots');
  const videosDir = path.join(recordDir, 'videos');
  const tmpVideo = '/tmp/rag261219opt/video-tmp-resume';
  for (const d of [shotsDir, videosDir, tmpVideo]) fs.mkdirSync(d, { recursive: true });
  const base = 'http://localhost:8765';
  const payload = encodeURIComponent(JSON.stringify({
    datasetId: 3,
    adapter: 'sandbox_baseline',
    trials: 1,
    options: {
      mode: 'hybrid',
      include_title: true,
      candidate_k: 20,
      max_chunks_per_doc: 1,
      query_rewrite_mode: 'rule',
      rerank: { enabled: true, provider: 'dashscope', model: 'qwen3-rerank', top_n: 40, timeout_ms: 3000, fail_open: true, concurrency: 4 },
    },
  }));
  const browser = await chromium.launch({ headless: true });
  const context = await browser.newContext({
    viewport: { width: 1440, height: 900 },
    recordVideo: { dir: tmpVideo, size: { width: 1440, height: 900 } },
  });
  const page = await context.newPage();
  const errors = [];
  page.on('pageerror', (e) => errors.push(String(e)));
  const t0 = Date.now();
  const shot = async (name) => {
    await page.screenshot({ path: path.join(shotsDir, name) });
    console.log('shot', name);
  };

  // 1) 真实复跑验证：创建 run → 轮询 → 完成
  await page.goto(`${base}/monitor.html?payload=${payload}`, { waitUntil: 'load' });
  await page.waitForTimeout(500);
  await page.click('#start');
  await page.waitForFunction(() => document.getElementById('runId').textContent.startsWith('#'), { timeout: 15000 });
  const verifyRunId = (await page.textContent('#runId')).trim();
  // 运行中截图（等待进度至少 >0 或 3 秒）
  await page.waitForTimeout(3500);
  await shot('16-monitor-resume-running.png');
  await page.waitForFunction(() => document.getElementById('status').textContent === 'completed', { timeout: 120000 });
  await page.waitForTimeout(900);
  await shot('17-monitor-resume-completed.png');
  const verifyNdcg = (await page.textContent('#ndcg')).trim();
  const verifyProgress = (await page.textContent('#progressText')).trim();
  const videoSecAtComplete = ((Date.now() - t0) / 1000).toFixed(1);
  console.log('verify run', verifyRunId, 'ndcg', verifyNdcg, 'progress', verifyProgress, 'at', videoSecAtComplete + 's');

  // 2) 更新后的总览
  await page.goto(`${base}/index.html`, { waitUntil: 'load' });
  await page.waitForTimeout(600);
  await shot('11-overview-updated.png');
  // 3) Rerank 网格页
  await page.goto(`${base}/grid.html`, { waitUntil: 'load' });
  await page.waitForTimeout(500);
  await shot('12-rerank-grid.png');
  // 4) 中文 dense/hybrid/rerank 页
  await page.goto(`${base}/zh.html`, { waitUntil: 'load' });
  await page.waitForTimeout(500);
  await shot('13-zh-dense-hybrid-rerank.png');
  // 5) 延迟与 SLO 页
  await page.goto(`${base}/latency.html`, { waitUntil: 'load' });
  await page.waitForTimeout(500);
  await shot('14-latency-slo.png');
  // 6) 生产 rerank run #97 详情页
  await page.goto(`${base}/run_97.html`, { waitUntil: 'load' });
  await page.waitForTimeout(500);
  await shot('15-run97-production-rerank.png');
  // 7) 事故页（含已续跑记录）
  await page.goto(`${base}/incident.html`, { waitUntil: 'load' });
  await page.waitForTimeout(500);
  await shot('18-incident-resumed.png');
  // 8) 归档页
  await page.goto(`${base}/archive.html`, { waitUntil: 'load' });
  await page.waitForTimeout(500);
  await shot('19-archive-updated.png');
  // 9) 逐题证据链（新最佳 #89）
  await page.goto(`${base}/case_rerank_qwen3_k20_tn40_1278.html`, { waitUntil: 'load' });
  await page.waitForTimeout(500);
  await shot('20-case-best89-1278.png');

  await context.close();
  await browser.close();
  const files = fs.readdirSync(tmpVideo).filter((f) => f.endsWith('.webm')).sort();
  if (!files.length) throw new Error('no video produced');
  const srcVideo = path.join(tmpVideo, files[files.length - 1]);
  const destVideo = path.join(videosDir, '02-resume-rerank-and-report-review.webm');
  fs.copyFileSync(srcVideo, destVideo);
  console.log(JSON.stringify({ verifyRunId, verifyNdcg, verifyProgress, videoSecAtComplete, video: destVideo, errors }, null, 2));
})().catch((e) => { console.error('CAPTURE_FAILED', e); process.exit(1); });
