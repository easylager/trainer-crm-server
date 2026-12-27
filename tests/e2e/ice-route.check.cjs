/* node tests/e2e/ice-route.check.cjs (Playwright). Страницы и SVG с диска, Telegram и API изолированы. */
'use strict';
const { chromium } = require('playwright');
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const base = path.resolve(__dirname, '../..');
const manifest = require('../../data/ice-route.json');
const model = require('../../static/webapp/ice-route/model.js');

async function run(browser) {
  const page = await browser.newPage({ viewport: { width: 375, height: 812 }, isMobile: true, hasTouch: true });
  page.setDefaultTimeout(4500);
  const errors = [], posts = [];
  const stamp = Date.now();
  const iso = minutes => new Date(stamp + minutes * 60000).toISOString();
  let elapsed = 0;
  const rinks = manifest.map(r => ({
    ...r, rink_id: r.id, arena_id: 100 + r.id, center: [53.9, 27.5], visits: 0, badges: [],
    rewards: r.rewards.map((title, i) => {
      const threshold = [1, 3, 5, 10, 20][i];
      return { title, threshold, file: `badges/${String(r.id).padStart(2, '0')}/${String(threshold).padStart(2, '0')}.svg` };
    }),
    sessions: [{ starts_at: iso(-5), ends_at: iso(50), session_id: 888, kind: 'public_skate', active_now: true }],
  }));
  const profile = { crowns: [], titles: [] };
  page.on('pageerror', error => errors.push(error.message));
  await page.addInitScript(() => {
    window.Telegram = { WebApp: {
      initData: 'test-account', initDataUnsafe: { user: { allows_write_to_pm: true } },
      ready() {}, expand() {}, onEvent() {}, isVersionAtLeast() { return true; },
      LocationManager: {
        isInited: false, isLocationAvailable: false,
        init(cb) { this.isInited = this.isLocationAvailable = true; cb(); },
        getLocation(cb) { cb({ latitude: 53.9, longitude: 27.5, horizontal_accuracy: 12 }); },
      },
    } };
  });
  await page.route('**/*', route => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin !== 'https://glide.test') return route.abort();
    const p = url.pathname;
    const json = data => route.fulfill({ json: data });
    if (p.startsWith('/api/')) {
      if (/\/(ice-route|hockey\/profile)/.test(p) && request.headers()['x-telegram-init-data'] !== 'test-account') {
        errors.push('missing auth ' + p);
      }
      if (p.endsWith('/client/me')) return json({ name: 'Максим', city: 'Минск', rows: { family: { people: [{ active: true }] } } });
      if (p.endsWith('/hockey/profile')) return json(profile);
      if (p.endsWith('/ice-route/summary')) return json(model.stats(rinks));
      if (p.endsWith('/ice-route')) {
        const id = url.searchParams.get('arena_id');
        return json({ rinks: id ? rinks.filter(r => r.arena_id === Number(id)) : rinks, server_time: iso(elapsed) });
      }
      if (p.endsWith('/ice-route/checkin')) {
        const body = request.postDataJSON();
        posts.push(body);
        const r = rinks.find(r => r.arena_id === body.arena_id);
        if (body.mode === 'training' && !r.pending_training) {
          r.pending_training = { started_at: iso(0), confirm_from: iso(30), expires_at: iso(180) };
          return json({ status: 'pending', pending_training: r.pending_training });
        }
        if (body.mode === 'training') r.pending_training = null;
        r.visits++;
        const new_badge = r.rewards.find(b => b.threshold === r.visits) || null;
        if (new_badge) r.badges.push(new_badge);
        return json({ status: 'counted', visits: r.visits, session_id: body.session_id || null, new_badge });
      }
      if (p === '/api/public/arenas/100') return json({ id: 100, name: rinks[0].name, venue_type: 'ice', has_skating: true });
      return json({ items: [], days: [], groups: [] });
    }
    const source = p.startsWith('/static/') ? p : '/static' + p;
    const file = path.join(base, source + (request.resourceType() === 'document' ? '.html' : ''));
    if (!file.startsWith(path.join(base, 'static/')) || !fs.existsSync(file)) return route.abort();
    return route.fulfill({ path: file });
  });

  const click = action => page.locator(`dialog [data-ir="${action}"]`).first().click();
  const entry = act => page.locator(`[data-act="${act}"]`);
  const shot = async name => {
    assert.equal(await page.evaluate(() => {
      const el = document.querySelector('dialog.ir') || document.documentElement;
      return el.scrollWidth > el.clientWidth;
    }), false, name);
    if (process.env.IR_SHOTS) await page.screenshot({ animations: 'disabled', path: path.join(process.env.IR_SHOTS, name + '.png') });
  };
  try {
    await page.goto('https://glide.test/webapp/client-me');
    await entry('route').getByText('Отметь первый визит на катке').waitFor();
    await shot('me');
    await entry('route').click();
    await page.locator('.ir-pin').first().waitFor();
    assert.equal(await page.locator('.ir-pin').count(), 13);
    await shot('map');
    await page.selectOption('#ir-city', '');
    assert.equal(await page.locator('.ir-row').count(), 49);
    await shot('by');
    await click('rink:0');
    await shot('rink');
    await click('invite');
    await page.fill('#ir-date', '2027-01-02T17:00');
    assert.match(await page.inputValue('#ir-message'), /02\.01\.2027 в 17:00 по Минску/);
    await click('back');
    await click('check:888');
    await page.getByText('Новая награда!').waitFor();
    assert.equal(posts[0].session_id, 888);
    assert.equal(posts[0].accuracy, 12);
    await click('export');
    await page.locator('#ir-preview img').waitFor();
    assert.equal(await page.locator('#ir-preview img').evaluate(img => img.naturalWidth), 800);
    await shot('png');
    await click('close');
    assert.match(await entry('route').textContent(), /1 визит/);
    assert.match(await entry('awards').textContent(), /1 награда/);
    await entry('awards').click();
    await page.locator('.ir-shelf__tile').first().waitFor();
    assert.equal(await page.locator('.ir-shelf__tile').count(), 49);
    await shot('awards');
    await click('export');
    await page.locator('#ir-preview img').waitFor();
    await click('back');
    await click('game');
    await page.getByText('Пока без корон').waitFor();
    assert.equal(await page.locator('.ir-plq').count(), 2);
    await shot('game');
    await click('close');

    await page.goto('https://glide.test/webapp/arena?ref=100');
    await page.locator('#ir-arena button').waitFor();
    await shot('catalog');
    await page.click('#ir-arena button');
    await click('training');
    await click('check');
    await page.getByText('Первый замер сохранён').waitFor();
    await shot('pending');
    await click('close');
    elapsed = 31;
    await page.reload();
    await page.click('#ir-arena button');
    await page.getByText('Подтвердить тренировку', { exact: true }).click();
    await page.getByText('Визит засчитан!').waitFor();
    assert.equal(posts.length, 3);
    assert.ok(posts.slice(1).every(b => b.mode === 'training' && !('session_id' in b)));
    await click('close');
    assert.match(await page.locator('#ir-arena').textContent(), /2 визита/);

    profile.crowns.push({ kind: 'league_month', league_name: 'Лига <друзей>', period: '2026-12' });
    profile.titles.push({ season: '2025/26' });
    await page.goto('https://glide.test/webapp/client-me');
    await page.setViewportSize({ width: 320, height: 640 });
    await page.evaluate(() => {
      window.Telegram.WebApp.colorScheme = 'dark';
      window.__applyClientMiniAppTheme();
    });
    await entry('awards').getByText('3 награды').waitFor();
    await entry('awards').click();
    await click('game');
    await page.locator('.ir-plq', { hasText: 'Лиги' }).getByText('1', { exact: true }).waitFor();
    await page.getByText('Знаток сезона 2025/26').waitFor();
    await shot('crowns');
    assert.deepEqual(errors, []);
  } catch (e) {
    console.error(errors, (await page.locator('body').innerText()).slice(-650));
    throw e;
  }
}

(async () => {
  const browser = await chromium.launch();
  try { await run(browser); } finally { await browser.close(); }
  console.log('Ice route OK');
})();
