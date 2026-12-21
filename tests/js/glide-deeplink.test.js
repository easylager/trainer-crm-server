/**
 * TASK-223: ранний redirect и парсер start_param (glide-deeplink.js).
 * Run: node --test tests/js/glide-deeplink.test.js
 */
'use strict';

const { describe, it } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const webapp = path.resolve(__dirname, '../../static/webapp');

function load() {
  const modPath = path.join(webapp, 'glide-deeplink.js');
  delete require.cache[require.resolve(modPath)];
  return require(modPath);
}

describe('GlideDeepLink.deepLinkTarget', () => {
  const G = load();

  it('arena и catalog как в шелле', () => {
    assert.deepEqual(G.deepLinkTarget('arena_42'), { key: 'arena', path: 'arena?ref=42' });
    assert.deepEqual(G.deepLinkTarget('arena_42_s_9001'), { key: 'arena', path: 'arena?ref=42&s=9001' });
    assert.deepEqual(G.deepLinkTarget('catalog_7_skate_weekend'), {
      key: 'ice',
      path: 'ice?city_id=7&intent=skate&when=weekend',
    });
    assert.deepEqual(G.deepLinkTarget('catalog_7_ohm'), {
      key: 'ice',
      path: 'ice?city_id=7&intent=ohm',
    });
    assert.deepEqual(G.deepLinkTarget('catalog_7_ohm_weekend'), {
      key: 'ice',
      path: 'ice?city_id=7&intent=ohm&when=weekend',
    });
    assert.deepEqual(G.deepLinkTarget('catalog_7_service'), {
      key: 'ice',
      path: 'ice?city_id=7&intent=service',
    });
    assert.deepEqual(G.deepLinkTarget('trainer_15'), {
      key: 'trainers',
      path: 'trainers?trainer_id=15',
    });
    assert.equal(G.deepLinkTarget('nope'), null);
    assert.deepEqual(G.deepLinkTarget('giveaway'), { key: 'giveaway', path: 'giveaway' });
    assert.deepEqual(G.deepLinkTarget('giveaway_ref_7820123456'), {
      key: 'giveaway',
      path: 'giveaway?ref=7820123456',
    });
  });
});

describe('GlideDeepLink.readStartParam', () => {
  const G = load();

  it('trainer_ открывает карточку тренера в витрине (TASK-357); каток — фильтром', () => {
    assert.deepEqual(G.deepLinkTarget('trainer_7'), { key: 'trainers', path: 'trainers?trainer_id=7' });
    assert.deepEqual(G.deepLinkTarget('trainer_7_a_3'), {
      key: 'trainers',
      path: 'trainers?trainer_id=7&arena_id=3',
    });
    // TASK-351: метка источника не меняет экран; кривая метка игнорируется.
    assert.deepEqual(G.deepLinkTarget('trainer_7_v_p3'), { key: 'trainers', path: 'trainers?trainer_id=7' });
    assert.deepEqual(G.deepLinkTarget('trainer_7_v_x3'), { key: 'trainers', path: 'trainers?trainer_id=7' });
    assert.equal(G.deepLinkTarget('trainer_0'), null);
    assert.equal(G.deepLinkTarget('trainer_7_a_'), null);
  });

  it('trainer_<id>_s_<slot> — сразу запись на это время; хвосты _a_/_s_/_v_ в любом порядке (TASK-357)', () => {
    assert.deepEqual(G.deepLinkTarget('trainer_7_s_55'), { key: 'trainers', path: 'trainers?trainer_id=7&slot_id=55' });
    const want = { key: 'trainers', path: 'trainers?trainer_id=7&slot_id=55&arena_id=3&via=p3' };
    assert.deepEqual(G.deepLinkTarget('trainer_7_a_3_s_55_v_p3'), want);
    assert.deepEqual(G.deepLinkTarget('trainer_7_v_p3_s_55_a_3'), want);
    // Незнакомый хвост и via без слота — карточка тренера в витрине.
    assert.deepEqual(G.deepLinkTarget('trainer_7_v_c1'), { key: 'trainers', path: 'trainers?trainer_id=7' });
    assert.deepEqual(G.deepLinkTarget('trainer_7_zz_1_a_3'), { key: 'trainers', path: 'trainers?trainer_id=7&arena_id=3' });
    assert.deepEqual(G.parseTrainerDeepLink('trainer_7_s_0'), { trainerId: 7, arenaId: null, slotId: null, via: null, intent: null });
  });

  it('хвост _i_ — действие сразу при открытии карточки тренера (кнопки сайта)', () => {
    assert.deepEqual(G.deepLinkTarget('trainer_7_v_k1_i_save'), { key: 'trainers', path: 'trainers?trainer_id=7&intent=save' });
    assert.deepEqual(G.deepLinkTarget('trainer_7_i_request'), { key: 'trainers', path: 'trainers?trainer_id=7&intent=request' });
    assert.deepEqual(G.deepLinkTarget('trainer_7_i_drop'), { key: 'trainers', path: 'trainers?trainer_id=7' });
  });

  it('читает initDataUnsafe, hash и query', () => {
    assert.equal(
      G.readStartParam({
        Telegram: { WebApp: { initDataUnsafe: { start_param: 'arena_1' } } },
        location: { search: '', hash: '' },
      }),
      'arena_1'
    );
    assert.equal(
      G.readStartParam({
        location: { search: '', hash: '#tgWebAppData=1&tgWebAppStartParam=arena_2' },
      }),
      'arena_2'
    );
    assert.equal(
      G.readStartParam({
        location: { search: '?tgWebAppStartParam=catalog_3', hash: '' },
      }),
      'catalog_3'
    );
    assert.equal(
      G.readStartParam({
        location: { search: '?startapp=catalog', hash: '' },
      }),
      'catalog'
    );
  });
});

describe('GlideDeepLink.resolveArenaDeepLinkTarget (TASK-257)', () => {
  const G = load();

  it('без флага — arena?ref=42&s=9', async () => {
    const target = await G.resolveArenaDeepLinkTarget('arena_42_s_9', { serverPlaceCard: false });
    assert.deepEqual(target, { key: 'arena', path: 'arena?ref=42&s=9' });
  });

  it('с флагом — public_path?s=9', async () => {
    const target = await G.resolveArenaDeepLinkTarget('arena_42_s_9', {
      serverPlaceCard: true,
      fetchPublicArenaCard: async () => ({ public_path: '/p/minsk/chizhovka-arena' }),
    });
    assert.deepEqual(target, { key: 'place', path: '/p/minsk/chizhovka-arena?s=9' });
  });

  it('с флагом без public_path — fallback arena?ref=', async () => {
    const target = await G.resolveArenaDeepLinkTarget('arena_42_s_9', {
      serverPlaceCard: true,
      fetchPublicArenaCard: async () => ({}),
    });
    assert.deepEqual(target, { key: 'arena', path: 'arena?ref=42&s=9' });
  });
});

describe('GlideDeepLink.maybeEarlyRedirect', () => {
  const G = load();

  function memStorage() {
    const map = new Map();
    return {
      getItem(k) {
        return map.has(k) ? map.get(k) : null;
      },
      setItem(k, v) {
        map.set(k, String(v));
      },
    };
  }

  it('arena startapp не редиректит из head — ждёт session в shell (TASK-257)', () => {
    const storage = memStorage();
    let replaced = '';
    const loc = {
      href: 'https://app.test/webapp/client-home',
      pathname: '/webapp/client-home',
      search: '',
      hash: '#tgWebAppData=abc',
      replace(u) {
        replaced = u;
      },
    };
    const ok = G.maybeEarlyRedirect({
      location: loc,
      sessionStorage: storage,
      Telegram: { WebApp: { initDataUnsafe: { start_param: 'arena_9_s_11' } } },
    });
    assert.equal(ok, false);
    assert.equal(replaced, '');
  });

  it('не редиректит при уже использованном start_param', () => {
    const storage = memStorage();
    storage.setItem(G.DEEP_LINK_FLAG, 'arena_9');
    let replaced = '';
    const loc = {
      href: 'https://app.test/webapp/client-home',
      pathname: '/webapp/client-home',
      search: '',
      hash: '',
      replace(u) {
        replaced = u;
      },
    };
    const ok = G.maybeEarlyRedirect({
      location: loc,
      sessionStorage: storage,
      Telegram: { WebApp: { initDataUnsafe: { start_param: 'arena_9' } } },
    });
    assert.equal(ok, false);
    assert.equal(replaced, '');
  });

  it('не редиректит, если уже на целевой ice-странице', () => {
    const storage = memStorage();
    let replaced = '';
    const loc = {
      href: 'https://app.test/webapp/ice?city_id=7',
      pathname: '/webapp/ice',
      search: '?city_id=7',
      hash: '',
      replace(u) {
        replaced = u;
      },
    };
    const ok = G.maybeEarlyRedirect({
      location: loc,
      sessionStorage: storage,
      Telegram: { WebApp: { initDataUnsafe: { start_param: 'catalog_7' } } },
    });
    assert.equal(ok, false);
    assert.equal(replaced, '');
  });

  it('catalog_* с главной сразу уходит на ice, не дожидаясь body', () => {
    const storage = memStorage();
    let replaced = '';
    const loc = {
      href: 'https://app.test/webapp/client-home#tgWebAppStartParam=catalog_7',
      pathname: '/webapp/client-home',
      search: '',
      hash: '#tgWebAppStartParam=catalog_7',
      replace(u) {
        replaced = u;
      },
    };
    const ok = G.maybeEarlyRedirect({
      location: loc,
      sessionStorage: storage,
      Telegram: { WebApp: { initDataUnsafe: { start_param: 'catalog_7' } } },
    });
    assert.equal(ok, true);
    assert.equal(replaced, '/webapp/ice?city_id=7#tgWebAppStartParam=catalog_7');
    assert.equal(storage.getItem(G.DEEP_LINK_FLAG), 'catalog_7');
  });

  it('слот с сайта: WebApp.ready() раньше редиректа, иначе заставка Telegram не гаснет', () => {
    const storage = memStorage();
    const order = [];
    const loc = {
      href: 'https://app.test/webapp/client-home#tgWebAppStartParam=trainer_11_s_453',
      pathname: '/webapp/client-home',
      search: '',
      hash: '#tgWebAppStartParam=trainer_11_s_453',
      replace(u) {
        order.push('replace:' + u);
      },
    };
    const ok = G.maybeEarlyRedirect({
      location: loc,
      sessionStorage: storage,
      Telegram: {
        WebApp: {
          ready() {
            order.push('ready');
          },
          initDataUnsafe: { start_param: 'trainer_11_s_453' },
        },
      },
    });
    assert.equal(ok, true);
    assert.deepEqual(order, [
      'ready',
      'replace:/webapp/trainers?trainer_id=11&slot_id=453#tgWebAppStartParam=trainer_11_s_453',
    ]);
  });

  it('?startapp= тренера несёт слот, каток и via одним «?»', () => {
    const storage = memStorage();
    let replaced = '';
    const sp = 'trainer_7_s_55_a_3_v_p3';
    const loc = {
      href: 'https://app.test/webapp/client-home?startapp=' + sp,
      pathname: '/webapp/client-home',
      search: '?startapp=' + sp,
      hash: '',
      replace(u) { replaced = u; },
    };
    const ok = G.maybeEarlyRedirect({ location: loc, sessionStorage: storage, Telegram: { WebApp: {} } });
    assert.equal(ok, true);
    assert.equal((replaced.match(/\?/g) || []).length, 1, replaced);
    const u = new URL(replaced, 'https://app.test');
    assert.equal(u.pathname, '/webapp/trainers');
    assert.equal(u.searchParams.get('trainer_id'), '7');
    assert.equal(u.searchParams.get('slot_id'), '55');
    assert.equal(u.searchParams.get('arena_id'), '3');
    assert.equal(u.searchParams.get('via'), 'p3');
    assert.equal(u.searchParams.get('startapp'), sp);
  });

  it('повтор того же startapp в сессии не уводит со страницы', () => {
    const storage = memStorage();
    storage.setItem(G.DEEP_LINK_FLAG, 'trainer_7_s_55');
    let replaced = '';
    const loc = {
      href: 'https://app.test/webapp/client-home#tgWebAppStartParam=trainer_7_s_55',
      pathname: '/webapp/client-home',
      search: '',
      hash: '#tgWebAppStartParam=trainer_7_s_55',
      replace(u) { replaced = u; },
    };
    const ok = G.maybeEarlyRedirect({
      location: loc,
      sessionStorage: storage,
      Telegram: { WebApp: { initDataUnsafe: { start_param: 'trainer_7_s_55' } } },
    });
    assert.equal(ok, false);
    assert.equal(replaced, '');
  });
});

describe('client-home подключает early redirect до body', () => {
  const html = fs.readFileSync(path.join(webapp, 'client-home.html'), 'utf8');
  const head = html.slice(0, html.indexOf('</head>'));

  it('glide-deeplink.js синхронно после Telegram SDK, без defer', () => {
    assert.match(head, /<script src="glide-deeplink\.js\?v=[^"]+"><\/script>/);
    assert.doesNotMatch(head, /<script defer[^>]*glide-deeplink/);
    const tg = head.indexOf('telegram-web-app.js');
    const dl = head.indexOf('glide-deeplink.js');
    const bodyTag = html.indexOf('<body');
    assert.ok(tg >= 0 && dl > tg, 'redirect читает start_param из уже загруженного SDK');
    assert.ok(dl < bodyTag, 'уходим до разбора главной');
  });
});

describe('«Кто кого» из сообщений бота (TASK-335)', () => {
  const G = require('../../static/webapp/glide-deeplink.js');
  it('ход за сторону, матчи, итоги месяца, выключить напоминания', () => {
    assert.deepEqual(G.deepLinkTarget('kkn_42_h'), { key: 'kto-kogo', path: 'kto-kogo?pick=42&side=home' });
    assert.deepEqual(G.deepLinkTarget('kkn_42_a'), { key: 'kto-kogo', path: 'kto-kogo?pick=42&side=away' });
    assert.deepEqual(G.deepLinkTarget('kkn_42'), { key: 'kto-kogo', path: 'kto-kogo?match=42' }); // «Сыграть» — сразу матч
    // Ход с сайта: метка места уходит в заход игры.
    assert.deepEqual(G.deepLinkTarget('kkn_42_h_sitematch'), { key: 'kto-kogo', path: 'kto-kogo?pick=42&side=home&src=sitematch' });
    assert.equal(G.deepLinkTarget('kkn_42_h_x'), null);
    assert.deepEqual(G.deepLinkTarget('kkmo_7'), { key: 'kto-kogo', path: 'kto-kogo?month=7' });
    // «Вечер в лиге» (TASK-431): kkv_<лига>_<ГГГГММДД>.
    assert.deepEqual(G.deepLinkTarget('kkv_12_20261118'), { key: 'kto-kogo', path: 'kto-kogo?league=12&day=2026-11-18' });
    assert.equal(G.deepLinkTarget('kkv_0_20261118'), null);
    assert.equal(G.deepLinkTarget('kkv_12_2026-11-18'), null);
    // «Собрать лигу» (TASK-431): kkg_<метка> — экран «Лига готова» и метка входа.
    assert.deepEqual(G.deepLinkTarget('kkg_LG1'), { key: 'kto-kogo', path: 'kto-kogo?ready=1&src=lg1' });
    assert.equal(G.deepLinkTarget('kkg_a'), null);
    assert.deepEqual(G.deepLinkTarget('kkoff'), { key: 'kto-kogo', path: 'kto-kogo?remind=off' });
    assert.deepEqual(G.deepLinkTarget('kkml'), { key: 'kto-kogo', path: 'kto-kogo?tab=matches' });
    assert.deepEqual(G.deepLinkTarget('kktb'), { key: 'kto-kogo', path: 'kto-kogo?tab=table' });
    // Рекламный вход: kks_<метка> ведёт в игру с ?src=, метка 2–16 латиница/цифры.
    assert.deepEqual(G.deepLinkTarget('kks_push1'), { key: 'kto-kogo', path: 'kto-kogo?src=push1' });
    assert.deepEqual(G.deepLinkTarget('kks_Site'), { key: 'kto-kogo', path: 'kto-kogo?src=site' });
    assert.equal(G.deepLinkTarget('kks_a'), null);
    assert.equal(G.deepLinkTarget('kks_a-b'), null);
    assert.equal(G.deepLinkTarget('kks_' + 'a'.repeat(17)), null);
    assert.deepEqual(G.deepLinkTarget('kkm_5'), { key: 'client-match', path: 'client-match?id=5' });
  });
});

describe('Mini App public URL recovery', () => {
  const G = load();

  function browser(url, { initData = 'signed', startParam = '', arenaId = '31', cityId = '18', storage = new Map() } = {}) {
    let current = new URL(url);
    const entries = [current.href];
    let index = 0;
    const loc = {
      get href() { return current.href; },
      set href(value) {
        current = new URL(value, current);
        entries.splice(++index, entries.length, current.href);
      },
      get pathname() { return current.pathname; },
      get search() { return current.search; },
      get hash() { return current.hash; },
      replace(value) {
        current = new URL(value, current);
        entries[index] = current.href;
      },
    };
    const history = {
      get length() { return entries.length; },
      back() { if (index > 0) current = new URL(entries[--index]); },
    };
    return {
      location: loc, history, entries,
      sessionStorage: { getItem: (key) => storage.get(key) || null, setItem: (key, value) => storage.set(key, value) },
      Telegram: { WebApp: { initData, initDataUnsafe: { start_param: startParam } } },
      document: {
        querySelector(selector) {
          const id = selector.includes('arena') ? arenaId : cityId;
          return id ? { getAttribute() { return id; } } : null;
        },
      },
    };
  }

  it('resolves webapp paths under /webapp even when launched on / or /p/', () => {
    for (const url of ['https://app.test/', 'https://app.test/p/orsha/orsha-arena']) {
      assert.equal(G.resolveWebappPath('client-match?id=5', { href: url }), '/webapp/client-match?id=5');
    }
  });

  it('launch on / replaces / and arena Back returns to the Mini App home', () => {
    const ctx = browser('https://app.test/#tgWebAppData=signed');
    assert.equal(G.maybePublicRedirect(ctx), true);
    assert.equal(ctx.location.pathname, '/webapp/client-home');
    assert.equal(ctx.history.length, 1);
    ctx.location.href = '/webapp/arena?ref=31';
    ctx.history.back();
    assert.equal(ctx.location.pathname, '/webapp/client-home');
    assert.ok(ctx.entries.every((url) => new URL(url).pathname !== '/'));
  });

  it('public entry preserves kkm_, arena_ session and catalog_ startapp targets', () => {
    for (const [sp, target] of [
      ['kkm_5_ABCD', '/webapp/client-match?id=5&c=ABCD'],
      ['arena_31_s_99', '/webapp/arena?ref=31&s=99'],
      ['catalog_18_skate_tomorrow', '/webapp/ice?city_id=18&intent=skate&when=tomorrow'],
    ]) {
      const ctx = browser('https://app.test/#tgWebAppData=signed', { startParam: sp });
      assert.equal(G.maybePublicRedirect(ctx), true);
      assert.equal(ctx.location.pathname + ctx.location.search, target);
      assert.equal(ctx.location.hash, '#tgWebAppData=signed');
      assert.equal(ctx.history.length, 1);
      assert.equal(ctx.sessionStorage.getItem(G.DEEP_LINK_FLAG), sp);
    }
  });

  it('recovers /p/, /c/ and /m/ to the corresponding screen and keeps context', () => {
    for (const [url, target] of [
      ['/p/orsha/orsha-arena?s=99&init_data=signed', '/webapp/arena?ref=31&s=99&init_data=signed'],
      ['/c/orsha?when=tomorrow&init_data=signed', '/webapp/ice?city_id=18&when=tomorrow&init_data=signed'],
      ['/m/5-dinamo?c=ABCD&init_data=signed', '/webapp/client-match?id=5&c=ABCD&init_data=signed'],
      // TASK-350: страница тренера сайта → его карточка в Mini App.
      ['/t/9-aleksandr-gaevskiy?init_data=signed', '/webapp/trainers?trainer_id=9&init_data=signed'],
      ['/t/9?init_data=signed', '/webapp/trainers?trainer_id=9&init_data=signed'],
    ]) {
      const ctx = browser('https://app.test' + url, { initData: '' });
      assert.equal(G.maybePublicRedirect(ctx), true);
      assert.equal(ctx.location.pathname + ctx.location.search, target);
      assert.equal(ctx.history.length, 1);
    }
  });

  it('used startapp cannot hijack recovery after Back to public /', () => {
    const storage = new Map([[G.DEEP_LINK_FLAG, 'arena_31'], ['glide_mini_app_active_v1', '1']]);
    const ctx = browser('https://app.test/', { storage, initData: '', startParam: 'arena_31' });
    assert.equal(G.maybePublicRedirect(ctx), true);
    assert.equal(ctx.location.pathname, '/webapp/client-home');
  });

  it('ordinary browser including empty Telegram SDK and startapp query stays public', () => {
    for (const url of ['/', '/?startapp=kkm_5', '/p/orsha/orsha-arena', '/c/orsha', '/m/5-dinamo', '/t/9-aleksandr-gaevskiy']) {
      const ctx = browser('https://app.test' + url, { initData: '' });
      assert.equal(G.maybePublicRedirect(ctx), false);
      assert.equal(ctx.location.href, 'https://app.test' + url);
    }
  });

  it('does not redirect /webapp or guess arena/city IDs when SSR metadata is missing', () => {
    for (const url of ['/webapp/client-home', '/webapp/arena?ref=31', '/p/orsha/unknown', '/c/unknown']) {
      const ctx = browser('https://app.test' + url, { arenaId: '', cityId: '' });
      assert.equal(G.maybePublicRedirect(ctx), false);
    }
  });

  it('recovers /hockey to the Mini App matches catalog without the site city slug', () => {
    for (const [url, target] of [
      ['/hockey', '/webapp/client-matches'],
      ['/hockey?city=orsha', '/webapp/client-matches'],
      ['/hockey?club=lokomotiv-orsha&init_data=signed', '/webapp/client-matches?team=lokomotiv-orsha&init_data=signed'],
    ]) {
      const ctx = browser('https://app.test' + url, { initData: url.includes('init_data') ? '' : 'signed' });
      assert.equal(G.maybePublicRedirect(ctx), true);
      assert.equal(ctx.location.pathname + ctx.location.search, url.includes('init_data') ? target : target + (target.includes('?') ? '&' : '?') + 'init_data=signed');
      assert.equal(ctx.history.length, 1);
    }
  });

  it('ordinary browser keeps /hockey public', () => {
    const ctx = browser('https://app.test/hockey?city=orsha', { initData: '' });
    assert.equal(G.maybePublicRedirect(ctx), false);
    assert.equal(ctx.location.pathname, '/hockey');
  });

  it('повтор startapp тренера со страницы /t/ открывает карточку, не главную', () => {
    const storage = new Map([[G.DEEP_LINK_FLAG, 'trainer_7_s_55'], ['glide_mini_app_active_v1', '1']]);
    const ctx = browser('https://app.test/t/7-anna?init_data=signed', { storage, initData: '', startParam: 'trainer_7_s_55' });
    assert.equal(G.maybePublicRedirect(ctx), true);
    assert.equal(ctx.location.pathname, '/webapp/trainers');
    const u = new URL(ctx.location.href);
    assert.equal((u.search.match(/\?/g) || []).length, 1);
    assert.equal(u.searchParams.get('trainer_id'), '7');
    assert.equal(u.searchParams.get('slot_id'), '55');
    assert.doesNotMatch(ctx.location.pathname, /client-home/);
  });

  it('использованная ссылка тренера 7 на /t/ другого тренера не перехватывает — открывается тренер страницы', () => {
    for (const sp of ['trainer_7', 'trainer_7_s_55']) {
      const storage = new Map([[G.DEEP_LINK_FLAG, sp], ['glide_mini_app_active_v1', '1']]);
      const ctx = browser('https://app.test/t/9-aleksandr?init_data=signed', { storage, initData: '', startParam: sp });
      assert.equal(G.maybePublicRedirect(ctx), true);
      const u = new URL(ctx.location.href);
      assert.equal(u.pathname, '/webapp/trainers');
      assert.equal(u.searchParams.get('trainer_id'), '9', sp);
      assert.equal(u.searchParams.get('slot_id'), null, sp);
      assert.equal(storage.get(G.DEEP_LINK_FLAG), sp);
    }
  });

  it('id тренера на /t/ сверяется числом: /t/70 не совпадает с trainer_7, /t/7 без слага — совпадает', () => {
    const other = browser('https://app.test/t/70-ivan?init_data=signed', {
      storage: new Map([[G.DEEP_LINK_FLAG, 'trainer_7_s_55'], ['glide_mini_app_active_v1', '1']]), initData: '', startParam: 'trainer_7_s_55',
    });
    assert.equal(G.maybePublicRedirect(other), true);
    assert.equal(new URL(other.location.href).searchParams.get('trainer_id'), '70');
    const same = browser('https://app.test/t/7?init_data=signed', {
      storage: new Map([[G.DEEP_LINK_FLAG, 'trainer_7_s_55'], ['glide_mini_app_active_v1', '1']]), initData: '', startParam: 'trainer_7_s_55',
    });
    assert.equal(G.maybePublicRedirect(same), true);
    const u = new URL(same.location.href);
    assert.equal(u.searchParams.get('trainer_id'), '7');
    assert.equal(u.searchParams.get('slot_id'), '55');
  });

  it('повтор startapp тренера с корня / ведёт на карточку, не на главную', () => {
    const storage = new Map([[G.DEEP_LINK_FLAG, 'trainer_7_s_55_a_3_v_p3'], ['glide_mini_app_active_v1', '1']]);
    const ctx = browser('https://app.test/?startapp=trainer_7_s_55_a_3_v_p3', { storage, initData: 'signed', startParam: '' });
    assert.equal(G.maybePublicRedirect(ctx), true);
    assert.equal(ctx.location.pathname, '/webapp/trainers');
    const u = new URL(ctx.location.href);
    assert.equal((u.search.match(/\?/g) || []).length, 1);
    assert.equal(u.searchParams.get('slot_id'), '55');
    assert.equal(u.searchParams.get('arena_id'), '3');
    assert.equal(u.searchParams.get('via'), 'p3');
  });

  it('intent вместе с via и ареной доезжает в адрес карточки', () => {
    assert.deepEqual(G.deepLinkTarget('trainer_7_s_55_a_9_v_p3_i_save'), {
      key: 'trainers',
      path: 'trainers?trainer_id=7&slot_id=55&arena_id=9&via=p3&intent=save',
    });
  });

  it('повтор group/catalog/arena/col_ с / при стоящем флаге остаётся главной', () => {
    // group_ и col_ приложению не цели: иначе проверка «осталась главная» пустая
    // (любой незнакомый параметр и так ведёт на client-home).
    assert.equal(G.deepLinkTarget('group_12'), null);
    assert.equal(G.deepLinkTarget('col_zamok'), null);
    assert.equal(G.deepLinkTarget('catalog_7').key, 'ice');
    assert.equal(G.deepLinkTarget('arena_9').key, 'arena');
    for (const sp of ['group_12', 'catalog_7', 'arena_9', 'col_zamok']) {
      const storage = new Map([[G.DEEP_LINK_FLAG, sp], ['glide_mini_app_active_v1', '1']]);
      const ctx = browser('https://app.test/', { storage, initData: 'signed', startParam: sp });
      assert.equal(G.maybePublicRedirect(ctx), true, sp);
      assert.equal(ctx.location.pathname, '/webapp/client-home', sp);
      assert.equal(new URL(ctx.location.href).searchParams.get('trainer_id'), null, sp);
    }
  });

  it('/ без startapp при защёлке Mini App открывает главную', () => {
    const storage = new Map([['glide_mini_app_active_v1', '1']]);
    const ctx = browser('https://app.test/', { storage, initData: 'signed', startParam: '' });
    assert.equal(G.maybePublicRedirect(ctx), true);
    assert.equal(ctx.location.pathname, '/webapp/client-home');
  });

  it('public home and shared place/city/match template wire recovery', () => {
    for (const file of ['catalog-home.html', 'b.html']) {
      const html = fs.readFileSync(path.join(webapp, '../share', file), 'utf8');
      assert.match(html.slice(0, html.indexOf('</head>')), /src="\/static\/webapp\/glide-deeplink\.js\?v=/);
    }
  });
});
