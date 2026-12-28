/* Прогресс принадлежит аккаунту. Индекс рисунка rink_id не заменяет arena_id. */
(function (root) {
  'use strict';
  const ru = root.RuText || require('../ru-text.js');
  const visits = n => ru.countRu(n, 'визит', 'визита', 'визитов');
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

  const errors = {
    denied: 'Разреши доступ к геопозиции в настройках и попробуй ещё раз.',
    unavailable: 'На этом устройстве нет доступа к геопозиции. Открой Glide на телефоне.',
    error: 'Не удалось определить, где ты. Проверь геопозицию и попробуй ещё раз.',
    missing_coordinates: 'Уточняем координаты катка. Пока отметить визит здесь нельзя.',
    poor_accuracy: 'Нужна точность до 60 м. Включи точную геопозицию или подойди к окну и попробуй ещё раз.',
    stale_location: 'Геопозиция устарела. Проверь время на телефоне и повтори замер.',
    ambiguous_arena: 'Два катка рядом. Подойди ближе к своему входу и повтори замер.',
    impossible_travel: 'Ты недавно отметился на другом катке. Проверь геопозицию и попробуй позже.',
    outside_rink: 'Подойди ближе к катку. Отметиться можно в радиусе 150 м с учётом погрешности.',
    unknown_arena: 'Пока отметить визит здесь нельзя.',
    no_active_session: 'Сейчас нет подходящего сеанса. Обнови расписание.',
    session_already_counted: 'Этот сеанс уже засчитан.',
    training_already_counted: 'Тренировка на этом катке сегодня уже засчитана.',
    auth: 'Открой Glide заново в Telegram, чтобы продолжить.',
  };

  function checkin(rink, mode, sessionId, fix, clockOffset = 0) {
    if (fix.status !== 'granted') throw new Error(fix.status);
    if (!Number.isFinite(fix.accuracy) || fix.accuracy <= 0 || fix.accuracy > 60) throw new Error('poor_accuracy');
    if (!Number.isFinite(fix.timestamp)) throw new Error('stale_location');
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
    if (result.session_id == null) rink.pending_training = null;
    rink.visits = result.visits;
    if (result.new_badge && !earned(rink, result.new_badge)) rink.badges.push(result.new_badge);
  }

  const timeZone = 'Europe/Minsk';
  const dayFmt = new Intl.DateTimeFormat('ru-RU', { timeZone, day: 'numeric', month: 'short' });
  const timeFmt = new Intl.DateTimeFormat('ru-RU', { timeZone, hour: '2-digit', minute: '2-digit' });
  const time = iso => timeFmt.format(new Date(iso));
  const when = iso => dayFmt.format(new Date(iso)) + ', ' + time(iso);

  function invitation(rink, date) {
    const [day, hour] = date.split('T');
    const meet = hour ? 'Встречаемся ' + day.split('-').reverse().join('.') + ' в ' + hour + ' по Минску.'
      : 'Давай выберем сеанс!';
    return ['Пойдём кататься?', rink.city + ', ' + rink.name, rink.address, meet].filter(Boolean).join('\n');
  }

  const model = { visits, awards, hockeyCount, earned, next, collection, stats, training, active,
    errors, checkin, applyResult, time, when, invitation };
  if (typeof module === 'object' && module.exports) module.exports = model;
  else root.IceRouteModel = model;
})(globalThis);
