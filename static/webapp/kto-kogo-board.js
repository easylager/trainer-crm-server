/**
 * «Кто кого» — хаб игры, таблица и карточка болельщика (TASK-334 S5). Холст: Hub, Table, Profile, Edge (пауза, мало игроков, новичок).
 * Таблица одна: фильтр «Команда» (Все или клуб) × фильтр «Период» (месяц или сезон), по умолчанию «Все · текущий месяц».
 */
(function () {
  'use strict';

  var K = window.KK;
  var h = K.h;
  var M = K.M;
  var S = K.S;
  var I = K.I;
  var state = K.state;
  var icon = K.icon;
  var NBSP = '\u00a0';

  function name(t) {
    return S.clubName(t.name);
  }

  function nowIso() {
    return new Date().toISOString();
  }

  // ---------- напоминания и «спрятать строку» (TASK-335) ----------

  function saveRemind(on) {
    K.api('PUT', '/client/hockey/remind', { on: on })
      .then(function (r) {
        state.remind = !!(r && r.on);
        K.haptic('success');
        K.toast(on ? 'Напомним о твоём ходе и пришлём итог' : 'Сообщения в чате выключены');
      })
      .catch(K.fail);
  }

  var writeGranted = false;

  function enableRemind() {
    writeGranted = true;
    saveRemind(true);
  }

  function setRemind(on) {
    function save() {
      if (on) return enableRemind();
      saveRemind(on);
    }
    var tg = K.tg;
    if (!on || !tg || typeof tg.requestWriteAccess !== 'function') return save();
    try {
      tg.requestWriteAccess(function (granted) {
        if (granted === true) save();
        else K.toast('Без разрешения не получится написать в чат');
      });
    } catch (e) {
      save();
    }
  }

  function remindRow() {
    if (state.remind === null) return null;
    var wa = window.GlideWriteAccess;
    var needsPermission = !writeGranted && wa && typeof wa.writeAccessState === 'function' && wa.writeAccessState(K.tg) === 'askable';
    var enabled = state.remind && !needsPermission;
    return h('div', { class: 'kk-card kk-remind' }, [
      icon(I.bell, 20),
      h('span', { class: 'kk-grow kk-col' }, [
        h('b', { text: 'Сообщения в чате' }),
        h('span', { class: 'kk-sub', text: 'Напомним о ходе, если его нет, а после матча пришлём итог и место в таблице. Напоминания — не чаще раза в день, ночью не пишем.' }),
      ]),
      h('button', { type: 'button', class: 'kk-toggle' + (enabled ? ' is-on' : ''), role: 'switch', 'aria-checked': enabled ? 'true' : 'false', 'aria-label': 'Сообщения в чате', onclick: function () { setRemind(!enabled); } }, [h('span')]),
    ]);
  }

  // ---------- «Итог — в чат»: после первого хода просим разрешить боту писать первым ----------
  // Ход уже сохранён; всё ниже — необязательная надстройка: любой сбой молча пропускается.

  var ASK_DELAY_MS = 900; // выбор команды успевает подсветиться
  var ASK_RETRY_MS = 600; // монета, черновик счёта, ход в пути или тост — ждём, поверх не показываем
  var ASK_TRIES = 15;
  var askMemo = S.writeAskMemo((function () {
    try { return window.localStorage; } catch (e) { return null; }
  })());
  var askPlanned = false; // за сессию — не больше одной попытки

  function askCtx() {
    return { first: true, tg: K.tg, wa: window.GlideWriteAccess || null, asked: askMemo.asked(), remind: state.remind, sheet: state.sheet };
  }

  function settling() {
    if (K.coin && typeof K.coin.animating === 'function' && K.coin.animating()) return true;
    if (state.toast) return true;
    if (Object.keys(state.drafts || {}).length) return true;
    return (state.matches || []).some(function (m) { return m && m.pickPending > 0; });
  }

  /** Сервер принял первый ход игрока на экране owner. */
  function afterFirstPick(owner) {
    if (askPlanned || !S.shouldAskWrite(askCtx())) return;
    askPlanned = true;
    var tries = 0;
    function check() {
      try {
        // Игрок ушёл с экрана или открыл другую шторку — не перебиваем.
        if (K.current() !== owner || state.sheet) return;
        if (!S.shouldAskWrite(askCtx())) return;
        if (settling()) {
          if (++tries < ASK_TRIES) setTimeout(check, ASK_RETRY_MS);
          return;
        }
        askMemo.mark();
        state.sheet = { kind: 'writeAsk' };
        K.render();
      } catch (e) { /* */ }
    }
    setTimeout(check, ASK_DELAY_MS);
  }

  function answerWriteAsk(choice) {
    state.sheet = null;
    K.render();
    // «Не сейчас» только закрывает шторку: напоминания остаются как были, спросить можно тумблером на хабе.
    if (choice !== 'allow') {
      S.answerWriteAsk(choice, { memo: askMemo, tg: K.tg, wa: window.GlideWriteAccess || null });
      return;
    }
    S.answerWriteAsk(choice, { memo: askMemo, tg: K.tg, wa: window.GlideWriteAccess || null, save: enableRemind });
  }

  function writeAskSheet() {
    var T = S.WRITE_ASK;
    return K.sheet(T.title, null, [
      h('span', { class: 'kk-tx', text: T.text }),
      h('div', { class: 'kk-two' }, [
        h('button', { type: 'button', class: 'kk-btn kk-btn--alt', text: T.later, onclick: function () { answerWriteAsk('later'); } }),
        h('button', { type: 'button', class: 'kk-btn kk-btn--gold', text: T.allow, onclick: function () { answerWriteAsk('allow'); } }),
      ]),
    ], 'kk-sheet--pts');
  }

  K.afterFirstPick = afterFirstPick;
  K.writeAskSheet = writeAskSheet;

  function showOnMatches() {
    K.api('PUT', '/client/hockey/prefs', { kk_hidden: false })
      .then(function () {
        state.kkHidden = false;
        K.haptic('success');
        K.toast('Строка игры снова на главной');
      })
      .catch(K.fail);
  }

  // ---------- Хаб ----------

  /** Знак игры: шайба влетает в стикер «КТО КОГО?». Заставка один раз за сессию, дальше шайба просто стоит рядом. */
  function brand() {
    var el = K.introElapsed();
    return h('h1', { class: 'kk-brand kk-grow' + (el === null ? '' : ' is-intro'), 'aria-label': 'Кто кого', style: el === null ? null : '--kk-el:' + el + 'ms' }, [
      K.puck('kk-puck--lg'),
      h('span', { class: 'kk-brand__tag', 'aria-hidden': 'true', text: 'КТО КОГО?' }),
    ]);
  }

  /** Козырь одной фразой: свободен · на матче «Динамо — Торпедо» · сыгран. */
  function trumpStatus(trump) {
    if (!trump || !trump.match_id) return 'козырь свободен';
    if (trump.locked) return 'козырь сыгран';
    var m = K.findMatch(trump.match_id);
    return m ? 'козырь на ' + S.clubShort(m.home.name) + ' — ' + S.clubShort(m.away.name) : 'козырь на матче';
  }

  function fanCard() {
    var p = state.profile;
    if (!p) {
      if (!state.hubReady) return h('div', { class: 'kk-skel kk-skel--card' });
      return K.retryCard(function () { state.hubReady = false; K.reset('hub', {}); });
    }
    if (!p.played) {
      // Стикер «КТО КОГО?» уже в шапке хаба: второй на карточке повторял его (владелец 2026-11-20).
      var next = S.nearestOpen(state.matches);
      var line = next
        ? 'Ближайший матч: ' + S.clubShort(next.home.name) + ' — ' + S.clubShort(next.away.name) + '. Тапни за команду.'
        : 'Тапни за команду в карточке матча.';
      return h('section', { class: 'kk-card kk-card--fan kk-card--intro' }, [
        h('b', { class: 'kk-hd', text: 'Угадай матч — один тап' }),
        h('span', { class: 'kk-tx', text: line }),
      ]);
    }
    var club = p.club;
    var trump = state.double;
    var trumpText = trumpStatus(trump);
    var crowns = (p.crowns || []).length;
    return h('button', { type: 'button', class: 'kk-card kk-card--fan', style: club ? 'background:' + club.color : '', onclick: function () { K.go('profile', {}); } }, [
      club ? K.logoDisc(club, 52) : K.worldDisc(52),
      h('span', { class: 'kk-col kk-grow' }, [
        h('span', { class: 'kk-fan__t' }, [(p.display_name || 'Ты'), club ? ' · ' : null, club ? h('span', { class: 'kk-nowrap', text: 'за ' + name(club) }) : null]),
        h('span', { class: 'kk-fan__s' }, [
          crowns ? h('span', { class: 'kk-crownw kk-crownw--on' }, [K.crownIcon(14), S.crownCount(crowns)]) : null,
          p.streak ? h('span', { text: 'угадано подряд: ' + p.streak }) : null,
          h('span', { class: 'kk-fan__bolt' }, [icon(I.bolt, 13), trumpText]),
        ]),
      ]),
    ]);
  }

  function peaksBlock() {
    var p = state.profile;
    if (!p || !p.played || !state.peaks || !state.peaks.length) return null;
    return h('div', { class: 'kk-sec' }, [
      h('span', { class: 'kk-lbl', text: 'ТВОИ ВЕРШИНЫ' }),
      h('div', { class: 'kk-peaks' }, state.peaks.map(function (pk) {
        var t = S.peakTile(pk, p.crowns);
        return h('button', { type: 'button', class: 'kk-peak' + (t.gold ? ' is-gold' : ''), onclick: function () { K.go('table', { club: pk.club, period: pk.period }); } }, [
          h('span', { class: 'kk-peak__n', text: t.rank }),
          h('span', { class: 'kk-peak__s', text: t.note }),
          h('span', { class: 'kk-peak__l', text: t.name }),
          h('span', { class: 'kk-peak__w', text: t.slice }),
        ]);
      })),
    ]);
  }

  /**
   * «Стопка наклеек» в шапке игры: до трёх лиц лиг веером, как наклейки на клюшке, и жёлтая плашка лучшего места.
   * Тап — прыжок к «Лигам» внизу, список подпрыгивает; лига одна — сразу в неё. Лиг нет — пустое место под наклейку («своя лига»). Пока грузится — ничего.
   */
  var STICKER_TILT = [-8, 5, -3];
  function leagueStack() {
    var list = state.leagues;
    if (!list) return null;
    // Лиг нет — пустое место под наклейку: пунктир, жёлтый «+», подпись. Тап — новая лига.
    if (!list.length) {
      return h('button', { type: 'button', class: 'kk-stack kk-stack--new', 'aria-label': 'Создать свою лигу', onclick: function () { K.go('leagueNew', {}); } }, [
        h('span', { class: 'kk-slot', 'aria-hidden': 'true' }, [h('span', { class: 'kk-slot__plus', text: '+' })]),
        h('span', { class: 'kk-slot__t', 'aria-hidden': 'true', text: 'своя лига' }),
      ]);
    }
    var only = list.length === 1 ? list[0] : null;
    var live = list.filter(function (l) { return l.active; });
    var ranks = (live.length ? live : list).map(function (l) { return l.my_rank; }).filter(Boolean);
    var best = ranks.length ? Math.min.apply(null, ranks) : null;
    var face = K.leagueFace || function () { return null; };
    return h('button', {
      type: 'button',
      class: 'kk-stack',
      'aria-label': (only ? 'Лига «' + (only.name || '') + '»' : 'Мои лиги: ' + list.length) + (best ? ', лучшее место ' + best : ''),
      // Одна лига — сразу в неё; несколько — прыжок к списку.
      onclick: only ? function () { K.go('league', { id: only.id }); } : jumpToLeagues,
    }, [
      h('span', { class: 'kk-stack__fan', 'aria-hidden': 'true' }, list.slice(0, 3).map(function (l, i) {
        var f = face(l);
        return h('span', { class: 'kk-sticker', style: '--kk-tilt:' + STICKER_TILT[i] + 'deg;z-index:' + (3 - i) }, [
          f ? h('img', { class: 'kk-stk__img', src: f.thumb, alt: '', decoding: 'async', onerror: function (e) { e.target.remove(); } })
            : h('span', { class: 'kk-stk__t', text: String(l.name || '?').trim().charAt(0).toUpperCase() }),
        ]);
      })),
      // Первое место — золотом, без короны: с ней бейдж выходил шире обложки.
      best ? h('span', { class: 'kk-stack__rank' + (best === 1 ? ' is-gold' : ''), 'aria-hidden': 'true' }, [String(best)]) : null,
    ]);
  }

  function jumpToLeagues() {
    var sec = document.getElementById('kk-leagues');
    if (!sec) return;
    K.haptic && K.haptic('light');
    var reduce = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    sec.scrollIntoView({ behavior: reduce ? 'auto' : 'smooth', block: 'start' });
    sec.classList.remove('is-bump');
    void sec.offsetWidth; // перезапуск анимации при повторном тапе
    sec.classList.add('is-bump');
  }

  function leaguesSection() {
    var list = state.leagues;
    return h('div', { class: 'kk-sec kk-leagues', id: 'kk-leagues' }, [
      h('div', { class: 'kk-sec__head' }, [
        h('span', { class: 'kk-lbl', text: 'ЛИГИ' }),
        h('button', { type: 'button', class: 'kk-linkbtn', onclick: function () { K.go('leagueNew', {}); } }, ['+ Создать']),
      ]),
      !list ? h('div', { class: 'kk-skel kk-skel--line' })
        : list.length ? h('div', { class: 'kk-rows' }, list.map(function (l) {
            return h('button', { type: 'button', class: 'kk-lg' + (l.active ? '' : ' is-ended'), onclick: function () { K.go('league', { id: l.id }); } }, [
              K.leagueThumb ? K.leagueThumb(l) : null,
              h('span', { class: 'kk-col kk-grow' }, [h('b', { text: l.name }), h('span', { class: 'kk-sub', text: S.leagueSub(l) + (l.active ? '' : ' · закончилась') })]),
              h('span', { class: 'kk-lg__r' + (l.my_rank === 1 ? ' is-gold' : '') }, [l.my_rank === 1 ? K.crownIcon(15) : null, l.my_rank ? String(l.my_rank) : '—']),
            ]);
          }))
          : h('span', { class: 'kk-sub', text: 'Лига — своя таблица с друзьями. Очки за матчи идут и в общую таблицу.' }),
    ]);
  }

  K.register('hub', {
    enter: function () {
      // Главная карточка ждёт только матчи и профиль (клуб игрока нужен для его матчей); вершины и лиги дорисовываются сами,
      // и медленный второстепенный запрос её не задерживает.
      var matches = state.matchesFresh
        ? Promise.resolve()
        : K.loadMatches().then(function () { state.matchesFailed = false; }, function () { state.matchesFailed = true; });
      state.matchesFresh = false;
      Promise.all([K.loadProfile(), matches])
        .then(K.loadClubMatches)
        .then(function () { state.hubReady = true; K.render(); }, function (e) { state.hubReady = true; K.fail(e); });
      K.loadPeaks().then(K.render, function () {});
      K.loadLeagues(true).then(K.render, function () {});
    },
    render: function () {
      return [
        h('main', { class: 'kk-main' }, [
          h('div', { class: 'kk-top' }, [
            brand(),
            leagueStack(),
            h('button', { type: 'button', class: 'kk-btn kk-btn--alt kk-btn--sm', onclick: function () { K.go('table', {}); }, text: 'Таблица' }),
          ]),
          fanCard(),
          K.hubCards.hero(),
          K.hubCards.pending(),
          K.hubCards.day(),
          state.hubReady && K.matchRows ? K.matchRows.link() : null,
          peaksBlock(),
          leaguesSection(),
          K.hubCards.pointsLink(),
          remindRow(),
          state.kkHidden ? h('button', { type: 'button', class: 'kk-btn kk-btn--alt', onclick: showOnMatches, text: 'Вернуть строку игры на главную' }) : null,
        ]),
      ];
    },
    sheet: function (s) {
      return s.kind === 'points' ? K.hubCards.pointsSheet() : null;
    },
  });

  // ---------- Таблица ----------

  function tableKey(a) {
    return (a.club || '') + '|' + (a.period || S.monthKey(nowIso()));
  }

  function loadTable(a) {
    var key = tableKey(a);
    var url = '/client/hockey/standings?period=' + encodeURIComponent(a.period || S.monthKey(nowIso())) + (a.club ? '&club=' + encodeURIComponent(a.club) : '');
    return K.api('GET', url).then(function (d) {
      state.tables[key] = d;
      if (d && d.period && d.period.kind === 'season') state.seasonTitle = d.period.title;
    });
  }

  function chipTeam(a) {
    var club = a.club && (state.clubs || []).filter(function (c) { return c.name === a.club; })[0];
    return h('button', { type: 'button', class: 'kk-chip', 'aria-haspopup': 'dialog', style: club ? 'background:' + club.color + ';color:#fff' : '', onclick: function () { state.sheet = { kind: 'team' }; K.render(); } }, [
      club ? K.logoDisc(club, 28) : K.worldDisc(28),
      h('span', { class: 'kk-chip__t', text: a.club ? S.clubName(a.club) : 'Все матчи' }),
      icon(I.down, 16),
    ]);
  }

  /**
   * Строка общей таблицы. Тап по строке открывает стенд игрока (TASK-430); у строки без pid (лиги, старый ответ) строка
   * просто текст. Экипировка от капитанов лиг (TASK-432): у того, на ком она есть, — аватар с вещью (владелец 2026-11-19:
   * значок у имени не читался). Под именем у всех одно и то же — ходы и «в точку»: название вещи и «от капитана» обрезались
   * в узкой строке (владелец 2026-11-20), они остаются на стенде и для экранного диктора.
   */
  function rowEl(r) {
    var open = r.pid ? function () { if (r.is_me) K.go('stand', {}); else K.go('player', { pid: r.pid }); } : null;
    var kit = r.outfit && K.Kit.outfit(r.outfit.item) ? r.outfit : null;
    return h(open ? 'button' : 'div', open ? { type: 'button', class: 'kk-r kk-r--btn' + (r.is_me ? ' is-me' : ''), onclick: open } : { class: 'kk-r' + (r.is_me ? ' is-me' : '') }, [
      h('span', { class: 'kk-r__n' + (r.rank === 1 ? ' is-gold' : ''), text: String(r.rank) }),
      h('span', { class: 'kk-r__w' + (kit ? ' kk-r__w--kit' : ' kk-col') }, (function () {
        var col = [
          h('span', { class: 'kk-r__name' }, [h('span', { class: 'kk-r__nm', text: r.display_name }), r.is_me ? h('span', { class: 'kk-me', text: 'ты' }) : null, K.crownTag(r.crowns)]),
          h('span', { class: 'kk-sub', text: S.rowSub(r) }),
          kit ? h('span', { class: 'kk-vh', text: K.Kit.outsideNote(kit) }) : null,
        ];
        if (!kit) return col;
        return [K.kitAva(r.display_name, 36, { head: kit, cls: r.is_me ? '' : 'kk-ava--soft', wrap: 'kk-kit--room' }), h('span', { class: 'kk-col kk-r__wt' }, col)];
      })()),
      h('span', { class: 'kk-r__pt', text: S.spaced(r.points) }),
    ]);
  }

  /**
   * Кнопка «Таблица» приходит без среза (auto): срез выбираем, когда известны вершины. Первый кадр рисуется до enter:
   * без умолчаний закешированная таблица падала на period === undefined.
   */
  function settle(a) {
    if (a.auto === undefined) a.auto = !('club' in a) && !('period' in a);
    if (a.auto && state.peaks) {
      var s = S.tableStartArgs(state.tableChoice, state.tableStart, nowIso());
      a.club = s.club;
      a.period = s.period;
      a.auto = false;
    }
    if (a.auto) return;
    a.club = a.club || null;
    a.period = a.period || S.monthKey(nowIso());
  }

  K.register('table', {
    enter: function (a) {
      settle(a);
      a.failed = false;
      var table = a.auto ? K.loadPeaks().then(function () { settle(a); return loadTable(a); }) : loadTable(a);
      Promise.all([table, K.loadClubs().catch(function () {}), K.loadPeaks(), K.loadProfile()]).then(K.render, function (e) { a.failed = true; K.render(); K.fail(e); });
    },
    render: function (a) {
      settle(a);
      if (a.auto) return [h('main', { class: 'kk-main' }, [K.topbar('Таблица', ' '), K.loading()])];
      var view = state.tables[tableKey(a)];
      var seasonTitle = state.seasonTitle || S.seasonTitleFor(nowIso());
      var peaks = (state.peaks || []).map(function (p) {
        var sel = (p.club || null) === (a.club || null) && p.period === a.period;
        return h('button', { type: 'button', class: 'kk-sc' + (sel ? ' is-on' : ''), 'aria-pressed': sel ? 'true' : 'false', onclick: function () { a.club = p.club; a.period = p.period; load(a); }, text: S.peakChip(p) });
      });
      var main = h('main', { class: 'kk-main' }, [
        K.topbar('Таблица', view ? S.tableCaption(view, a.club) : ' '),
        h('div', { class: 'kk-two kk-two--flex' }, [
          chipTeam(a),
          h('button', { type: 'button', class: 'kk-chip kk-chip--alt', 'aria-haspopup': 'dialog', onclick: function () { state.sheet = { kind: 'period' }; K.render(); } }, [S.periodLabel(a.period, seasonTitle), icon(I.down, 16)]),
        ]),
        S.isGeneralTable(a, nowIso()) ? null : h('button', { type: 'button', class: 'kk-btn kk-btn--alt kk-btn--sm', onclick: function () { a.club = null; a.period = S.monthKey(nowIso()); load(a); }, text: 'Общая таблица' }),
        peaks.length ? h('div', { class: 'kk-scs' }, [h('span', { class: 'kk-sub kk-nowrap', text: 'Твои вершины:' })].concat(peaks)) : null,
        state.profile ? K.standStrip('Мои награды') : null,
      ]);
      if (!view) {
        main.appendChild(a.failed ? K.retryCard(function () { a.failed = false; K.render(); load(a); }) : K.loading());
        return [main];
      }
      var few = S.fewPlayers(view, a.club, a.period);
      if (!few) {
        main.appendChild(h('div', { class: 'kk-crownbar' + (S.tableCrownMuted(view, a.period) ? ' kk-crownbar--muted' : '') }, [K.crownIcon(18), h('span', { text: S.tableCrownLine(view, a.club, a.period, view.period && view.period.kind === 'season' ? view.period.title : seasonTitle) })]));
      }
      /* TASK-437: «Сделать ход» ведёт прямо на матч выбранного клуба и периода. */
      var match = view.me ? null : S.tableMatch(state.matches, a.club, a.period, nowIso());
      var moveCta = !!match;
      if (few) {
        main.appendChild(h('section', { class: 'kk-card kk-note' }, [
          h('span', { class: 'kk-lbl', text: 'МАЛО ИГРОКОВ' }),
          h('b', { class: 'kk-hd', text: few.head }),
          h('span', { class: 'kk-tx', text: few.body }),
          h('button', { type: 'button', class: 'kk-btn ' + (moveCta ? 'kk-btn--alt' : 'kk-btn--gold'), onclick: function () { K.go('leagueNew', { club: a.club }); }, text: few.invite }),
        ]));
      }
      var rows = S.tableRows(view, a.full).map(function (x) {
        return x.type === 'gap' ? h('div', { class: 'kk-gap', 'aria-hidden': 'true', text: '···' }) : rowEl(x.r);
      });
      if (rows.length) main.appendChild(h('div', { class: 'kk-tbl' + K.stagger(a, 'tbl:' + tableKey(a)) }, rows));
      var more = S.tableMore(view, a.full);
      if (more) main.appendChild(h('button', { type: 'button', class: 'kk-ml-more', onclick: function () { a.full = true; K.render(); }, text: more }));
      if (!view.me) {
        main.appendChild(h('span', { class: 'kk-tx', text: S.noMeLine(a.club, a.period, nowIso(), !!match) }));
        if (moveCta) main.appendChild(h('button', { type: 'button', class: 'kk-btn kk-btn--gold', onclick: function () { K.go('match', { id: match.id }); }, text: 'Сделать ход' }));
      }
      return [main];
    },
    sheet: function (s, a) {
      if (s.kind === 'team') {
        var clubs = state.clubs || [];
        var cells = [{ name: null, short: 'Все матчи', all: true }].concat(clubs);
        return K.sheet('Чьи матчи считать', 'Только матчи выбранного клуба — дома и в гостях', [
          h('div', { class: 'kk-grid4' }, cells.map(function (c) {
            var sel = (c.name || null) === (a.club || null);
            return h('button', { type: 'button', class: 'kk-tm' + (sel ? ' is-on' : ''), 'aria-pressed': sel ? 'true' : 'false', onclick: function () { a.club = c.name; state.sheet = null; load(a); } }, [
              c.all ? K.worldDisc(36) : K.logoDisc(c, 36),
              h('span', { text: c.all ? 'Все' : S.clubShort(c.name) }),
            ]);
          })),
        ]);
      }
      if (s.kind === 'period') {
        var crowns = (state.profile && state.profile.crowns) || [];
        var choices = S.periodChoices(state.seasonTitle || S.seasonTitleFor(nowIso()), nowIso(), crowns);
        return K.sheet('Период', null, choices.map(function (p) {
          var sel = p.key === a.period;
          return h('button', { type: 'button', class: 'kk-pr' + (sel ? ' is-on' : ''), 'aria-pressed': sel ? 'true' : 'false', onclick: function () { a.period = p.key; state.sheet = null; load(a); } }, [
            h('span', { text: p.label }),
            h('span', { class: 'kk-pr__n' }, [p.note, p.crown ? K.crownIcon(15, 'у тебя корона') : null]),
          ]);
        }));
      }
      return null;
    },
  });

  /** Сменили фильтр: показываем то, что есть, и догружаем таблицу. */
  function load(a) {
    state.tableChoice = { club: a.club, period: a.period };
    K.render();
    if (!state.tables[tableKey(a)]) loadTable(a).then(K.render, function (e) { a.failed = true; K.render(); K.fail(e); });
  }

  // ---------- Карточка болельщика ----------

  K.register('profile', {
    enter: function () {
      state.profileFailed = false;
      Promise.all([K.loadProfile(true), K.loadPeaks(), K.loadLeagues().catch(function () {}), K.loadClubs().catch(function () {})]).then(function () { state.profileFailed = !state.profile; K.render(); }, function (e) { state.profileFailed = true; K.render(); K.fail(e); });
    },
    render: function () {
      var p = state.profile;
      if (!p) return [h('main', { class: 'kk-main' }, [K.topbar('Болельщик', null), state.profileFailed ? K.retryCard(function () { K.replace('profile', {}); }) : K.loading()])];
      var club = p.club;
      var best = (state.peaks || [])[0];
      var main = h('main', { class: 'kk-main' }, [K.topbar('Болельщик', 'сезон ' + p.season)]);
      main.appendChild(h('section', { class: 'kk-card kk-card--fan kk-card--big', style: club ? 'background:' + club.color : '' }, [
        K.sticker('КТО КОГО? · ' + p.season),
        h('div', { class: 'kk-fan' }, [
          club ? K.logoDisc(club, 60) : K.worldDisc(60),
          h('span', { class: 'kk-col' }, [h('span', { class: 'kk-lbl kk-lbl--on', text: club ? 'БОЛЕЮ ЗА ' + name(club).toUpperCase() : 'КТО КОГО?' }), h('span', { class: 'kk-fan__name', text: p.display_name || 'Ты' })]),
        ]),
        h('div', { class: 'kk-stats' }, [
          stat(String(p.played), M.plural(p.played, 'ход', 'хода', 'ходов')),
          stat(String(p.exact), 'в точку'),
          stat(String(p.streak), 'угадано подряд', 'рекорд — ' + p.best_streak),
        ]),
        best ? h('span', { class: 'kk-fan__line', text: 'Лучшее место: ' + S.sliceLabel(best.club, best.period_title) + ' — ' + best.rank + NBSP + 'из' + NBSP + S.spaced(best.players) }) : null,
      ]));
      main.appendChild(K.standStrip('Короны и награды'));
      var lines = S.seasonTitleLine(p, p.season);
      var earned = (p.titles || []).map(function (t) {
        return h('div', { class: 'kk-cr' }, [icon(I.check, 18), h('span', { class: 'kk-grow', text: 'Знаток ' + (t.club ? S.clubGen(t.club) : 'сезона') + ' ' + t.season })]);
      });
      if (lines.length || earned.length) {
        main.appendChild(h('div', { class: 'kk-sec' }, [
          h('span', { class: 'kk-lbl', text: 'ЗВАНИЯ СЕЗОНА · ПОСЛЕ ПОСЛЕДНЕГО МАТЧА' }),
          h('div', { class: 'kk-rows' }, earned.concat(lines.map(function (l) {
            return h('div', { class: 'kk-cr' }, [h('span', { class: 'kk-cr__n', text: String(l.rank) }), h('span', { class: 'kk-grow', text: l.label }), h('span', { class: 'kk-mute', text: l.note })]);
          }))),
        ]));
      }
      if ((p.duels || []).length) {
        main.appendChild(h('div', { class: 'kk-sec' }, [
          h('span', { class: 'kk-lbl', text: 'ДУЭЛИ ЗА СЕЗОН' }),
          h('span', { class: 'kk-sub', text: S.DUEL_HINT }),
          h('div', { class: 'kk-duels' }, p.duels.map(function (d) { return h('span', { class: 'kk-cr kk-cr--c' }, [d.display_name, h('b', { text: d.won + ':' + d.lost })]); })),
        ]));
      }
      if (K.matchRows) main.appendChild(K.matchRows.link());
      var league = (state.leagues || []).filter(function (l) { return l.active; })[0];
      main.appendChild(h('div', { class: 'kk-two' }, [
        h('button', { type: 'button', class: 'kk-btn kk-btn--gold', onclick: function () { if (league) K.shareCard({ card: 'league', league_id: league.id }, league.invite_url, S.inviteText(league.name, league)); else K.go('leagueNew', {}); }, text: league ? 'Позвать в лигу' : 'Создать лигу' }),
        h('button', { type: 'button', class: 'kk-btn kk-btn--alt', onclick: function () { K.go('table', {}); }, text: 'Таблица' }),
      ]));
      return [main];
    },
  });

  function stat(v, l, extra) {
    return h('span', { class: 'kk-stat' }, [h('span', { class: 'kk-stat__v', text: v }), h('span', { class: 'kk-stat__l', text: l }), extra ? h('span', { class: 'kk-stat__l kk-stat__l--sub', text: extra }) : null]);
  }
})();
