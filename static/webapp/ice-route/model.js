/* Прогресс принадлежит аккаунту. Индекс рисунка rink_id не заменяет arena_id. */
(function (root) {
  'use strict';
  const ru = root.RuText || require('../ru-text.js');
  const visits = n => ru.countRu(n, 'визит', 'визита', 'визитов');
  const needed = n => ru.pluralRu(n, 'нужен', 'нужно', 'нужно') + ' ' + visits(n);
  const awards = n => ru.countRu(n, 'награда', 'награды', 'наград');
  const hockeyCount = profile => profile.crowns.length + profile.titles.length;
  const earned = (rink, reward) => rink.badges.some(b => b.threshold === reward.threshold);

  function next(rink) {
    const reward = rink.rewards.find(b => b.threshold > rink.visits);
    return reward ? 'Ещё ' + visits(reward.threshold - rink.visits) + ' до награды' : 'Все награды собраны';
  }

  function collection(rinks) {
    return rinks.slice().sort((a, b) => b.badges.length - a.badges.length || b.visits - a.visits);
  }

  function stats(rinks) {
    return rinks.reduce((s, r) => {
      s.visits += r.visits;
      s.rinks_unlocked += Number(r.visits > 0);
      s.badges_unlocked += r.badges.length;
      s.badges_total += r.rewards.length;
      return s;
    }, { visits: 0, rinks_unlocked: 0, rinks_total: rinks.length, badges_unlocked: 0, badges_total: 0 });
  }

  function training(rink, now) {
    const p = rink.pending_training;
    if (!p || now > Date.parse(p.expires_at)) return 'start';
    return now < Date.parse(p.confirm_from) ? 'wait' : 'confirm';
  }

  function active(rink, now) {
    return rink.sessions.filter(s => Date.parse(s.starts_at) <= now && now < Date.parse(s.ends_at));
  }

  const MAX_ACCURACY = 100;
  const MAX_AGE_MS = 60000;

  const errors = {
    denied: 'Без геопозиции не получится отметить визит. Разреши доступ в настройках и попробуй ещё раз.',
    unavailable: 'Это устройство не отдаёт геопозицию. Открой Glide на телефоне.',
    error: 'Не получилось определить, где ты. Проверь, что геолокация включена, и попробуй ещё раз.',
    missing_coordinates: 'Мы ещё уточняем, где этот каток на карте. Отметиться здесь пока нельзя.',
    poor_accuracy: 'Геопозиция слишком неточная, нужно до 100 м. Включи точную геопозицию в настройках телефона или подойди к выходу и попробуй ещё раз.',
    stale_location: 'Телефон прислал устаревшую геопозицию. Попробуй ещё раз.',
    ambiguous_arena: 'Здесь рядом два катка, и пока непонятно, на каком ты. Подойди ближе ко входу своего катка и попробуй ещё раз.',
    impossible_travel: 'Совсем недавно у тебя была отметка на другом катке. Попробуй чуть позже.',
    outside_rink: 'Похоже, ты далеко от катка. Отметиться можно, когда ты на месте.',
    unknown_arena: 'Этот каток сейчас недоступен, отметиться здесь нельзя.',
    no_active_session: 'Этот сеанс уже закончился или изменился. Мы обновили расписание.',
    session_already_counted: 'Этот сеанс уже засчитан.',
    training_already_counted: 'Тренировка на этом катке сегодня уже засчитана. Следующую можно отметить завтра.',
    unexpected_session: 'Не получилось отметить визит. Попробуй ещё раз.',
    invalid: 'Телефон прислал странную геопозицию. Попробуй ещё раз.',
    rate_limited: 'Слишком много попыток. Подожди немного и попробуй снова.',
    network: 'Нет связи с сервером. Проверь интернет и попробуй ещё раз.',
    auth: 'Открой Glide заново в Telegram, чтобы продолжить.',
  };

  function isStale(fix, at) {
    return !Number.isFinite(fix.timestamp) || Math.abs(at - fix.timestamp) > MAX_AGE_MS;
  }

  function checkin(rink, mode, sessionId, fix, clockOffset = 0) {
    if (fix.status !== 'granted') throw new Error(fix.status);
    if (!Number.isFinite(fix.accuracy) || fix.accuracy <= 0 || fix.accuracy > MAX_ACCURACY) throw new Error('poor_accuracy');
    if (!Number.isFinite(fix.timestamp)) throw new Error('stale_location');
    if (!Number.isFinite(fix.lat) || !Number.isFinite(fix.lon)) throw new Error('invalid');
    const body = {
      mode, arena_id: rink.arena_id, latitude: fix.lat, longitude: fix.lon,
      // Время замера переводим на часы сервера: спешащие часы телефона не должны давать stale_location.
      accuracy: fix.accuracy,
      measured_at: new Date(fix.timestamp + (Number.isFinite(clockOffset) ? clockOffset : 0)).toISOString(),
    };
    if (mode === 'mass') body.session_id = sessionId;
    return body;
  }

  function applyResult(rink, result) {
    if (result.status === 'pending') {
      rink.pending_training = result.pending_training;
      return;
    }
    if (result.session_id == null) {
      rink.pending_training = null;
      rink.training_counted = true;
    } else {
      const slot = (rink.sessions || []).find(s => s.session_id === result.session_id);
      if (slot) slot.counted = true;
    }
    rink.visits = result.visits;
    if (result.new_badge && !earned(rink, result.new_badge)) rink.badges.push(result.new_badge);
  }

  const timeZone = 'Europe/Minsk';
  const dayFmt = new Intl.DateTimeFormat('ru-RU', { timeZone, day: 'numeric', month: 'short' });
  const timeFmt = new Intl.DateTimeFormat('ru-RU', { timeZone, hour: '2-digit', minute: '2-digit' });
  const time = iso => timeFmt.format(new Date(iso));
  const day = iso => dayFmt.format(new Date(iso));
  const when = iso => day(iso) + ', ' + time(iso);
  const span = s => time(s.starts_at) + '–' + time(s.ends_at);
  // Конец окна в тот же день пишем без даты.
  const until = (from, to) => day(from) === day(to) ? time(to) : when(to);
  const isoDay = new Intl.DateTimeFormat('en-US', { timeZone, year: 'numeric', month: '2-digit', day: '2-digit' });
  function localInput(iso) {
    const p = {};
    for (const part of isoDay.formatToParts(new Date(iso))) p[part.type] = part.value;
    return p.year + '-' + p.month + '-' + p.day + 'T' + time(iso);
  }

  function invitation(rink, date) {
    const [day, hour] = date.split('T');
    const meet = hour ? 'Встречаемся ' + day.split('-').reverse().join('.') + ' в ' + hour + ' по Минску.'
      : 'Давай выберем сеанс!';
    return ['Пойдём кататься?', rink.city + ', ' + rink.name, rink.address, meet].filter(Boolean).join('\n');
  }

  // Выбранный сеанс: тот, что нажали, иначе единственный сеанс на это время.
  function inviteSlot(rink, date, picked) {
    if (!date) return null;
    const same = (rink.sessions || []).filter(s => localInput(s.starts_at) === date);
    const slot = same.find(s => s.session_id === picked) || (same.length === 1 ? same[0] : null);
    return slot ? slot.session_id : null;
  }

  // Страница катка /p/... по ?s= сразу показывает этот сеанс и кнопку «Я иду».
  function inviteUrl(rink, sessionId) {
    if (!sessionId) return rink.url;
    let url;
    try {
      url = new URL(rink.url);
    } catch {
      return rink.url;
    }
    if (!url.pathname.startsWith('/p/')) return rink.url;
    url.searchParams.set('s', String(sessionId));
    return url.href;
  }

  // С одной арены на другую ClientShell.navigate не уводит: для оболочки это повторное нажатие на ту же страницу.
  function arenaHop(path, pathname, shell) {
    if (!path.startsWith('arena?') || !/\/arena(\.html)?\/?$/.test(pathname || '')) return null;
    if (!shell?.withInit || !shell.webappBasePath) return null;
    return shell.withInit(shell.webappBasePath() + path);
  }

  // То же расстояние, что на сервере при чекине (src/application/ice_route.py).
  function distanceMetres(lat1, lon1, lat2, lon2) {
    return Math.hypot((lat1 - lat2) * 111300, (lon1 - lon2) * 111300 * Math.cos(lat2 * Math.PI / 180));
  }

  const AT_RINK_M = 300;
  const NEARBY_M = 20000;

  function hasCenter(r) {
    return Array.isArray(r.center) && r.center.length === 2 && r.center.every(Number.isFinite)
      && !r.season_closed && r.schedule_mode !== 'season_closed';
  }

  function nearestRinks(rinks, lat, lon) {
    return (rinks || []).filter(hasCenter)
      .map(rink => ({ rink, metres: distanceMetres(lat, lon, rink.center[0], rink.center[1]) }))
      .sort((a, b) => a.metres - b.metres);
  }

  function formatDistance(metres) {
    if (metres < 1000) {
      const rounded = Math.round(metres / 10) * 10;
      if (rounded < 1000) return rounded + ' м';
    }
    const km = metres / 1000;
    if (km < 9.95) return (Math.round(km * 10) / 10).toFixed(1).replace('.', ',').replace(',0', '') + ' км';
    return Math.round(km) + ' км';
  }

  // Что показать после «Я на катке»: открыть каток, дать выбрать из соседних, показать ближайший или строку.
  function locateOutcome(rinks, lat, lon) {
    const sorted = nearestRinks(rinks, lat, lon);
    if (!sorted.length) return { kind: 'none' };
    const close = sorted.filter(item => item.metres <= AT_RINK_M);
    if (close.length === 1) return { kind: 'open', rink: close[0].rink };
    if (close.length > 1) return { kind: 'choice', items: close };
    return { kind: sorted[0].metres <= NEARBY_M ? 'near' : 'far', rink: sorted[0].rink, metres: sorted[0].metres };
  }

  // Тихий замер: только если доступ к геопозиции уже разрешён, системный запрос никогда не показываем.
  function silentFix(deps = {}) {
    const telegram = deps.telegram;
    const nav = deps.navigator;
    return new Promise(resolve => {
      const point = (lat, lon) => resolve(Number.isFinite(Number(lat)) && Number.isFinite(Number(lon)) && lat != null && lon != null
        ? { lat: Number(lat), lon: Number(lon) } : null);
      const lm = telegram && telegram.LocationManager;
      // telegram-web-app.js создаёт LocationManager и в обычном браузере, но там он не инициализирован.
      const old = telegram && typeof telegram.isVersionAtLeast === 'function' && !telegram.isVersionAtLeast('8.0');
      if (lm && typeof lm.getLocation === 'function' && lm.isInited && !old) {
        if (lm.isLocationAvailable !== true || lm.isAccessGranted !== true) return resolve(null);
        try {
          lm.getLocation(loc => loc ? point(loc.latitude, loc.longitude) : resolve(null));
        } catch {
          resolve(null);
        }
        return;
      }
      // Внутри Telegram без LocationManager веб-геолокация может показать свой запрос.
      if (telegram && telegram.initData) return resolve(null);
      const query = nav && nav.permissions && nav.permissions.query;
      if (typeof query !== 'function' || !nav.geolocation || typeof nav.geolocation.getCurrentPosition !== 'function') return resolve(null);
      let asked;
      try {
        asked = nav.permissions.query({ name: 'geolocation' });
      } catch {
        return resolve(null);
      }
      Promise.resolve(asked).then(status => {
        if (!status || status.state !== 'granted') return resolve(null);
        nav.geolocation.getCurrentPosition(
          pos => pos && pos.coords ? point(pos.coords.latitude, pos.coords.longitude) : resolve(null),
          () => resolve(null),
          { maximumAge: 60000, timeout: 10000 },
        );
      }, () => resolve(null));
    });
  }


  const MAP_MIN_ZOOM = 5.5;
  const MAP_MAX_ZOOM = 16;

  // Короткие подписи для пилюль на карте.
  const SHORT_NAMES = {
    0: 'Немига',
    1: 'ТЦ Замок',
    2: 'Юность',
    3: 'DiaMond',
    4: 'Чижовка',
    5: 'Стадион',
    6: 'Lays',
    7: 'Лайм',
    8: 'Ледовый дворец',
    9: 'СДЮШОР',
    10: 'Парк Чавеса',
    11: 'Минск-Арена',
    12: 'Олимпик',
    13: 'Ледовый дворец',
    14: 'Городской каток',
    15: 'Приорбанк',
    16: 'Солнечный',
    17: 'Дворец спорта',
    18: 'Приорбанк',
    19: 'Дворец спорта',
    20: 'пл. Единства',
    21: 'Ледовый дворец',
    22: 'Приорбанк',
    23: 'Пышки',
    24: 'Ледовый дворец',
    25: 'Тринити',
    26: 'Global ICE',
    27: 'СДЮШОР №1',
    28: 'Ледовый дворец',
    29: 'Силичи',
    30: 'СДЮШОР',
    31: 'Ледовая арена',
    32: 'Ледовая арена',
    33: 'Ледовая арена',
    34: 'Олимп-2011',
    35: 'Волна',
    36: 'СДЮШОР №2',
    37: 'Ледовый дворец',
    38: 'Ледовая арена',
    39: 'Металлург',
    40: 'Ледовый дворец',
    41: 'Ледовый дворец',
    42: 'Ледовая площадка',
    43: 'СРЦ',
    44: 'Раубичи',
    45: 'СЗК',
    46: 'Бобруйск-арена',
    47: 'Ледовый дворец',
    48: 'Ледовая арена',
  };

  function shortName(rink) {
    if (!rink) return '';
    if (Object.prototype.hasOwnProperty.call(SHORT_NAMES, rink.rink_id)) return SHORT_NAMES[rink.rink_id];
    const name = String(rink.name || '').trim();
    return name.length > 18 ? name.slice(0, 17).trim() + '…' : name;
  }

  function hasMapCenter(r) {
    return Array.isArray(r?.center) && r.center.length === 2 && r.center.every(Number.isFinite);
  }

  function latLonToWorld(lat, lon, zoom) {
    const size = 256 * Math.pow(2, zoom);
    const clamped = Math.max(-85.0511, Math.min(85.0511, lat));
    const sin = Math.sin(clamped * Math.PI / 180);
    return {
      x: ((lon + 180) / 360) * size,
      y: (0.5 - Math.log((1 + sin) / (1 - sin)) / (4 * Math.PI)) * size,
    };
  }

  function worldToLatLon(wx, wy, zoom) {
    const size = 256 * Math.pow(2, zoom);
    const lon = (wx / size) * 360 - 180;
    const n = Math.PI - (2 * Math.PI * wy) / size;
    const lat = (180 / Math.PI) * Math.atan(0.5 * (Math.exp(n) - Math.exp(-n)));
    return { lat, lon };
  }

  function fitMapBounds(rinks, width, height, isCountry = false) {
    const pts = (rinks || []).filter(hasMapCenter).map(r => r.center);
    if (!pts.length) {
      return isCountry ? { lat: 53.7, lon: 27.95, zoom: 6.1 } : { lat: 53.9, lon: 27.56, zoom: 11.2 };
    }
    if (pts.length === 1) {
      return { lat: pts[0][0], lon: pts[0][1], zoom: 13.2 };
    }
    let minLat = Infinity, maxLat = -Infinity, minLon = Infinity, maxLon = -Infinity;
    for (const [lat, lon] of pts) {
      if (lat < minLat) minLat = lat;
      if (lat > maxLat) maxLat = lat;
      if (lon < minLon) minLon = lon;
      if (lon > maxLon) maxLon = lon;
    }
    const midLat = (minLat + maxLat) / 2;
    const midLon = (minLon + maxLon) / 2;
    if (Math.abs(maxLat - minLat) < 0.0005 && Math.abs(maxLon - minLon) < 0.0005) {
      return { lat: midLat, lon: midLon, zoom: 12.6 };
    }
    const padX = 46;
    const padTop = 54;
    const padBottom = 48;
    const availW = Math.max(80, width - padX * 2);
    const availH = Math.max(80, height - padTop - padBottom);
    const nw0 = latLonToWorld(maxLat, minLon, 0);
    const se0 = latLonToWorld(minLat, maxLon, 0);
    const spanX = Math.max(1e-6, se0.x - nw0.x);
    const spanY = Math.max(1e-6, se0.y - nw0.y);
    const zx = Math.log2(availW / spanX);
    const zy = Math.log2(availH / spanY);
    const maxFit = isCountry ? 8.5 : 13.6;
    const zoom = Math.max(MAP_MIN_ZOOM, Math.min(maxFit, Math.min(zx, zy)));
    // Центрируем в проекции Меркатора с лёгким смещением под нижнюю подпись.
    const nw = latLonToWorld(maxLat, minLon, zoom);
    const se = latLonToWorld(minLat, maxLon, zoom);
    const center = worldToLatLon((nw.x + se.x) / 2, (nw.y + se.y) / 2 + (padBottom - padTop) / 4, zoom);
    return { lat: center.lat, lon: center.lon, zoom };
  }

  function visibleTiles(view) {
    const { lat, lon, zoom, width, height } = view;
    const tileZ = Math.max(5, Math.min(17, Math.floor(zoom)));
    const scale = Math.pow(2, zoom - tileZ);
    const tilePx = 256 * scale;
    const center = latLonToWorld(lat, lon, zoom);
    const originX = center.x - width / 2;
    const originY = center.y - height / 2;
    const maxIdx = Math.pow(2, tileZ) - 1;
    const minTx = Math.max(0, Math.floor(originX / tilePx) - 1);
    const maxTx = Math.min(maxIdx, Math.floor((originX + width) / tilePx) + 1);
    const minTy = Math.max(0, Math.floor(originY / tilePx) - 1);
    const maxTy = Math.min(maxIdx, Math.floor((originY + height) / tilePx) + 1);
    // ArcGIS World Topo Map: светлая зимняя палитра, без ключа API.
    const tiles = [];
    for (let ty = minTy; ty <= maxTy; ty++) {
      for (let tx = minTx; tx <= maxTx; tx++) {
        tiles.push({
          key: tileZ + '/' + tx + '/' + ty,
          left: tx * tilePx - originX,
          top: ty * tilePx - originY,
          size: tilePx + 0.6,
          url: 'https://server.arcgisonline.com/ArcGIS/rest/services/World_Topo_Map/MapServer/tile/' + tileZ + '/' + ty + '/' + tx,
        });
      }
    }
    return tiles;
  }

  function boxOverlap(a, b) {
    const ox = Math.max(0, Math.min(a.x + a.w, b.x + b.w) - Math.max(a.x, b.x));
    const oy = Math.max(0, Math.min(a.y + a.h, b.y + b.h) - Math.max(a.y, b.y));
    return ox * oy;
  }

  function layoutMapPins(rinks, view) {
    const { lat, lon, zoom, width, height, cluster } = view;
    const center = latLonToWorld(lat, lon, zoom);
    const originX = center.x - width / 2;
    const originY = center.y - height / 2;
    const valid = (rinks || []).filter(hasMapCenter);
    const raw = valid.map(r => {
      const w = latLonToWorld(r.center[0], r.center[1], zoom);
      return { rink: r, x: w.x - originX, y: w.y - originY };
    });

    // Кластеризуем близкие катки и на карте страны, и в городе (пока масштаб не раскроет их отдельно).
    const isCountryCluster = Boolean(cluster) && zoom < 9.5;
    const clusterRadius = isCountryCluster ? 54 : (zoom >= MAP_MAX_ZOOM - 0.3 ? 18 : 38);
    const groups = [];
    for (const p of raw) {
      let best = null;
      let bestDist = Infinity;
      for (const g of groups) {
        const d = Math.hypot(g.x - p.x, g.y - p.y);
        if (d < clusterRadius && d < bestDist) {
          best = g;
          bestDist = d;
        }
      }
      if (!best) {
        groups.push({ x: p.x, y: p.y, items: [p] });
      } else {
        best.items.push(p);
        best.x = best.items.reduce((s, i) => s + i.x, 0) / best.items.length;
        best.y = best.items.reduce((s, i) => s + i.y, 0) / best.items.length;
      }
    }
    // Сливаем пары кластеров, чьи центры после добавления точек оказались ближе clusterRadius.
    for (;;) {
      let bi = -1, bj = -1, bd = clusterRadius;
      for (let i = 0; i < groups.length; i++) {
        for (let j = i + 1; j < groups.length; j++) {
          const d = Math.hypot(groups[i].x - groups[j].x, groups[i].y - groups[j].y);
          if (d < bd) { bd = d; bi = i; bj = j; }
        }
      }
      if (bi < 0) break;
      groups[bi].items.push(...groups[bj].items);
      groups[bi].x = groups[bi].items.reduce((s, i) => s + i.x, 0) / groups[bi].items.length;
      groups[bi].y = groups[bi].items.reduce((s, i) => s + i.y, 0) / groups[bi].items.length;
      groups.splice(bj, 1);
    }

    const items = groups.map(g => {
      if (g.items.length === 1) {
        const r = g.items[0].rink;
        return {
          kind: 'rink',
          rink: r,
          action: 'rink:' + r.rink_id,
          label: isCountryCluster ? r.city : shortName(r),
          aria: isCountryCluster ? r.name + ' (' + r.city + ')' : r.name,
          visited: r.visits > 0,
          x: g.x,
          y: g.y,
        };
      }
      const sorted = [...g.items].sort((a, b) =>
        (b.rink.visits > 0 ? 1 : 0) - (a.rink.visits > 0 ? 1 : 0) || a.rink.rink_id - b.rink.rink_id
      );
      const ids = sorted.map(i => i.rink.rink_id);
      let label, aria;
      if (isCountryCluster) {
        const cities = [...new Set(sorted.map(i => i.rink.city))];
        label = cities.length === 1 ? cities[0] : cities[0] + ' +' + (cities.length - 1);
        aria = cities.join(', ') + ' (' + sorted.length + ')';
      } else {
        label = shortName(sorted[0].rink) + ' +' + (sorted.length - 1);
        aria = sorted.map(i => i.rink.name).join(', ') + ' (' + sorted.length + ')';
      }
      return {
        kind: 'cluster',
        ids,
        action: 'group:' + ids.join(','),
        count: sorted.length,
        label,
        aria,
        visited: sorted.some(i => i.rink.visits > 0),
        x: g.x,
        y: g.y,
      };
    });

    // Оставляем только видимые маркеры и жёстко привязываем подпись вплотную к своему пину (<= 3px).
    const visible = items.filter(it => it.x > -40 && it.x < width + 40 && it.y > -40 && it.y < height + 40);
    const pinBoxes = visible.map(it => ({ x: it.x - 15, y: it.y - 36, w: 30, h: 36 }));
    const uiBoxes = [
      { x: width - 46, y: height - 86, w: 46, h: 86 },
      { x: 0, y: height - 24, w: 96, h: 24 },
    ];

    const candList = visible.map(it => {
      const w = Math.max(40, Math.round(it.label.length * 6.3 + 18));
      const h = 22;
      // Горизонтальный сдвиг допустим только пока остриё пина остаётся прямо над/под пилюлей.
      const clampTightX = rawX => {
        const sc = Math.max(6, Math.min(width - w - 6, rawX));
        return Math.max(it.x - w + 8, Math.min(it.x - 8, sc));
      };
      return [
        { pos: 'below', x: clampTightX(it.x - w / 2),  y: it.y + 3,          w, h, pen: 0 },
        { pos: 'below', x: clampTightX(it.x - 16),     y: it.y + 3,          w, h, pen: 2 },
        { pos: 'below', x: clampTightX(it.x - w + 16), y: it.y + 3,          w, h, pen: 2 },
        { pos: 'above', x: clampTightX(it.x - w / 2),  y: it.y - 36 - h - 3, w, h, pen: 4 },
        { pos: 'above', x: clampTightX(it.x - 16),     y: it.y - 36 - h - 3, w, h, pen: 6 },
        { pos: 'above', x: clampTightX(it.x - w + 16), y: it.y - 36 - h - 3, w, h, pen: 6 },
        { pos: 'right', x: it.x + 17,                  y: it.y - 28,         w, h, pen: 7 },
        { pos: 'left',  x: it.x - 17 - w,              y: it.y - 28,         w, h, pen: 7 },
      ];
    });

    const chosen = new Array(visible.length).fill(null);
    const scoreBox = (idx, c) => {
      const outX = Math.max(0, 6 - c.x) + Math.max(0, c.x + c.w - (width - 6));
      const outY = Math.max(0, 6 - c.y) + Math.max(0, c.y + c.h - (height - 6));
      let score = c.pen + (outX * c.h + outY * c.w) * 160;
      const padBox = { x: c.x - 3, y: c.y - 3, w: c.w + 6, h: c.h + 6 };
      for (let j = 0; j < chosen.length; j++) {
        if (j === idx || !chosen[j]) continue;
        score += boxOverlap(padBox, chosen[j]) * 90;
      }
      const nearBox = { x: c.x - 10, y: c.y - 10, w: c.w + 20, h: c.h + 20 };
      for (let p = 0; p < pinBoxes.length; p++) {
        score += boxOverlap(p === idx ? c : padBox, pinBoxes[p]) * 130;
        if (p !== idx && boxOverlap(nearBox, pinBoxes[p]) > 0) score += 120;
      }
      for (const ub of uiBoxes) score += boxOverlap(padBox, ub) * 50;
      return score;
    };

    const order = visible.map((_, i) => i).sort((a, b) => (visible[b].visited ? 1 : 0) - (visible[a].visited ? 1 : 0) || (visible[b].count || 1) - (visible[a].count || 1) || visible[a].y - visible[b].y || visible[a].x - visible[b].x);
    for (let pass = 0; pass < 4; pass++) {
      for (const i of order) {
        let best = candList[i][0], bestScore = Infinity;
        for (const c of candList[i]) {
          const s = scoreBox(i, c);
          if (s < bestScore) { bestScore = s; best = c; }
        }
        chosen[i] = best;
      }
    }

    for (let i = 0; i < visible.length; i++) {
      const best = chosen[i];
      visible[i].labelX = Math.round(best.x);
      visible[i].labelY = Math.round(best.y);
      visible[i].labelW = best.w;
      visible[i].labelPos = best.pos;
    }

    return visible;
  }

  const model = { visits, needed, awards, arenaHop, hockeyCount, earned, next, collection, stats, training, active,
    errors, checkin, applyResult, distanceMetres, nearestRinks, formatDistance, locateOutcome, silentFix, AT_RINK_M, time, day, span, when, until, localInput, invitation, inviteSlot, inviteUrl, isStale, MAX_ACCURACY, MAP_MIN_ZOOM, MAP_MAX_ZOOM, SHORT_NAMES, shortName, latLonToWorld, worldToLatLon, fitMapBounds, visibleTiles, layoutMapPins };
  if (typeof module === 'object' && module.exports) module.exports = model;
  else root.IceRouteModel = model;
})(globalThis);
