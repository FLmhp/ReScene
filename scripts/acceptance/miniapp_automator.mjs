// Sign in to the built mini program in the WeChat devtools simulator with a password,
// then walk the bottom navigation. Class names come from apps/miniapp/src/pages/index.
import { mkdirSync, writeFileSync } from 'node:fs';
import path from 'node:path';
import automator from 'miniprogram-automator';

const args = Object.fromEntries(
  process.argv.slice(2).reduce((acc, cur, i, all) => {
    if (cur.startsWith('--')) acc.push([cur.slice(2), all[i + 1]]);
    return acc;
  }, []),
);
const port = Number(args.port ?? 9420);
const out = args.out ?? '.';
mkdirSync(out, { recursive: true });

const email = process.env.RESCENE_MINIAPP_EMAIL;
const password = process.env.RESCENE_MINIAPP_PASSWORD;
const steps = [];
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function step(name, fn) {
  try {
    await fn();
    steps.push({ name, ok: true });
    console.log('ok', name);
  } catch (error) {
    steps.push({ name, ok: false, error: String(error?.message ?? error) });
    console.log('fail', name, String(error?.message ?? error));
  }
}

const mp = await automator.connect({ wsEndpoint: `ws://127.0.0.1:${port}` });

await step('01-password-form', async () => {
  const page = await mp.currentPage();
  // leave the code-login screen if the previous run left it open
  const back = await page.$('.auth-switch-text + .auth-link, .auth-link');
  const codeHeading = await page.$('.auth-title');
  const title = codeHeading ? await codeHeading.text() : '';
  if (!title.includes('登录') || title.includes('验证码')) {
    const links = await page.$$('.auth-link');
    if (links.length) await links[links.length - 1].tap();
    await sleep(1200);
  }
  const current = await mp.currentPage();
  const inputs = await current.$$('input');
  if (inputs.length < 2) throw new Error(`expected 2 inputs, saw ${inputs.length}`);
  await inputs[0].input(String(email));
  await inputs[1].input(String(password));
  await sleep(500);
  await mp.screenshot({ path: path.join(out, '01-login.png') });
});

await step('02-signed-in', async () => {
  const page = await mp.currentPage();
  const submit = await page.$('.auth-primary');
  if (!submit) throw new Error('auth-primary button missing');
  await submit.tap();
  await sleep(7000);
  await mp.screenshot({ path: path.join(out, '02-projects.png') });
  const data = await page.data();
  writeFileSync(path.join(out, 'page-state.json'), JSON.stringify(data, null, 2), 'utf8');
  if (data && data.authError) throw new Error(String(data.authError));
});

await step('03-notifications', async () => {
  const page = await mp.currentPage();
  const items = await page.$$('.bottom-nav-item');
  if (items.length < 3) throw new Error(`bottom nav items: ${items.length}`);
  await items[1].tap();
  await sleep(2500);
  await mp.screenshot({ path: path.join(out, '03-notifications.png') });
});

await step('04-settings', async () => {
  const page = await mp.currentPage();
  const items = await page.$$('.bottom-nav-item');
  await items[2].tap();
  await sleep(2500);
  await mp.screenshot({ path: path.join(out, '04-settings.png') });
});

await step('05-projects-again', async () => {
  const page = await mp.currentPage();
  const items = await page.$$('.bottom-nav-item');
  await items[0].tap();
  await sleep(2000);
  await mp.screenshot({ path: path.join(out, '05-projects-final.png') });
});

writeFileSync(
  path.join(out, 'summary.json'),
  JSON.stringify({ steps, endpoint: `ws://127.0.0.1:${port}`, at: new Date().toISOString() }, null, 2),
  'utf8',
);
await mp.disconnect();
console.log(JSON.stringify({ steps }));
