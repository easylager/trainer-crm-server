/**
 * TASK-252: place-share.js — тот же контракт GlideShareSheet.open, что arena-card.
 */
'use strict';

const { describe, it } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const placeSharePath = path.resolve(__dirname, '../../static/share/place-share.js');
const src = fs.readFileSync(placeSharePath, 'utf8');
const PD = require(path.resolve(__dirname, '../../static/webapp/public-display-model.js'));

describe('place-share.js (TASK-252)', () => {
  it('открывает GlideShareSheet с arena_card и sessionId', () => {
    assert.match(src, /GlideShareSheet\.open\(/);
    assert.match(src, /context:\s*'arena_card'/);
    assert.match(src, /venueType:\s*'ice'/);
    assert.match(src, /sessionId:\s*sid/);
    assert.match(src, /shareSlots/);
    assert.match(src, /shareSlotsGrouped/);
  });

  it('тап по билету не уходит с страницы', () => {
    assert.match(src, /preventDefault\(\)/);
    assert.match(src, /data-session-id/);
  });

  it('тап показывает и обновляет блок «Выбранный сеанс»', () => {
    assert.match(src, /paintPlan\(/);
    assert.match(src, /setPlanText\(plan, 'time'/);
    assert.match(src, /setPlanText\(plan, 'soon'/);
    assert.match(src, /showPlan: true/);
  });

  it('док зовёт «Погнали», а не «Расписание»', () => {
    assert.match(src, /invite:\s*true/);
    assert.doesNotMatch(src, /invite:\s*invite\b/);
    assert.match(src, /PD\.inviteCtaWhen/);
    assert.doesNotMatch(src, /formatClock\(when\)/);
  });

  it('без ?s= окно не прокручивается', () => {
    assert.match(src, /searchParams\.has\('s'\)/);
    assert.match(src, /if \(openedOnSession\) revealAboveDock\(\)/);
    assert.doesNotMatch(src, /place-share-zovi/);
  });

  it('смена дня не уводит полосу дней к верху окна', () => {
    assert.match(src, /querySelectorAll\('\.b-sched > a\.b-day'\)/);
    assert.match(src, /var before = strip\.getBoundingClientRect\(\)\.top/);
    assert.match(src, /window\.scrollBy\(0, shift\)/);
  });

  it('сеанс из ?s= за пределами недели остаётся выбранным', () => {
    const vm = require('node:vm');
    const webapp = name => require(path.resolve(__dirname, '../../static/webapp/' + name));
    const slot = (id, local_date, starts_at_local) => ({ id, local_date, starts_at_local, ends_at_local: '23:00', kind: 'public_skate' });
    const near = slot(1, '2026-12-29', '10:00');
    const far = slot(2, '2027-01-04', '18:45');
    let onShare, opened;
    const btn = { textContent: '', addEventListener: (_, fn) => { onShare = fn; } };
    const time = {};
    const plan = { classList: { contains: () => false }, querySelector: sel => sel === '.b-plan__time' ? time : null };
    const document = {
      documentElement: { classList: { add() {} } },
      querySelectorAll: () => [],
      querySelector: () => null,
      getElementById: id => id === 'placeShareBtn' ? btn : id === 'plan' ? { querySelector: () => plan } : null,
    };
    const window = {
      __PLACE_SHARE__: {
        ref: '5', today: '2026-12-28', timezone: 'Europe/Minsk', sessionId: 2, basePath: '/p/minsk/x',
        days: [{ local_date: near.local_date, sessions: [near] }, { local_date: far.local_date, sessions: [far] }],
      },
      ArenaCardModel: webapp('arena-card-model.js'),
      PublicDisplayModel: PD,
      MinskTime: webapp('minsk-time.js'),
      GlideShareSheet: { open: opts => { opened = opts; } },
      addEventListener() {},
    };
    vm.runInNewContext(src, { window, document, URL, fetch: () => new Promise(() => {}), location: { href: 'https://glideclub.by/p/minsk/x?s=2' } });
    assert.match(time.textContent, /^18:45/);
    assert.match(btn.textContent, /18:45/);
    onShare();
    assert.equal(opened.sessionId, '2');
  });

  it('подпись: сегодня, завтра, дальше', () => {
    const today = '2026-10-13';
    assert.equal(PD.inviteCtaWhen(today, '22:15', today), '22:15');
    assert.equal(PD.inviteCtaWhen('2026-10-14', '12:15', today), 'завтра 12:15');
    assert.equal(PD.inviteCtaWhen('2026-10-17', '10:15', today), 'сб 10:15');
    assert.equal(PD.inviteCtaWhen('2026-10-14', '09:00', today), 'завтра 9:00');
  });
});
