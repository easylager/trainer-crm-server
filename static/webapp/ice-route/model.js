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

  const model = { visits, needed, awards, arenaHop, hockeyCount, earned, next, collection, stats, training, active,
    errors, checkin, applyResult, time, day, span, when, until, localInput, invitation, inviteSlot, inviteUrl, isStale, MAX_ACCURACY };
  if (typeof module === 'object' && module.exports) module.exports = model;
  else root.IceRouteModel = model;
})(globalThis);
