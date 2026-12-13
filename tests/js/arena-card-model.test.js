/**
 * TASK-052: arena card model — ribbon, prices, freshness, empty states.
 * Run: node --test tests/js/arena-card-model.test.js
 */
'use strict';

const { describe, it } = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');

const stalePath = path.resolve(__dirname, '../../static/webapp/schedule-staleness-model.js');
const modePath = path.resolve(__dirname, '../../static/webapp/arena-schedule-mode-model.js');
const modelPath = path.resolve(
  __dirname,
  '../../static/webapp/arena-card-model.js'
);

function loadModel() {
  delete require.cache[require.resolve(stalePath)];
  require(stalePath);
  delete require.cache[require.resolve(modePath)];
  require(modePath);
  const resolved = require.resolve(modelPath);
  delete require.cache[resolved];
  return require(modelPath);
}

describe('formatSessionPrices', () => {
  it('renders adult, child and rental as three prices, not one string from the API', () => {
    const { formatSessionPrices } = loadModel();
    const text = formatSessionPrices({
      price_adult_minor: 1200,
      price_child_minor: 800,
      price_rental_minor: 600,
      currency_code: 'BYN',
    });
    assert.match(text, /взр/);
    assert.match(text, /дет/);
    assert.match(text, /прокат/);
    assert.ok(!text.includes('12 / 8'));
    assert.ok(text.includes('12'));
    assert.ok(text.includes('8'));
    assert.ok(text.includes('6'));
  });

  it('says без проката when rental is missing', () => {
    const { formatSessionPrices } = loadModel();
    const text = formatSessionPrices({
      price_adult_minor: 2000,
      price_child_minor: null,
      price_rental_minor: null,
      currency_code: 'BYN',
    });
    assert.match(text, /без проката/);
    assert.match(text, /20/);
  });
});

describe('sessionNowState', () => {
  it('marks a session as live when now is between start and end', () => {
    const { sessionNowState } = loadModel();
    const state = sessionNowState(
      {
        starts_at_utc: '2026-09-06T10:00:00+00:00',
        ends_at_utc: '2026-09-06T11:00:00+00:00',
      },
      new Date('2026-09-06T10:30:00Z')
    );
    assert.equal(state, 'live');
  });

  it('marks a session as upcoming before start', () => {
    const { sessionNowState } = loadModel();
    const state = sessionNowState(
      {
        starts_at_utc: '2026-09-06T10:00:00+00:00',
        ends_at_utc: '2026-09-06T11:00:00+00:00',
      },
      new Date('2026-09-06T09:00:00Z')
    );
    assert.equal(state, 'upcoming');
  });

  it('is live at starts_at and past at ends_at (half-open interval)', () => {
    const { sessionNowState } = loadModel();
    const session = {
      starts_at_utc: '2026-09-06T10:00:00+00:00',
      ends_at_utc: '2026-09-06T11:00:00+00:00',
    };
    assert.equal(sessionNowState(session, new Date('2026-09-06T10:00:00Z')), 'live');
    assert.equal(sessionNowState(session, new Date('2026-09-06T11:00:00Z')), 'past');
  });
});

describe('buildRibbonForDay', () => {
  it('merges ice sessions and group lessons on one time axis', () => {
    const { buildRibbonForDay } = loadModel();
    const rows = buildRibbonForDay({
      localDate: '2026-09-06',
      sessions: [
        {
          id: 1,
          kind: 'public_skate',
          session_label: 'Массовое катание',
          starts_at_local: '11:00',
          starts_at_utc: '2026-09-06T08:00:00+00:00',
          ends_at_utc: '2026-09-06T09:00:00+00:00',
          price_adult_minor: 1200,
          price_child_minor: 800,
          price_rental_minor: 600,
          currency_code: 'BYN',
        },
      ],
      groups: [
        {
          id: 9,
          name: 'Первый лёд',
          trainer_id: 4,
          spots_left: 2,
          schedule_rules: [
            { day_of_week: 0, start_time: '17:30', duration_minutes: 45 },
          ],
        },
      ],
      weekday: 0,
      now: new Date('2026-09-06T06:00:00Z'),
    });
    assert.equal(rows.length, 2);
    assert.equal(rows[0].nature, 'ice');
    assert.equal(rows[0].stripe, 'ice');
    // Ни ссылки сеанса, ни кассы места — кнопки нет: «Билет на месте» было бы выдумкой.
    assert.equal(rows[0].cta, '');
    assert.equal(rows[0].href, null);
    assert.equal(rows[1].nature, 'lesson');
    assert.equal(rows[1].stripe, 'lesson');
    assert.equal(rows[1].cta, 'Заявка');
    assert.equal(rows[1].ctaKind, 'solid');
    assert.ok(rows[0].time < rows[1].time);
  });

  it('never puts Записаться on public_skate or open_ice, even with external_url', () => {
    const { buildRibbonForDay } = loadModel();
    ['public_skate', 'open_ice'].forEach((kind) => {
      const rows = buildRibbonForDay({
        localDate: '2026-09-06',
        sessions: [
          {
            id: 3,
            kind,
            starts_at_local: '11:00',
            starts_at_utc: '2026-09-06T08:00:00+00:00',
            ends_at_utc: '2026-09-06T09:00:00+00:00',
            price_adult_minor: 1200,
            price_child_minor: 800,
            price_rental_minor: 600,
            currency_code: 'BYN',
            external_url: 'https://rink.example/tickets',
            can_book: true,
          },
        ],
        groups: [],
        weekday: 0,
        now: new Date('2026-09-06T06:00:00Z'),
      });
      assert.equal(rows.length, 1);
      assert.equal(rows[0].nature, 'ice');
      assert.equal(rows[0].bookable, false);
      assert.equal(rows[0].ctaKind, 'link');
      assert.notEqual(rows[0].cta, 'Записаться');
      assert.ok(!/запис/i.test(rows[0].cta));
      assert.equal(rows[0].href, 'https://rink.example/tickets');
    });
  });

  it('drops an in-progress ice session from the ribbon (PDEC-005)', () => {
    const { buildRibbonForDay } = loadModel();
    const rows = buildRibbonForDay({
      localDate: '2026-09-06',
      sessions: [
        {
          id: 2,
          kind: 'open_ice',
          starts_at_local: '10:00',
          starts_at_utc: '2026-09-06T07:00:00+00:00',
          ends_at_utc: '2026-09-06T08:00:00+00:00',
          price_adult_minor: 2000,
          currency_code: 'BYN',
        },
      ],
      groups: [],
      weekday: 6,
      now: new Date('2026-09-06T07:20:00Z'),
    });
    assert.equal(rows.length, 0);
  });

  it('drops live and ended ice rows, keeps the next start', () => {
    const { buildRibbonForDay } = loadModel();
    const rows = buildRibbonForDay({
      localDate: '2026-09-06',
      sessions: [
        {
          id: 1,
          kind: 'public_skate',
          session_label: 'Утреннее МК',
          starts_at_local: '08:00',
          starts_at_utc: '2026-09-06T05:00:00+00:00',
          ends_at_utc: '2026-09-06T06:00:00+00:00',
          price_adult_minor: 1200,
          currency_code: 'BYN',
        },
        {
          id: 2,
          kind: 'public_skate',
          session_label: 'Массовое катание',
          starts_at_local: '10:00',
          starts_at_utc: '2026-09-06T07:00:00+00:00',
          ends_at_utc: '2026-09-06T08:00:00+00:00',
          price_adult_minor: 1200,
          currency_code: 'BYN',
        },
        {
          id: 3,
          kind: 'open_ice',
          session_label: 'Свободный лёд',
          starts_at_local: '19:00',
          starts_at_utc: '2026-09-06T16:00:00+00:00',
          ends_at_utc: '2026-09-06T17:00:00+00:00',
          price_adult_minor: 2000,
          currency_code: 'BYN',
        },
      ],
      groups: [],
      weekday: 6,
      now: new Date('2026-09-06T07:20:00Z'),
    });
    assert.equal(rows.length, 1);
    assert.equal(rows[0].nowState, 'upcoming');
    assert.equal(rows[0].title, 'Свободный лёд');
    assert.ok(!/идёт/i.test(rows[0].meta));
  });
});

describe('ribbonLegend', () => {
  it('matches the prototype legend under the ribbon', () => {
    const { ribbonLegend } = loadModel();
    const items = ribbonLegend();
    assert.equal(items.length, 2);
    assert.equal(items[0].nature, 'ice');
    assert.equal(items[0].stripe, 'ice');
    assert.match(items[0].text, /открытый лёд/);
    assert.match(items[0].text, /информац/);
    assert.equal(items[1].nature, 'lesson');
    assert.equal(items[1].stripe, 'lesson');
    assert.match(items[1].text, /занятие/);
    assert.match(items[1].text, /записаться/i);
  });
});

describe('buildWeekSummaries', () => {
  it('says Сеансов нет for a weekday with no sessions or lessons', () => {
    const { buildWeekSummaries } = loadModel();
    const days = buildWeekSummaries({
      from: '2026-09-07',
      to: '2026-09-10',
      sessionDays: [
        { local_date: '2026-09-07', sessions: [{ id: 1 }, { id: 2 }] },
      ],
      groups: [],
    });
    const empty = days.find((d) => d.localDate === '2026-09-08');
    assert.ok(empty);
    assert.equal(empty.empty, true);
    assert.equal(empty.title, 'Сеансов нет');
    assert.equal(empty.meta, '');
  });
});

describe('heroPhotoUrl', () => {
  it('returns null when there is no hero so the UI can show a placeholder', () => {
    const { heroPhotoUrl } = loadModel();
    assert.equal(heroPhotoUrl({ hero: null, gallery: [] }), null);
    assert.equal(heroPhotoUrl({}), null);
  });

  it('prefers the list card frame, then thumb, then hero', () => {
    const { heroPhotoUrl, heroPhotoUrls } = loadModel();
    assert.equal(
      heroPhotoUrl({
        hero: { variants: { thumb: '/t.jpg', hero: '/h.jpg', card: '/c.jpg' } },
      }),
      '/c.jpg'
    );
    assert.deepEqual(
      heroPhotoUrls({
        hero: { variants: { thumb: '/t.jpg', hero: '/h.jpg', card: '/c.jpg' } },
      }),
      ['/c.jpg', '/t.jpg', '/h.jpg']
    );
  });

  it('still shows a photo when only the thumb variant exists', () => {
    const { heroPhotoUrl } = loadModel();
    assert.equal(heroPhotoUrl({ hero: { variants: { thumb: '/t.jpg' } } }), '/t.jpg');
  });

  it('puts the mini-card photo first when we already showed it', () => {
    const { heroPhotoUrls } = loadModel();
    assert.deepEqual(
      heroPhotoUrls(
        { hero: { variants: { thumb: '/t.jpg', hero: '/h.jpg', card: '/c.jpg' } } },
        '/t.jpg'
      ),
      ['/t.jpg', '/c.jpg', '/h.jpg']
    );
  });
});

describe('heroView', () => {
  it('uses placeholder mode when there is no hero photo', () => {
    const { heroView } = loadModel();
    const view = heroView({ hero: null, gallery: [] });
    assert.equal(view.mode, 'placeholder');
    assert.equal(view.url, null);
  });

  it('uses photo mode when a hero variant exists', () => {
    const { heroView } = loadModel();
    const view = heroView({
      hero: { variants: { hero: '/h.jpg' } },
    });
    assert.equal(view.mode, 'photo');
    assert.equal(view.url, '/h.jpg');
    assert.deepEqual(view.urls, ['/h.jpg']);
  });

  it('prefetch record is the list photo and matches id or slug', () => {
    const { heroPrefetchRecord, heroPrefetchMatches } = loadModel();
    const rec = heroPrefetchRecord({
      id: 3,
      slug: 'tc-zamok',
      card: '/c.jpg',
      thumb: '/t.jpg',
    });
    assert.deepEqual(rec, { id: 3, slug: 'tc-zamok', url: '/c.jpg' });
    assert.equal(heroPrefetchMatches(rec, '3'), true);
    assert.equal(heroPrefetchMatches(rec, 'tc-zamok'), true);
    assert.equal(heroPrefetchMatches(rec, '9'), false);
    assert.equal(heroPrefetchRecord({ id: 1 }), null);
  });
});

describe('iceRowCta', () => {
  it('без ссылки — без кнопки; ничего не обещаем «на месте»', () => {
    const { iceRowCta } = loadModel();
    assert.deepEqual(iceRowCta({ kind: 'public_skate' }), {
      cta: '', ctaKind: '', href: null, bookable: false, saleNote: '',
    });
    assert.equal(iceRowCta({ kind: 'public_skate' }, 'javascript:alert(1)').href, null);
  });

  it('ссылка сеанса важнее общей кассы места; это ссылка, не запись', () => {
    const { iceRowCta } = loadModel();
    const linked = iceRowCta({ kind: 'open_ice', external_url: 'https://chizhovka.example/e/1' }, 'https://kassa.example');
    assert.equal(linked.cta, 'Билеты');
    assert.equal(linked.ctaKind, 'link');
    assert.equal(linked.bookable, false);
    assert.equal(linked.href, 'https://chizhovka.example/e/1');
    assert.equal(iceRowCta({ kind: 'public_skate' }, 'https://koronaticket.by/rink').href, 'https://koronaticket.by/rink');
  });

  it('manual без external_url — не наследует tickets_url арены; «Билетов пока нет»', () => {
    const { iceRowCta } = loadModel();
    const announced = iceRowCta(
      { kind: 'public_skate', schedule_basis: 'manual' },
      'https://saleframe.minskarena.by/service/139',
    );
    assert.equal(announced.href, null);
    assert.equal(announced.cta, '');
    assert.equal(announced.saleNote, 'Билетов пока нет');
  });

  it('manual с external_url после adopt — Buy на saleframe', () => {
    const { iceRowCta } = loadModel();
    const live = iceRowCta(
      {
        kind: 'public_skate',
        schedule_basis: 'live',
        external_url: 'https://saleframe.minskarena.by/service/139',
      },
      'https://minskarena.by/page.html?slug=massovie-katania',
    );
    assert.equal(live.href, 'https://saleframe.minskarena.by/service/139');
    assert.equal(live.saleNote, '');
  });

  it('live/projected без своей ссылки — по-прежнему tickets_url арены (будни овала)', () => {
    const { iceRowCta } = loadModel();
    assert.equal(
      iceRowCta({ kind: 'public_skate', schedule_basis: 'live' }, 'https://saleframe.minskarena.by/service/139').href,
      'https://saleframe.minskarena.by/service/139',
    );
    assert.equal(
      iceRowCta({ kind: 'public_skate', schedule_basis: 'projected' }, 'https://koronaticket.by/rink').href,
      'https://koronaticket.by/rink',
    );
  });

  it('касса места доходит до каждой строки ленты', () => {
    const { buildRibbonForDay } = loadModel();
    const rows = buildRibbonForDay({
      localDate: '2026-09-06',
      sessions: [{ kind: 'public_skate', local_date: '2026-09-06', starts_at_local: '20:15:00',
        starts_at_utc: '2026-09-06T17:15:00Z', ends_at_utc: '2026-09-06T18:00:00Z' }],
      groups: [],
      weekday: 6,
      now: new Date('2026-09-06T06:00:00Z'),
      ticketsUrl: 'https://koronaticket.by/rink',
    });
    assert.equal(rows[0].cta, 'Билеты');
    assert.equal(rows[0].href, 'https://koronaticket.by/rink');
  });
});

describe('ticketCta', () => {
  it('shows Купить билет only for an http(s) tickets_url', () => {
    const { ticketCta } = loadModel();
    assert.equal(ticketCta({}), null);
    assert.equal(ticketCta({ tickets_url: '  ' }), null);
    assert.equal(ticketCta({ tickets_url: 'javascript:alert(1)' }), null);
    assert.deepEqual(ticketCta({ tickets_url: 'https://koronaticket.by/rink' }), {
      href: 'https://koronaticket.by/rink',
      label: 'Купить билет',
    });
  });
});

describe('trainerCta', () => {
  it('uses Записаться only when can_book is true, otherwise Написать', () => {
    const { trainerCta } = loadModel();
    assert.deepEqual(trainerCta({ can_book: true }), {
      label: 'Записаться',
      kind: 'solid',
    });
    assert.deepEqual(trainerCta({ can_book: false }), {
      label: 'Написать',
      kind: 'ghost',
    });
  });
});

describe('buildBookingHref', () => {
  it('preselects this arena on the catalog booking path', () => {
    const { buildBookingHref } = loadModel();
    const href = buildBookingHref({ trainerId: 15, arenaId: 42 });
    assert.match(href, /catalog/);
    assert.match(href, /trainer_id=15/);
    assert.match(href, /arena_id=42/);
    assert.match(href, /from=arena/);
  });
});

describe('parseArenaRef', () => {
  it('reads ?ref= then start_param arena_*', () => {
    const { parseArenaRef } = loadModel();
    assert.equal(parseArenaRef('?ref=chizhovka', null), 'chizhovka');
    assert.equal(parseArenaRef('', 'arena_88'), '88');
    assert.equal(parseArenaRef('', 'arena_88_s_15'), '88');
    assert.equal(parseArenaRef('?arena_id=12', 'arena_other'), '12');
  });

  it('сеанс из start_param и день этого сеанса в ленте', () => {
    const { sessionIdFromStartParam, dayForSession } = loadModel();
    assert.equal(sessionIdFromStartParam('arena_88_s_15'), '15');
    assert.equal(sessionIdFromStartParam('arena_88'), null);
    assert.equal(
      dayForSession(
        [{ local_date: '2026-10-04', sessions: [{ id: 15 }] }, { local_date: '2026-10-05', sessions: [] }],
        '15'
      ),
      '2026-10-04'
    );
    assert.equal(dayForSession([{ local_date: '2026-10-04', sessions: [{ id: 1 }] }], '15'), null);
  });
});

describe('focusState (TASK-223)', () => {
  const today = '2026-10-09';
  const now = new Date('2026-10-09T10:00:00+03:00');
  const days = [
    {
      local_date: today,
      sessions: [
        { id: 7, starts_at_local: '19:00', starts_at_utc: '2026-10-09T16:00:00Z' },
        { id: 8, starts_at_local: '21:00', starts_at_utc: '2026-10-09T18:00:00Z' },
      ],
    },
    {
      local_date: '2026-10-10',
      sessions: [{ id: 9, starts_at_local: '11:00', starts_at_utc: '2026-10-10T08:00:00Z' }],
    },
  ];

  it('none when no focus session id', () => {
    const { focusState } = loadModel();
    assert.deepEqual(
      focusState({ focusSessionId: null, days, sessionsLoaded: true, todayIso: today, now }),
      { kind: 'none' }
    );
  });

  it('found when session is in the feed', () => {
    const { focusState } = loadModel();
    assert.deepEqual(
      focusState({
        focusSessionId: '7',
        days,
        sessionsLoaded: true,
        todayIso: today,
        now,
      }),
      { kind: 'found', focusSessionId: '7', day: today }
    );
  });

  it('gone with nearest slot when focus id is absent and feed loaded', () => {
    const { focusState } = loadModel();
    const gone = focusState({
      focusSessionId: '99',
      days,
      freshness: { schedule_stale: false },
      sessionsLoaded: true,
      todayIso: today,
      now,
    });
    assert.equal(gone.kind, 'gone');
    assert.equal(gone.focusSessionId, '99');
    assert.equal(gone.nearest.id, 7);
    assert.match(gone.nearest.label, /Сегодня 19:00/);
  });

  it('gone with null nearest on empty feed', () => {
    const { focusState } = loadModel();
    const gone = focusState({
      focusSessionId: '5',
      days: [],
      sessionsLoaded: true,
      todayIso: today,
      now,
    });
    assert.equal(gone.kind, 'gone');
    assert.equal(gone.nearest, null);
  });

  it('none while sessions not loaded or on error', () => {
    const { focusState } = loadModel();
    assert.equal(
      focusState({ focusSessionId: '7', days, sessionsLoaded: false, todayIso: today }).kind,
      'none'
    );
    assert.equal(
      focusState({
        focusSessionId: '7',
        days,
        sessionsLoaded: true,
        sessionsError: true,
        todayIso: today,
      }).kind,
      'none'
    );
  });

  it('TASK-243: very stale schedule does not change focus — found or gone as usual', () => {
    const { focusState } = loadModel();
    const freshness = { schedule_stale: true, schedule_very_stale: true };
    const found = focusState({
      focusSessionId: '7',
      days,
      freshness,
      sessionsLoaded: true,
      todayIso: today,
      now,
    });
    assert.equal(found.kind, 'found');
    const gone = focusState({
      focusSessionId: '99',
      days,
      freshness,
      sessionsLoaded: true,
      todayIso: today,
      now,
    });
    assert.equal(gone.kind, 'gone');
  });
});

describe('tierBlocks', () => {
  it('ribbon when sessions exist; without them B is pending and C is none', () => {
    const { iceSectionMode } = loadModel();
    assert.equal(iceSectionMode({ tier: 'A', hasSessions: true }), 'ribbon');
    assert.equal(iceSectionMode({ tier: 'B', hasSessions: false }), 'pending');
    assert.equal(iceSectionMode({ tier: 'C', hasSessions: false }), 'none');
  });
});

describe('seasonClosedBanner', () => {
  it('wins over the ribbon when the arena is out of season', () => {
    const { seasonClosedBanner } = loadModel();
    const text = seasonClosedBanner({
      in_season: false,
      season_end_month: 4,
      season_start_month: 9,
    });
    assert.ok(text);
    assert.match(text, /закрыт до/i);
    assert.match(text, /сентября/);
  });

  it('is null while in season', () => {
    const { seasonClosedBanner } = loadModel();
    assert.equal(
      seasonClosedBanner({ in_season: true, season_start_month: 1, season_end_month: 12 }),
      null
    );
  });
});

describe('seasonRemindView', () => {
  it('offers season reminder on a closed-season card with a start month', () => {
    const { seasonRemindView } = loadModel();
    const view = seasonRemindView(
      { in_season: false, season_start_month: 12, season_end_month: 3 },
      { subscribed: false }
    );
    assert.equal(view.show, true);
    assert.match(view.labelOff, /Напомнить, когда начнётся сезон/);
    assert.match(view.labelOn, /декабре/);
    assert.match(view.hint, /В декабре напишем один раз/);
    assert.match(view.hint, /по погоде/);
    assert.doesNotMatch(view.hint, /каток открыт/);
  });

  it('hides while in season', () => {
    const { seasonRemindView } = loadModel();
    assert.equal(seasonRemindView({ in_season: true, season_start_month: 12 }).show, false);
  });
});

describe('closedSeasonHoursLabel', () => {
  it('labels hours as last season when closed', () => {
    const { closedSeasonHoursLabel } = loadModel();
    assert.equal(closedSeasonHoursLabel({ in_season: false, season_start_month: 12 }), 'Часы прошлого сезона');
    assert.equal(closedSeasonHoursLabel({ in_season: true }), 'Часы работы');
  });
});

describe('iceFeedView', () => {
  it('shows закрыт до above the feed and hides the ribbon even when sessions exist', () => {
    const { iceFeedView } = loadModel();
    const view = iceFeedView({
      card: { in_season: false, season_start_month: 9, tier: 'A' },
      hasSessions: true,
    });
    assert.equal(view.mode, 'closed');
    assert.equal(view.showRibbon, false);
    assert.match(view.banner, /закрыт до/i);
    assert.match(view.banner, /сентября/);
  });

  it('keeps the ribbon while the arena is in season and has sessions', () => {
    const { iceFeedView } = loadModel();
    const view = iceFeedView({
      card: { in_season: true, tier: 'A' },
      hasSessions: true,
    });
    assert.equal(view.mode, 'ribbon');
    assert.equal(view.showRibbon, true);
    assert.equal(view.banner, null);
  });
});

describe('amenityChips', () => {
  it('lists only true amenities with prototype labels', () => {
    const { amenityChips } = loadModel();
    const chips = amenityChips({
      skate_rental: true,
      skate_sharpening: true,
      parking: false,
      locker_rooms: true,
      cafe: true,
    });
    assert.deepEqual(chips, ['Прокат', 'Заточка', 'Раздевалки', 'Кафе']);
  });
});

describe('dayTabFromIso', () => {
  it('maps the clicked week date to today, tomorrow, or that ISO day', () => {
    const { dayTabFromIso } = loadModel();
    const today = '2026-09-06';
    assert.equal(dayTabFromIso('2026-09-06', today), 'today');
    assert.equal(dayTabFromIso('2026-09-07', today), 'tomorrow');
    assert.equal(dayTabFromIso('2026-09-10', today), '2026-09-10');
  });
});

describe('ribbonIsoForDay', () => {
  it('resolves today/tomorrow/week and a specific YYYY-MM-DD onto one local date', () => {
    const { ribbonIsoForDay } = loadModel();
    const today = '2026-09-06';
    assert.equal(ribbonIsoForDay('today', today), '2026-09-06');
    assert.equal(ribbonIsoForDay('tomorrow', today), '2026-09-07');
    assert.equal(ribbonIsoForDay('week', today), null);
    assert.equal(ribbonIsoForDay('2026-09-10', today), '2026-09-10');
  });
});

describe('practiceContacts', () => {
  it('exposes website, known socials, and short_description without inventing URLs', () => {
    const { practiceContacts } = loadModel();
    const filled = practiceContacts({
      website_url: 'https://chizhovka-arena.by/',
      venue_site_label: 'Сайт катка',
      short_description: 'Крытый каток в Чижовке.',
      social_urls: {
        instagram: 'https://instagram.com/chizhovka',
        facebook: 'https://facebook.com/chizhovka',
        vk: 'https://vk.com/chizhovka',
        telegram: 'https://t.me/chizhovka',
        youtube: 'https://youtube.com/should-not-show',
      },
    });
    assert.equal(filled.shortDescription, 'Крытый каток в Чижовке.');
    assert.deepEqual(filled.website, {
      href: 'https://chizhovka-arena.by/',
      label: 'Сайт катка',
    });
    // Подпись ссылки склоняет сервер по типу площадки: у зала это «Сайт зала».
    // Модель её не выдумывает — только подставляет нейтральный фолбэк, если
    // ответ пришёл от старого API без поля.
    assert.deepEqual(
      practiceContacts({ website_url: 'https://fitness-club.by/', venue_site_label: 'Сайт зала' })
        .website,
      { href: 'https://fitness-club.by/', label: 'Сайт зала' }
    );
    assert.equal(
      practiceContacts({ website_url: 'https://example.by/' }).website.label,
      'Сайт площадки'
    );
    assert.deepEqual(
      filled.socials.map((s) => s.key),
      ['instagram', 'facebook', 'vk', 'telegram']
    );
    assert.equal(filled.socials[0].href, 'https://instagram.com/chizhovka');
    assert.ok(!filled.socials.some((s) => s.key === 'youtube'));

    const empty = practiceContacts({
      website_url: '  ',
      short_description: '',
      social_urls: { instagram: '', facebook: null },
    });
    assert.equal(empty.website, null);
    assert.equal(empty.shortDescription, null);
    assert.deepEqual(empty.socials, []);
  });
});

describe('shareSlotsGrouped (TASK-158)', () => {
  it('группирует сеансы по дням для share sheet', () => {
    const { shareSlotsGrouped } = loadModel();
    const days = [
      {
        local_date: '2026-10-02',
        sessions: [
          { id: 1, starts_at_local: '19:00:00', price_adult_minor: 1100, currency_code: 'BYN' },
          { id: 2, starts_at_local: '21:00:00', price_adult_minor: 1100, currency_code: 'BYN' },
        ],
      },
      { local_date: '2026-10-03', sessions: [{ id: 3, starts_at_local: '11:00:00', price_adult_minor: 1100, currency_code: 'BYN' }] },
    ];
    const g = shareSlotsGrouped(days, '2026-10-02');
    assert.equal(g.length, 2);
    assert.equal(g[0].dayLabel, 'Сегодня');
    assert.equal(g[0].localDate, '2026-10-02');
    assert.equal(g[0].dayNum, '2');
    assert.deepEqual(g[0].rows.map((r) => r.time), ['19:00', '21:00']);
    assert.equal(g[0].rows[0].meta, '11 BYN');
    assert.equal(g[1].dayLabel, 'Завтра');
  });
});

describe('shareSlots (TASK-146)', () => {
  it('ближайшие сеансы с человеческими подписями и лимитом', () => {
    const { shareSlots } = loadModel();
    const days = [
      { local_date: '2026-10-02', sessions: [{ id: 1, starts_at_local: '19:00' }, { id: 2, starts_at_local: '20:45:00' }] },
      { local_date: '2026-10-03', sessions: [{ id: 3, starts_at_local: '11:00' }] },
      { local_date: '2026-10-04', sessions: [{ id: 4, starts_at_local: '18:30' }, { id: 5, starts_at_local: '' }] },
    ];
    assert.deepEqual(shareSlots(days, '2026-10-02', 3), [
      { id: 1, label: 'Сегодня 19:00', localDate: '2026-10-02', time: '19:00' },
      { id: 2, label: 'Сегодня 20:45', localDate: '2026-10-02', time: '20:45' },
      { id: 3, label: 'Завтра 11:00', localDate: '2026-10-03', time: '11:00' },
    ]);
    assert.deepEqual(shareSlots(days, '2026-10-02', 10).slice(-1), [
      { id: 4, label: 'Вс 18:30', localDate: '2026-10-04', time: '18:30' },
    ]);
    assert.deepEqual(shareSlots([], '2026-10-02'), []);
  });
});

describe('магазин и доверие (TASK-146)', () => {
  it('плитки услуг в порядке показа, специализация отдельно, false не рисуется', () => {
    const { shopServicesView } = loadModel();
    const v = shopServicesView({
      repair: true,
      retail: true,
      skate_molding: true,
      foot_scan: false,
      discipline_hockey: true,
      discipline_figure: false,
    });
    assert.deepEqual(v.tiles.map((t) => t.title), ['Розница', 'Формовка', 'Ремонт']);
    assert.deepEqual(v.disciplines, ['Хоккей']);
  });

  it('TASK-243: подвал карточки без строк свежести, проверки и оговорок', () => {
    const M = loadModel();
    assert.equal(M.trustLines, undefined);
    assert.equal(M.formatFreshness, undefined);
    const fs = require('node:fs');
    const src = fs.readFileSync(path.resolve(__dirname, '../../static/webapp/arena-card.js'), 'utf8');
    for (const bad of ['Проверено командой', 'Данные обновлены', 'уточняйте перед выездом', 'Расписание обновлено', 'по открытым данным']) {
      assert.equal(src.includes(bad), false, bad);
    }
    assert.match(src, /Сообщить об ошибке/);
  });
});

describe('formatChildTicketAgeNote', () => {
  it('добавляет «Детский билет» к голому возрастному лимиту и типовым формулировкам', () => {
    const { formatChildTicketAgeNote, showtimesForDay } = loadModel();
    assert.equal(formatChildTicketAgeNote('до 16 лет'), 'Детский билет — до 16 лет');
    // Уже готовая фраза (Брест) не должна получить второй «билет».
    assert.equal(formatChildTicketAgeNote('Детский билет — до 12 лет'), 'Детский билет — до 12 лет');
    assert.equal(formatChildTicketAgeNote('Детский билет до 12 лет'), 'Детский билет — до 12 лет');
    assert.equal(formatChildTicketAgeNote('детский до 14 лет'), 'Детский билет — до 14 лет');
    assert.equal(formatChildTicketAgeNote('детский от 3 до 12 лет'), 'Детский билет — от 3 до 12 лет');
    assert.equal(formatChildTicketAgeNote('дети до 14 лет'), 'Детский билет — до 14 лет');
    const now = new Date('2026-10-02T10:00:00Z');
    const v = showtimesForDay({
      sessions: [{
        id: 1,
        kind: 'public_skate',
        starts_at_local: '14:15:00',
        ends_at_local: '14:59:00',
        starts_at_utc: '2026-10-02T11:15:00Z',
        ends_at_utc: '2026-10-02T11:59:00Z',
        price_adult_minor: 1000,
        price_child_minor: 800,
        currency_code: 'BYN',
        age_note: 'до 16 лет',
      }],
      now,
    });
    assert.equal(v.groups[0].note, 'Детский билет — до 16 лет');
  });
});

describe('showtimesForDay: заметка о возрасте не дробит один тариф', () => {
  const now = new Date('2026-10-24T10:00:00Z');
  const slot = (id, hh, extra) => ({
    id, kind: 'public_skate', local_date: '2026-10-24',
    starts_at_local: hh + ':15:00', ends_at_local: String(Number(hh) + 1) + ':15:00',
    starts_at_utc: '2026-10-24T' + String(Number(hh) - 3).padStart(2, '0') + ':15:00Z',
    ends_at_utc: '2026-10-24T' + String(Number(hh) - 2).padStart(2, '0') + ':15:00Z',
    price_adult_minor: 1000, price_child_minor: 800, price_rental_minor: 500, currency_code: 'BYN', ...extra,
  });

  it('сеанс с заметкой и без неё при тех же ценах — одна группа', () => {
    const { showtimesForDay } = loadModel();
    const v = showtimesForDay({
      sessions: [slot(1, '19', { age_note: 'детский с 3 до 14 лет' }), slot(2, '20', { age_note: null })],
      now,
    });
    assert.equal(v.groups.length, 1);
    assert.equal(v.groups[0].times.length, 2);
    assert.match(v.groups[0].note, /3 до 14/);
  });

  it('две разные заметки при тех же ценах остаются разными группами', () => {
    const { showtimesForDay } = loadModel();
    const v = showtimesForDay({
      sessions: [slot(1, '19', { age_note: 'до 12 лет' }), slot(2, '20', { age_note: 'до 16 лет' })],
      now,
    });
    assert.equal(v.groups.length, 2);
  });
});

describe('TASK-146: расписание как сеансы в кино', () => {
  const now = new Date('2026-10-02T10:00:00Z'); // 13:00 по Минску
  const s = (id, t, extra = {}) => ({
    id, kind: 'public_skate', local_date: '2026-10-02',
    starts_at_local: t + ':00', ends_at_local: t.replace(/:\d+$/, ':59') + ':00',
    starts_at_utc: '2026-10-02T' + String(Number(t.slice(0, 2)) - 3).padStart(2, '0') + t.slice(2) + ':00Z',
    ends_at_utc: '2026-10-02T' + String(Number(t.slice(0, 2)) - 2).padStart(2, '0') + t.slice(2) + ':00Z',
    price_adult_minor: 1000, price_child_minor: 800, price_rental_minor: 900, currency_code: 'BYN', ...extra,
  });

  it('«Ближайший» — по starts_at_utc, не по порядку в ленте и не лексикографии', () => {
    const { showtimesForDay } = loadModel();
    const now = new Date('2026-10-04T09:28:00Z'); // 12:28 Минск
    const v = showtimesForDay({
      sessions: [
        {
          id: 99,
          kind: 'public_skate',
          local_date: '2026-10-04',
          starts_at_local: '16:15:00',
          ends_at_local: '16:59:00',
          starts_at_utc: '2026-10-04T13:15:00Z',
          ends_at_utc: '2026-10-04T14:00:00Z',
          currency_code: 'BYN',
        },
        {
          id: 10,
          kind: 'public_skate',
          local_date: '2026-10-04',
          starts_at_local: '13:00:00',
          ends_at_local: '13:44:00',
          starts_at_utc: '2026-10-04T10:00:00Z',
          ends_at_utc: '2026-10-04T10:45:00Z',
          currency_code: 'BYN',
        },
      ],
      now,
      markNext: true,
      pickedId: '99',
    });
    const times = v.groups[0].times;
    assert.equal(times.find((t) => t.time === '13:00').next, true);
    assert.equal(times.find((t) => t.time === '13:00').picked, false);
    assert.equal(times.find((t) => t.time === '16:15').next, false);
    assert.equal(times.find((t) => t.time === '16:15').picked, true);
  });

  it('одинаковые сеансы — одна группа, цены один раз, ближайший подсвечен, прошедшие скрыты', () => {
    const { showtimesForDay } = loadModel();
    const v = showtimesForDay({
      sessions: [s(1, '11:15'), s(2, '14:15'), s(3, '15:15'), s(4, '18:00', { price_adult_minor: 1200 })],
      now, ticketsUrl: 'https://koronaticket.by/rink', markNext: true,
    });
    assert.equal(v.count, 3);
    assert.equal(v.groups.length, 2);
    assert.deepEqual(v.groups[0].times.map((t) => t.time), ['14:15', '15:15']);
    assert.equal(v.groups[0].times[0].next, true);
    assert.equal(v.groups[0].times[1].next, false);
    assert.equal(v.groups[0].times[0].ticketHref, 'https://koronaticket.by/rink');
    assert.deepEqual(v.groups[0].prices.map((p) => p.label + ' ' + p.value), ['Взрослый 10 BYN', 'Детский 8 BYN', 'Прокат 9 BYN']);
    assert.equal(v.groups[1].prices[0].value, '12 BYN');
  });

  it('без кассы время — не ссылка', () => {
    const { showtimesForDay } = loadModel();
    const v = showtimesForDay({ sessions: [s(2, '14:15')], now });
    assert.equal(v.groups[0].times[0].ticketHref, null);
  });

  it('полоса дней считает только будущие сеансы; по умолчанию — первый день со льдом', () => {
    const { dayStrip, defaultScheduleDay } = loadModel();
    const strip = dayStrip([{ local_date: '2026-10-02', sessions: [s(1, '11:15')] },
      { local_date: '2026-10-04', sessions: [s(5, '18:00', { local_date: '2026-10-04' })] }], '2026-10-02', now, 7);
    assert.equal(strip.length, 7);
    assert.equal(strip[0].top, 'Сегодня');
    assert.equal(strip[1].top, 'Завтра');
    assert.equal(strip[2].top, 'Вс');
    assert.equal(strip[0].count, 0); // единственный сеанс сегодня уже прошёл
    assert.equal(defaultScheduleDay(strip), '2026-10-04');
  });

  it('быстрые действия — только то, что есть; сайт важнее инстаграма', () => {
    const { quickActions } = loadModel();
    assert.deepEqual(quickActions({}), []);
    const a = quickActions({ latitude: 53.9, longitude: 27.5, phone: '+375 (29) 111-22-33',
      social_urls: { instagram: 'https://instagram.com/x' } });
    assert.deepEqual(a.map((x) => x.id), ['route', 'copyPhone', 'insta']);
    assert.equal(a[1].label, 'Телефон');
    assert.equal(a[1].phone, '+375 (29) 111-22-33');
    const multi = quickActions({ phone: '+375447838518; +375173095476' });
    assert.equal(multi[0].phone, '+375447838518');
    assert.deepEqual(multi[0].phones, ['+375447838518', '+375173095476']);
  });

  it('часы по дням: сегодня отмечен, одинаковые дни — «ежедневно»', () => {
    const { weekHours } = loadModel();
    assert.equal(weekHours(null, now), null);
    assert.equal(weekHours({ daily: { open: '10:00', close: '23:00' } }, now).uniform, true);
    const w = weekHours({ weekly: { mon: ['10:00', '20:00'], tue: ['10:00', '20:00'], wed: ['10:00', '20:00'],
      thu: ['10:00', '20:00'], fri: ['10:00', '20:00'], sat: ['11:00', '18:00'], sun: null } }, now);
    assert.equal(w.uniform, false);
    assert.equal(w.rows.filter((r) => r.today)[0].label, 'Пт');
    assert.equal(w.rows[6].value, 'выходной');
  });
});

describe('TASK-146: карточка открывается на дне и сеансе из ленты', () => {
  it('parseScheduleFocus читает day и s, мусор отбрасывает', () => {
    const { parseScheduleFocus } = loadModel();
    assert.deepEqual(parseScheduleFocus('?ref=1&day=2026-10-03&s=77'), { day: '2026-10-03', sessionId: '77' });
    assert.deepEqual(parseScheduleFocus('?ref=1&day=завтра&s=x'), { day: null, sessionId: null });
  });

  it('сеанс из ленты подсвечен, «Ближайший» — у реально следующего по времени', () => {
    const { showtimesForDay } = loadModel();
    const mk = (id, h) => ({ id, kind: 'public_skate', starts_at_local: h + ':15:00', ends_at_local: h + ':59:00',
      starts_at_utc: '2026-10-02T' + String(h - 3).padStart(2, '0') + ':15:00Z',
      ends_at_utc: '2026-10-02T' + String(h - 3).padStart(2, '0') + ':59:00Z', currency_code: 'BYN' });
    const now = new Date('2026-10-02T10:00:00Z');
    const v = showtimesForDay({ sessions: [mk(1, 14), mk(2, 18)], now, markNext: true, pickedId: '2' });
    assert.deepEqual(v.groups[0].times.map((t) => [t.time, t.next, t.picked]), [['14:15', true, false], ['18:15', false, true]]);
    const w = showtimesForDay({ sessions: [mk(1, 14), mk(2, 18)], now, markNext: true, pickedId: '999' });
    assert.equal(w.groups[0].times[0].next, true);
  });
});

describe('TASK-180/243: свежесть расписания не меняет карточку', () => {
  it('stale и very_stale — лента сеансов как обычно, без баннера', () => {
    const M = loadModel();
    assert.equal(M.staleScheduleNote, undefined);
    assert.equal(M.shouldWarnScheduleStale, undefined);
    const now = new Date('2026-10-02T10:00:00Z');
    const stale = {
      schedule_stale: true,
      schedule_very_stale: false,
      schedule_observed_at: '2026-10-01T11:00:00Z',
    };
    const very = {
      schedule_stale: true,
      schedule_very_stale: true,
      schedule_observed_at: '2026-09-28T10:00:00Z',
    };
    for (const freshness of [stale, very]) {
      const feed = M.iceFeedView({
        card: { freshness, tier: 'A', phone: '+375 17 1' },
        hasSessions: true,
        now,
      });
      assert.deepEqual(feed, { mode: 'ribbon', banner: null, showRibbon: true });
    }
  });
});

describe('TASK-204 iceFeedView schedule_mode', () => {
  it('phone mode shows call href', () => {
    const { iceFeedView } = loadModel();
    const feed = iceFeedView({
      card: { schedule_mode: 'phone', phone: '+375291112233', tier: 'B' },
      hasSessions: false,
    });
    assert.equal(feed.mode, 'phone');
    assert.equal(feed.banner, null);
    assert.equal(feed.callHref, 'tel:+375291112233');
  });

  it('no sessions: phone/hours, site sentence, or no section', () => {
    const { iceFeedView } = loadModel();
    const phone = iceFeedView({
      card: { tier: 'C', phone: '+375291112233', freshness: { schedule_auto: true } },
      hasSessions: false,
    });
    assert.equal(phone.mode, 'phone');
    assert.equal(phone.banner, null);
    assert.equal(phone.callHref, 'tel:+375291112233');

    const site = iceFeedView({
      card: { tier: 'B', website_url: 'https://rink.example/ice', freshness: { schedule_auto: true } },
      hasSessions: false,
    });
    assert.equal(site.mode, 'site');
    assert.equal(site.banner, 'Время массового катания — на сайте катка');
    assert.equal(site.siteHref, 'https://rink.example/ice');

    const skip = iceFeedView({
      card: {
        tier: 'B',
        website_url: 'https://rink.example/ice',
        freshness: { schedule_auto: false },
      },
      hasSessions: false,
    });
    assert.equal(skip.mode, 'site');
    assert.equal(skip.banner, 'Время массового катания — на сайте катка');

    const none = iceFeedView({
      card: { tier: 'B', phone: 'unknown', website_url: 'javascript:alert(1)' },
      hasSessions: false,
    });
    assert.equal(none.mode, 'none');
    assert.equal(none.banner, null);
  });

  it('season_closed mode before calendar season banner', () => {
    const { iceFeedView } = loadModel();
    const feed = iceFeedView({
      card: {
        schedule_mode: 'season_closed',
        schedule_reopen_date: '2026-11-01',
        schedule_mode_note: 'ремонт',
        in_season: false,
        season_start_month: 11,
      },
      hasSessions: false,
    });
    assert.equal(feed.mode, 'closed');
    assert.match(feed.banner, /Сезон закрыт/);
    assert.match(feed.banner, /1 ноября/);
  });
});

describe('massAccessView', () => {
  const lyzhHours = {
    weekly: {
      mon: [['11:00', '15:00'], ['19:00', '22:00']],
      sat: [['11:00', '22:00']],
      sun: [['08:00', '22:00']],
    },
    rental_close: '21:00',
    track_close: '22:00',
    free_entry: true,
    access_note: 'Бронь не нужна.',
    rental_catalog: [{ label: 'Ролики', price: '8 BYN', per: 'час' }],
  };

  it('включает окна, прокат и не требует сеансов льда', () => {
    const { massAccessView } = loadModel();
    const v = massAccessView({ opening_hours: lyzhHours });
    assert.equal(v.enabled, true);
    assert.equal(v.freeEntry, true);
    assert.equal(v.rentalClose, '21:00');
    assert.equal(v.rentalCatalog.length, 1);
    assert.match(v.week.rows[0].value, /11:00/);
  });

  it('выключен без данных массового доступа', () => {
    const { massAccessView } = loadModel();
    assert.equal(massAccessView({ opening_hours: { weekly: { mon: [['10:00', '18:00']] } } }).enabled, false);
    assert.equal(massAccessView({}).enabled, false);
  });

  it('у Minikatok прайс называется «Услуги» и без сноски ФК «Минск»', () => {
    const { massAccessView } = loadModel();
    const v = massAccessView({
      name: 'Minikatok.by',
      website_url: 'https://minikatok.by/',
      opening_hours: {
        rental_catalog: [{ label: 'Каток на компанию, 45 мин', price: '100 BYN' }],
      },
    });
    assert.equal(v.rentalTitle, 'Услуги');
    assert.equal(v.rentalNote, '');
  });

  it('центр по записи не включает «Когда можно приехать», прайс — отдельный блок', () => {
    const { massAccessView, centerOfferView } = loadModel();
    const card = {
      name: 'Хоккейный центр «Финт»',
      short_description: 'Бросковый центр на синтетическом льду.',
      opening_hours: {
        center_badge: 'Синтетика',
        weekly: { mon: [['07:00', '22:00']] },
        rental_title: 'Услуги',
        rental_catalog: [{ label: 'Накануне или в день визита', price: '12 BYN', per: 'час' }],
      },
    };
    assert.equal(massAccessView(card).enabled, false);
    const offer = centerOfferView(card);
    assert.equal(offer.enabled, true);
    assert.equal(offer.title, 'Услуги');
    assert.equal(offer.catalog.length, 1);
    assert.match(offer.about, /синтетическом/);
  });

  it('сноска проката только если она записана у места', () => {
    const { massAccessView } = loadModel();
    const v = massAccessView({
      name: 'Лыжероллерная трасса',
      opening_hours: {
        ...lyzhHours,
        rental_note: 'Ориентиры проката ФК «Минск» — на кассе могут отличаться.',
      },
    });
    assert.equal(v.rentalTitle, 'Прокат инвентаря');
    assert.match(v.rentalNote, /ФК «Минск»/);
  });
});

describe('TASK-290: обычная загрузка на плитке и в подсказке', () => {
  it('плитка несёт уровень сеанса; без уровня — пусто', () => {
    const { showtimesForDay } = loadModel();
    const base = {
      kind: 'public_skate', local_date: '2026-10-02', ends_at_local: '19:59:00',
      starts_at_utc: '2026-10-02T16:15:00Z', ends_at_utc: '2026-10-02T16:59:00Z',
      price_adult_minor: 1000, currency_code: 'BYN',
    };
    const v = showtimesForDay({
      sessions: [
        { ...base, id: 1, starts_at_local: '19:15:00', typical_load_level: 'busy' },
        { ...base, id: 2, starts_at_local: '20:15:00', ends_at_local: '20:59:00', starts_at_utc: '2026-10-02T17:15:00Z', ends_at_utc: '2026-10-02T17:59:00Z' },
      ],
      now: new Date('2026-10-02T10:00:00Z'),
    });
    assert.deepEqual(v.groups[0].times.map((t) => t.load), ['busy', '']);
  });

  it('подсказка объясняет полоску, когда она есть', () => {
    const { scheduleInviteHint } = loadModel();
    assert.equal(
      scheduleInviteHint(true, true),
      'Выберите время — позовём на него друзей. Полоска — насколько обычно людно; на красные часы билет лучше взять заранее.'
    );
    assert.equal(scheduleInviteHint(true, false), 'Выберите время — позовём на него друзей.');
    assert.equal(scheduleInviteHint(false, true), 'Полоска под временем — насколько обычно людно в эти часы.');
    assert.equal(scheduleInviteHint(false, false), '');
  });
});

describe('TASK-290: живой остаток вместо полоски', () => {
  it('«N мест» из кассы — «осталось N», только когда 20 и меньше (TASK-333); прочие заметки — не остаток', () => {
    const { liveSeats } = loadModel();
    const pick = (x) => x && { label: x.label, low: x.low, gone: x.gone };
    assert.deepEqual(pick(liveSeats('110 мест')), { label: '110 мест', low: false, gone: false });
    assert.deepEqual(pick(liveSeats('23 мест')), { label: '23 места', low: false, gone: false });
    assert.deepEqual(pick(liveSeats('21 мест')), { label: '21 место', low: false, gone: false });
    assert.deepEqual(pick(liveSeats('20 мест')), { label: 'осталось\u00a020', low: true, gone: false });
    assert.deepEqual(pick(liveSeats('12 мест')), { label: 'осталось\u00a012', low: true, gone: false });
    assert.deepEqual(pick(liveSeats('нет мест')), { label: 'нет мест', low: true, gone: true });
    assert.deepEqual(pick(liveSeats('продажа закрыта')), { label: 'продажа закрыта', low: true, gone: true });
    assert.deepEqual(pick(liveSeats('мало мест, проверь в кассе')), {
      label: 'мало мест, проверь в кассе', low: true, gone: false,
    });
    assert.equal(liveSeats('30–35 человек'), null);
    assert.equal(liveSeats(''), null);
  });

  it('на времени видно и «96 мест», не только остаток до двадцати', () => {
    const { liveSeats, seatChipLabel } = loadModel();
    assert.equal(seatChipLabel(liveSeats('96 мест')), '96 мест');
    assert.equal(seatChipLabel(liveSeats('20 мест')), 'осталось\u00a020');
    assert.equal(seatChipLabel(liveSeats('мало мест, проверь в кассе')), 'мало мест, проверь в кассе');
    assert.equal(seatChipLabel(liveSeats('продажа закрыта')), 'продажа закрыта');
    assert.equal(seatChipLabel(liveSeats('нет мест')), 'нет мест');
    assert.equal(seatChipLabel(null), '');
  });

  it('с вместимостью: полоска — когда раскупили треть, цифра «72 из 115» (TASK-333)', () => {
    const { liveSeats, seatsFreeText } = loadModel();
    const half = liveSeats('72 мест', 115);
    assert.equal(half.filling, true);
    assert.equal(Math.round(half.sold * 100), 37);
    assert.equal(seatsFreeText(half), '72 из\u00a0115');
    assert.equal(liveSeats('97 мест', 115).filling, false);
    // «Осталось 13» уже говорит словом — полоска не дублирует.
    assert.equal(liveSeats('13 мест', 115).filling, false);
    assert.equal(seatsFreeText(liveSeats('13 мест', 115)), '13 из\u00a0115');
    // Без снимка кассы вместимости нет: ни полоски, ни «из».
    assert.equal(liveSeats('72 мест').filling, false);
    assert.equal(seatsFreeText(liveSeats('72 мест')), '72 места');
    assert.equal(seatsFreeText(liveSeats('нет мест', 115)), '');
    assert.equal(seatsFreeText(liveSeats('мало мест, проверь в кассе', 115)), 'мало мест, проверь в кассе');
  });

  it('при остатке из кассы подсказка не объясняет ни его, ни полоску (TASK-333)', () => {
    const { scheduleInviteHint } = loadModel();
    assert.equal(scheduleInviteHint(true, true, true), 'Выберите время — позовём на него друзей.');
    assert.equal(scheduleInviteHint(false, true, true), '');
  });
});

describe('scheduleWaitView (TASK-330)', () => {
  const NB = '\u00a0';

  it('says when the rink usually publishes, not when sessions are', () => {
    const { scheduleWaitView } = loadModel();
    const day = scheduleWaitView({ schedule_habit: { level: 'day', weekday: 4 } });
    assert.equal(day.title, 'Ждём новое расписание');
    assert.equal(day.habit, 'Каток обычно выкладывает расписание по' + NB + 'пятницам');
    const week = scheduleWaitView({ schedule_habit: { level: 'week', weekday: null } });
    assert.equal(week.habit, 'Каток обычно выкладывает расписание раз в' + NB + 'неделю');
    assert.equal(day.kicker, undefined);
    assert.equal(day.cta, 'Сообщить, когда появится');
  });

  it('keeps quiet without a habit or with a broken weekday', () => {
    const { scheduleWaitView } = loadModel();
    [
      {},
      { schedule_habit: null },
      { schedule_habit: { level: 'none', weekday: null } },
      { schedule_habit: { level: 'day', weekday: 7 } },
      { schedule_habit: { level: 'day', weekday: '4' } },
      { schedule_habit: { level: 'day', weekday: 2.5 } },
    ].forEach((card) => {
      const v = scheduleWaitView(card);
      assert.equal(v.title, 'Ждём новое расписание');
      assert.equal(v.habit, '');
    });
  });
});

describe('iceFeedView wait block (TASK-330)', () => {
  it('waits only for a rink that keeps a schedule and has no sessions', () => {
    const { iceFeedView } = loadModel();
    const habit = { level: 'day', weekday: 4 };
    const tracked = iceFeedView({ card: { schedule_tracked: true, schedule_habit: habit }, hasSessions: false });
    assert.ok(tracked.wait);
    assert.equal(tracked.wait.title, 'Ждём новое расписание');
    assert.equal(iceFeedView({ card: { schedule_tracked: false }, hasSessions: false }).wait, undefined);
    assert.equal(iceFeedView({ card: { schedule_tracked: true }, hasSessions: true }).wait, undefined);
  });

  it('keeps the phone-only and closed-season rinks as they are', () => {
    const { iceFeedView } = loadModel();
    const phone = iceFeedView({
      card: { schedule_tracked: true, schedule_mode: 'phone', phone: '+375 29 330-07-49' },
      hasSessions: false,
    });
    assert.equal(phone.wait, undefined);
    const closed = iceFeedView({
      card: { schedule_tracked: true, in_season: false, season_start_month: 12 },
      hasSessions: false,
    });
    assert.equal(closed.mode, 'closed');
    assert.equal(closed.wait, undefined);
  });

  it('keeps the call button next to the bell', () => {
    const { iceFeedView } = loadModel();
    const feed = iceFeedView({ card: { schedule_tracked: true, phone: '+375 29 330-07-49' }, hasSessions: false });
    assert.ok(feed.wait);
    assert.equal(feed.mode, 'phone');
    assert.ok(feed.callHref);
  });
});

describe('тёплый кэш карточки (TASK-332)', () => {
  const memStorage = () => {
    const mem = {};
    return { mem, getItem: (k) => (k in mem ? mem[k] : null), setItem: (k, v) => { mem[k] = String(v); }, removeItem: (k) => { delete mem[k]; } };
  };

  it('каток и расписание читаются обратно, пока не протухли', () => {
    const { readArenaWarm, writeArenaWarm, ARENA_WARM_TTL_MS } = loadModel();
    const st = memStorage();
    assert.equal(writeArenaWarm(st, '3', { card: { id: 3 } }, 1000), true);
    assert.equal(writeArenaWarm(st, '3', { sessions: { days: [] } }, 1500), true);
    const got = readArenaWarm(st, '3', 2000);
    assert.deepEqual(got.card, { id: 3 });
    assert.deepEqual(got.sessions, { days: [] });
    assert.equal(readArenaWarm(st, '3', 1500 + ARENA_WARM_TTL_MS + 1), null);
    writeArenaWarm(st, '3', {
      sessions: { days: [{ sessions: [{ capacity_note: '96 мест' }] }] },
    }, 2000);
    assert.equal(readArenaWarm(st, '3', 2000 + 30 * 1000).sessions.days[0].sessions[0].capacity_note, '96 мест');
    assert.equal(readArenaWarm(st, '3', 2000 + 61 * 1000).sessions.days[0].sessions[0].capacity_note, undefined);
    assert.equal(readArenaWarm(st, '4', 2000), null);
  });

  it('без катка расписание одно не пишется; держит четыре последних', () => {
    const { readArenaWarm, writeArenaWarm } = loadModel();
    const st = memStorage();
    assert.equal(writeArenaWarm(st, '9', { sessions: { days: [] } }, 1), false);
    for (let i = 1; i <= 5; i++) writeArenaWarm(st, String(i), { card: { id: i } }, i * 10);
    assert.equal(readArenaWarm(st, '1', 60), null);
    assert.deepEqual(readArenaWarm(st, '5', 60).card, { id: 5 });
  });
});
