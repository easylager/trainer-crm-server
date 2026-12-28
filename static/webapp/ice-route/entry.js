(function (root) {
  'use strict';
  if (root.IceRouteEntry) return;
  const doc = root.document;
  const ru = root.RuText;
  if (!ru) return;
  const me = doc.currentScript;
  const version = me && /[?&]v=(\d+)/.exec(me.getAttribute('src') || me.getAttribute('data-file') || '');
  const stamp = version ? '?v=' + version[1] : '';
  const asset = file => '/static/webapp/ice-route/' + file + stamp;
  for (const name of ['minsk', 'map', 'belarus']) {
    doc.documentElement.style.setProperty('--ir-' + name, 'url("' + asset(name + '.svg') + '")');
  }

  const visits = n => ru.countRu(n, 'визит', 'визита', 'визитов');
  const timeFmt = new Intl.DateTimeFormat('ru-RU', { timeZone: 'Europe/Minsk', hour: '2-digit', minute: '2-digit' });
  const M = {
    visits,
    awards: n => ru.countRu(n, 'награда', 'награды', 'наград'),
    hockeyCount: profile => profile.crowns.length + profile.titles.length,
    next: rink => {
      const reward = rink.rewards.find(b => b.threshold > rink.visits);
      return reward ? 'Ещё ' + visits(reward.threshold - rink.visits) + ' до награды' : 'Все награды собраны';
    },
    time: iso => timeFmt.format(new Date(iso)),
  };

  const esc = value => String(value ?? '').replace(/[&<>"']/g, c =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]);
  const action = (key, label, style = '', attrs = '') =>
    `<button type="button" class="ir-btn ${style}" data-ir="${key}" ${attrs}>${label}</button>`;
  const note = text => `<span class="ir-note">${text}</span>`;
  const picture = (reward, lazy = false) =>
    `<img src="${esc(asset(reward.file))}" alt="" ${lazy ? 'loading="lazy"' : ''} decoding="async">`;
  const chevron = '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="m9 5 7 7-7 7"/></svg>';
  const crownIcon = (size = 14) =>
    `<svg class="ir-crown" width="${size}" height="${size}" viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M3 18 1.5 6.5l5.5 4L12 3l5 7.5 5.5-4L21 18z"/><rect x="3" y="19.5" width="18" height="2" rx="1" fill="currentColor"/></svg>`;
  const pill = (n, crown = false) => `<span class="ir-pill">${crown ? crownIcon(12) : ''}${n}</span>`;
  function medals(summary, profile, clubs) {
    const items = [];
    for (const b of (summary && summary.preview) || []) {
      items.push(`<span class="ir-medal"><img src="${esc(asset(b.file))}" alt="" decoding="async">${pill(b.visits)}</span>`);
    }
    const byClub = new Map();
    for (const c of (profile && profile.crowns) || []) {
      if (!c.club || c.league_id || String(c.kind || '').startsWith('league_')) continue;
      byClub.set(c.club, (byClub.get(c.club) || 0) + 1);
    }
    for (const [club, n] of [...byClub].sort((a, b) => b[1] - a[1])) {
      items.push(`<span class="ir-medal">${clubDisc(clubInfo(clubs, club), 48)}${pill(n, true)}</span>`);
    }
    const plain = ((profile && profile.crowns) || []).filter(c => !c.club || c.league_id || String(c.kind || '').startsWith('league_')).length
      + ((profile && profile.titles) || []).length;
    if (plain) items.push(`<span class="ir-medal"><span class="ir-disc ir-disc--crown">${crownIcon(26)}</span>${pill(plain, true)}</span>`);
    if (!items.length) {
      return ['00', '01', '03'].map(id =>
        `<span class="ir-medal is-dim"><img src="${esc(asset('badges/' + id + '/01.svg'))}" alt="" decoding="async"></span>`).join('') +
        `<span class="ir-medal is-dim"><span class="ir-disc ir-disc--crown">${crownIcon(26)}</span></span>`;
    }
    const shown = items.slice(0, 6);
    return shown.join('') + (items.length > shown.length ? `<span class="ir-more">+${items.length - shown.length}</span>` : '');
  }

  function clubInfo(clubs, name) {
    return (clubs || []).find(c => c.name === name) || { name };
  }

  function clubDisc(club, size) {
    const px = `width:${size}px;height:${size}px`;
    if (club.logo) {
      const inner = Math.round(size * 0.72);
      return `<span class="ir-disc" style="${px}"><img src="${esc(club.logo)}" alt="" loading="lazy" style="width:${inner}px;height:${inner}px"></span>`;
    }
    const letters = club.short || String(club.name || '').slice(0, 2);
    return `<span class="ir-disc ir-disc--txt" style="${px};font-size:${Math.round(size * 0.34)}px" aria-hidden="true">${esc(letters)}</span>`;
  }

  function entries(summary, profile, clubs) {
    const progress = summary
      ? (summary.visits ? `${summary.rinks_unlocked} из ${summary.rinks_total} катков · ${M.visits(summary.visits)}`
        : 'Отметься на катке и получи первый значок')
      : 'Отмечайся на катках и собирай значки';
    const earned = summary || profile ? ((summary && summary.badges_unlocked) || 0) + (profile ? M.hockeyCount(profile) : 0) : null;
    const total = earned == null ? '' : earned ? M.awards(earned) : 'Пока пусто';
    const hint = earned === 0
      ? '<span class="ir-awards-card__hint">Значки дают за визиты на катки, а короны можно выиграть в «Кто кого».</span>'
      : '';
    return `<div class="ir-me" data-block="route">
      <button class="ir-route-card ga-press" type="button" data-act="route">
        <span class="ir-route-card__art" aria-hidden="true"></span>
        <span class="ir-route-card__text"><strong>Ледовый маршрут</strong><span>${progress}</span></span>
        ${chevron}
      </button>
      <button class="ir-awards-card ga-press" type="button" data-act="awards">
        <span class="ir-awards-card__top"><strong>Ачивки</strong><span class="ir-awards-card__n">${total}${chevron}</span></span>
        <span class="ir-awards-card__row">${medals(summary, profile, clubs)}</span>${hint}
      </button>
    </div>`;
  }

  function rinkRow(r, catalog = false, showCity = true) {
    const state = !r.arena_id ? 'Сейчас недоступен'
      : !r.center ? 'Пока нельзя отметиться'
      : r.pending_training ? 'Тренировка идёт, подтверди с ' + M.time(r.pending_training.confirm_from)
      : r.visits ? M.visits(r.visits) + ' · ' + M.next(r) : '';
    const title = catalog ? 'Ледовый маршрут' : esc(r.name);
    const place = showCity ? esc(r.city) : esc(r.address);
    const sub = catalog
      ? (state || 'Отметься здесь и получи значок')
      : showCity ? [place, state].filter(Boolean).join(' · ') : (state || place);
    const ready = catalog && (r.sessions || []).some(s => s.active_now && !s.counted);
    const mark = catalog && r.center && r.arena_id && (ready || r.pending_training)
      ? '<span class="ir-mark">' + (r.pending_training ? 'К тренировке' : 'Отметить визит') + '</span>' : '';
    return action('rink:' + r.rink_id, `${picture(r.badges[r.badges.length - 1] || r.rewards[0], !catalog)}
      <span><strong>${title}</strong>${note(sub)}${mark}</span>${chevron}`,
      'ir-row' + (catalog ? ' ir-catalog' : r.visits ? '' : ' is-new'));
  }

  const tg = () => root.Telegram?.WebApp;
  const credential = () => root.MiniAppRuntime?.getCredential() || tg()?.initData ||
    new URLSearchParams(location.search).get('init_data') || '';

  async function get(path) {
    const response = await fetch('/api/webapp/client/' + path, { cache: 'no-store', headers: { 'X-Telegram-Init-Data': credential() } });
    if (!response.ok) throw new Error(response.status);
    return response.json();
  }

  const state = { summary: undefined, profile: undefined, clubs: undefined, meChanged: null, arenaId: undefined, arenaRink: undefined };
  let entryVersion = 0, summaryVersion = 0;
  // Ссылка из напоминания бота: /webapp/client-me?ice_route=<rink_id> сразу открывает чекин катка.
  let linked = false;
  function openLinked() {
    if (linked) return;
    const m = /[?&]ice_route=(\d+)(?:&|$)/.exec(location.search || '');
    if (!m) { linked = true; return; }
    if (!credential()) return;
    linked = true;
    const url = new URL(location.href);
    url.searchParams.delete('ice_route');
    root.history?.replaceState(root.history.state, '', url.href);
    open('checkin', Number(m[1]));
  }

  function refreshMe(onChange) {
    state.meChanged = onChange;
    openLinked();
    const version = ++entryVersion;
    const request = ++summaryVersion;
    get('ice-route/summary').then(data => {
      if (request !== summaryVersion) return;
      state.summary = data;
      onChange();
    }).catch(() => {});
    get('hockey/profile').then(data => {
      if (version !== entryVersion) return;
      state.profile = data;
      onChange();
    }).catch(() => {});
    if (!state.clubs) {
      get('hockey/clubs').then(data => {
        state.clubs = data.items || [];
        if (version === entryVersion) onChange();
        else state.onClubs?.();
      }).catch(() => {});
    }
  }

  function setSummary(summary) {
    ++summaryVersion;
    state.summary = summary;
    state.meChanged();
  }

  let arenaPending;
  function renderArena() {
    const el = doc.getElementById('ir-arena');
    const r = state.arenaRink;
    if (!el || !r || r.arena_id !== state.arenaId) return;
    el.innerHTML = rinkRow(r, true);
    el.onclick = () => open('rink', state.arenaRink.rink_id);
  }

  function mountArena(id) {
    if (!credential()) return;
    if (state.arenaId === id && (arenaPending || state.arenaRink !== undefined)) return renderArena();
    state.arenaId = id;
    state.arenaRink = undefined;
    arenaPending = true;
    get('ice-route?arena_id=' + encodeURIComponent(id)).then(data => {
      if (id !== state.arenaId) return;
      state.arenaRink = data.rinks[0] || null;
      renderArena();
    }).catch(() => {}).finally(() => {
      if (id === state.arenaId) arenaPending = false;
    });
  }

  const BUNDLE = [
    ['catalog-geo-model.js', 'CatalogGeoModel'], ['kto-kogo-model.js', 'KtoKogoModel'],
    ['ice-route/model.js', 'IceRouteModel'], ['ice-route/share.js', 'IceRouteShare'],
    ['ice-route/views.js', 'IceRouteViews'], ['ice-route/main.js', 'IceRouteScreen'],
  ];
  function attach(tag, props) {
    return new Promise((resolve, reject) => {
      const el = Object.assign(doc.createElement(tag), props);
      el.onload = resolve;
      el.onerror = () => { el.remove(); reject(new Error('load')); };
      doc.head.appendChild(el);
    });
  }

  let loading, styled;
  function load() {
    if (loading) return loading;
    const css = styled ? null : attach('link', { rel: 'stylesheet', href: asset('style.css') }).then(() => { styled = true; });
    const scripts = BUNDLE.filter(([, name]) => !root[name]).map(([file, name]) =>
      attach('script', { src: '/static/webapp/' + file + stamp, async: false }).then(() => {
        if (!root[name]) throw new Error('load');
      }));
    loading = Promise.allSettled([css, ...scripts]).then(results => {
      if (results.some(r => r.status === 'rejected')) {
        loading = null;
        throw new Error('load');
      }
      return root.IceRouteScreen;
    });
    return loading;
  }

  let opening = false;
  function open(screen, id, city) {
    if (opening) return;
    opening = true;
    const from = location.href;
    load().then(route => {
      opening = false;
      if (location.href === from) route.open(screen, id, city);
    }, () => {
      opening = false;
      const app = tg();
      if (app?.initData && app.showAlert) app.showAlert('Не получилось открыть. Проверь интернет и попробуй ещё раз.');
    });
  }

  root.addEventListener('pageshow', event => {
    if (event.persisted && state.arenaId && !root.IceRouteScreen?.isOpen()) {
      state.arenaRink = undefined;
      mountArena(state.arenaId);
    }
  });

  root.IceRouteEntry = {
    asset, credential, state, setSummary, renderArena, refreshMe, mountArena,
    esc, action, note, picture, chevron, crownIcon, pill, clubDisc, entries, rinkRow,
  };
  root.IceRoute = { entries: () => entries(state.summary, state.profile, state.clubs), refreshMe, mountArena, open };
})(window);
