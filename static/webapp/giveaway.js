(function () {
  'use strict';

  var tg = window.Telegram && window.Telegram.WebApp;
  if (tg) {
    try { tg.ready(); tg.expand(); } catch (e) { /* старый клиент */ }
  }

  var state = null;
  var timerId = null;
  var editing = false;
  var outsideTelegram = false;
  var sendingIdea = false;
  var loadVersion = 0;

  var els = {
    timerCard: document.getElementById('timerCard'),
    timer: document.getElementById('timer'),
    timerLabel: document.getElementById('timerLabel'),
    joinCard: document.getElementById('joinCard'),
    joinTitle: document.getElementById('joinTitle'),
    playCard: document.getElementById('playCard'),
    tasksCard: document.getElementById('tasksCard'),
    tasksTitle: document.getElementById('tasksTitle'),
    summaryCard: document.getElementById('summaryCard'),
    endCard: document.getElementById('endCard'),
    tgGate: document.getElementById('tgGate'),
    banCard: document.getElementById('banCard'),
    nickForm: document.getElementById('nickForm'),
    nickInput: document.getElementById('nickInput'),
    nickSubmit: document.getElementById('nickSubmit'),
    cancelEditBtn: document.getElementById('cancelEditBtn'),
    formStatus: document.getElementById('formStatus'),
    statusBadge: document.getElementById('statusBadge'),
    chancesLine: document.getElementById('chancesLine'),
    chancesNum: document.getElementById('chancesNum'),
    chancesOf: document.getElementById('chancesOf'),
    chancesMeter: document.getElementById('chancesMeter'),
    chancesFill: document.getElementById('chancesFill'),
    nickLine: document.getElementById('nickLine'),
    countLine: document.getElementById('countLine'),
    followNote: document.getElementById('followNote'),
    followPills: document.getElementById('followPills'),
    joinPills: document.getElementById('joinPills'),
    joinSteps: document.getElementById('joinSteps'),
    ideaCard: document.getElementById('ideaCard'),
    ideaCheck: document.getElementById('ideaCheck'),
    ideaHint: document.getElementById('ideaHint'),
    ideaForm: document.getElementById('ideaForm'),
    ideaInput: document.getElementById('ideaInput'),
    ideaSubmit: document.getElementById('ideaSubmit'),
    ideaError: document.getElementById('ideaError'),
    sumIdea: document.getElementById('sumIdea'),
    storyHint: document.getElementById('storyHint'),
    baseTasksLine: document.getElementById('baseTasksLine'),
    friendsBonusLine: document.getElementById('friendsBonusLine'),
    sumTotal: document.getElementById('sumTotal'),
    editNickBtn: document.getElementById('editNickBtn'),
    rinkSubCheck: document.getElementById('rinkSubCheck'),
    goingCheck: document.getElementById('goingCheck'),
    kkCheck: document.getElementById('kkCheck'),
    storyCheck: document.getElementById('storyCheck'),
    inviteCheck: document.getElementById('inviteCheck'),
    rinkSubMeta: document.getElementById('rinkSubMeta'),
    goingMeta: document.getElementById('goingMeta'),
    kkMeta: document.getElementById('kkMeta'),
    storyMeta: document.getElementById('storyMeta'),
    inviteMeta: document.getElementById('inviteMeta'),
    rinkSubText: document.getElementById('rinkSubText'),
    goingText: document.getElementById('goingText'),
    kkText: document.getElementById('kkText'),
    storyText: document.getElementById('storyText'),
    inviteProgress: document.getElementById('inviteProgress'),
    inviteBtn: document.getElementById('inviteBtn'),
    inviteStatus: document.getElementById('inviteStatus'),
    endTitle: document.getElementById('endTitle'),
    endText: document.getElementById('endText'),
    rinkSubLink: document.getElementById('rinkSubLink'),
    goingLink: document.getElementById('goingLink'),
    kkLink: document.getElementById('kkLink'),
    storyLink: document.getElementById('storyLink'),
    sumJoin: document.getElementById('sumJoin'),
    sumRinkSub: document.getElementById('sumRinkSub'),
    sumGoing: document.getElementById('sumGoing'),
    sumKk: document.getElementById('sumKk'),
    sumStory: document.getElementById('sumStory'),
    sumInvite: document.getElementById('sumInvite')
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
          var err = new Error(
            res.status === 401 || res.status === 403
              ? 'Открой этот экран из Telegram'
              : (res.status === 429
                ? (typeof detail === 'string' ? detail : 'Слишком много попыток, подожди минуту')
                : (typeof detail === 'string' ? detail : 'Не получилось, попробуй ещё раз'))
          );
          err.status = res.status;
          throw err;
        }
        return body;
      });
    });
  }

  function pad(n) {
    return n < 10 ? '0' + n : String(n);
  }

  function referralRef() {
    var query = new URLSearchParams(location.search || '');
    var fromQuery = query.get('ref');
    if (fromQuery && /^[1-9][0-9]{0,15}$/.test(fromQuery)) return fromQuery;
    var start = '';
    if (tg && tg.initDataUnsafe && tg.initDataUnsafe.start_param) start = String(tg.initDataUnsafe.start_param);
    if (!start) start = query.get('startapp') || '';
    var matched = /^giveaway_ref_([1-9][0-9]{0,15})$/i.exec(start);
    return matched ? matched[1] : '';
  }

  var REF_KEY = 'glide_giveaway_ref_v1';

  function readStoredRef() {
    try {
      var saved = window.localStorage.getItem(REF_KEY) || '';
      return /^[1-9][0-9]{0,15}$/.test(saved) ? saved : '';
    } catch (e) {
      return '';
    }
  }

  function rememberRef() {
    var ref = referralRef();
    if (!ref) return;
    try { window.localStorage.setItem(REF_KEY, ref); } catch (e) { /* хранилище недоступно */ }
  }

  function forgetRef() {
    try { window.localStorage.removeItem(REF_KEY); } catch (e) { /* хранилище недоступно */ }
  }

  /* Друг мог открыть ссылку-приглашение, закрыть экран и вступить позже с главной: ref запоминаем. */
  rememberRef();

  function renderTimer() {
    if (!state || !els.timer || outsideTelegram) return;
    if (state.phase === 'ended') {
      els.timerLabel.textContent = 'Розыгрыш закрыт';
      els.timer.textContent = '';
      return;
    }
    var end = Date.parse(state.ends_at);
    var start = Date.parse(state.starts_at);
    var now = Date.now();
    var target = state.phase === 'upcoming' ? start : end;
    var diff = Math.max(0, target - now);
    if (state.phase === 'upcoming') els.timerLabel.textContent = 'До старта розыгрыша';
    else els.timerLabel.textContent = 'До конца розыгрыша';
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

  function plural(n, one, few, many) {
    var n10 = n % 10;
    var n100 = n % 100;
    if (n10 === 1 && n100 !== 11) return one;
    if (n10 >= 2 && n10 <= 4 && (n100 < 12 || n100 > 14)) return few;
    return many;
  }

  function renderChances(chances, baseDone, friends) {
    var current = Math.max(0, Number(chances || 0));
    var max = Number(state.base_max_chances) || 6;
    var base = Math.max(0, Math.min(max, Number(baseDone || 0)));
    if (els.chancesNum) els.chancesNum.textContent = String(current);
    if (els.chancesOf) els.chancesOf.textContent = plural(current, 'шанс', 'шанса', 'шансов');
    if (els.chancesFill) els.chancesFill.style.width = (base / max * 100) + '%';
    if (els.chancesMeter) {
      els.chancesMeter.setAttribute('aria-valuemax', String(max));
      els.chancesMeter.setAttribute('aria-valuenow', String(base));
      els.chancesMeter.setAttribute('aria-label', 'Задания: ' + base + ' из ' + max);
    }
    if (els.baseTasksLine) els.baseTasksLine.textContent = 'Задания: ' + base + ' из ' + max;
    if (els.friendsBonusLine) {
      if (friends > 0) {
        els.friendsBonusLine.hidden = false;
        els.friendsBonusLine.textContent = '+' + friends + ' за ' + plural(friends, 'друга', 'друзей', 'друзей');
      } else {
        els.friendsBonusLine.hidden = true;
        els.friendsBonusLine.textContent = '';
      }
    }
  }

  function taskDoneLabel(done) {
    return done ? 'засчитано' : 'не засчитано';
  }

  function render() {
    if (outsideTelegram) {
      els.timerCard.hidden = true;
      els.joinCard.hidden = false;
      els.playCard.hidden = true;
      els.tasksCard.hidden = true;
      els.ideaCard.hidden = true;
      els.summaryCard.hidden = true;
      els.endCard.hidden = true;
      if (els.banCard) els.banCard.hidden = true;
      els.tgGate.hidden = false;
      els.nickSubmit.disabled = true;
      els.nickInput.disabled = true;
      els.cancelEditBtn.hidden = true;
      if (els.followPills) els.followPills.hidden = true;
      return;
    }
    if (!state) return;
    renderTimer();
    var banned = state.disqualified === true;
    var registered = !!state.registered;
    if (registered) forgetRef();
    var ended = !!state.ended;
    var upcoming = state.phase === 'upcoming';
    var rinkSubDone = !!(state.rink_subscribed || (state.tasks && state.tasks.rink_sub && state.tasks.rink_sub.done));
    var goingDone = !!(state.going_done || (state.tasks && state.tasks.going && state.tasks.going.done));
    var kkDone = !!(state.tasks && state.tasks.kk && state.tasks.kk.done);
    var storyDone = !!(state.tasks && state.tasks.story && state.tasks.story.done);
    var idea = (state.tasks && state.tasks.idea) || {};
    var invite = (state.tasks && state.tasks.invite) || {};
    var inviteCount = Number(invite.count || state.referrals_count || 0);
    var inviteCredited = Math.max(0, Number(invite.credited != null ? invite.credited : inviteCount) || 0);
    var inviteDone = inviteCredited > 0;
    var baseDone = state.base_chances != null
      ? Number(state.base_chances)
      : (1 + (rinkSubDone ? 1 : 0) + (goingDone ? 1 : 0) + (kkDone ? 1 : 0) + (storyDone ? 1 : 0) + (idea.done ? 1 : 0));

    els.tgGate.hidden = true;
    els.timerCard.hidden = false;
    els.joinCard.hidden = ended ? true : (registered && !editing);
    els.playCard.hidden = !registered;
    els.tasksCard.hidden = !registered || ended;
    els.ideaCard.hidden = banned || ended || upcoming;
    els.ideaForm.hidden = !registered || !!idea.done;
    setCheck(els.ideaCheck, idea.done);
    if (!registered) {
      els.ideaHint.textContent = 'Сначала укажи свой ник в Instagram выше и вступи в розыгрыш.';
    } else if (idea.done) {
      els.ideaHint.textContent = 'Спасибо за идею! Мы добавили тебе 1 шанс.';
    } else if (idea.rejected) {
      els.ideaHint.textContent = 'Мы отклонили твою идею. Попробуй ещё раз и расскажи, чего тебе не хватает в Glide. Напиши от 15 до 1000 символов.';
    } else {
      els.ideaHint.textContent = 'Чего тебе не хватает в Glide? Напиши от 15 до 1000 символов.';
    }
    els.summaryCard.hidden = !(registered && ended);
    els.endCard.hidden = !ended;
    els.nickSubmit.disabled = ended || upcoming;
    els.nickInput.disabled = ended || upcoming || (registered && !state.can_edit_nick);
    els.editNickBtn.hidden = !state.can_edit_nick || ended;
    els.nickSubmit.textContent = registered ? 'Сохранить ник' : 'Участвовать';
    els.joinTitle.textContent = editing ? 'Исправь ник' : 'Как войти';
    els.joinSteps.hidden = !!editing;
    if (els.joinPills) els.joinPills.hidden = !!editing;
    els.cancelEditBtn.hidden = !editing;
    els.followNote.hidden = !registered;
    if (els.followPills) els.followPills.hidden = !registered;
    document.body.classList.toggle('gw-in', registered);
    if (els.banCard) els.banCard.hidden = !banned;
    if (banned) {
      els.joinCard.hidden = true;
      els.playCard.hidden = true;
      els.tasksCard.hidden = true;
      els.summaryCard.hidden = true;
      els.endCard.hidden = true;
      els.cancelEditBtn.hidden = true;
      document.body.classList.remove('gw-in');
      return;
    }

    if (registered) {
      els.statusBadge.textContent = ended ? 'Твой итог' : 'Ты в розыгрыше';
      renderChances(state.chances, baseDone, inviteCredited);
      els.nickLine.textContent = '@' + state.instagram;
      if (state.participant_count) {
        els.countLine.hidden = false;
        els.countLine.textContent = 'Уже участвуют: ' + state.participant_count;
      } else {
        els.countLine.hidden = true;
      }
      setCheck(els.rinkSubCheck, rinkSubDone);
      setCheck(els.goingCheck, goingDone);
      setCheck(els.kkCheck, kkDone);
      setCheck(els.storyCheck, storyDone);
      setCheck(els.inviteCheck, inviteDone);
      if (els.rinkSubMeta) els.rinkSubMeta.textContent = '+1';
      if (els.goingMeta) els.goingMeta.textContent = '+1';
      els.kkMeta.textContent = '+1';
      els.storyMeta.textContent = '+1';
      els.inviteMeta.textContent = '+1 за друга';
      els.inviteProgress.textContent = 'Приглашено друзей: ' + inviteCredited + ' · без лимита';
      if (els.rinkSubLink) els.rinkSubLink.hidden = rinkSubDone;
      if (els.goingLink) els.goingLink.hidden = goingDone;
      if (els.kkLink) els.kkLink.hidden = kkDone;
      if (els.storyLink) els.storyLink.hidden = storyDone;
      if (els.inviteBtn) els.inviteBtn.hidden = false;
      if (els.rinkSubText) els.rinkSubText.hidden = ended;
      if (els.goingText) els.goingText.hidden = ended;
      els.kkText.hidden = ended;
      els.storyText.hidden = ended;
      if (els.storyHint) els.storyHint.hidden = ended || storyDone;
    }

    if (ended) {
      els.endTitle.textContent = registered ? 'Розыгрыш закончился' : 'Вход закрыт';
      els.endText.textContent = registered
        ? 'Новых участников и заданий больше не принимаем. Шансы за сторис, которые были до конца розыгрыша, ещё могут добавиться.'
        : 'Розыгрыш уже закрыт, войти больше нельзя.';
      if (registered) {
        els.sumJoin.textContent = 'Вход: засчитано';
        if (els.sumRinkSub) els.sumRinkSub.textContent = 'Подписка на каток: ' + taskDoneLabel(rinkSubDone);
        if (els.sumGoing) els.sumGoing.textContent = '«Я иду» на сеансе: ' + taskDoneLabel(goingDone);
        els.sumKk.textContent = '«Кто кого»: ' + taskDoneLabel(kkDone);
        els.sumInvite.textContent = 'Друзья: ' + inviteCredited + (inviteCredited > 0 ? ' (+' + inviteCredited + ')' : '');
        if (els.sumTotal) {
          var totalTickets = Math.max(0, Number(state.chances || 0));
          els.sumTotal.textContent = 'Всего ' + plural(totalTickets, 'шанс', 'шанса', 'шансов') + ': ' + totalTickets;
        }
        els.sumIdea.textContent = 'Идея для Glide: ' + (idea.done ? 'засчитана' : idea.rejected ? 'отклонена' : 'не засчитана');
        els.sumStory.textContent = 'Сторис со льда: ' + taskDoneLabel(storyDone);
      }
    } else if (upcoming) {
      els.formStatus.textContent = 'Розыгрыш ещё не начался.';
    }
  }

  function showOutsideTelegram() {
    outsideTelegram = true;
    render();
  }

  function load() {
    var version = ++loadVersion;
    return api('/api/webapp/client/giveaway').then(function (data) {
      if (version !== loadVersion) return;
      outsideTelegram = false;
      state = data;
      if (state.registered || state.joined) forgetRef();
      if (state.instagram && !editing) els.nickInput.value = state.instagram;
      render();
    }).catch(function (err) {
      if (version !== loadVersion) return;
      if (err && (err.status === 401 || err.status === 403)) {
        showOutsideTelegram();
        return;
      }
      els.formStatus.textContent = err.message || 'Открой этот экран из Telegram';
      els.formStatus.classList.add('is-err');
    });
  }

  els.ideaForm.addEventListener('submit', function (ev) {
    ev.preventDefault();
    if (sendingIdea || els.ideaCard.hidden || els.ideaForm.hidden) return;
    var idea = els.ideaInput.value.trim().replace(/\s+/g, ' ');
    var length = Array.from(idea).length;
    if (length < 15 || length > 1000) {
      els.ideaError.textContent = length < 15 ? 'Напиши хотя бы 15 символов.' : 'Сократи идею до 1000 символов.';
      return;
    }
    sendingIdea = true;
    els.ideaSubmit.disabled = true;
    els.ideaError.textContent = '';
    api('/api/webapp/client/giveaway/idea', {
      method: 'POST',
      body: JSON.stringify({ idea: idea })
    }).then(function (data) {
      loadVersion++;
      state = data;
      els.ideaInput.value = '';
      render();
    }).catch(function (err) {
      els.ideaError.textContent = err.message;
      if (err.status === 409) load();
    }).then(function () {
      sendingIdea = false;
      els.ideaSubmit.disabled = false;
    });
  });

  els.nickForm.addEventListener('submit', function (ev) {
    ev.preventDefault();
    if (outsideTelegram) return;
    els.formStatus.classList.remove('is-err');
    var nick = (els.nickInput.value || '').trim();
    if (!nick) {
      els.formStatus.textContent = 'Напиши свой ник в Instagram.';
      els.formStatus.classList.add('is-err');
      return;
    }
    els.nickSubmit.disabled = true;
    els.formStatus.textContent = '';
    var body = { instagram: nick };
    var ref = referralRef() || (state && state.registered ? '' : readStoredRef());
    if (ref) body.ref = ref;
    api('/api/webapp/client/giveaway/instagram', {
      method: 'POST',
      body: JSON.stringify(body)
    }).then(function (data) {
      state = data;
      editing = false;
      forgetRef();
      els.nickInput.value = data.instagram || '';
      els.formStatus.textContent = '';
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
    render();
    els.nickInput.focus();
  });

  els.cancelEditBtn.addEventListener('click', function () {
    editing = false;
    if (state && state.instagram) els.nickInput.value = state.instagram;
    els.formStatus.textContent = '';
    els.formStatus.classList.remove('is-err');
    render();
  });

  if (els.rinkSubLink) {
    els.rinkSubLink.addEventListener('click', function (ev) {
      ev.preventDefault();
      location.href = '/webapp/ice';
    });
  }

  if (els.goingLink) {
    els.goingLink.addEventListener('click', function (ev) {
      ev.preventDefault();
      location.href = '/webapp/ice';
    });
  }

  if (els.kkLink) {
    els.kkLink.addEventListener('click', function (ev) {
      ev.preventDefault();
      location.href = '/webapp/kto-kogo';
    });
  }

  function copyLink(link) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      return navigator.clipboard.writeText(link);
    }
    return Promise.reject(new Error('copy'));
  }

  if (els.inviteBtn) {
    els.inviteBtn.addEventListener('click', function () {
      var link = state && state.referral_link;
      if (!link) {
        els.inviteStatus.textContent = 'Ссылка пока недоступна.';
        return;
      }
      var share = 'https://t.me/share/url?url=' + encodeURIComponent(link) +
        '&text=' + encodeURIComponent('Заходи в розыгрыш коньков Glide × JUSTSKATE.BY');
      if (tg && typeof tg.openTelegramLink === 'function') {
        try {
          tg.openTelegramLink(share);
          return;
        } catch (e) { /* fallback ниже */ }
      }
      copyLink(link).then(function () {
        els.inviteStatus.textContent = 'Ссылка скопирована.';
      }).catch(function () {
        els.inviteStatus.textContent = link;
      });
    });
  }

  /* Пришли с баннера на главной (?from=home): нативная стрелка «назад» Telegram возвращает на главную. */
  (function setupBackFromHome() {
    var from = new URLSearchParams(location.search || '').get('from');
    if (from !== 'home' || !window.MiniAppBack) return;
    window.MiniAppBack.set(function () {
      // Прячем стрелку до ухода: главная может вернуться из bfcache без перезапуска скриптов.
      try { window.MiniAppBack.clear(); } catch (e) { /* старый клиент */ }
      if (history.length > 1) history.back();
      else location.href = '/webapp/client-home';
    });
  })();

  load();
  timerId = setInterval(renderTimer, 1000);
  document.addEventListener('visibilitychange', function () {
    if (!document.hidden) load();
  });
})();
