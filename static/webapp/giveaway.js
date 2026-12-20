(function () {
  'use strict';

  var tg = window.Telegram && window.Telegram.WebApp;
  if (tg) {
    try { tg.ready(); tg.expand(); } catch (e) { /* старый клиент */ }
  }

  var state = null;
  var timerId = null;
  var editing = false;

  var els = {
    timer: document.getElementById('timer'),
    timerLabel: document.getElementById('timerLabel'),
    joinCard: document.getElementById('joinCard'),
    playCard: document.getElementById('playCard'),
    tasksCard: document.getElementById('tasksCard'),
    endCard: document.getElementById('endCard'),
    nickForm: document.getElementById('nickForm'),
    nickInput: document.getElementById('nickInput'),
    nickSubmit: document.getElementById('nickSubmit'),
    formStatus: document.getElementById('formStatus'),
    statusBadge: document.getElementById('statusBadge'),
    chancesLine: document.getElementById('chancesLine'),
    nickLine: document.getElementById('nickLine'),
    countLine: document.getElementById('countLine'),
    editNickBtn: document.getElementById('editNickBtn'),
    kkCheck: document.getElementById('kkCheck'),
    storyCheck: document.getElementById('storyCheck'),
    endTitle: document.getElementById('endTitle'),
    endText: document.getElementById('endText'),
    kkLink: document.getElementById('kkLink')
  };

  function headers() {
    var h = { 'Content-Type': 'application/json' };
    if (tg && tg.initData) h['X-Telegram-Init-Data'] = tg.initData;
    return h;
  }

  function api(path, opts) {
    return fetch(path, Object.assign({ headers: headers() }, opts || {})).then(function (res) {
      return res.json().catch(function () { return {}; }).then(function (body) {
        if (!res.ok) {
          var detail = body && body.detail;
          if (res.status === 401 || res.status === 403) {
            throw new Error('Открой этот экран из Telegram');
          }
          throw new Error(typeof detail === 'string' ? detail : 'Не получилось, попробуй ещё раз');
        }
        return body;
      });
    });
  }

  function pad(n) {
    return n < 10 ? '0' + n : String(n);
  }

  function renderTimer() {
    if (!state || !els.timer) return;
    var end = Date.parse(state.ends_at);
    var start = Date.parse(state.starts_at);
    var now = Date.now();
    var target = state.phase === 'upcoming' ? start : end;
    var diff = Math.max(0, target - now);
    if (state.phase === 'upcoming') els.timerLabel.textContent = 'До старта конкурса';
    else if (state.phase === 'ended') els.timerLabel.textContent = 'Конкурс закончился';
    else els.timerLabel.textContent = 'До конца конкурса';
    var sec = Math.floor(diff / 1000);
    var days = Math.floor(sec / 86400);
    sec -= days * 86400;
    var hours = Math.floor(sec / 3600);
    sec -= hours * 3600;
    var mins = Math.floor(sec / 60);
    sec -= mins * 60;
    els.timer.textContent = days + 'д ' + pad(hours) + ':' + pad(mins) + ':' + pad(sec);
  }

  function setCheck(el, on) {
    if (!el) return;
    el.classList.toggle('is-on', !!on);
  }

  function render() {
    if (!state) return;
    renderTimer();
    var registered = !!state.registered;
    var ended = !!state.ended;
    var upcoming = state.phase === 'upcoming';

    els.joinCard.hidden = registered && !editing;
    els.playCard.hidden = !registered;
    els.tasksCard.hidden = !registered;
    els.endCard.hidden = !ended;
    els.nickSubmit.disabled = ended || upcoming;
    els.nickInput.disabled = ended || upcoming || (registered && !state.can_edit_nick);
    els.editNickBtn.hidden = !state.can_edit_nick;
    els.nickSubmit.textContent = registered ? 'Сохранить ник' : 'Участвовать';

    if (registered) {
      els.statusBadge.textContent = ended ? 'Твой итог' : 'Ты в розыгрыше';
      els.chancesLine.textContent = state.chances + ' из ' + state.max_chances + ' шансов';
      els.nickLine.textContent = 'Instagram: @' + state.instagram;
      if (state.participant_count) {
        els.countLine.hidden = false;
        els.countLine.textContent = 'Уже участвуют: ' + state.participant_count;
      } else {
        els.countLine.hidden = true;
      }
      setCheck(els.kkCheck, state.tasks && state.tasks.kk && state.tasks.kk.done);
      setCheck(els.storyCheck, state.tasks && state.tasks.story && state.tasks.story.done);
    }

    if (ended) {
      els.endTitle.textContent = registered ? 'Конкурс закончился' : 'Вход закрыт';
      els.endText.textContent = registered
        ? 'Новые шаги больше не считаем. У тебя ' + state.chances + ' из ' + state.max_chances + ' шансов.'
        : 'Розыгрыш уже закрыт, новые заявки не принимаем.';
    } else if (upcoming) {
      els.formStatus.textContent = 'Конкурс ещё не начался.';
    }
  }

  function load() {
    return api('/api/webapp/client/giveaway').then(function (data) {
      state = data;
      if (state.instagram && !editing) els.nickInput.value = state.instagram;
      render();
    }).catch(function (err) {
      els.formStatus.textContent = err.message || 'Открой экран из Telegram';
      els.formStatus.classList.add('is-err');
    });
  }

  els.nickForm.addEventListener('submit', function (ev) {
    ev.preventDefault();
    els.formStatus.classList.remove('is-err');
    els.formStatus.textContent = 'Сохраняю...';
    els.nickSubmit.disabled = true;
    api('/api/webapp/client/giveaway/instagram', {
      method: 'POST',
      body: JSON.stringify({ instagram: els.nickInput.value })
    }).then(function (data) {
      state = data;
      editing = false;
      els.formStatus.textContent = 'Готово, ты в розыгрыше.';
      render();
    }).catch(function (err) {
      els.formStatus.textContent = err.message;
      els.formStatus.classList.add('is-err');
    }).then(function () {
      els.nickSubmit.disabled = false;
    });
  });

  els.editNickBtn.addEventListener('click', function () {
    editing = true;
    els.joinCard.hidden = false;
    els.nickInput.focus();
  });

  if (els.kkLink) {
    els.kkLink.addEventListener('click', function (ev) {
      ev.preventDefault();
      location.href = '/webapp/kto-kogo';
    });
  }

  load();
  timerId = setInterval(renderTimer, 1000);
  document.addEventListener('visibilitychange', function () {
    if (!document.hidden) load();
  });
})();
