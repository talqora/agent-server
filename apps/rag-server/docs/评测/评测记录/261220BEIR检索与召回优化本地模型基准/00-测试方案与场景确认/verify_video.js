// 校验 WebM 录屏可被 Chromium 解码（duration/readyState/error）
const fs = require('fs');
const { chromium } = require('/Users/jaytu/.npm/_npx/41b79885fbdb2a18/node_modules/playwright');
(async () => {
  const file = process.argv[2];
  if (!file) throw new Error('missing video');
  const data = fs.readFileSync(file).toString('base64');
  const browser = await chromium.launch({ headless: true });
  const page = await browser.newPage();
  await page.setContent('<video id="v" muted></video>');
  const result = await page.evaluate(async (b64) => {
    const v = document.getElementById('v');
    v.src = 'data:video/webm;base64,' + b64;
    await new Promise((resolve) => {
      const done = () => resolve(null);
      v.onloadedmetadata = done;
      v.onerror = done;
      setTimeout(done, 8000);
    });
    return { duration: v.duration, readyState: v.readyState, error: v.error ? String(v.error.code) : null, width: v.videoWidth, height: v.videoHeight };
  }, data);
  await browser.close();
  console.log(JSON.stringify(result));
})().catch((e) => { console.error('VERIFY_FAILED', e); process.exit(1); });
