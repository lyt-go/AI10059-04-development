import { chromium } from 'playwright';
try {
  const browser = await chromium.launch({ headless: true, args: ['--no-sandbox'] });
  const page = await browser.newPage();
  await page.setContent('<h1>ok</h1>');
  console.log('LAUNCH_OK', await page.textContent('h1'));
  await browser.close();
} catch (e) { console.error('LAUNCH_FAIL', e.message.split('\n')[0]); process.exit(1); }
