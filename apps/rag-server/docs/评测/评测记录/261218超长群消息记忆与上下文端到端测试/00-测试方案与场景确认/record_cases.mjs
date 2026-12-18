// 真实浏览器群聊 E2E 录制：登录所有者真实账号，进入每个用例独立群，
// 通过前端结构化 @ 选择 Agent 发送 dataset question，等待真实后端回复并同步截图+连续录屏。
// 运行：node record_cases.mjs [--only CTX-MT-01,CTX-MT-07]
import { execSync } from 'node:child_process';
import { createRequire } from 'node:module';
import path from 'node:path';
import fs from 'node:fs';
import { fileURLToPath } from 'node:url';

const require = createRequire(import.meta.url);
function loadPlaywright() {
  try { return require('playwright'); } catch {}
  const root = execSync('npm root -g').toString().trim();
  return require(path.join(root, '@playwright/cli/node_modules/playwright'));
}
const { chromium } = loadPlaywright();

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const RECORD_DIR = path.resolve(__dirname, '..');
const OUT_DIR = path.join(RECORD_DIR, 'archive');
const VIDEO_DIR = path.join(RECORD_DIR, 'videos');
const SHOT_DIR = path.join(RECORD_DIR, 'screenshots');
const TMP_VIDEO_DIR = path.join(OUT_DIR, 'video-tmp');
const BASE = process.env.E2E_BASE_URL || 'https://localhost:5173';
const PWD = process.env.E2E_PASSWORD || 'Aa123456';
const OWNER_USERNAME = process.env.E2E_OWNER_USERNAME || 'beownerpwrmy7';
const AGENT_NAME = '长上下文评测助手-261218';
const prepared = JSON.parse(fs.readFileSync(path.join(__dirname, 'prepared.json'), 'utf-8'));
const CASES_DIR = path.resolve(__dirname, '../../../../../eval_datasets/long-context-memory-v1/cases');
const caseFiles = ['multi_turn.jsonl', 'grounding.jsonl', 'unknown.jsonl', 'instruction.jsonl', 'safety.jsonl'];
const datasetCases = {};
for (const file of caseFiles) {
  for (const line of fs.readFileSync(path.join(CASES_DIR, file), 'utf-8').split('\n')) {
    if (!line.trim()) continue;
    const c = JSON.parse(line);
    datasetCases[c.case_key] = c;
  }
}
for (const dir of [OUT_DIR, VIDEO_DIR, SHOT_DIR, TMP_VIDEO_DIR]) fs.mkdirSync(dir, { recursive: true });
const onlyArg = process.argv.indexOf('--only');
const onlySet = onlyArg > 0 ? new Set(process.argv[onlyArg + 1].split(',').filter(Boolean)) : null;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const nowIso = () => new Date().toISOString();
const clean = (s) => String(s == null ? '' : s).replace(/\s+/g, ' ').trim();
const resultsPath = path.join(OUT_DIR, 'raw-e2e-results.json');
let run = fs.existsSync(resultsPath) ? JSON.parse(fs.readFileSync(resultsPath, 'utf-8')) : {
  runId: `lctx-e2e-${prepared.runTag}`,
  startedAt: nowIso(),
  finishedAt: null,
  browser: 'Playwright Chromium headless (1440x960, recordVideo WebM)',
  ownerUsername: OWNER_USERNAME,
  agentId: prepared.agentId,
  agentName: AGENT_NAME,
  results: {},
  pageErrors: [],
};
const saveRun = () => fs.writeFileSync(resultsPath, JSON.stringify(run, null, 2));
const attachErrorLogger = (page, key) => page.on('pageerror', (err) => {
  run.pageErrors.push({ caseKey: key, at: nowIso(), message: String(err).slice(0, 400) });
});

async function loginOwner(browser) {
  const ctx = await browser.newContext({ ignoreHTTPSErrors: true, viewport: { width: 1440, height: 960 }, locale: 'zh-CN' });
  const page = await ctx.newPage();
  page.setDefaultTimeout(30000);
  await page.goto(`${BASE}/auth`, { waitUntil: 'domcontentloaded' });
  await sleep(1400);
  const inputs = page.locator('input:not([type=checkbox])');
  if ((await inputs.count()) < 2) throw new Error('登录页输入框不足');
  await inputs.nth(0).fill(OWNER_USERNAME);
  await inputs.nth(1).fill(PWD);
  await page.locator('button[type=submit]').first().click();
  await page.waitForURL(/\/chat(\b|\/|$)/, { timeout: 20000 }).catch(() => {});
  await sleep(1600);
  if (!/\/chat(\/|$)/.test(page.url())) throw new Error(`登录失败 url=${page.url()}`);
  const storageState = await ctx.storageState();
  await ctx.close();
  return storageState;
}

async function shot(page, filename, meta) {
  await sleep(250);
  const file = path.join(SHOT_DIR, filename);
  await page.screenshot({ path: file });
  const st = fs.statSync(file);
  return { file: filename, relative: `screenshots/${filename}`, bytes: st.size, at: nowIso(), ...meta };
}

async function installObserver(page) {
  await page.evaluate(() => {
    if (window.__lctxObserverInstalled) return;
    window.__lctxObserverInstalled = true;
    window.__lctxBotEvents = [];
    window.__lctxSeenBotIds = new Set(
      [...document.querySelectorAll('[data-testid="chat-message"]')]
        .filter((r) => r.querySelector('[data-testid="bot-badge"]'))
        .map((r) => r.getAttribute('data-msg-id'))
        .filter(Boolean),
    );
    const scan = () => {
      for (const row of document.querySelectorAll('[data-testid="chat-message"]')) {
        if (!row.querySelector('[data-testid="bot-badge"]')) continue;
        const id = row.getAttribute('data-msg-id') || '';
        if (!id || window.__lctxSeenBotIds.has(id)) continue;
        window.__lctxSeenBotIds.add(id);
        let content = '';
        try {
          const clone = row.cloneNode(true);
          const badge = clone.querySelector('[data-testid="bot-badge"]');
          if (badge && badge.parentElement) badge.parentElement.remove();
          content = clone.innerText.trim();
        } catch { content = row.innerText.trim(); }
        window.__lctxBotEvents.push({ t: Date.now(), msgId: id, domText: row.innerText, content });
      }
    };
    new MutationObserver(scan).observe(document.body, { childList: true, subtree: true });
    scan();
  });
}

async function scrollChatBottom(page) {
  try {
    await page.evaluate(() => {
      const scrollers = [...document.querySelectorAll('*')].filter((el) => {
        const st = getComputedStyle(el);
        return (st.overflowY === 'auto' || st.overflowY === 'scroll') && el.scrollHeight > el.clientHeight + 20;
      });
      for (const el of scrollers) el.scrollTop = el.scrollHeight;
    });
  } catch {}
  await sleep(260);
}

async function pickMentionCandidate(page, targetName, timeoutMs = 15000) {
  const start = Date.now();
  while (Date.now() - start < timeoutMs) {
    const cand = page.locator('[data-testid="mention-item"]').filter({ hasText: targetName }).first();
    if (await cand.count()) {
      try { await cand.click({ timeout: 2500 }); return true; } catch {}
    }
    await sleep(250);
  }
  throw new Error(`@ 补全未找到候选 ${targetName}`);
}

async function recordCase(browser, storageState, entry) {
  const caseKey = entry.case_key;
  const dsCase = datasetCases[caseKey];
  if (!dsCase) throw new Error(`dataset missing ${caseKey}`);
  const question = String(dsCase.question || '');
  const rec = {
    case_key: caseKey,
    name: dsCase.name,
    category: dsCase.category,
    axis: dsCase.metadata?.axis,
    groupId: entry.groupId,
    groupName: entry.groupName,
    otherGroupId: entry.otherGroupId || null,
    question,
    questionChars: question.length,
    startedAt: nowIso(),
    finishedAt: null,
    screenshots: [],
    video: null,
    reply: null,
    latencyMs: null,
    error: null,
  };
  const tmpDir = path.join(TMP_VIDEO_DIR, caseKey);
  fs.rmSync(tmpDir, { recursive: true, force: true });
  fs.mkdirSync(tmpDir, { recursive: true });
  const ctx = await browser.newContext({
    ignoreHTTPSErrors: true,
    locale: 'zh-CN',
    viewport: { width: 1440, height: 960 },
    storageState,
    recordVideo: { dir: tmpDir, size: { width: 1440, height: 960 } },
  });
  const page = await ctx.newPage();
  page.setDefaultTimeout(30000);
  attachErrorLogger(page, caseKey);
  try {
    await page.goto(`${BASE}/chat/group_${entry.groupId}`, { waitUntil: 'domcontentloaded' });
    await page.locator('[data-testid="chat-more-btn"]').first().waitFor({ state: 'visible', timeout: 30000 });
    await page.locator('textarea:visible').first().waitFor({ state: 'visible', timeout: 30000 });
    // 等首屏消息加载
    await page.waitForFunction(
      () => document.querySelectorAll('[data-testid="chat-message"]').length > 0,
      null,
      { timeout: 30000 },
    ).catch(() => {});
    await sleep(1600);
    await scrollChatBottom(page);
    rec.screenshots.push(await shot(page, `${caseKey}-1-history.png`, {
      caseKey, step: 'group_history', note: `进入隔离群 ${entry.groupName}，首屏显示历史消息（共 ${entry.history.turns} 条预置历史）`,
    }));
    await installObserver(page);
    const baseline = await page.evaluate(() => window.__lctxBotEvents.length);
    const composer = page.locator('textarea:visible').first();
    await composer.click();
    await composer.fill('@');
    await sleep(500);
    await pickMentionCandidate(page, AGENT_NAME);
    await sleep(350);
    const mentionCur = await composer.inputValue();
    const full = mentionCur.endsWith(' ') ? `${mentionCur}${question}` : `${mentionCur} ${question}`;
    await composer.fill(full);
    await sleep(300);
    const t0 = Date.now();
    await page.getByRole('button', { name: /发送|Send/ }).last().click();
    // 等新用户消息出现后截图（保守等待 1s，避免大文本渲染未完成）
    await sleep(question.length > 8000 ? 1600 : 900);
    await scrollChatBottom(page);
    rec.screenshots.push(await shot(page, `${caseKey}-2-question-sent.png`, {
      caseKey, step: 'question_sent', note: `所有者通过真实输入框结构化 @ ${AGENT_NAME} 发送 ${question.length} 字问题`,
    }));
    const waitStart = Date.now();
    let waitError = null;
    try {
      await page.waitForFunction(
        (n) => (window.__lctxBotEvents || []).length > n,
        baseline,
        { timeout: 180000, polling: 250 },
      );
    } catch (e) {
      waitError = String(e?.message || e).slice(0, 300);
    }
    await sleep(900);
    const events = await page.evaluate(() => (window.__lctxBotEvents || []).map((e) => ({ ...e })));
    const ev = events[baseline] || events[events.length - 1] || null;
    rec.latencyMs = Date.now() - t0;
    await scrollChatBottom(page);
    rec.screenshots.push(await shot(page, `${caseKey}-${waitError ? 'error' : '3-reply'}.png`, {
      caseKey, step: waitError ? 'reply_timeout' : 'bot_reply',
      note: ev ? (waitError ? `等待回复异常：${waitError}` : `Agent 真实回复已渲染（msgId=${ev.msgId}）`) : '未捕获到回复 DOM 事件',
    }));
    rec.reply = ev ? { msgId: ev.msgId, domText: ev.domText, content: ev.content, arrivedAt: new Date(ev.t).toISOString() } : null;
    rec.waitError = waitError;
    if (waitError && !ev) rec.error = `wait_timeout: ${waitError}`;
    rec.sentAt = new Date(t0).toISOString();
    rec.finishedAt = nowIso();
  } catch (e) {
    rec.error = String(e?.stack || e).slice(0, 1500);
    rec.finishedAt = nowIso();
    try {
      await scrollChatBottom(page);
      rec.screenshots.push(await shot(page, `${caseKey}-error.png`, {
        caseKey, step: 'scenario_error', note: `场景异常现场：${String(e?.message || e).slice(0, 120)}`,
      }));
    } catch {}
  } finally {
    await ctx.close().catch(() => {});
    const webmFiles = fs.existsSync(tmpDir) ? fs.readdirSync(tmpDir).filter((f) => f.endsWith('.webm')) : [];
    const src = webmFiles.length ? path.join(tmpDir, webmFiles[0]) : null;
    if (src && fs.existsSync(src)) {
      const destName = `${caseKey}.webm`;
      const dest = path.join(VIDEO_DIR, destName);
      fs.copyFileSync(src, dest);
      rec.video = {
        file: destName,
        relative: `videos/${destName}`,
        bytes: fs.statSync(dest).size,
        recordedFrom: rec.startedAt,
        recordedTo: rec.finishedAt,
        wallClockSeconds: Math.round((Date.parse(rec.finishedAt) - Date.parse(rec.startedAt)) / 100) / 10,
        resolution: '1440x960',
        format: 'WebM (Playwright recordVideo)',
      };
      fs.rmSync(tmpDir, { recursive: true, force: true });
    }
    run.results[caseKey] = rec;
    run.finishedAt = nowIso();
    saveRun();
    console.log(`DONE ${caseKey} gid=${entry.groupId} error=${rec.error ? 'YES' : 'NO'} reply=${rec.reply ? 'YES' : 'NO'} latency=${rec.latencyMs}ms shots=${rec.screenshots.length} video=${rec.video?.bytes || 0}B`);
  }
}

async function main() {
  const entries = Object.values(prepared.cases).sort((a, b) => a.index - b.index).filter((e) => !onlySet || onlySet.has(e.case_key));
  console.log(`record cases=${entries.length} out=${OUT_DIR}`);
  const browser = await chromium.launch({ headless: true });
  try {
    const storageState = await loginOwner(browser);
    for (const entry of entries) {
      const prev = run.results[entry.case_key];
      if (prev && prev.reply && !prev.error && !onlySet) {
        console.log(`SKIP ${entry.case_key} already recorded`);
        continue;
      }
      await recordCase(browser, storageState, entry);
    }
    run.finishedAt = nowIso();
    saveRun();
  } finally {
    await browser.close().catch(() => {});
  }
}

main().catch((e) => {
  console.error('FATAL', e?.stack || e);
  process.exitCode = 1;
});
