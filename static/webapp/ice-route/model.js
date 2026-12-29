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

  // Границы отметки присылает сервер. Без них остаётся время самого сеанса.
  function checkinFrom(s) {
    return Date.parse(s.checkin_from || s.starts_at);
  }
  function checkinUntil(s) {
    return Date.parse(s.checkin_until || s.ends_at);
  }
  function active(rink, now) {
    return rink.sessions.filter(s => checkinFrom(s) <= now && now < checkinUntil(s));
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


  const SHORT_NAMES = {
    0: 'Немига',
    1: 'ТЦ Замок',
    2: 'Юность',
    3: 'Diamond',
    4: 'Чижовка',
    5: 'Стадион',
    6: 'Lay’s',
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

  // Для scripts/build_ice_route_maps.py и точек в приложении. Файл, широта и долгота центра, ширина в км.
  const FRAMES = {
    "": ["by", 53.68, 27.98, 697],
    "Минск": ["minsk", 53.895, 27.529, 16.5],
    "Минск-Арена": ["minsk-arena", 53.9354, 27.481, 0.86],
    "Центр Минска": ["minsk-center", 53.903, 27.561, 3.7],
    "Гомель": ["gomel", 52.434, 30.98, 11.6],
    "Витебск": ["vitebsk", 55.177, 30.21, 6.2],
    "Могилёв": ["mogilev", 53.896, 30.34, 6.4],
    "Брест": ["brest", 52.089, 23.71, 7.8],
    "Гродно": ["grodno", 53.674, 23.827, 9.7],
    "Мозырь": ["mozyr", 52.033, 29.252, 4.1],
    "Барановичи": ["baranovichi", 53.14, 26.013, 6.5],
    "Силичи": ["silichi", 54.157, 27.832, 2.1],
    "Жодино": ["zhodino", 54.094, 28.322, 4.8],
    "Берёза": ["bereza", 52.531, 24.981, 4.4],
    "Ивацевичи": ["ivacevichi", 52.716, 25.338, 4.5],
    "Кобрин": ["kobrin", 52.211, 24.36, 4.8],
    "Лунинец": ["luninec", 52.253, 26.797, 4.5],
    "Пинск": ["pinsk", 52.119, 26.114, 6.3],
    "Пружаны": ["pruzhany", 52.56, 24.467, 4.5],
    "Новополоцк": ["novopolock", 55.53, 28.654, 5.5],
    "Орша": ["orsha", 54.516, 30.439, 5.6],
    "Жлобин": ["zhlobin", 52.902, 30.043, 5.6],
    "Светлогорск": ["svetlogorsk", 52.632, 29.734, 5.3],
    "Лида": ["lida", 53.893, 25.312, 5.2],
    "Островец": ["ostrovec", 54.611, 25.961, 3.8],
    "Молодечно": ["molodechno", 54.306, 26.856, 5.5],
    "Раубичи": ["raubichi", 54.065, 27.735, 2.4],
    "Солигорск": ["soligorsk", 52.786, 27.536, 4.5],
    "Бобруйск": ["bobruysk", 53.143, 29.236, 6.8],
    "Горки": ["gorki", 54.28, 30.998, 4.6],
    "Шклов": ["shklov", 54.207, 30.3, 4.4],
  };

  const REGIONS = [
    ['Брестская', 82, 242, ['Брест', 'Барановичи', 'Берёза', 'Ивацевичи', 'Кобрин', 'Лунинец', 'Пинск', 'Пружаны']],
    ['Витебская', 197, 70, ['Витебск', 'Новополоцк', 'Орша']],
    ['Гомельская', 240, 247, ['Гомель', 'Жлобин', 'Мозырь', 'Светлогорск']],
    ['Гродненская', 69, 141, ['Гродно', 'Лида', 'Островец']],
    ['Минская', 162, 166, ['Минск', 'Жодино', 'Молодечно', 'Раубичи', 'Силичи', 'Солигорск']],
    ['Могилёвская', 268, 149, ['Могилёв', 'Бобруйск', 'Горки', 'Шклов']],
  ];

  function regions(rows) {
    return REGIONS.map(([name, x, y, cities]) => ({
      name, x, y, rows: rows.filter(r => cities.includes(r.city)),
    }));
  }

  const WIDTH = 356, HEIGHT = 320;
  function point(frame, rink) {
    if (!Array.isArray(rink.center) || rink.center.length !== 2 || !rink.center.every(Number.isFinite)) return null;
    const [, lat, lon, km] = frame;
    const scale = WIDTH * 111.3 / km;
    const x = WIDTH / 2 + (rink.center[1] - lon) * Math.cos(lat * Math.PI / 180) * scale;
    const y = HEIGHT / 2 + (lat - rink.center[0]) * scale;
    // Не прижимаем потерянные координаты к краю. Все катки остаются в списке.
    return x >= 12 && x <= WIDTH - 12 && y >= 12 && y <= HEIGHT - 12 ? { x, y, rink } : null;
  }

  function pin(group) {
    const x = group.reduce((s, p) => s + p.x, 0) / group.length;
    const y = group.reduce((s, p) => s + p.y, 0) / group.length;
    const rows = group.map(p => p.rink);
    const label = rows.length === 1 ? shortName(rows[0]) : ru.countRu(rows.length, 'каток', 'катка', 'катков');
    const width = 32 + label.length * 7.1 + (/[А-ЯЁ]{4}/.test(label) ? 8 : 0);
    return { x, y, rows, label, width };
  }

  // Плашка и указатель составляют одну кнопку 36 единиц высотой.
  // Положение перебираем в координатах картинки, без измерений DOM.
  function positions(pin) {
    const { x, y, width } = pin;
    const boxes = [];
    for (const below of [false, true]) {
      const top = below ? y - 4 : y - 32;
      if (top < 3 || top + 36 > HEIGHT - 3) continue;
      for (const offset of [width / 2, 14, width - 14]) {
        const left = Math.max(5, Math.min(x - offset, WIDTH - width - 5));
        boxes.push({ ...pin, top, left, below });
      }
    }
    return boxes;
  }

  function place(pins) {
    const placed = [];
    // Ограничиваем перебор и на плотной карте с совпадающими координатами.
    let remaining = 80;
    function fit(i) {
      if (i === pins.length) return true;
      if (--remaining < 0) return false;
      for (const box of positions(pins[i])) {
        const { left, top, width } = box;
        if (placed.some(p => left < p.left + p.width + 1 && p.left < left + width + 1 && Math.abs(top - p.top) < 37)) continue;
        if (pins.some(p => p !== pins[i] && p.x > left - 5 && p.x < left + width + 5 && p.y > top - 5 && p.y < top + 41)) continue;
        placed.push(box);
        if (fit(i + 1)) return true;
        placed.pop();
      }
      return false;
    }
    return fit(0) ? placed : null;
  }

  function cityPins(points) {
    const groups = points.slice().sort((a, b) => a.y - b.y).map(p => [p]);
    while (groups.length) {
      const pins = groups.map(pin);
      const placed = place(pins);
      if (placed) return placed;

      // Если подписи не помещаются, объединяем ближайшую пару, сохраняя все катки.
      let min = Infinity, a, b;
      pins.forEach((p, i) => {
        for (let j = i + 1; j < pins.length; j++) {
          const d = Math.hypot(p.x - pins[j].x, p.y - pins[j].y);
          if (d < min) { min = d; a = i; b = j; }
        }
      });
      groups[a].push(...groups.splice(b, 1)[0]);
    }
    return [];
  }

  function routeMap(city, rows) {
    if (!Object.prototype.hasOwnProperty.call(FRAMES, city)) return null;
    const frame = FRAMES[city];
    const points = rows.map(r => point(frame, r)).filter(Boolean);
    if (city && !points.length) return null;
    return { file: 'maps/' + frame[0] + '.webp', points, pins: city ? cityPins(points) : regions(rows) };
  }

  function detailMap(rows) {
    if (!rows.length || rows.some(r => r.city !== 'Минск')) return null;
    for (const title of ['Минск-Арена', 'Центр Минска']) {
      const map = routeMap(title, rows);
      if (map && map.pins.length === rows.length) return { ...map, title };
    }
    return null;
  }

  const model = { visits, needed, awards, arenaHop, hockeyCount, earned, next, collection, stats, training, active, checkinFrom, checkinUntil,
    errors, checkin, applyResult, distanceMetres, nearestRinks, formatDistance, locateOutcome, silentFix, AT_RINK_M, time, day, span, when, until, localInput, invitation, inviteSlot, inviteUrl, isStale, MAX_ACCURACY, shortName, routeMap, detailMap, regions, FRAMES };
  if (typeof module === 'object' && module.exports) module.exports = model;
  else root.IceRouteModel = model;
})(globalThis);
