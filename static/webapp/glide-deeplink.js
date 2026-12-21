/**
 * startapp-диплинки Mini App (TASK-223 / P1-4).
 * Парсер start_param и ранний redirect до загрузки тела entry-страницы.
 * Контракт совпадает с src/application/place_links.py и mini-app-client-shell.js.
 */
(function (global, factory) {
  'use strict';
  var api = factory();
  if (typeof module !== 'undefined' && module.exports) {
    module.exports = api;
  }
  if (global) {
    global.GlideDeepLink = api;
  }
})(typeof window !== 'undefined' ? window : typeof global !== 'undefined' ? global : this, function () {
  'use strict';

  var DEEP_LINK_FLAG = 'glide_start_param_used_v1';

  function readStartParam(ctx) {
    ctx = ctx || {};
    var loc = ctx.location || (typeof location !== 'undefined' ? location : null);
    var tg =
      ctx.Telegram ||
      (typeof window !== 'undefined' && window.Telegram) ||
      (typeof global !== 'undefined' && global.Telegram);
    var webApp = tg && tg.WebApp;
    var fromTg = webApp && webApp.initDataUnsafe && webApp.initDataUnsafe.start_param;
    if (fromTg) return String(fromTg);
    if (!loc) return '';
    try {
      var hash = loc.hash || '';
      var m = /(?:^|[&#])tgWebAppStartParam=([^&]+)/.exec(hash);
      if (m) return decodeURIComponent(m[1]);
    } catch (e) { /* ignore */ }
    try {
      var qp = new URLSearchParams(loc.search || '');
      return qp.get('tgWebAppStartParam') || qp.get('startapp') || '';
    } catch (e2) {
      return '';
    }
  }

  function parseArenaDeepLink(sp) {
    sp = String(sp || '').trim();
    var arena = /^arena[_-]([1-9][0-9]*)(?:_s_([1-9][0-9]*))?$/i.exec(sp);
    if (!arena) return null;
    return { arenaId: arena[1], sessionId: arena[2] || null };
  }

  function arenaLegacyMiniAppPath(arenaId, sessionId) {
    var arenaPath = 'arena?ref=' + encodeURIComponent(String(arenaId));
    if (sessionId != null) arenaPath += '&s=' + encodeURIComponent(String(sessionId));
    return arenaPath;
  }

  function arenaPlacePath(publicPath, sessionId) {
    var path = String(publicPath || '').trim();
    if (!path) return '';
    if (sessionId != null) return path + '?s=' + encodeURIComponent(String(sessionId));
    return path;
  }

  /**
   * TASK-257: при serverPlaceCard — public_path из GET /api/public/arenas/{id}, иначе arena?ref=.
   */
  function resolveArenaDeepLinkTarget(sp, options) {
    options = options || {};
    var parsed = parseArenaDeepLink(sp);
    if (!parsed) return Promise.resolve(null);
    var legacy = { key: 'arena', path: arenaLegacyMiniAppPath(parsed.arenaId, parsed.sessionId) };
    if (!options.serverPlaceCard) return Promise.resolve(legacy);
    var fetchCard = options.fetchPublicArenaCard;
    if (typeof fetchCard !== 'function') return Promise.resolve(legacy);
    return Promise.resolve()
      .then(function () {
        return fetchCard(parsed.arenaId);
      })
      .then(function (card) {
        var pub = card && card.public_path;
        if (!pub) return legacy;
        return { key: 'place', path: arenaPlacePath(pub, parsed.sessionId) };
      })
      .catch(function () {
        return legacy;
      });
  }

  /**
   * ``trainer_<id>`` + хвосты ``_<ключ>_<значение>`` в любом порядке (place_links.parse_trainer_start_param):
   * ``_a_<arena>`` — пришли с катка, ``_s_<slot>`` — запись на это время (TASK-357), ``_v_<via>`` —
   * откуда (TASK-351), ``_i_save`` / ``_i_request`` — действие сразу при открытии карточки (кнопки сайта).
   * Незнакомые хвосты игнорируются; кривой хвост (``trainer_7_a_``) — не ссылка тренера.
   */
  function parseTrainerDeepLink(sp) {
    var m = /^trainer_([1-9][0-9]*)((?:_[a-z]+_[A-Za-z0-9]+)*)$/i.exec(String(sp || '').trim());
    if (!m) return null;
    var out = { trainerId: Number(m[1]), arenaId: null, slotId: null, via: null, intent: null };
    var re = /_([a-z]+)_([A-Za-z0-9]+)/gi;
    var t;
    while ((t = re.exec(m[2]))) {
      var key = t[1].toLowerCase();
      var val = t[2];
      var num = /^[1-9][0-9]*$/.test(val) ? Number(val) : null;
      if (key === 'a' && num && out.arenaId == null) out.arenaId = num;
      else if (key === 's' && num && out.slotId == null) out.slotId = num;
      else if (key === 'v' && out.via == null && /^[pck][1-9][0-9]{0,8}$/i.test(val)) out.via = val.toLowerCase();
      else if (key === 'i' && out.intent == null && /^(save|request)$/i.test(val)) out.intent = val.toLowerCase();
    }
    return out;
  }

  /**
   * Карточка тренера — тот же путь, что тап по тренеру на карточке катка (arena-card-model.buildBookingHref).
   * Со слотом — сразу запись на это время в витрине тренеров (``trainers``); занято/прошло — «Время заняли».
   */
  function trainerDeepLinkTarget(sp) {
    var p = parseTrainerDeepLink(sp);
    if (!p) return null;
    if (p.slotId) {
      var q = 'trainers?trainer_id=' + p.trainerId + '&slot_id=' + p.slotId;
      if (p.arenaId) q += '&arena_id=' + p.arenaId;
      if (p.via) q += '&via=' + encodeURIComponent(p.via);
      if (p.intent) q += '&intent=' + p.intent;
      return { key: 'trainers', path: q };
    }
    // TASK-357: ссылка тренера с сайта открывает новую карточку тренера в витрине.
    var path = 'trainers?trainer_id=' + p.trainerId + (p.arenaId ? '&arena_id=' + p.arenaId : '');
    if (p.intent) path += '&intent=' + p.intent;
    return { key: 'trainers', path: path };
  }

  function deepLinkTarget(sp) {
    sp = String(sp || '').trim();
    var parsed = parseArenaDeepLink(sp);
    if (parsed) {
      return { key: 'arena', path: arenaLegacyMiniAppPath(parsed.arenaId, parsed.sessionId) };
    }
    if (/^catalog$/i.test(sp)) return { key: 'ice', path: 'ice' };
    if (/^giveaway$/i.test(sp)) return { key: 'giveaway', path: 'giveaway' };
    var giveawayRef = /^giveaway_ref_([1-9][0-9]{0,15})$/i.exec(sp);
    if (giveawayRef) return { key: 'giveaway', path: 'giveaway?ref=' + giveawayRef[1] };
    var coach = trainerDeepLinkTarget(sp);
    if (coach) return coach;
    var catalog =
      /^catalog_([1-9][0-9]*)(?:_(skate|coach|shop|gym|ice|outdoor|choreo|pool|other|ohm|service))?(?:_(today_evening|today|tomorrow|weekend))?$/i.exec(
        sp
      );
    // «Кто кого»: приглашение в лигу друзей (TASK-298/299).
    var league = /^kk_([A-Za-z0-9]{4,16})$/.exec(sp);
    if (league) return { key: 'kto-kogo', path: 'kto-kogo?join=' + league[1].toUpperCase() };
    // Рекламный вход: kks_<метка> — откуда пришёл человек (соцсети, рассылка); метка 2–16 латиница/цифры.
    var promo = /^kks_([A-Za-z0-9]{2,16})$/.exec(sp);
    if (promo) return { key: 'kto-kogo', path: 'kto-kogo?src=' + promo[1].toLowerCase() };
    // Кнопки карточек в чате (TASK-300): kkl_КОД — приглашение, kkr[_КОД] — итог «в точку!».
    var fromCard = /^kk([lr])(?:_([A-Za-z0-9]{4,16}))?$/.exec(sp);
    if (fromCard) {
      var cardKind = fromCard[1] === 'l' ? 'league' : 'result';
      if (fromCard[2]) return { key: 'kto-kogo', path: 'kto-kogo?join=' + fromCard[2].toUpperCase() + '&from=' + cardKind };
      if (cardKind === 'result') return { key: 'kto-kogo', path: 'kto-kogo?from=result' };
    }
    // Сообщения бота «Кто кого» (TASK-335): kkn[_<матч>[_h|_a]] — к матчу или сразу ход за сторону,
    // kkmo_<гонка> — итоги месяца, kkoff — выключить напоминания.
    // kkn_<матч>_<h|a>_<метка> — тот же ход с сайта: метка места уходит в заход и первый ход.
    var kkPick = /^kkn(?:_([1-9][0-9]*)(?:_([ha])(?:_([A-Za-z0-9]{2,16}))?)?)?$/.exec(sp);
    if (kkPick) {
      if (kkPick[2]) {
        var pickPath = 'kto-kogo?pick=' + kkPick[1] + '&side=' + (kkPick[2] === 'h' ? 'home' : 'away');
        return { key: 'kto-kogo', path: pickPath + (kkPick[3] ? '&src=' + kkPick[3].toLowerCase() : '') };
      }
      // «Сыграть» / «Открыть матч» из чата: сразу экран матча (счёт и козырь — там), без номера — главная игры.
      return { key: 'kto-kogo', path: kkPick[1] ? 'kto-kogo?match=' + kkPick[1] : 'kto-kogo' };
    }
    // «Собрать лигу» из еженедельного приглашения (TASK-431): kkg_<метка> — экран «Лига готова» и метка входа.
    var kkReady = /^kkg_([A-Za-z0-9]{2,16})$/.exec(sp);
    if (kkReady) return { key: 'kto-kogo', path: 'kto-kogo?ready=1&src=' + kkReady[1].toLowerCase() };
    // «Вечер в лиге» из вечерней сводки (TASK-431): kkv_<лига>_<ГГГГММДД> — вечер лиги за игровой день.
    var kkEvening = /^kkv_([1-9][0-9]*)_(\d{4})(\d{2})(\d{2})$/.exec(sp);
    if (kkEvening) return { key: 'kto-kogo', path: 'kto-kogo?league=' + kkEvening[1] + '&day=' + kkEvening[2] + '-' + kkEvening[3] + '-' + kkEvening[4] };
    var kkMonth = /^kkmo_([1-9][0-9]*)$/.exec(sp);
    if (kkMonth) return { key: 'kto-kogo', path: 'kto-kogo?month=' + kkMonth[1] };
    if (sp === 'kkoff') return { key: 'kto-kogo', path: 'kto-kogo?remind=off' };
    // Кнопки под итогом в чате: kkml — «Следующие матчи» (ход со счётом и козырем — в приложении), kktb — «Таблица».
    if (sp === 'kkml') return { key: 'kto-kogo', path: 'kto-kogo?tab=matches' };
    if (sp === 'kktb') return { key: 'kto-kogo', path: 'kto-kogo?tab=table' };
    // Домашний матч — ивент (TASK-304): kkm_<матч>[_<код компании>] — «Подробнее» и «Позвать» из чата.
    var matchEvent = /^kkm_([1-9][0-9]*)(?:_([A-Za-z0-9]{4,16}))?$/.exec(sp);
    if (matchEvent) {
      return { key: 'client-match', path: 'client-match?id=' + matchEvent[1] + (matchEvent[2] ? '&c=' + matchEvent[2] : '') };
    }
    var company = /^company_([1-9][0-9]*)$/i.exec(sp);
    if (company) return { key: 'ice-company', path: 'ice-company?s=' + company[1] };
    if (catalog) {
      var q = 'city_id=' + catalog[1];
      var intent = (catalog[2] || '').toLowerCase();
      var when = (catalog[3] || '').toLowerCase();
      var venueToken =
        intent === 'shop' ||
        intent === 'gym' ||
        intent === 'ice' ||
        intent === 'outdoor' ||
        intent === 'choreo' ||
        intent === 'pool' ||
        intent === 'other';
      if (venueToken) q += '&venue=' + intent;
      else if (intent) q += '&intent=' + intent;
      else if (when) q += '&intent=skate';
      if (when) q += '&when=' + when;
      return { key: 'ice', path: 'ice?' + q };
    }
    return null;
  }

  function pathnameKey(loc) {
    loc = loc || (typeof location !== 'undefined' ? location : { pathname: '' });
    var p = String(loc.pathname || '').replace(/\/$/, '');
    var seg = p.split('/').pop() || '';
    return seg.replace(/\.html$/, '');
  }

  function isAlreadyOnTarget(loc, target) {
    var current = pathnameKey(loc);
    if (current === target.key && target.key === 'arena') return true;
    if (current === target.key) {
      var wantQ = target.path.indexOf('?') >= 0 ? '?' + target.path.split('?')[1] : '';
      if (String(loc.search || '') === wantQ) return true;
      // Пришли редиректом с параметром из адреса (carryStartParam): тот же экран, без startapp.
      var have = new URLSearchParams(String(loc.search || ''));
      if (have.has('startapp')) {
        have.delete('startapp');
        var rest = have.toString();
        if ((rest ? '?' + rest : '') === wantQ) return true;
      }
    }
    return false;
  }

  function resolveWebappPath(relativePath, loc) {
    var u = new URL(String(relativePath || ''), new URL('/webapp/', loc.href));
    return u.pathname + u.search;
  }

  /**
   * Экран загрузки Telegram висит, пока документ не вызовет ``ready()``.
   * Редирект по startapp (слот с сайта → витрина) уходит из ``<head>`` раньше theme.js,
   * и без этого вызова клиент остаётся на белом экране.
   */
  function notifyTelegramReady(ctx) {
    var tg = ctx && ctx.Telegram && ctx.Telegram.WebApp;
    if (!tg || typeof tg.ready !== 'function') return;
    try { tg.ready(); } catch (e) { /* старый клиент */ }
  }

  function maybePublicRedirect(ctx) {
    ctx = ctx || (typeof window !== 'undefined' ? window : {});
    var loc = ctx.location;
    if (!loc) return false;
    var p = loc.pathname;
    var hockeyList = p === '/hockey' || p === '/hockey/';
    if (p !== '/' && !hockeyList && !/^\/(p|c|m|t)\//.test(p)) return false;
    var tg = ctx.Telegram && ctx.Telegram.WebApp;
    var query = new URLSearchParams(loc.search || '');
    var hashParams = new URLSearchParams(String(loc.hash || '').replace(/^#/, ''));
    var storage;
    var active = !!((tg && tg.initData) || query.get('init_data') || hashParams.get('tgWebAppData'));
    try {
      storage = ctx.sessionStorage;
      if (active && storage) storage.setItem('glide_mini_app_active_v1', '1');
      if (storage && storage.getItem('glide_mini_app_active_v1') === '1') active = true;
    } catch (e) { /* storage может быть запрещён */ }
    if (!active) return false;

    var sp = String(readStartParam(ctx) || '').trim();
    var target = deepLinkTarget(sp);
    try {
      /* Повтор той же ссылки тренера с «/» или со страницы /t/ этого же тренера — снова карточка, слот не теряется
         (SPEC §8.3). На /t/ другого тренера использованная ссылка не перехватывает — открывается тренер страницы. */
      var coach = target && parseTrainerDeepLink(sp);
      var tPage = /^\/t\/([1-9][0-9]*)(?:-|$)/.exec(p);
      var trainerAgain = !!coach && (p === '/' || (!!tPage && Number(tPage[1]) === coach.trainerId));
      if (storage && storage.getItem(DEEP_LINK_FLAG) === sp && !trainerAgain) target = null;
    } catch (e2) { /* */ }
    var path = target && target.path;
    if (!path) {
      if (p === '/') path = 'client-home';
      /* Список сайта /hockey → каталог матчей Mini App. Город сайта — slug, каталог ждёт название: не подставляем. */
      else if (hockeyList) path = 'client-matches' + (/^[a-z0-9-]{1,64}$/.test(query.get('club') || '') ? '?team=' + query.get('club') : '');
      else if (/^\/m\/[1-9][0-9]*-/.test(p)) path = 'client-match?id=' + p.split('/')[2].split('-')[0];
      else if (/^\/t\/[1-9][0-9]*(?:-|$)/.test(p)) path = 'trainers?trainer_id=' + p.split('/')[2].split('-')[0];
      else {
        var attr = p.indexOf('/p/') === 0 ? 'data-arena-id' : 'data-city-id';
        var tag = ctx.document && ctx.document.querySelector('script[' + attr + ']');
        var id = tag && tag.getAttribute(attr);
        if (!/^[1-9][0-9]*$/.test(String(id || ''))) return false;
        path = attr === 'data-arena-id' ? 'arena?ref=' + id : 'ice?city_id=' + id;
      }
    }
    var url = new URL(resolveWebappPath(path, loc), loc.href);
    query.forEach(function (value, key) {
      if (hockeyList && (key === 'city' || key === 'club')) return;
      if (!url.searchParams.has(key)) url.searchParams.set(key, value);
    });
    if (p.indexOf('/c/') === 0 && !url.searchParams.has('when') && query.get('w')) {
      url.searchParams.set('when', query.get('w'));
    }
    if (!url.searchParams.has('init_data') && !hashParams.get('tgWebAppData') && tg && tg.initData) {
      url.searchParams.set('init_data', tg.initData);
    }
    try {
      if (target && storage) storage.setItem(DEEP_LINK_FLAG, sp);
    } catch (e3) { /* */ }
    notifyTelegramReady(ctx);
    loc.replace(url.pathname + url.search + (loc.hash || ''));
    return true;
  }

  function telegramStartParam(ctx) {
    var tg =
      (ctx && ctx.Telegram) ||
      (typeof window !== 'undefined' && window.Telegram) ||
      (typeof global !== 'undefined' && global.Telegram);
    var webApp = tg && tg.WebApp;
    return (webApp && webApp.initDataUnsafe && webApp.initDataUnsafe.start_param) || '';
  }

  /**
   * Параметр пришёл адресом (``?startapp=`` — кнопка бота на ``/start``), а не от Telegram:
   * несём его на экран назначения. От Telegram ``start_param`` виден на любой странице сеанса,
   * из адреса — только здесь; без этого метка источника записи (``trainer_7_v_p3``) и учёт
   * входа терялись бы на редиректе. Защёлка ``DEEP_LINK_FLAG`` уже стоит — петли нет.
   */
  function carryStartParam(pathAndQuery, sp, ctx) {
    if (!sp || telegramStartParam(ctx)) return pathAndQuery;
    var parts = String(pathAndQuery).split('?');
    var query = new URLSearchParams(parts.slice(1).join('?'));
    if (query.has('startapp') || query.has('tgWebAppStartParam')) return pathAndQuery;
    query.set('startapp', sp);
    return parts[0] + '?' + query.toString();
  }

  /**
   * Синхронный redirect из <head> entry-страницы. Возвращает true, если ушли со страницы.
   */
  function maybeEarlyRedirect(ctx) {
    ctx = ctx || {};
    var loc = ctx.location || (typeof location !== 'undefined' ? location : null);
    var storage = ctx.sessionStorage;
    if (!loc || !/^\/(?:webapp|static\/webapp)\//.test(loc.pathname || '')) return false;
    if (!storage && typeof sessionStorage !== 'undefined') storage = sessionStorage;
    var sp = String(readStartParam(ctx) || '').trim();
    /* Arena startapp ждёт mini_app_server_place_card из /client/session — обрабатывает shell. */
    if (parseArenaDeepLink(sp)) return false;
    var target = deepLinkTarget(sp);
    if (!target) return false;
    try {
      if (storage && storage.getItem(DEEP_LINK_FLAG) === sp) return false;
      if (storage) storage.setItem(DEEP_LINK_FLAG, sp);
    } catch (e) { /* без storage — как в шелле */ }
    if (isAlreadyOnTarget(loc, target)) return false;
    var pathAndQuery = carryStartParam(resolveWebappPath(target.path, loc), sp, ctx);
    var hash = loc.hash || '';
    notifyTelegramReady(ctx);
    loc.replace(pathAndQuery + hash);
    return true;
  }

  return {
    DEEP_LINK_FLAG: DEEP_LINK_FLAG,
    readStartParam: readStartParam,
    parseArenaDeepLink: parseArenaDeepLink,
    arenaLegacyMiniAppPath: arenaLegacyMiniAppPath,
    arenaPlacePath: arenaPlacePath,
    resolveArenaDeepLinkTarget: resolveArenaDeepLinkTarget,
    deepLinkTarget: deepLinkTarget,
    parseTrainerDeepLink: parseTrainerDeepLink,
    pathnameKey: pathnameKey,
    isAlreadyOnTarget: isAlreadyOnTarget,
    resolveWebappPath: resolveWebappPath,
    maybePublicRedirect: maybePublicRedirect,
    maybeEarlyRedirect: maybeEarlyRedirect,
    carryStartParam: carryStartParam,
  };
});

/* entry-страница подключает этот файл синхронно в <head> — уходим до разбора body */
(function () {
  if (typeof window === 'undefined' || !window.GlideDeepLink) return;
  function recover() {
    return window.GlideDeepLink.maybePublicRedirect(window);
  }
  try {
    if (!recover()) window.GlideDeepLink.maybeEarlyRedirect(window);
    window.document.addEventListener('DOMContentLoaded', recover);
    window.addEventListener('pageshow', recover);
  } catch (e) { /* не ломаем загрузку хаба */ }
})();
