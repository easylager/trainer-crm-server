/**
 * TASK-252: выбор сеанса на /p/… и GlideShareSheet как в Mini App.
 */
(function () {
  'use strict';

  var boot = window.__PLACE_SHARE__;
  if (!boot || !boot.ref) return;

  var root = document.documentElement;
  root.classList.add('js');

  var M = window.ArenaCardModel;
  var PD = window.PublicDisplayModel;
  var MT = window.MinskTime;
  if (!M || !PD || !MT || !window.GlideShareSheet) return;

  var pickId = boot.sessionId != null ? String(boot.sessionId) : null;
  var invite = !!boot.invite;

  function queryHasSession() {
    try {
      return new URL(location.href).searchParams.has('s');
    } catch (e) {
      return false;
    }
  }

  /* Прокрутка окна — только если сеанс пришёл в адресе (?s=) или после тапа. */
  var openedOnSession = queryHasSession();

  function todayIso() {
    return boot.today || MT.todayIsoInTz(boot.timezone || 'Europe/Minsk');
  }

  function combinedDays() {
    // Тап по билету фигурного/семейного ищет сеанс здесь: без этих списков applyPick молча выходил.
    return M.combineSessionDayLists(boot.days || [], boot.ohmDays || [], boot.figureDays || [], boot.familyDays || []);
  }

  function scheduleSlots() {
    return M.shareSlots(combinedDays(), todayIso(), 0);
  }

  function sessionExists(id) {
    if (id == null) return false;
    var sid = String(id);
    return scheduleSlots().some(function (s) {
      return String(s.id) === sid;
    });
  }

  function resolvedSessionId() {
    if (pickId && sessionExists(pickId)) return pickId;
    var slots = scheduleSlots();
    return slots.length ? String(slots[0].id) : null;
  }

  var PLAN_WD_FULL = [
    'Понедельник',
    'Вторник',
    'Среда',
    'Четверг',
    'Пятница',
    'Суббота',
    'Воскресенье',
  ];
  var PLAN_MONTHS_GEN = [
    'января',
    'февраля',
    'марта',
    'апреля',
    'мая',
    'июня',
    'июля',
    'августа',
    'сентября',
    'октября',
    'ноября',
    'декабря',
  ];

  function weekdayMon0FromIso(iso) {
    var sun = MT.weekdaySun0FromIso(iso);
    return sun === 0 ? 6 : sun - 1;
  }

  function findSession(sessionId) {
    var sid = String(sessionId);
    var days = combinedDays();
    for (var i = 0; i < days.length; i++) {
      var sessions = days[i].sessions || [];
      for (var j = 0; j < sessions.length; j++) {
        if (sessions[j] && String(sessions[j].id) === sid) return sessions[j];
      }
    }
    return null;
  }

  function planDayHeading(localDate) {
    var day = String(localDate || '').slice(0, 10);
    var today = todayIso();
    if (!day) return '';
    var wd = PLAN_WD_FULL[weekdayMon0FromIso(day)];
    if (day === today) return 'Сегодня, ' + wd.toLowerCase();
    if (day === MT.addDaysIso(today, 1)) return 'Завтра, ' + wd.toLowerCase();
    var bits = day.split('-');
    return wd + ', ' + Number(bits[2]) + ' ' + PLAN_MONTHS_GEN[Number(bits[1]) - 1];
  }

  function planPriceParts(session) {
    session = session || {};
    var cur = session.currency_code || 'BYN';
    var parts = [];
    (Array.isArray(session.price_tiers) ? session.price_tiers : []).forEach(function (t) {
      if (t && t.label && t.minor) parts.push([String(t.label), PD.formatPriceMinor(t.minor, cur)]);
    });
    var adult = session.price_adult_minor != null ? session.price_adult_minor : session.price_minor;
    if (adult != null) parts.push(['Взрослый', PD.formatPriceMinor(adult, cur)]);
    if (session.price_child_minor != null) parts.push(['Детский', PD.formatPriceMinor(session.price_child_minor, cur)]);
    if (session.price_rental_minor != null) parts.push(['Прокат', PD.formatPriceMinor(session.price_rental_minor, cur)]);
    // Окно свободного катания с почасовым билетом: без «/час» сумма читается как цена всего окна.
    if (/^\s*билет на 1 час(?=[\s,.]|$)/i.test(String(session.price_note || ''))) {
      parts = parts.map(function (pair) { return [pair[0], pair[1] + '/час']; });
    }
    return parts;
  }

  function paintPlanPrices(plan, session) {
    var dl = plan.querySelector('.b-plan__prices');
    if (!dl) return;
    var parts = planPriceParts(session);
    dl.textContent = '';
    parts.forEach(function (pair) {
      var wrap = document.createElement('div');
      var dt = document.createElement('dt');
      var dd = document.createElement('dd');
      dt.textContent = pair[0];
      dd.textContent = pair[1];
      wrap.appendChild(dt);
      wrap.appendChild(dd);
      dl.appendChild(wrap);
    });
    dl.hidden = !parts.length;
    setPlanText(plan, 'note', String(session.price_note || '').trim());
  }

  function syncPlanStatus(plan) {
    var status = plan.querySelector('.b-plan__status');
    if (!status) return;
    var soon = plan.querySelector('.b-plan__soon');
    var load = plan.querySelector('.b-plan__load');
    status.hidden = !((soon && !soon.hidden) || (load && !load.hidden));
  }

  /* Зал («Большая арена») не говорит, что это ОХМ: тип впереди, как на сервере. */
  function planKindLabel(session) {
    var label = M.iceKindLabel ? M.iceKindLabel(session) : '';
    if (session.kind === 'hockey_practice' && session.session_label) {
      var ohm = M.iceKindLabel(Object.assign({}, session, { session_label: '' }));
      if (label.toLowerCase().indexOf(ohm.toLowerCase()) === -1) return ohm + ' · ' + label;
    }
    return label;
  }

  function pluralRu(n, one, few, many) {
    var m10 = n % 10;
    var m100 = n % 100;
    if (m10 === 1 && m100 !== 11) return one;
    if (m10 >= 2 && m10 <= 4 && (m100 < 12 || m100 > 14)) return few;
    return many;
  }

  /* «Через 40 минут» — те же правила, что starts_in_label на сервере. */
  function planSoonLine(session) {
    var starts = Date.parse(String(session.starts_at_utc || ''));
    if (isNaN(starts)) return '';
    var minutes = Math.floor((starts - Date.now()) / 60000);
    if (minutes <= 0 || minutes > 180) return '';
    if (minutes < 60) return 'Через ' + minutes + ' ' + pluralRu(minutes, 'минуту', 'минуты', 'минут');
    var hours = Math.floor(minutes / 60);
    var rest = minutes % 60;
    if (rest < 10) return 'Через ' + hours + ' ' + pluralRu(hours, 'час', 'часа', 'часов');
    return 'Через ' + hours + ' ч ' + rest + ' мин';
  }

  function setPlanText(plan, cls, text) {
    var el = plan.querySelector('.b-plan__' + cls);
    if (!el) return;
    el.textContent = text || '';
    el.hidden = !text;
  }

  function paintPlan(sessionId) {
    var section = document.getElementById('plan');
    var plan = section && section.querySelector('.b-plan');
    if (!plan || plan.classList.contains('b-plan--gone')) return;
    var session = findSession(sessionId);
    if (!session) return;
    var start = PD.formatClock(String(session.starts_at_local || '').slice(0, 5));
    var end = PD.formatClock(String(session.ends_at_local || '').slice(0, 5));
    setPlanText(plan, 'day', planDayHeading(session.local_date));
    setPlanText(plan, 'time', end ? start + '–' + end : start);
    setPlanText(plan, 'kind', [planKindLabel(session), String((M.sessionHall ? M.sessionHall(session) : session.hall) || '').trim()].filter(Boolean).join(' · '));
    paintPlanPrices(plan, session);
    setPlanText(plan, 'soon', planSoonLine(session));
    paintPlanLoad(plan, session.typical_load_level, seatsPlanLine(session.capacity_note));
    syncPlanStatus(plan);
    paintGoing(plan, sessionId);
  }

  var goingCounts = null;
  var GOING_STORE_KEY = 'glide_place_going_v1';

  function readGoingStore() {
    try {
      var raw = sessionStorage.getItem(GOING_STORE_KEY);
      return raw ? JSON.parse(raw) : null;
    } catch (e) {
      return null;
    }
  }

  function writeGoingStore(obj) {
    try {
      if (!obj) sessionStorage.removeItem(GOING_STORE_KEY);
      else sessionStorage.setItem(GOING_STORE_KEY, JSON.stringify(obj));
    } catch (e) {
      /* */
    }
  }

  function patchGoingHref(el, sessionId) {
    if (!el) return;
    var attr = el.hasAttribute('href') ? 'href' : 'data-href';
    var href = el.getAttribute(attr) || '';
    if (!href) return;
    el.setAttribute(
      attr,
      href.replace(/go_\d+/, 'go_' + sessionId).replace(/([?&]s=)\d+/, '$1' + sessionId)
    );
  }

  function peopleWord(n) {
    var n10 = n % 10;
    var n100 = n % 100;
    if (n10 === 1 && n100 !== 11) return 'человек';
    if (n10 >= 2 && n10 <= 4 && (n100 < 12 || n100 > 14)) return 'человека';
    return 'человек';
  }

  function idleGoingTitle(n) {
    n = Math.max(0, Number(n) || 0);
    if (!n) return 'Пока никто не идёт';
    var verb = (n % 10 === 1 && n % 100 !== 11) ? 'Идёт' : 'Идут';
    return verb + ' ' + n + ' ' + peopleWord(n);
  }

  function othersBesideYou(n, stored) {
    n = Math.max(0, Number(n) || 0);
    if (stored && stored.countAt != null && n <= Number(stored.countAt)) return n;
    return Math.max(0, n - 1);
  }

  function goingStateFor(sessionId) {
    var stored = readGoingStore();
    if (!stored || String(stored.sid) !== String(sessionId)) return 'idle';
    if (stored.phase === 'pending' || stored.phase === 'done') return stored.phase;
    return 'idle';
  }

  function setGoingRowState(row, state) {
    if (!row) return;
    row.setAttribute('data-state', state || 'idle');
  }

  function applyGoing(plan, sessionId) {
    var row = plan.querySelector('.b-plan__go');
    if (!row) return;
    var sid = String(sessionId);
    row.setAttribute('data-session-id', sid);
    patchGoingHref(row.querySelector('.b-plan__go-link'), sid);
    patchGoingHref(row.querySelector('.b-plan__go-retry'), sid);
    patchGoingHref(row.querySelector('.b-plan__go-undo'), sid);
    var state = goingStateFor(sid);
    var n = goingCounts ? Number((goingCounts[sid] || {}).count) || 0 : 0;
    var stored = readGoingStore();
    if (state === 'pending' && stored && stored.countAt != null && n > Number(stored.countAt)) {
      state = 'done';
      writeGoingStore({ sid: sid, phase: 'done', countAt: stored.countAt });
      stored = readGoingStore();
    }
    setGoingRowState(row, state);
    var title = row.querySelector('.b-plan__go-title');
    if (title) title.textContent = idleGoingTitle(n);
    var faces = row.querySelector('.b-plan__go-faces');
    if (faces) faces.setAttribute('data-faces', String(Math.min(3, n)));
    var others = row.querySelector('.b-plan__go-others');
    if (others) {
      var beside = othersBesideYou(n, stored);
      others.textContent = beside > 0 ? ('С тобой ещё ' + beside + ' ' + peopleWord(beside) + ' · ') : '';
    }
  }

  function openGoingHref(href) {
    if (!href) return;
    try {
      window.location.assign(href);
    } catch (e) {
      window.open(href, '_blank', 'noopener');
    }
  }

  function bindGoing(plan) {
    var row = plan.querySelector('.b-plan__go');
    if (!row || row.getAttribute('data-going-bound') === '1') return;
    row.setAttribute('data-going-bound', '1');
    var link = row.querySelector('.b-plan__go-link');
    if (link) {
      link.addEventListener('click', function (event) {
        var sid = row.getAttribute('data-session-id');
        if (!sid) return;
        var n = goingCounts ? Number((goingCounts[String(sid)] || {}).count) || 0 : 0;
        writeGoingStore({ sid: String(sid), phase: 'pending', countAt: n });
        setGoingRowState(row, 'pending');
        event.preventDefault();
        openGoingHref(link.getAttribute('href'));
      });
    }
    var invite = row.querySelector('.b-plan__go-invite');
    if (invite) {
      invite.addEventListener('click', function (event) {
        event.preventDefault();
        openShare();
      });
    }
    var undo = row.querySelector('.b-plan__go-undo');
    if (undo) {
      undo.addEventListener('click', function (event) {
        event.preventDefault();
        writeGoingStore(null);
        setGoingRowState(row, 'idle');
        applyGoing(plan, row.getAttribute('data-session-id'));
        openGoingHref(undo.getAttribute('data-href'));
      });
    }
  }

  function paintGoing(plan, sessionId, refresh) {
    bindGoing(plan);
    applyGoing(plan, sessionId);
    if (!boot.ref || (goingCounts && !refresh)) return;
    fetch('/api/public/arenas/' + encodeURIComponent(String(boot.ref)) + '/going', { cache: 'no-store' })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (data) {
        goingCounts = (data && data.sessions) || {};
        applyGoing(plan, sessionId);
      })
      .catch(function () { goingCounts = {}; });
  }

  function confirmGoingBack() {
    var stored = readGoingStore();
    if (!stored || stored.phase !== 'pending') return;
    writeGoingStore({ sid: String(stored.sid), phase: 'done', countAt: stored.countAt });
    var plan = document.querySelector('#plan .b-plan');
    if (plan) paintGoing(plan, stored.sid, true);
  }

  document.addEventListener('visibilitychange', function () {
    if (document.visibilityState !== 'visible') return;
    confirmGoingBack();
  });
  window.addEventListener('focus', confirmGoingBack);
  /* Страница открылась заново после ухода в бота: «ждём» уже позади. */
  if ((readGoingStore() || {}).phase === 'pending') confirmGoingBack();

  /* Слово к черточкам на квадрате: здесь человек и узнаёт, что они значат. Тексты — как в
     src/application/session_load.py LOAD_PLAN_LINES. */
  var LOAD_LINES = {
    calm: 'Обычно свободно — можно без спешки',
    medium: 'Обычно народу в меру',
    busy: 'Обычно людно — билет лучше взять заранее',
  };

  /* Живой остаток кассы («70 мест» / «нет мест») — как live_seats_plan_line на сервере. */
  function seatsPlanLine(note) {
    var text = String(note || '').trim();
    if (/^нет мест$/i.test(text)) return 'Мест не осталось';
    var m = /^(\d+)\s+мест[а-я]*$/i.exec(text);
    if (!m) return '';
    var n = Number(m[1]);
    var word = n % 10 === 1 && n % 100 !== 11 ? 'место'
      : n % 10 >= 2 && n % 10 <= 4 && (n % 100 < 12 || n % 100 > 14) ? 'места' : 'мест';
    return n <= 30
      ? 'Осталось ' + n + ' ' + word + ' — лучше взять сейчас'
      : n + ' ' + word;
  }

  function paintPlanLoad(plan, level, seatsLine) {
    var row = plan.querySelector('.b-plan__load');
    if (!row) return;
    var text = seatsLine || LOAD_LINES[level] || '';
    row.hidden = !text;
    if (!text) return;
    var word = row.querySelector(':scope > span:not(.b-load)');
    if (seatsLine) {
      var old = row.querySelector('.b-load');
      if (old) old.remove();
      if (word) word.textContent = text;
      return;
    }
    var meter = row.querySelector('.b-load');
    if (!meter) {
      meter = document.createElement('span');
      meter.className = 'b-load';
      meter.setAttribute('role', 'img');
      meter.innerHTML = '<i></i><i></i><i></i>';
      row.insertBefore(meter, row.firstChild);
    }
    meter.setAttribute('data-level', level);
    meter.setAttribute('aria-label', text);
    var word = row.querySelector(':scope > span:not(.b-load)');
    if (word) word.textContent = text;
  }

  /* Тап на время показывает скрытый билет «Выбранный сеанс» над расписанием. Он
     толкает всё ниже — докручиваем окно на ту же величину, чтобы тапнутое время
     осталось под пальцем. */
  function showPlan(anchorEl) {
    var section = document.getElementById('plan');
    if (!section || !section.hidden) return;
    var before = anchorEl ? anchorEl.getBoundingClientRect().top : null;
    section.hidden = false;
    if (before != null) window.scrollBy(0, anchorEl.getBoundingClientRect().top - before);
  }

  function inviteLabel(sessionId) {
    if (!sessionId || !PD.inviteCtaWhen) return 'Позвать с собой';
    var sid = String(sessionId);
    var slots = scheduleSlots();
    var slot = null;
    for (var i = 0; i < slots.length; i++) {
      if (String(slots[i].id) === sid) {
        slot = slots[i];
        break;
      }
    }
    if (!slot) return 'Позвать с собой';
    var when = PD.inviteCtaWhen(slot.localDate, slot.time, todayIso());
    return when ? 'Позвать на ' + when : 'Позвать с собой';
  }

  function sharePayload() {
    var days = combinedDays();
    var today = todayIso();
    return {
      slots: M.shareSlots(days, today, 0),
      slotSections: M.shareSlotsGrouped(days, today),
    };
  }

  function syncUrl(sessionId) {
    if (!sessionId || !boot.basePath) return;
    try {
      var u = new URL(boot.basePath, location.origin);
      u.searchParams.set('s', String(sessionId));
      if (invite) u.searchParams.set('i', '1');
      else u.searchParams.delete('i');
      history.replaceState(null, '', u.pathname + u.search + u.hash);
    } catch (e) {
      /* */
    }
  }

  function applyPick(sessionId, opts) {
    var sid = sessionId != null ? String(sessionId) : null;
    if (!sid || !sessionExists(sid)) return;
    pickId = sid;
    document.querySelectorAll('.b-ticket[data-session-id]').forEach(function (el) {
      var on = el.getAttribute('data-session-id') === sid;
      el.classList.toggle('b-ticket--picked', on);
      var fb = el.nextElementSibling;
      if (fb && fb.classList.contains('place-share-fallback')) {
        fb.hidden = !on;
      }
    });
    var btn = document.getElementById('placeShareBtn');
    if (btn) btn.textContent = inviteLabel(sid);
    paintPlan(sid);
    if (opts && opts.showPlan) showPlan(opts.anchor);
    if (!opts || !opts.skipUrl) syncUrl(sid);
    if (opts && opts.reveal) revealAboveDock();
  }

  function dockClearanceTop() {
    var dock = document.getElementById('placeShareDock');
    if (!dock) return window.innerHeight;
    return dock.getBoundingClientRect().top - 8;
  }

  /* Полос дней две — массовое катание и ОХМ: каждая докручивает свой текущий день. */
  function alignCurrentDay() {
    document.querySelectorAll('.b-sched').forEach(function (strip) {
      var day = strip.querySelector(':scope > .b-day:target') || strip.querySelector(':scope > .b-day--current');
      if (!day || !day.getBoundingClientRect) return;
      var dayRect = day.getBoundingClientRect();
      var stripRect = strip.getBoundingClientRect();
      if (dayRect.left < stripRect.left) strip.scrollLeft -= stripRect.left - dayRect.left;
      else if (dayRect.right > stripRect.right) strip.scrollLeft += dayRect.right - stripRect.right;
    });
  }

  function revealAboveDock() {
    var ticket = document.querySelector('.b-ticket--picked');
    if (!ticket) return;
    var nodes = [ticket];
    var run = function () {
      var limit = dockClearanceTop();
      var maxBottom = 0;
      var minTop = Infinity;
      for (var i = 0; i < nodes.length; i++) {
        var r = nodes[i].getBoundingClientRect();
        if (r.bottom > maxBottom) maxBottom = r.bottom;
        if (r.top < minTop) minTop = r.top;
      }
      if (maxBottom > limit) window.scrollBy(0, maxBottom - limit);
      if (minTop < 0) window.scrollBy(0, minTop);
    };
    run();
    if (typeof requestAnimationFrame === 'function') {
      requestAnimationFrame(function () {
        requestAnimationFrame(run);
      });
    }
  }

  function openShare() {
    var sid = resolvedSessionId();
    if (!sid) return;
    var payload = sharePayload();
    var loadSlots =
      payload.slots.length <= 1
        ? function () {
            var today = todayIso();
            var to = MT.addDaysIso(today, 13);
            return fetch(
              '/api/public/arenas/' +
                encodeURIComponent(String(boot.ref)) +
                '/sessions?from=' +
                encodeURIComponent(today) +
                '&to=' +
                encodeURIComponent(to),
              { credentials: 'same-origin' }
            )
              .then(function (r) {
                return r.ok ? r.json() : null;
              })
              .then(function (data) {
                if (!data) return payload;
                var days = M.combineSessionDayLists(data.days || [], data.ohm_days || [], data.figure_days || [], data.family_days || []);
                return {
                  slots: M.shareSlots(days, today, 0),
                  slotSections: M.shareSlotsGrouped(days, today),
                };
              })
              .catch(function () {
                return payload;
              });
          }
        : null;
    window.GlideShareSheet.open({
      ref: boot.ref,
      slots: payload.slots,
      slotSections: payload.slotSections,
      sessionId: sid,
      sessionMissing: boot.sessionMissing && !sessionExists(sid),
      invite: true,
      venueType: 'ice',
      context: 'arena_card',
      placeName: boot.placeName || '',
      loadSlots: loadSlots,
    });
  }

  document.querySelectorAll('.b-ticket[data-session-id]').forEach(function (el) {
    el.addEventListener('click', function (event) {
      event.preventDefault();
      applyPick(el.getAttribute('data-session-id'), { reveal: true, showPlan: true, anchor: el });
    });
  });

  /* День выбирается якорем :target (работает без JS), а браузер при переходе по якорю
     крутит страницу так, что полоса дней оказывается у самого верха окна. Запоминаем
     положение полосы и возвращаем его, чтобы интерфейс не прыгал. */
  document.querySelectorAll('.b-sched > a.b-day').forEach(function (day) {
    day.addEventListener('click', function () {
      var strip = day.parentNode;
      if (!strip || !strip.getBoundingClientRect) return;
      var before = strip.getBoundingClientRect().top;
      var restore = function () {
        var shift = strip.getBoundingClientRect().top - before;
        if (shift) window.scrollBy(0, shift);
      };
      restore();
      if (typeof requestAnimationFrame === 'function') {
        requestAnimationFrame(function () {
          restore();
          requestAnimationFrame(restore);
        });
      }
    });
  });

  window.addEventListener('load', function () {
    alignCurrentDay();
    if (openedOnSession) revealAboveDock();
  });

  var btn = document.getElementById('placeShareBtn');
  var dockEl = document.getElementById('placeShareDock');
  if (dockEl) dockEl.hidden = false;
  if (btn) {
    btn.hidden = false;
    // Рядом с «Позвать» Telegram сжимается до короткой кнопки (TASK-278).
    if (btn.parentNode && btn.parentNode.classList) btn.parentNode.classList.add('has-invite');
  }
  if (btn) {
    btn.addEventListener('click', function () {
      openShare();
    });
  }

  document.querySelectorAll('.place-share-fallback [data-copy]').forEach(function (copyBtn) {
    copyBtn.addEventListener('click', function () {
      var text = copyBtn.getAttribute('data-copy') || '';
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).catch(function () {});
      }
    });
  });

  var initial = resolvedSessionId();
  if (initial) applyPick(initial, { skipUrl: true, reveal: openedOnSession });
  else if (btn) btn.disabled = true;
})();
