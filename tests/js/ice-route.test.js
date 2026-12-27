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
  for (const accuracy of [null, undefined, 0, 61]) {
    assert.throws(() => M.checkin(rink(), 'mass', 1, { status: 'granted', accuracy }), /poor_accuracy/);
  }
  assert.throws(() => M.checkin(rink(), 'mass', 1, { status: 'denied' }), /denied/);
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
