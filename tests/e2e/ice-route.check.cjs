/* node tests/e2e/ice-route.check.cjs (Playwright). Страницы и SVG с диска, Telegram и API изолированы. */
'use strict';
const { chromium, webkit } = require('playwright');
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const base = path.resolve(__dirname, '../..');
const manifest = require('../../data/ice-route.json');
const centers = require('../fixtures/ice_route_centers.json');
const model = require('../../static/webapp/ice-route/model.js');

async function run(browser) {
  const page = await browser.newPage({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true });
  page.setDefaultTimeout(4500);
  const errors = [], posts = [];
  const stamp = Date.now();
  const iso = minutes => new Date(stamp + minutes * 60000).toISOString();
  let elapsed = 0;
  let failViews = false, holdReload, holdSummary, sixMedals = false, rejectWith = null;
  const rinks = manifest.map(r => ({
    ...r, rink_id: r.id, arena_id: 100 + r.id, center: centers[r.id], visits: 0, badges: [],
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
        getLocation(cb) {
          const deliver = () => cb({ latitude: 53.9, longitude: 27.5, horizontal_accuracy: 12 });
          if (window.delayGPS) window.deliverGPS = deliver;
          else deliver();
        },
      },
    } };
  });
  await page.route('**/*', async route => {
    const request = route.request();
    const url = new URL(request.url());
    // WebKit routes blob: through Playwright too. Let it decode our in-memory PNG.
    if (url.protocol === 'blob:' && url.origin === 'https://glide.test') return route.continue();
    if (url.origin !== 'https://glide.test') return route.abort();
    const p = url.pathname;
    if (failViews && p.endsWith('/ice-route/views.js')) return route.abort();
    const json = data => route.fulfill({ json: data });
    if (p.startsWith('/api/')) {
      if (/\/(ice-route|hockey\/profile)/.test(p) && request.headers()['x-telegram-init-data'] !== 'test-account') {
        errors.push('missing auth ' + p);
      }
      if (p.endsWith('/client/me')) return json({ name: 'Максим', city: 'Минск', rows: { family: { people: [{ active: true }] } } });
      if (p.endsWith('/hockey/profile')) return json(profile);
      if (p.endsWith('/ice-route/summary')) {
        const snapshot = model.stats(rinks);
        if (holdSummary) await holdSummary;
        if (sixMedals) snapshot.preview = rinks.slice(0, 6).map(r => ({ file: r.rewards[0].file, visits: 12 }));
        return json(snapshot);
      }
      if (p.endsWith('/ice-route')) {
        if (holdReload) await holdReload;
        const id = url.searchParams.get('arena_id');
        return json({ rinks: id ? rinks.filter(r => r.arena_id === Number(id)) : rinks, server_time: iso(elapsed) });
      }
      if (p.endsWith('/ice-route/checkin')) {
        const body = request.postDataJSON();
        if (rejectWith) return route.fulfill({ status: 422, json: { detail: rejectWith } });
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
      if (p === '/api/public/arenas/101') return json({ id: 101, name: rinks[1].name, venue_type: 'ice', has_skating: false });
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
    // The route screen loads only on tap, and a failed load can be retried.
    failViews = true;
    await page.goto('https://glide.test/webapp/client-me');
    await page.locator('#meRoot [data-block="header"]').waitFor();
    await entry('route').waitFor();
    assert.equal(await page.evaluate(() => !!window.IceRouteModel || !!window.CatalogGeoModel), false);
    assert.match(await page.locator('.ir-medal img').first().getAttribute('src'), /\.svg\?v=\d+$/);
    const failed = page.waitForEvent('requestfailed', req => req.url().includes('/ice-route/views.js'));
    await entry('route').click();
    await failed;
    await page.waitForFunction(() => !!window.IceRouteShare);
    assert.equal(await page.locator('dialog.ir').count(), 0);
    failViews = false;
    await page.waitForTimeout(100);
    await entry('route').click();
    await page.locator('.ir-pin').first().waitFor();

    let releaseSummary, releaseReload;
    holdSummary = new Promise(resolve => { releaseSummary = resolve; });
    const summarySent = page.waitForRequest(req => req.url().endsWith('/ice-route/summary'));
    await page.goto('https://glide.test/webapp/client-me');
    await summarySent;
    await entry('route').waitFor();
    await shot('me');
    await entry('route').click();
    await page.locator('.ir-pin').first().waitFor();
    const map = page.locator('.ir-map-stage');
    const pins = page.locator('.ir-pin');
    async function checkMap(name) {
      await map.evaluate(async el => {
        await document.fonts.ready;
        const img = new Image();
        img.src = getComputedStyle(el).backgroundImage.slice(5, -2);
        await img.decode();
      });
      const issues = await map.evaluate(el => {
        const bounds = el.getBoundingClientRect();
        const buttons = [...el.querySelectorAll('button, a')];
        const boxes = buttons.map(b => b.getBoundingClientRect());
        return buttons.filter((button, i) => {
          const b = boxes[i], label = button.querySelector('b');
          return b.left < bounds.left || b.right > bounds.right || b.top < bounds.top || b.bottom > bounds.bottom ||
            (label && label.scrollWidth > label.clientWidth) ||
            boxes.some((a, j) => i !== j && a.left < b.right && a.right > b.left && a.top < b.bottom && a.bottom > b.top);
        }).map(b => b.innerText);
      });
      assert.deepEqual(issues, [], name);
      await shot(name);
    }
    await checkMap('minsk');
    const groups = page.locator('.ir-pin[data-ir^="group:"]');
    assert.equal(await groups.count(), 2);
    for (const [i, name] of ['minsk-arena', 'minsk-center'].entries()) {
      const ids = (await groups.nth(i).getAttribute('data-ir')).slice(6).split(',');
      await groups.nth(i).tap();
      await checkMap(name);
      assert.equal(await pins.count(), ids.length);
      await pins.first().tap();
      await page.locator('.ir-title--rink').waitFor();
      await click('back');
      await click('back');
    }
    await page.selectOption('#ir-city', 'Гродно');
    await checkMap('grodno');
    await page.selectOption('#ir-city', 'Гомель');
    await checkMap('gomel');
    await page.selectOption('#ir-city', '');
    assert.equal(await page.locator('.ir-row').count(), 49);
    await checkMap('by');
    await map.getByText('Брестская').tap();
    await page.getByText('Брест', { exact: true }).tap();
    await checkMap('brest');
    assert.equal(await pins.count(), 2);
    await pins.first().tap();
    await page.locator('.ir-title--rink').waitFor();
    await click('back');
    assert.equal(await page.locator('#ir-city').inputValue(), 'Брест');
    await page.selectOption('#ir-city', 'Минск');
    await click('rink:0');
    await shot('rink');
    assert.match(await page.textContent('#ir-title'), new RegExp(rinks[0].name));
    assert.equal(await page.locator('dialog [data-ir="reload"], dialog [data-ir="awards"], dialog a[target="_blank"]').count(), 0);
    assert.equal(await page.locator('dialog [data-ir="arena"]').count(), 1);
    await click('invite');
    await page.fill('#ir-date', '2027-01-02T17:00');
    assert.match(await page.inputValue('#ir-message'), /02\.01\.2027 в 17:00 по Минску/);
    await click('back');
    // Schedule refresh finishes while the native permission prompt is open.
    holdReload = new Promise(resolve => { releaseReload = resolve; });
    const requested = page.waitForRequest(req => req.url().endsWith('/ice-route'));
    await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
    await requested;
    await page.evaluate(() => { window.delayGPS = true; });
    await click('check:888');
    const refreshed = page.waitForResponse(res => res.url().endsWith('/ice-route'));
    releaseReload();
    holdReload = null;
    await (await refreshed).finished();
    await page.evaluate(() => window.deliverGPS());
    await page.getByText('Новая награда!').waitFor();
    const stale = page.waitForResponse(res => res.url().endsWith('/ice-route/summary'));
    releaseSummary();
    holdSummary = null;
    await (await stale).finished();
    assert.equal(posts[0].session_id, 888);
    assert.equal(posts[0].accuracy, 12);
    await click('export');
    await page.locator('#ir-preview img').waitFor();
    assert.equal(await page.locator('#ir-preview img').evaluate(async img => { await img.decode(); return img.naturalWidth; }), 800);
    await shot('png');
    await click('close');
    assert.match(await entry('route').textContent(), /1 визит/);
    assert.equal(await entry('awards').locator('.ir-awards-card__n').textContent(), '1');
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
    await page.locator('dialog [data-ir="training"]').waitFor();
    assert.equal(await page.locator('dialog [data-ir="arena"], dialog [data-ir="invite"]').count(), 0);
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
    await page.click('#ir-arena button');
    await click('route');
    await click('rink:1');
    await click('arena');
    await page.waitForURL(/\/webapp\/arena\?ref=101&init_data=test-account/);
    await page.locator('#ir-arena button').waitFor();

    // Геолокация: отказы и запасной путь через navigator.geolocation.
    await page.goto('https://glide.test/webapp/client-me');
    await entry('route').click();
    await click('rink:1');
    const notice = page.locator('#ir-notice');
    const gps = (mode, web) => page.evaluate(([mode, web]) => {
      const lm = window.Telegram.WebApp.LocationManager;
      lm.openSettings = () => { window.settingsOpened = true; };
      lm.isAccessRequested = true;
      lm.isAccessGranted = mode !== 'denied';
      lm.getLocation = cb => cb(mode === 'denied' || mode === 'fail' ? null
        : { latitude: 53.9, longitude: 27.5, horizontal_accuracy: mode === 'none' ? null : mode === 'poor' ? 140 : 12 });
      Object.defineProperty(navigator, 'geolocation', { configurable: true, value: {
        getCurrentPosition(ok, fail, opts) {
          window.webOpts = opts;
          if (!web) return fail({ code: 2 });
          ok({ coords: { latitude: 53.9, longitude: 27.5, accuracy: web.accuracy }, timestamp: Date.now() - (web.age || 0) });
        },
      } });
    }, [mode, web]);
    const before = posts.length;
    await gps('denied');
    await click('check:888');
    await click('settings');
    assert.equal(await page.evaluate(() => window.settingsOpened), true);
    await gps('poor', { accuracy: 150 });
    await click('check:888');
    await notice.getByText(/слишком неточная/).waitFor();
    await gps('none', { accuracy: 10, age: 120000 });
    await click('check:888');
    await notice.getByText(/устаревшую/).waitFor();
    await gps('fail');
    await click('check:888');
    await notice.getByText(/Не получилось определить/).waitFor();
    assert.equal(posts.length, before);
    for (const code of ['outside_rink', 'ambiguous_arena', 'impossible_travel', 'stale_location']) {
      rejectWith = code;
      await gps('ok');
      await click('check:888');
      await notice.getByText(model.errors[code]).waitFor();
    }
    rejectWith = null;
    await gps('none', { accuracy: 9 });
    await click('check:888');
    await page.getByText('Новая награда!').waitFor();
    assert.equal(posts[posts.length - 1].accuracy, 9);
    assert.deepEqual(await page.evaluate(() => [window.webOpts.enableHighAccuracy, window.webOpts.maximumAge]), [true, 0]);
    await click('back');
    await page.getByText(/засчитан$/).first().waitFor();
    assert.equal(await page.locator('dialog [data-ir="check:888"]').count(), 0);
    await click('close');

    profile.crowns.push({ kind: 'league_month', league_name: 'Лига <друзей>', period: '2026-12' });
    profile.titles.push({ season: '2025/26' });
    await page.goto('https://glide.test/webapp/client-me');
    await page.setViewportSize({ width: 320, height: 640 });
    await page.evaluate(() => {
      window.Telegram.WebApp.colorScheme = 'dark';
      window.__applyClientMiniAppTheme();
    });
    await entry('awards').locator('.ir-awards-card__n', { hasText: /^4$/ }).waitFor();
    await entry('awards').click();
    await click('game');
    await page.locator('.ir-plq', { hasText: 'Лиги' }).getByText('1', { exact: true }).waitFor();
    await page.getByText('Знаток сезона 2025/26').waitFor();
    await shot('crowns');
    await click('close');
    profile.crowns = [];
    profile.titles = [];
    sixMedals = true;
    await page.addInitScript(() => {
      HTMLDialogElement.prototype.showModal = undefined;
      HTMLDialogElement.prototype.close = undefined;
      Array.prototype.at = undefined;
    });
    await page.reload();
    const pills = entry('awards').locator('.ir-pill');
    await pills.nth(5).waitFor();
    for (const width of [320, 375, 430]) {
      await page.setViewportSize({ width, height: 640 });
      assert.equal(await pills.last().evaluate(pill => {
        const bounds = pill.closest('.ir-awards-card__row').getBoundingClientRect();
        const rect = pill.getBoundingClientRect();
        return rect.right <= bounds.right && rect.top >= bounds.top;
      }), true, 'last medal clipped at ' + width);
    }
    await entry('route').click();
    await page.locator('dialog.ir-fallback .ir-pin').first().waitFor();
    await click('rink:0');
    await click('back');
    await click('close');
    await entry('awards').click();
    await page.locator('.ir-shelf__tile').first().waitFor();
    await click('close');
    assert.deepEqual(errors, []);
  } catch (e) {
    console.error(errors, (await page.locator('body').innerText()).slice(-650));
    throw e;
  }
}

(async () => {
  const browser = await (process.env.IR_BROWSER === 'webkit' ? webkit : chromium).launch();
  try { await run(browser); } finally { await browser.close(); }
  console.log('Ice route OK');
})();
