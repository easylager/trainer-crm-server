'use strict';

const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const M = require('../../static/webapp/ice-route/model.js');
const geo = require('../../static/webapp/catalog-geo-model.js');
const route = path.resolve(__dirname, '../../static/webapp/ice-route');

function rink() {
  return {
    rink_id: 0, arena_id: 42, visits: 0, badges: [], city: 'Минск', name: 'Каток', address: 'Парк',
    rewards: [1, 3, 5, 10, 20].map(threshold => ({ threshold })),
  };
}

test('все 245 рисунков доступны по путям из API', () => {
  const files = new Set();
  for (let i = 0; i < 49; i++) {
    for (const b of rink().rewards) {
      const file = path.join(route, 'badges', String(i).padStart(2, '0'), String(b.threshold).padStart(2, '0') + '.svg');
      assert.match(fs.readFileSync(file, 'utf8'), /^<svg/);
      files.add(file);
    }
  }
  assert.equal(files.size, 245);
});

test('порядок коллекции, счётчики и следующий порог следуют ответу сервера', () => {
  const a = rink(), b = rink();
  M.applyResult(b, { status: 'counted', visits: 1, session_id: 7, new_badge: b.rewards[0] });
  assert.equal(M.collection([a, b])[0], b);
  assert.equal(M.next(b), 'Ещё 2 визита до награды');
  M.applyResult(b, { status: 'counted', visits: 2, session_id: 8, new_badge: null });
  assert.equal(M.next(b), 'Ещё 1 визит до награды');
  assert.deepEqual(M.stats([a, b]), { visits: 2, rinks_unlocked: 1, rinks_total: 2, badges_unlocked: 1, badges_total: 10 });
  assert.equal(M.hockeyCount({ crowns: [{}, {}], titles: [{}] }), 3);
  assert.equal(M.hockeyCount({ crowns: [], titles: [] }), 0);
  assert.equal(M.next({ ...b, visits: 20 }), 'Все награды собраны');
});

test('окно подтверждения тренировки, пересечение с сеансом и границы времени', () => {
  const r = rink();
  const start = '2026-12-27T08:00Z', end = '2026-12-27T10:30Z';
  M.applyResult(r, { status: 'pending', pending_training: { confirm_from: start, expires_at: end } });
  assert.equal(r.visits, 0);
  r.sessions = [{ starts_at: start, ends_at: end }];
  assert.equal(M.training(r, Date.parse(start) - 1), 'wait');
  assert.equal(M.training(r, Date.parse(start)), 'confirm');
  assert.equal(M.active(r, Date.parse(start)).length, 1);
  assert.equal(M.active(r, Date.parse(end)).length, 0);
  M.applyResult(r, { status: 'counted', session_id: 7, visits: 1, new_badge: r.rewards[0] });
  assert.equal(M.training(r, Date.parse(end)), 'confirm');
  assert.equal(M.training(r, Date.parse(end) + 1), 'start');
  M.applyResult(r, { status: 'counted', session_id: null, visits: 2 });
  assert.equal(r.pending_training, null);
});

test('Telegram передаёт реальную точность, без точности или доступа визит не отправляется', () => {
  const loc = { latitude: 53, longitude: 27, horizontal_accuracy: 22 };
  const telegram = { LocationManager: { isInited: true, getLocation(cb) { cb(loc); } } };
  geo.requestLocation({ telegram }, fix => {
    assert.equal(fix.accuracy, 22);
    assert.ok(Number.isFinite(fix.timestamp));
    assert.deepEqual(M.checkin(rink(), 'training', undefined, fix), {
      mode: 'training', arena_id: 42, latitude: 53, longitude: 27, accuracy: 22,
      measured_at: new Date(fix.timestamp).toISOString(),
    });
  });
  for (const accuracy of [null, undefined, 0, 101]) {
    assert.throws(() => M.checkin(rink(), 'mass', 1, { status: 'granted', accuracy }), /poor_accuracy/);
  }
  assert.throws(() => M.checkin(rink(), 'mass', 1, { status: 'denied' }), /denied/);
  for (const accuracy of [61, 80, 100]) {
    assert.equal(M.checkin(rink(), 'mass', 1, { status: 'granted', accuracy, lat: 53, lon: 27, timestamp: Date.now() }).accuracy, accuracy);
  }
  assert.equal(M.MAX_ACCURACY, 100);
  assert.match(M.errors.poor_accuracy, /до 100 м/);
});

test('веб-замер без кэша сохраняет timestamp и id выбранного сеанса', () => {
  let result;
  const navigator = { geolocation: { getCurrentPosition(ok, fail, opts) {
    assert.equal(opts.maximumAge, 0);
    assert.equal(opts.enableHighAccuracy, true);
    ok({ coords: { latitude: 53, longitude: 27, accuracy: 10 }, timestamp: 1234 });
  } } };
  geo.requestLocation({ navigator, maximumAgeMs: 0, enableHighAccuracy: true }, fix => {
    result = M.checkin(rink(), 'mass', 51, fix);
  });
  assert.equal(result.session_id, 51);
  assert.equal(Date.parse(result.measured_at), 1234);
});

test('приглашение не меняет выбранное местное время', () => {
  assert.match(M.invitation(rink(), '2027-01-01T00:15'), /01\.01\.2027 в 00:15 по Минску/);
  assert.match(M.invitation(rink(), ''), /выберем сеанс/);
});

test('каждый из 245 значков несёт эмблему своего катка', { skip: !fs.existsSync(path.resolve(__dirname, '../../.prototype/ice-route/app/badges.js')) }, () => {
  const vm = require('node:vm');
  const badgesSrc = fs.readFileSync(path.resolve(__dirname, '../../.prototype/ice-route/app/badges.js'), 'utf8');
  const belarusSrc = fs.readFileSync(path.resolve(__dirname, '../../.prototype/ice-route/app/belarus.js'), 'utf8');
  const from = belarusSrc.indexOf('[', belarusSrc.indexOf('const regions ='));
  let depth = 0, to = from;
  for (; to < belarusSrc.length; to++) {
    if (belarusSrc[to] === '[') depth++;
    else if (belarusSrc[to] === ']' && --depth === 0) break;
  }
  const regions = vm.runInNewContext(belarusSrc.slice(from, to + 1));
  const { emblems, badge } = vm.runInNewContext(
    badgesSrc + '\nregions.forEach(r => emblems.push(\'<path d="\' + r.path + \'"/>\'));\n({ emblems, badge })',
    { regions },
  );
  assert.equal(emblems.length, 49);
  assert.equal(new Set(emblems).size, 49);
  const stages = [1, 3, 5, 10, 20];
  for (let i = 0; i < 49; i++) {
    stages.forEach((stage, t) => {
      const file = path.join(route, 'badges', String(i).padStart(2, '0'), String(stage).padStart(2, '0') + '.svg');
      const expected = decodeURIComponent(badge(i, t, false).replace(/^data:image\/svg\+xml;charset=utf-8,/, ''));
      assert.equal(fs.readFileSync(file, 'utf8'), expected, file);
    });
  }
  assert.match(fs.readFileSync(path.join(route, 'badges/00/01.svg'), 'utf8'), /M-25 5Q-16 -23/);
});

const vm = require('node:vm');

function telegramWithoutAccuracy(accuracy, web) {
  const calls = { web: 0, options: null };
  const telegram = { LocationManager: { isInited: true, getLocation(cb) {
    cb({ latitude: 53, longitude: 27, ...(accuracy === undefined ? {} : { horizontal_accuracy: accuracy }) });
  } } };
  const navigator = web && { geolocation: { getCurrentPosition(ok, fail, opts) {
    calls.web++;
    calls.options = opts;
    if (web === 'denied') return fail({ code: 1, PERMISSION_DENIED: 1 });
    ok({ coords: { latitude: 53.1, longitude: 27.1, accuracy: 15 }, timestamp: 5000 });
  } } };
  return { calls, deps: { telegram, navigator, maximumAgeMs: 0, enableHighAccuracy: true } };
}

test('Telegram без точности: чекин перепроверяет замер через navigator.geolocation', () => {
  for (const accuracy of [undefined, null, 0, -1]) {
    const { calls, deps } = telegramWithoutAccuracy(accuracy, 'ok');
    let fix;
    geo.requestLocation({ ...deps, requireAccuracy: true }, result => { fix = result; });
    assert.equal(calls.web, 1, String(accuracy));
    assert.equal(calls.options.enableHighAccuracy, true);
    assert.equal(calls.options.maximumAge, 0);
    assert.equal(fix.source, 'web');
    assert.equal(M.checkin(rink(), 'mass', 7, fix).accuracy, 15);
  }
});

test('без requireAccuracy и при нормальной точности Telegram поведение прежнее', () => {
  let plain = telegramWithoutAccuracy(undefined, 'ok');
  let fix;
  geo.requestLocation(plain.deps, result => { fix = result; });
  assert.equal(plain.calls.web, 0);
  assert.equal(fix.source, 'telegram');
  assert.equal(fix.accuracy, undefined);

  const good = telegramWithoutAccuracy(18, 'ok');
  geo.requestLocation({ ...good.deps, requireAccuracy: true }, result => { fix = result; });
  assert.equal(good.calls.web, 0);
  assert.equal(fix.source, 'telegram');
  assert.equal(fix.accuracy, 18);

  const noWeb = telegramWithoutAccuracy(null, null);
  geo.requestLocation({ ...noWeb.deps, requireAccuracy: true }, result => { fix = result; });
  assert.equal(fix.source, 'telegram');
  assert.throws(() => M.checkin(rink(), 'mass', 7, fix), /poor_accuracy/);

  const denied = telegramWithoutAccuracy(0, 'denied');
  geo.requestLocation({ ...denied.deps, requireAccuracy: true }, result => { fix = result; });
  assert.equal(fix.status, 'granted');
  assert.equal(fix.source, 'telegram');
  assert.throws(() => M.checkin(rink(), 'mass', 7, fix), /poor_accuracy/);
});

test('Telegram без точности и отказ веб-геолокации дают poor_accuracy', () => {
  const { deps } = telegramWithoutAccuracy(undefined, 'denied');
  let fix;
  geo.requestLocation({ ...deps, requireAccuracy: true, maxAccuracy: 100 }, result => { fix = result; });
  assert.throws(() => M.checkin(rink(), 'mass', 7, fix), /poor_accuracy/);
});

test('молчащий LocationManager в каталоге не держит запрос вечно', () => {
  for (const [granted, wait] of [[true, 10000], [false, 60000]]) {
    const results = [];
    let late, delay;
    geo.requestLocation({
      telegram: { LocationManager: { isInited: true, isAccessGranted: granted, getLocation(cb) { late = cb; } } },
      setTimeout: (fn, ms) => { delay = ms; fn(); return 1; },
    }, r => results.push(r));
    assert.equal(delay, wait);
    late({ latitude: 53, longitude: 27 });
    assert.equal(results.length, 1);
    assert.equal(results[0].status, 'error');
  }
});

test('«Страница катка» с другой арены уводит на нужную арену с init_data', () => {
  const shell = { webappBasePath: () => '/webapp/', withInit: url => url + '&init_data=abc' };
  assert.equal(M.arenaHop('arena?ref=7', '/webapp/arena', shell), '/webapp/arena?ref=7&init_data=abc');
  assert.equal(M.arenaHop('arena?ref=7', '/webapp/client-me', shell), null);
  assert.equal(M.arenaHop('client-support', '/webapp/arena', shell), null);
  assert.match(fs.readFileSync(path.join(route, 'main.js'), 'utf8'), /M\.arenaHop\(path, location\.pathname, shell\)/);
});

test('порог награды согласован с числом визитов', () => {
  assert.equal(M.needed(1), 'нужен 1 визит');
  assert.equal(M.needed(3), 'нужно 3 визита');
  assert.equal(M.needed(5), 'нужно 5 визитов');
  assert.equal(M.needed(21), 'нужен 21 визит');
});

test('время замера переводится на часы сервера, если часы телефона спешат', () => {
  const fix = { status: 'granted', lat: 53, lon: 27, accuracy: 10, timestamp: Date.parse('2026-12-27T20:00:30Z') };
  const offset = Date.parse('2026-12-27T20:00:00Z') - Date.parse('2026-12-27T20:00:30Z');
  assert.equal(M.checkin(rink(), 'mass', 1, fix, offset).measured_at, '2026-12-27T20:00:00.000Z');
  assert.equal(M.checkin(rink(), 'mass', 1, fix).measured_at, '2026-12-27T20:00:30.000Z');
  assert.equal(M.checkin(rink(), 'mass', 1, fix, undefined).measured_at, '2026-12-27T20:00:30.000Z');
  const main = fs.readFileSync(path.join(route, 'main.js'), 'utf8');
  assert.match(main, /M\.checkin\(r, mode, session, fix, offset\)/);
  assert.match(main, /requireAccuracy: true/);
});

function loadEntry() {
  const added = [];
  const document = {
    currentScript: { getAttribute: name => name === 'src' ? '/static/webapp/ice-route/entry.js?v=123' : null },
    documentElement: { style: { setProperty() {} } },
    createElement: tag => ({ tag, remove() {} }),
    head: { appendChild: el => added.push(el) },
    getElementById: () => null,
  };
  const context = { document, location: { href: 'x', search: '' }, addEventListener() {}, RuText: require('../../static/webapp/ru-text.js') };
  context.window = context;
  vm.runInNewContext(fs.readFileSync(path.join(route, 'entry.js'), 'utf8'), context);
  return { context, added };
}

function loadViews() {
  const { context } = loadEntry();
  context.IceRouteModel = M;
  vm.runInNewContext(fs.readFileSync(path.join(route, 'share.js'), 'utf8'), context);
  vm.runInNewContext(fs.readFileSync(path.join(route, 'views.js'), 'utf8'), context);
  return context.IceRouteViews;
}

test('страницы грузят только вход маршрута, а экран догружается по нажатию с той же меткой', () => {
  for (const page of ['client-me.html', 'arena.html']) {
    const html = fs.readFileSync(path.join(route, '..', page), 'utf8');
    assert.match(html, /ice-route\/entry\.js\?v=\d+/);
    assert.match(html, /ice-route\/entry\.css\?v=\d+/);
    assert.doesNotMatch(html, /ice-route\/(main|views|model|share)\.js|ice-route\/style\.css|catalog-geo-model|kto-kogo-model/);
  }
  const { context, added } = loadEntry();
  assert.equal(added.length, 0);
  assert.equal(context.IceRouteEntry.asset('badges/00/01.svg'), '/static/webapp/ice-route/badges/00/01.svg?v=123');
  context.IceRoute.open('route');
  context.IceRoute.open('route');
  assert.deepEqual(added.map(el => el.src || el.href), [
    '/static/webapp/ice-route/style.css?v=123',
    '/static/webapp/catalog-geo-model.js?v=123',
    '/static/webapp/kto-kogo-model.js?v=123',
    '/static/webapp/ice-route/model.js?v=123',
    '/static/webapp/ice-route/share.js?v=123',
    '/static/webapp/ice-route/views.js?v=123',
    '/static/webapp/ice-route/main.js?v=123',
  ]);
  context.IceRouteModel = M;
  vm.runInNewContext(fs.readFileSync(path.join(route, 'share.js'), 'utf8'), context);
  assert.equal(context.IceRouteShare.asset('map.svg'), '/static/webapp/ice-route/map.svg?v=123');
});

test('счётчик «Награды» на вкладке «Я» не пропадает, если загрузилась только одна из сводок', () => {
  const V = loadViews();
  const summary = { visits: 3, rinks_unlocked: 2, rinks_total: 49, badges_unlocked: 2, preview: [] };
  const profile = { crowns: [{ kind: 'league_month' }], titles: [{}] };
  assert.match(V.entries(summary, undefined, undefined), /ir-awards-card__n">2</);
  assert.match(V.entries(undefined, profile, []), /ir-awards-card__n">2</);
  assert.match(V.entries(summary, profile, []), /ir-awards-card__n">4</);
  assert.match(V.entries({ ...summary, badges_unlocked: 0 }, undefined, undefined), /Пока пусто/);
  assert.doesNotMatch(V.entries(undefined, undefined, undefined), /ir-awards-card__n">\d|Пока пусто/);
  assert.match(V.entries(summary, profile, []), /<strong>Награды<\/strong>/);
  assert.doesNotMatch(V.entries(summary, profile, []), /Ачивк/i);
});

test('строка медальонов «Награды» помещается на узком экране', () => {
  const css = fs.readFileSync(path.join(route, 'entry.css'), 'utf8');
  assert.match(css, /\.ir-awards-card__row \{[^}]*overflow: hidden/);
  assert.match(css, /\.ir-awards-card\s*\{[^}]*min-width: 0/);
  assert.match(css, /\.ir-awards-card \.ir-medal \{ flex: 0 1 48px; min-width: 0; \}/);
  assert.match(css, /\.ir-awards-card \.ir-more \{ flex: none; \}/);
});

test('экспорт PNG: canShare в try/catch, в Telegram без ссылки blob на скачивание', () => {
  const main = fs.readFileSync(path.join(route, 'main.js'), 'utf8');
  assert.match(main, /try \{\s*canShare = !!navigator\.canShare/);
  assert.match(main, /inTelegram \? '' : `<a class="ir-btn" href="\$\{fileUrl\}" download="Glide\.png"/);
  assert.doesNotMatch(main, /\$\{navigator\.canShare/);
});

test('стенд «Кто кого» догружает клубы, если их ещё нет', () => {
  const main = fs.readFileSync(path.join(route, 'main.js'), 'utf8');
  const load = main.slice(main.indexOf('async function loadHockey()'), main.indexOf('function content('));
  assert.match(load, /if \(!entry\.clubs\) \{[\s\S]*api\('hockey\/clubs'\)/);
  assert.match(main, /\|\| \(!entry\.clubs && !clubsTried\)\) loadHockey\(\)/);
});

test('у каждой серверной ошибки чекина есть понятный текст', () => {
  const source = fs.readFileSync(path.resolve(__dirname, '../../src/application/ice_route.py'), 'utf8');
  const codes = new Set([...source.matchAll(/CheckinError\(([^)]*)\)/g)].flatMap(m => [...m[1].matchAll(/"(\w+)"/g)].map(c => c[1])));
  assert.ok(codes.size >= 10);
  for (const code of [...codes, ...Object.values(geo.GEO_STATUS).filter(s => s !== 'granted'), 'network', 'invalid', 'rate_limited', 'auth']) {
    assert.ok(M.errors[code], code);
  }
});

test('тексты маршрута без длинных тире и рудиментов прототипа', () => {
  for (const file of ['entry.js', 'main.js', 'views.js', 'model.js', 'share.js']) {
    const text = fs.readFileSync(path.join(route, file), 'utf8');
    assert.doesNotMatch(text, /—/, file);
    assert.doesNotMatch(text, /Обновить расписание|Открыть в Glide|Все ачивки/, file);
  }
});

test('старый Telegram и обычный браузер сразу идут в navigator.geolocation', () => {
  let fix;
  const telegram = { isVersionAtLeast: () => false, LocationManager: { isInited: false, isLocationAvailable: false, init() {}, getLocation() {} } };
  const navigator = { geolocation: { getCurrentPosition(ok) { ok({ coords: { latitude: 53, longitude: 27, accuracy: 8 }, timestamp: 1 }); } } };
  geo.requestLocation({ telegram, navigator }, result => { fix = result; });
  assert.equal(fix.source, 'web');
});

test('сбой или молчание Telegram при чекине переключается на navigator.geolocation', () => {
  const navigator = { geolocation: { getCurrentPosition(ok) { ok({ coords: { latitude: 53, longitude: 27, accuracy: 8 }, timestamp: 1 }); } } };
  const run = (LocationManager, extra = {}) => {
    let fix;
    geo.requestLocation({ telegram: { LocationManager }, navigator, requireAccuracy: true, maxAccuracy: 100, ...extra }, r => { fix = r; });
    return fix;
  };
  assert.equal(run({ isInited: true, getLocation(cb) { cb(null); } }).source, 'web');
  assert.equal(run({ isInited: true, getLocation() { throw new Error('x'); } }).source, 'web');
  assert.equal(run({ isInited: false, init() {}, getLocation() {} }, { setTimeout: fn => { fn(); return 1; } }).source, 'web');
  assert.equal(run({ isInited: true, isAccessGranted: true, getLocation() {} }, { setTimeout: fn => { fn(); return 1; } }).source, 'web');
  assert.equal(run({ isInited: true, getLocation(cb) { cb({ latitude: 53, longitude: 27, horizontal_accuracy: 140 }); } }).accuracy, 8);
  const denied = run({ isInited: true, isAccessRequested: true, isAccessGranted: false, getLocation(cb) { cb(null); }, openSettings() {} });
  assert.equal(denied.status, 'denied');
  assert.equal(denied.canOpenSettings, true);
});

test('устаревший замер и засчитанный сеанс', () => {
  assert.equal(M.isStale({ timestamp: 100000 }, 150000), false);
  assert.equal(M.isStale({ timestamp: 100000 }, 170000), true);
  const r = { ...rink(), sessions: [{ session_id: 5 }] };
  M.applyResult(r, { status: 'counted', session_id: 5, visits: 1 });
  assert.equal(r.sessions[0].counted, true);
  assert.equal(M.localInput('2026-12-28T18:10:00Z'), '2026-12-28T21:10');
});

test('каток без координат не предлагает чекин, а страница катка скрыта на самой арене', () => {
  const V = loadViews();
  const now = Date.parse('2026-12-28T18:30:00Z');
  const r = { ...rink(), center: [53, 27], url: 'https://glideclub.by/p/x',
    sessions: [{ session_id: 1, starts_at: '2026-12-28T18:00:00Z', ends_at: '2026-12-28T19:00:00Z' }] };
  const page = V.rink(r, { mode: 'mass' }, now);
  assert.match(page, /data-ir="arena"/);
  assert.match(page, /data-ir="check:1"/);
  const here = V.rink(r, { mode: 'mass', onArena: true }, now);
  assert.doesNotMatch(here, /data-ir="(arena|invite)"/);
  const lost = V.rink({ ...r, center: null }, { mode: 'mass' }, now);
  assert.doesNotMatch(lost, /data-ir="check/);
  assert.ok(lost.includes(M.errors.missing_coordinates));
  const hidden = V.rink({ ...r, arena_id: null, center: null }, { mode: 'mass' }, now);
  assert.doesNotMatch(hidden, /data-ir="(arena|check)/);
  const done = V.rink({ ...r, sessions: [{ ...r.sessions[0], counted: true }] }, { mode: 'mass' }, now);
  assert.doesNotMatch(done, /data-ir="check/);
});

test('приглашение на выбранный сеанс ведёт на /p/...?s= и не трогает /c/', () => {
  const r = { ...rink(), url: 'https://glideclub.by/p/minsk/zamok', sessions: [
    { session_id: 11, starts_at: '2026-12-28T18:10:00Z' },
    { session_id: 12, starts_at: '2026-12-28T20:00:00Z' },
    { session_id: 13, starts_at: '2026-12-28T20:00:00Z' },
  ] };
  assert.equal(M.inviteSlot(r, '2026-12-28T21:10', 11), 11);
  assert.equal(M.inviteSlot(r, '2026-12-28T21:10', null), 11);
  assert.equal(M.inviteSlot(r, '2026-12-28T23:00', 13), 13);
  assert.equal(M.inviteSlot(r, '2026-12-28T23:00', null), null);
  assert.equal(M.inviteSlot(r, '2026-12-28T22:00', 11), null);
  assert.equal(M.inviteSlot(r, '', 11), null);
  assert.equal(M.inviteUrl(r, 11), 'https://glideclub.by/p/minsk/zamok?s=11');
  assert.equal(M.inviteUrl(r, null), r.url);
  assert.equal(M.inviteUrl({ url: 'https://glideclub.by/p/minsk/zamok?src=tg#x' }, 5), 'https://glideclub.by/p/minsk/zamok?src=tg&s=5#x');
  assert.equal(M.inviteUrl({ url: 'https://glideclub.by/p/minsk/zamok?s=1' }, 5), 'https://glideclub.by/p/minsk/zamok?s=5');
  assert.equal(M.inviteUrl({ url: 'https://glideclub.by/c/luninec' }, 5), 'https://glideclub.by/c/luninec');
  assert.equal(M.inviteUrl({ url: 'не ссылка' }, 5), 'не ссылка');
});

test('отправка приглашения передаёт ссылку на выбранный сеанс', async () => {
  const { context } = loadEntry();
  context.IceRouteModel = M;
  context.URLSearchParams = URLSearchParams;
  let shared;
  context.Telegram = { WebApp: { initData: 'x', openTelegramLink: link => { shared = new URL(link).searchParams.get('url'); } } };
  vm.runInNewContext(fs.readFileSync(path.join(route, 'share.js'), 'utf8'), context);
  const r = { ...rink(), url: 'https://glideclub.by/p/minsk/zamok', sessions: [{ session_id: 7, starts_at: '2026-12-28T18:10:00Z' }] };
  context.IceRouteShare.invite(r, '2026-12-28T21:10', 7);
  assert.equal(shared, 'https://glideclub.by/p/minsk/zamok?s=7');
  context.IceRouteShare.invite(r, '');
  assert.equal(shared, r.url);
  context.Telegram = undefined;
  context.navigator = { share: async data => { shared = data.url; } };
  await context.IceRouteShare.invite(r, '2026-12-28T21:10', 7);
  assert.equal(shared, 'https://glideclub.by/p/minsk/zamok?s=7');
});

function linkedEntry(href) {
  const { context, added } = loadEntry();
  const url = new URL(href);
  context.location = { href: url.href, search: url.search };
  context.URL = URL;
  context.URLSearchParams = URLSearchParams;
  context.Telegram = { WebApp: { initData: 'x' } };
  context.fetch = () => new Promise(() => {});
  const replaced = [];
  context.history = { state: null, replaceState: (_, __, next) => {
    replaced.push(next);
    const u = new URL(next);
    context.location.href = u.href;
    context.location.search = u.search;
  } };
  const opened = [];
  for (const name of ['CatalogGeoModel', 'KtoKogoModel', 'IceRouteModel', 'IceRouteShare', 'IceRouteViews']) context[name] = {};
  context.IceRouteScreen = { open: (...args) => opened.push(args) };
  return { context, added, replaced, opened };
}

test('ссылка ?ice_route= на вкладке «Я» один раз открывает чекин этого катка', async () => {
  const { context, added, replaced, opened } = linkedEntry('https://glide.example/webapp/client-me?ice_route=0&init_data=a#tgWebAppData=b');
  context.IceRoute.refreshMe(() => {});
  assert.deepEqual(replaced, ['https://glide.example/webapp/client-me?init_data=a#tgWebAppData=b']);
  added[0].onload();
  await new Promise(r => setImmediate(r));
  assert.deepEqual(opened, [['checkin', 0, undefined]]);
  context.IceRoute.refreshMe(() => {});
  await new Promise(r => setImmediate(r));
  assert.equal(opened.length, 1);
});

test('без ссылки или с кривой ссылкой маршрут сам не открывается', () => {
  for (const query of ['', '?ice_route=', '?ice_route=abc', '?x_ice_route=3']) {
    const { context, added, replaced } = linkedEntry('https://glide.example/webapp/client-me' + query);
    context.IceRoute.refreshMe(() => {});
    assert.equal(added.length, 0, query);
    assert.equal(replaced.length, 0, query);
  }
});

async function screen(rinks, now) {
  const { context } = loadEntry();
  context.IceRouteModel = M;
  vm.runInNewContext(fs.readFileSync(path.join(route, 'share.js'), 'utf8'), context);
  vm.runInNewContext(fs.readFileSync(path.join(route, 'views.js'), 'utf8'), context);
  const nodes = {};
  const node = sel => nodes[sel] || (nodes[sel] = { value: '', textContent: '', focus() {}, classList: { add() {}, remove() {} } });
  const chips = rinks[0].sessions.map(s => ({ dataset: { ir: 'slot:' + s.session_id }, setAttribute(k, v) { this[k] = v; } }));
  const handlers = {};
  const dialog = {
    innerHTML: '', scrollTop: 0, setAttribute() {}, showModal() {}, close() {}, remove() {},
    classList: { add() {} },
    addEventListener: (type, fn) => { handlers[type] = fn; },
    querySelector: node,
    querySelectorAll: sel => sel === '.ir-chip' ? chips : [],
  };
  Object.assign(context.document, {
    createElement: () => dialog, body: { appendChild() {} }, addEventListener() {},
    documentElement: { classList: { add() {}, remove() {} } },
  });
  context.Telegram = { WebApp: { initData: 'x' } };
  context.fetch = async () => ({ ok: true, status: 200, json: async () => ({ server_time: now, rinks }) });
  context.setTimeout = () => 0;
  context.clearTimeout = () => {};
  const sent = [];
  context.IceRouteShare = { ...context.IceRouteShare, invite: (...args) => sent.push(args) };
  vm.runInNewContext(fs.readFileSync(path.join(route, 'main.js'), 'utf8'), context);
  const click = key => handlers.click({ target: { closest: () => ({ dataset: { ir: key } }) } });
  const open = async (...args) => {
    context.IceRouteScreen.open(...args);
    await new Promise(r => setImmediate(r));
  };
  return { dialog, node, chips, handlers, click, open, sent };
}

test('экран checkin открывает массовое катание катка поверх маршрута', async () => {
  const r = { ...rink(), center: [53, 27], url: 'https://glideclub.by/p/minsk/zamok',
    pending_training: { confirm_from: '2026-12-28T19:00:00Z', expires_at: '2026-12-28T21:00:00Z' },
    sessions: [{ session_id: 9, starts_at: '2026-12-28T18:00:00Z', ends_at: '2026-12-28T19:00:00Z' }] };
  const s = await screen([r], '2026-12-28T18:05:00Z');
  await s.open('checkin', 0);
  assert.match(s.dialog.innerHTML, /data-ir="check:9"/);
  assert.doesNotMatch(s.dialog.innerHTML, /Каток пока недоступен/);
  await s.click('back');
  assert.match(s.dialog.innerHTML, /Ледовый маршрут/);
});

test('«Назад» с чекина по ссылке открывает маршрут города этого катка', async () => {
  const sessions = [{ session_id: 9, starts_at: '2026-12-28T18:00:00Z', ends_at: '2026-12-28T19:00:00Z' }];
  const minsk = { ...rink(), center: [53, 27], sessions };
  const gomel = { ...rink(), rink_id: 20, arena_id: 77, city: 'Гомель', name: 'Гомельский', center: [52, 31], sessions };
  const s = await screen([minsk, gomel], '2026-12-28T18:05:00Z');
  await s.open('checkin', 20);
  await s.click('back');
  assert.match(s.dialog.innerHTML, /<option selected>Гомель<\/option>/);
  assert.doesNotMatch(s.dialog.innerHTML, /<option selected>Минск<\/option>/);
});

test('выбор сеанса в приглашении подставляет ?s= в текст и в отправку', async () => {
  const r = { ...rink(), center: [53, 27], url: 'https://glideclub.by/p/minsk/zamok', sessions: [
    { session_id: 21, starts_at: '2026-12-28T19:00:00Z', ends_at: '2026-12-28T20:00:00Z' },
    { session_id: 22, starts_at: '2026-12-28T19:00:00Z', ends_at: '2026-12-28T20:00:00Z' },
  ] };
  const s = await screen([r], '2026-12-28T18:05:00Z');
  await s.open('checkin', 0);
  await s.click('invite');
  await s.click('slot:22');
  assert.match(s.node('#ir-message').value, /\nhttps:\/\/glideclub\.by\/p\/minsk\/zamok\?s=22$/);
  assert.deepEqual(s.chips.map(c => c['aria-pressed']), ['false', 'true']);
  await s.click('send');
  assert.deepEqual(s.sent[0].slice(1), ['2026-12-28T22:00', 22]);
  s.handlers.input({ target: { id: 'ir-date', value: '2026-12-28T23:30' } });
  assert.match(s.node('#ir-message').value, /\nhttps:\/\/glideclub\.by\/p\/minsk\/zamok$/);
});

// «Я на катке»: расстояние, ближайшие катки и три исхода поиска.
const dLat = m => m / 111300;
const place = (id, name, north, extra = {}) => ({
  ...rink(), rink_id: id, arena_id: 100 + id, name, center: [53 + dLat(north), 27], sessions: [], ...extra,
});

test('расстояние до катка считается как на сервере при чекине', () => {
  assert.equal(M.distanceMetres(53.9, 27.5, 53.9, 27.5), 0);
  assert.ok(Math.abs(M.distanceMetres(53 + dLat(250), 27, 53, 27) - 250) < 0.01);
  const east = M.distanceMetres(53, 27.01, 53, 27);
  assert.ok(Math.abs(east - 0.01 * 111300 * Math.cos(53 * Math.PI / 180)) < 0.01);
  const py = fs.readFileSync(path.resolve(__dirname, '../../src/application/ice_route.py'), 'utf8');
  assert.match(py, /hypot\(\(latitude - lat\) \* 111300, \(longitude - lon\) \* 111300 \* cos\(radians\(lat\)\)\)/);
});

test('ближайшие катки: без координат и закрытые на сезон пропускаются, порядок по расстоянию', () => {
  const rows = [place(1, 'Дальний', 5000), place(2, 'Близкий', 100), { ...place(3, 'Без точки', 0), center: null },
    place(4, 'Закрыт', 10, { season_closed: true }), place(5, 'Кривой', 0, { center: [53] })];
  const sorted = M.nearestRinks(rows, 53, 27);
  assert.deepEqual(sorted.map(x => x.rink.name), ['Близкий', 'Дальний']);
  assert.ok(Math.abs(sorted[0].metres - 100) < 0.01);
});

test('расстояние пишется по-русски: метры до километра, дальше километры с запятой', () => {
  assert.equal(M.formatDistance(124), '120 м');
  assert.equal(M.formatDistance(0), '0 м');
  assert.equal(M.formatDistance(996), '1 км');
  assert.equal(M.formatDistance(1400), '1,4 км');
  assert.equal(M.formatDistance(2000), '2 км');
  assert.equal(M.formatDistance(12340), '12 км');
});

test('исход «Я на катке»: один каток рядом, два рядом, недалеко и далеко', () => {
  const one = M.locateOutcome([place(1, 'А', 120), place(2, 'Б', 900)], 53, 27);
  assert.equal(one.kind, 'open');
  assert.equal(one.rink.name, 'А');
  const two = M.locateOutcome([place(1, 'А', 120), place(2, 'Б', -200), place(3, 'В', 2000)], 53, 27);
  assert.equal(two.kind, 'choice');
  assert.deepEqual(two.items.map(x => x.rink.name), ['А', 'Б']);
  const near = M.locateOutcome([place(1, 'А', 1400)], 53, 27);
  assert.equal(near.kind, 'near');
  assert.equal(M.formatDistance(near.metres), '1,4 км');
  assert.equal(M.locateOutcome([place(1, 'А', 299)], 53, 27).kind, 'open');
  assert.equal(M.locateOutcome([place(1, 'А', 20000)], 53, 27).kind, 'near');
  assert.equal(M.locateOutcome([place(1, 'А', 20100)], 53, 27).kind, 'far');
});

test('тихий замер в Telegram только при уже выданном доступе', async () => {
  const calls = [];
  const tgWith = flags => ({ initData: 'x', LocationManager: { isInited: true, isLocationAvailable: true, isAccessGranted: true, ...flags,
    getLocation(cb) { calls.push('get'); cb({ latitude: 53, longitude: 27 }); } } });
  assert.deepEqual(await M.silentFix({ telegram: tgWith({}) }), { lat: 53, lon: 27 });
  for (const flags of [{ isAccessGranted: false }, { isAccessGranted: undefined }, { isLocationAvailable: false }, { isInited: false }]) {
    assert.equal(await M.silentFix({ telegram: tgWith(flags) }), null, JSON.stringify(flags));
  }
  assert.equal(await M.silentFix({ telegram: { initData: 'x' }, navigator: { permissions: { query: async () => ({ state: 'granted' }) },
    geolocation: { getCurrentPosition() { calls.push('web'); } } } }), null);
  assert.deepEqual(calls, ['get']);
});

test('тихий замер в браузере только при granted, иначе getCurrentPosition не вызывается', async () => {
  let web = 0;
  const nav = state => ({ permissions: state === 'none' ? undefined : { query: async () => ({ state }) },
    geolocation: { getCurrentPosition(ok) { web++; ok({ coords: { latitude: 53.5, longitude: 27.5 } }); } } });
  assert.deepEqual(await M.silentFix({ navigator: nav('granted') }), { lat: 53.5, lon: 27.5 });
  for (const state of ['prompt', 'denied', 'none']) assert.equal(await M.silentFix({ navigator: nav(state) }), null);
  assert.equal(await M.silentFix({ navigator: { geolocation: nav('granted').geolocation } }), null);
  assert.equal(web, 1);
});

async function routeScreen(rinks, { fix, silent } = {}) {
  const { context } = loadEntry();
  context.IceRouteModel = M;
  vm.runInNewContext(fs.readFileSync(path.join(route, 'share.js'), 'utf8'), context);
  vm.runInNewContext(fs.readFileSync(path.join(route, 'views.js'), 'utf8'), context);
  const handlers = {};
  const status = { innerHTML: '' };
  const dialog = {
    innerHTML: '', scrollTop: 0, setAttribute() {}, showModal() {}, close() {}, remove() {},
    classList: { add() {} }, addEventListener: (type, fn) => { handlers[type] = fn; },
    querySelector: sel => sel === '.ir-near' ? status : ({ textContent: '', classList: { add() {}, remove() {} }, focus() {} }),
    querySelectorAll: () => [],
  };
  Object.assign(context.document, {
    createElement: () => dialog, body: { appendChild() {} }, addEventListener() {},
    documentElement: { classList: { add() {}, remove() {} } },
  });
  context.Telegram = silent ? undefined : { WebApp: { initData: 'x' } };
  context.URLSearchParams = URLSearchParams;
  context.fetch = async () => ({ ok: true, status: 200, json: async () => ({ server_time: '2026-12-28T18:05:00Z', rinks }) });
  let requests = 0;
  context.CatalogGeoModel = { requestLocation(deps, done) { requests++; if (fix) done(fix); } };
  context.navigator = silent || {};
  context.setTimeout = () => 0;
  context.clearTimeout = () => {};
  vm.runInNewContext(fs.readFileSync(path.join(route, 'main.js'), 'utf8'), context);
  const click = key => handlers.click({ target: { closest: () => ({ dataset: { ir: key } }) } });
  context.IceRouteScreen.open('route', undefined, 'Минск');
  for (let i = 0; i < 5; i++) await new Promise(r => setImmediate(r));
  return { dialog, status, click, requests: () => requests, opened: () => context.IceRouteScreen.isOpen() };
}

const settle = async () => { for (let i = 0; i < 5; i++) await new Promise(r => setImmediate(r)); };
const granted = north => ({ status: 'granted', lat: 53 + dLat(north), lon: 27, accuracy: 20, timestamp: Date.now() });

test('на маршруте есть кнопка «Я на катке» под картой, без запроса геопозиции при открытии', async () => {
  const s = await routeScreen([place(1, 'А', 100)]);
  assert.match(s.dialog.innerHTML, /data-ir="locate"/);
  assert.match(s.dialog.innerHTML, /Я на катке/);
  assert.ok(s.dialog.innerHTML.indexOf('ir-map') < s.dialog.innerHTML.indexOf('data-ir="locate"'));
  assert.ok(s.dialog.innerHTML.indexOf('data-ir="locate"') < s.dialog.innerHTML.indexOf('ir-card'));
  assert.equal(s.requests(), 0);
  assert.doesNotMatch(s.dialog.innerHTML, /Ты у катка/);
});

test('«Я на катке»: один каток в 300 м открывает его сразу', async () => {
  const s = await routeScreen([place(1, 'Чижовка', 150), place(2, 'Другой', 3000)], { fix: granted(0) });
  await s.click('locate');
  await settle();
  assert.match(s.dialog.innerHTML, /ir-title--rink" tabindex="-1"><span>Чижовка/);
});

test('«Я на катке»: два катка в 300 м дают выбор с расстоянием в метрах', async () => {
  const s = await routeScreen([place(1, 'Первый', 120), place(2, 'Второй', -210)], { fix: granted(0) });
  await s.click('locate');
  await settle();
  assert.match(s.status.innerHTML, /Рядом несколько катков/);
  assert.match(s.status.innerHTML, /Первый<\/strong><span class="ir-note">Минск · 120 м/);
  assert.match(s.status.innerHTML, /Второй<\/strong><span class="ir-note">Минск · 210 м/);
});

test('«Я на катке»: ближайший каток от 300 м до 20 км показывается карточкой', async () => {
  const s = await routeScreen([place(1, 'Олимпик', 1400), place(2, 'Дальний', 8000)], { fix: granted(0) });
  await s.click('locate');
  await settle();
  assert.match(s.status.innerHTML, /<strong>Ближайший каток<\/strong>/);
  assert.match(s.status.innerHTML, /data-ir="rink:1"[^>]*>[\s\S]*?Олимпик<\/strong><span class="ir-note">Минск · 1,4 км/);
  assert.doesNotMatch(s.status.innerHTML, /Дальний<\/strong><span class="ir-note">Минск · 8/);
});

test('«Я на катке»: дальше 20 км спокойная строка, при ошибке GPS подсказка и поддержка', async () => {
  const far = await routeScreen([place(1, 'Ледовый', 34000, { city: 'Борисов' })], { fix: granted(0) });
  await far.click('locate');
  await settle();
  assert.match(far.status.innerHTML, /Ближайший каток: Ледовый \(Борисов\), 34 км/);

  const denied = await routeScreen([place(1, 'А', 100)], { fix: { status: 'denied' } });
  await denied.click('locate');
  await settle();
  assert.match(denied.status.innerHTML, /Включи геолокацию, чтобы определить каток рядом/);
  assert.doesNotMatch(denied.status.innerHTML, /client-support/);
  assert.doesNotMatch(denied.status.innerHTML, /is-error/);

  const failed = await routeScreen([place(1, 'А', 100)], { fix: { status: 'error' } });
  await failed.click('locate');
  await settle();
  assert.match(failed.status.innerHTML, /Включи геолокацию, чтобы определить каток рядом/);
  assert.match(failed.status.innerHTML, /href="\/webapp\/client-support"/);
});

test('тихая подсказка «Ты у катка» появляется только рядом с катком и ведёт на него', async () => {
  const grantedNav = north => ({ permissions: { query: async () => ({ state: 'granted' }) },
    geolocation: { getCurrentPosition: ok => ok({ coords: { latitude: 53 + dLat(north), longitude: 27 } }) } });

  const s = await routeScreenBrowser([place(1, 'Минск-Арена', 80)], grantedNav(0));
  assert.match(s.status.innerHTML, /Ты у катка «Минск-Арена» · Отметиться/);
  await s.click('rink:1');
  assert.match(s.dialog.innerHTML, /ir-title--rink/);

  const away = await routeScreenBrowser([place(1, 'Минск-Арена', 900)], grantedNav(0));
  assert.doesNotMatch(away.status.innerHTML, /Ты у катка/);

  let asked = 0;
  const prompt = await routeScreenBrowser([place(1, 'Минск-Арена', 80)], { permissions: { query: async () => ({ state: 'prompt' }) },
    geolocation: { getCurrentPosition() { asked++; } } });
  assert.equal(asked, 0);
  assert.doesNotMatch(prompt.status.innerHTML, /Ты у катка/);
});

async function routeScreenBrowser(rinks, nav) {
  const s = await routeScreen(rinks, { silent: nav });
  return s;
}

// География маршрута из каталога Glide. Для отметки на катке приложение
// всегда использует ответ API, эти координаты нужны только проверкам.
const centers = require('../fixtures/ice_route_centers.json');
const places = require('../../data/ice-route.json').map(r => ({
  ...rink(), rink_id: r.id, name: r.name, city: r.city, address: r.address, center: centers[r.id],
}));

test('на карте страны шесть областей, у каждого катка есть область и карта города', () => {
  const country = M.routeMap('', places);
  assert.equal(country.pins.length, 6);
  assert.equal(country.points.length, places.length);
  const ids = rows => rows.map(r => r.rink_id).sort((a, b) => a - b);
  assert.deepEqual(ids(country.pins.flatMap(p => p.rows)), ids(places));
  for (const city of new Set(places.map(r => r.city))) {
    const rows = places.filter(r => r.city === city);
    const map = M.routeMap(city, rows);
    assert.deepEqual(ids(map.pins.flatMap(p => p.rows)), ids(rows), city);
    assert.ok(fs.existsSync(path.join(route, map.file)), city);
    for (const p of map.pins) {
      assert.ok(p.x >= p.left && p.x <= p.left + p.width && p.y >= p.top && p.y <= p.top + 36);
      assert.ok(!map.pins.some(q => q !== p && p.left < q.left + q.width &&
        q.left < p.left + p.width && Math.abs(p.top - q.top) < 36), city);
    }
  }
});

test('плотные группы Минска раскрываются на картах с отдельными кнопками катков', () => {
  const map = M.routeMap('Минск', places.filter(r => r.city === 'Минск'));
  const groups = map.pins.filter(p => p.rows.length > 1);
  assert.equal(groups.length, 2);
  for (const group of groups) {
    const detail = M.detailMap(group.rows);
    assert.ok(fs.existsSync(path.join(route, detail.file)));
    assert.equal(detail.pins.length, group.rows.length);
    assert.ok(detail.pins.every(p => p.rows.length === 1));
  }
  assert.equal(M.shortName({ rink_id: 999, name: 'Очень длинное название нового катка' }), 'Очень длинное наз…');
});

test('метка следует за координатами, совпавшие точки доступны списком, неизвестные не выдумываются', () => {
  const a = { ...places[0], center: [53.895, 27.529] };
  const b = { ...places[1], center: a.center };
  const map = M.routeMap('Минск', [a, b]);
  assert.equal(map.pins.length, 1);
  assert.deepEqual(map.pins[0].rows, [a, b]);
  assert.equal(map.pins[0].x, 178);
  assert.equal(map.pins[0].y, 160);
  assert.equal(M.detailMap([a, b]), null);
  assert.equal(M.routeMap('Новый город', [a]), null);
  const noCenter = { ...a, center: null };
  assert.equal(M.routeMap('Минск', [noCenter, { ...b, center: [0, 0] }]), null);
  const html = loadViews().route([noCenter], { city: 'Минск' });
  assert.doesNotMatch(html, /ir-map-stage/);
  assert.match(html, /data-ir="rink:0"/);
  assert.match(html, /data-ir="locate"/);
});

test('карта загружает одну местную подложку, имя и статус входят в кнопку катка', () => {
  const V = loadViews();
  const rows = [{ ...places[0], visits: 1, badges: [rink().rewards[0]] }, places[1], places[21]];
  const html = V.route(rows, { city: 'Минск' });
  assert.match(html, /id="ir-city"/);
  assert.match(html, /1 из 2 катков/);
  assert.match(html, /maps\/minsk\.webp\?v=123/);
  assert.doesNotMatch(html, /\/tile\/|arcgisonline|brest\.webp|ir-pin__lbl|🔒/);
  assert.match(html, /class="ir-pin is-visited[^"]*" data-ir="rink:0"[^>]*уже был[^>]*>[^]*?<b>Немига<\/b>/);
  assert.match(html, /class="ir-pin[^"]*" data-ir="rink:1"[^>]*ещё не был[^>]*>[^]*?<b>ТЦ Замок<\/b>/);
  assert.match(html, /data-ir="locate"/);

  const brest = V.route(rows, { city: 'Брест' });
  assert.match(brest, /0 из 1 катка/);
  assert.match(brest, /maps\/brest\.webp/);
  assert.match(brest, />Ледовый дворец</);
  const by = V.route(rows, { city: '' });
  assert.match(by, /maps\/by\.webp/);
  assert.match(by, /data-ir="region:/);
  assert.doesNotMatch(by, /maps\/(minsk|brest)/);
});

test('отметка визита открывается до начала сеанса и закрывается после его конца', async () => {
  const s = { session_id: 9, starts_at: '2026-12-28T18:00:00Z', ends_at: '2026-12-28T19:00:00Z',
    checkin_from: '2026-12-28T17:50:00Z', checkin_until: '2026-12-28T19:10:00Z' };
  const r = { ...rink(), center: [53, 27], url: 'https://glideclub.by/p/minsk/zamok', sessions: [s] };
  for (const [at, open] of [
    ['2026-12-28T17:49:59Z', false], ['2026-12-28T17:50:00Z', true],
    ['2026-12-28T18:00:00Z', true], ['2026-12-28T19:00:00Z', true],
    ['2026-12-28T19:09:59Z', true], ['2026-12-28T19:10:00Z', false],
  ]) {
    assert.equal(M.active(r, Date.parse(at)).length, open ? 1 : 0, at);
    const page = await screen([r], at);
    await page.open('checkin', 0);
    if (open) {
      assert.match(page.dialog.innerHTML, /data-ir="check:9"/);
      assert.match(page.dialog.innerHTML, /отметиться можно до 22:10/);
    } else {
      assert.doesNotMatch(page.dialog.innerHTML, /data-ir="check:9"/);
    }
  }
  const early = await screen([r], '2026-12-28T17:40:00Z');
  await early.open('checkin', 0);
  assert.match(early.dialog.innerHTML, /Отметиться можно с 20:50/);
});
