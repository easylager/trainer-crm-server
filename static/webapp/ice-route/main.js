/* Один экран поверх «Я» и карточки арены. В памяти только последний ответ API. */
(function (root) {
  'use strict';
  const M = root.IceRouteModel;
  const V = root.IceRouteViews;
  const share = root.IceRouteShare;
  if (!M || !V || !share) return;
  const tg = () => root.Telegram?.WebApp;
  const credential = () => root.MiniAppRuntime?.getCredential() || tg()?.initData ||
    new URLSearchParams(location.search).get('init_data') || '';

  async function api(path, body) {
    const headers = { 'X-Telegram-Init-Data': credential() };
    const options = { cache: 'no-store', headers };
    if (body) {
      headers['Content-Type'] = 'application/json';
      options.method = 'POST';
      options.body = JSON.stringify(body);
    }
    let response;
    try {
      response = await fetch('/api/webapp/client/' + path, options);
    } catch {
      throw new Error('network');
    }
    if (response.status === 401 || response.status === 403) throw new Error('auth');
    if (response.status === 429) throw new Error('rate_limited');
    let result;
    try {
      result = await response.json();
    } catch {
      throw new Error('server');
    }
    if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : response.status === 422 ? 'invalid' : 'server');
    return result;
  }

  let summary, profile, clubs, meChanged, entryVersion = 0, summaryVersion = 0;
  function refreshMe(onChange) {
    meChanged = onChange;
    const version = ++entryVersion;
    const request = ++summaryVersion;
    api('ice-route/summary').then(data => {
      if (request !== summaryVersion) return;
      summary = data;
      onChange();
    }).catch(() => {});
    api('hockey/profile').then(data => {
      if (version !== entryVersion) return;
      profile = data;
      onChange();
    }).catch(() => {});
    if (!clubs) {
      api('hockey/clubs').then(data => {
        clubs = data.items || [];
        if (version === entryVersion) onChange();
        else if (current()?.screen === 'awards') paint(dialog.scrollTop);
      }).catch(() => {});
    }
  }

  let arenaId, arenaRink, arenaPending;
  function renderArena() {
    const el = document.getElementById('ir-arena');
    if (!el || !arenaRink || arenaRink.arena_id !== arenaId) return;
    el.innerHTML = V.rinkRow(arenaRink, true);
    el.onclick = () => open('rink', arenaRink.rink_id);
  }

  function mountArena(id) {
    if (!credential()) return;
    if (arenaId === id && (arenaPending || arenaRink !== undefined)) return renderArena();
    arenaId = id;
    arenaRink = undefined;
    arenaPending = true;
    api('ice-route?arena_id=' + encodeURIComponent(id)).then(data => {
      if (id !== arenaId) return;
      arenaRink = data.rinks[0] || null;
      renderArena();
    }).catch(() => {}).finally(() => {
      if (id === arenaId) arenaPending = false;
    });
  }

  const titles = {
    route: 'Ледовый маршрут', awards: 'Ачивки', rink: 'Каток', group: 'Катки рядом',
    badge: 'Награда', invite: 'Приглашение', export: 'Поделиться',
  };
  let dialog, stack, rinks, offset, loadId = 0, timer, busy = false;
  let renderJob, fileUrl, file;
  const current = () => stack?.[stack.length - 1];
  const now = () => Date.now() + offset;
  const find = id => rinks?.find(r => r.rink_id === id);
  const rewardFor = (r, page) => r.rewards.find(b => b.threshold === page.threshold);

  let homeCity = 'Минск';
  const cityKey = city => String(city || '').trim().toLowerCase().replace(/ё/g, 'е');

  function open(screen, id, city) {
    if (dialog) return;
    if (city) homeCity = city;
    stack = [{ screen, id, tab: 'album', city: homeCity }];
    rinks = null;
    dialog = document.createElement('dialog');
    dialog.className = 'ir';
    dialog.setAttribute('aria-labelledby', 'ir-title');
    document.body.appendChild(dialog);
    dialog.addEventListener('click', click);
    dialog.addEventListener('cancel', event => { event.preventDefault(); back(); });
    dialog.addEventListener('change', event => {
      if (event.target.id !== 'ir-city') return;
      current().city = event.target.value;
      paint();
    });
    dialog.addEventListener('input', event => {
      if (event.target.id !== 'ir-date') return;
      setInvite(event.target.value);
    });
    if (typeof dialog.showModal === 'function') dialog.showModal();
    else {
      dialog.setAttribute('open', '');
      dialog.setAttribute('role', 'dialog');
      dialog.setAttribute('aria-modal', 'true');
      dialog.classList.add('ir-fallback');
      dialog.addEventListener('keydown', event => {
        if (event.key === 'Escape') { event.preventDefault(); back(); }
      });
    }
    document.documentElement.classList.add('ir-active');
    root.MiniAppBack?.set(back);
    reload();
  }

  function clean() {
    clearTimeout(timer);
    renderJob?.abort();
    if (fileUrl) URL.revokeObjectURL(fileUrl);
    file = fileUrl = null;
  }

  function close() {
    clean();
    ++loadId;
    if (typeof dialog.close === 'function') dialog.close();
    dialog.remove();
    dialog = stack = rinks = null;
    document.documentElement.classList.remove('ir-active');
    const btn = document.getElementById('btnBack');
    if (arenaId && btn) root.MiniAppBack?.set(() => btn.click());
    else root.MiniAppBack?.clear();
  }

  function back() {
    if (stack.length === 1) return close();
    stack.pop();
    paint(current().scroll);
  }

  function push(screen, params = {}) {
    current().scroll = dialog.scrollTop;
    stack.push({ screen, tab: 'album', city: homeCity, ...params });
    paint();
  }

  function updateEntries() {
    if (meChanged) {
      ++summaryVersion;
      const stats = M.stats(rinks);
      const preview = rinks.filter(r => r.badges.length)
        .sort((a, b) => Date.parse(b.badges[b.badges.length - 1].awarded_at) - Date.parse(a.badges[a.badges.length - 1].awarded_at))
        .map(r => ({ file: r.badges[r.badges.length - 1].file, visits: r.visits }));
      summary = { ...stats, preview };
      meChanged();
    }
    if (arenaId) {
      arenaRink = rinks.find(r => r.arena_id === arenaId);
      renderArena();
    }
  }

  let loadError;
  async function reload() {
    const request = ++loadId;
    loadError = null;
    if (!rinks) paint();
    try {
      const data = await api('ice-route');
      if (request !== loadId) return;
      offset = Date.parse(data.server_time) - Date.now();
      rinks = data.rinks;
      // Город из профиля может не совпасть с городами маршрута: тогда показываем всю Беларусь.
      const match = rinks.find(r => cityKey(r.city) === cityKey(homeCity));
      const resolved = match ? match.city : '';
      for (const page of stack) if (page.city === homeCity) page.city = resolved;
      homeCity = resolved;
      updateEntries();
    } catch (err) {
      if (request !== loadId) return;
      loadError = M.errors[err.message] || 'Не получилось загрузить маршрут.';
    }
    if (['route', 'rink', 'group', 'awards'].includes(current().screen)) paint(dialog.scrollTop);
  }

  let hockeyLoading = false, hockeyError = false, clubsTried = false;
  async function loadHockey() {
    if (hockeyLoading) return;
    hockeyLoading = true;
    hockeyError = false;
    // Клубы с логотипами нужны стенду «Кто кого» и при открытии с карточки катка, где вкладку «Я» не открывали.
    const jobs = [api('hockey/profile').then(data => {
      profile = data;
      meChanged?.();
    }).catch(() => { hockeyError = true; })];
    if (!clubs) {
      clubsTried = true;
      jobs.push(api('hockey/clubs').then(data => { clubs = data.items || []; }).catch(() => {}));
    }
    await Promise.all(jobs);
    hockeyLoading = false;
    if (current()?.screen === 'awards' && current().tab === 'game') paint();
  }

  function content(page) {
    let tabs = '';
    if (page.screen === 'awards') {
      tabs = V.segments([['album', 'Ледовый маршрут'], ['game', 'Кто кого']], page.tab);
      if (page.tab === 'game') {
        if ((!profile && !hockeyError) || (!clubs && !clubsTried)) loadHockey();
        return tabs + (profile ? V.game(profile, clubs) : hockeyError
          ? V.card('Не удалось загрузить награды.' + V.action('retry-game', 'Повторить') + V.action('play', 'Открыть игру'))
          : '<p class="ir-loading">Загружаем награды…</p>');
      }
    }
    if (loadError) return tabs + V.card(loadError + V.action('reload', 'Повторить'));
    if (!rinks) return tabs + '<p class="ir-loading">Загружаем катки…</p>';
    const r = find(page.id);
    switch (page.screen) {
      case 'route': return V.route(rinks, page, now());
      case 'group': return V.list(rinks.filter(item => page.ids.includes(item.rink_id)));
      case 'awards': return tabs + V.album(rinks);
      case 'export': return '<div id="ir-preview" role="status">Готовим картинку…</div>';
      case 'invite': return V.invitation(r, now());
      case 'badge': {
        const previous = stack[stack.length - 2];
        return V.badge(r, rewardFor(r, page), page.won, previous?.screen === 'rink' && previous.id === r.rink_id);
      }
      case 'rink':
        if (!r || (stack.length === 1 && r.arena_id !== arenaId)) return V.card('Каток пока недоступен.');
        if (!page.mode) page.mode = M.training(r, now()) === 'start' ? 'mass' : 'training';
        page.onArena = !!arenaId && r.arena_id === arenaId;
        return V.rink(r, page, now());
    }
  }

  function paint(scroll = 0) {
    clean();
    const page = current();
    const native = root.MiniAppBack?.isNative?.();
    const prev = stack.length > 1 && !native ? V.action('back', '‹', 'ir-round', 'aria-label="Назад"') : '<span></span>';
    const shown = page.screen === 'rink' ? (find(page.id) || (arenaRink?.rink_id === page.id ? arenaRink : null)) : null;
    const title = shown
      ? `<h2 id="ir-title" class="ir-title--rink" tabindex="-1"><span>${V.esc(shown.name)}</span><small>${V.esc([shown.city, shown.address].filter(Boolean).join(' · '))}</small></h2>`
      : `<h2 id="ir-title" tabindex="-1">${titles[page.screen]}</h2>`;
    dialog.innerHTML = `<div class="ir-top">${prev}${title}
      ${V.action('close', '×', 'ir-round', 'aria-label="Закрыть"')}</div><div class="ir-body">${content(page)}</div>`;
    dialog.querySelector('h2').focus({ preventScroll: true });
    dialog.scrollTop = scroll;
    if (page.screen === 'export') {
      renderJob = new AbortController();
      preview(page, renderJob.signal);
    }
    const r = find(page.id);
    if (page.screen === 'rink' && r && !loadError) {
      const p = r.pending_training;
      const changes = r.sessions.flatMap(s => [Date.parse(s.starts_at), Date.parse(s.ends_at)]);
      if (p) changes.push(Date.parse(p.confirm_from), Date.parse(p.expires_at) + 1);
      const next = Math.min(...changes.filter(t => t > now()));
      if (Number.isFinite(next)) timer = setTimeout(() => {
        if (!busy) paint(dialog.scrollTop);
      }, next - now() + 50);
    }
  }

  async function preview(page, signal) {
    const r = find(page.id);
    const box = dialog.querySelector('#ir-preview');
    try {
      const result = await share.png(r ? [r] : rinks, r && rewardFor(r, page), signal);
      if (signal.aborted) return;
      file = result;
      fileUrl = URL.createObjectURL(file);
      let canShare = false;
      try {
        canShare = !!navigator.canShare?.({ files: [file] });
      } catch {}
      // В Telegram на iOS ссылка blob: с download не скачивает файл и открывает его без кнопки «Назад».
      const inTelegram = !!tg()?.initData;
      box.innerHTML = `<img alt="Карточка для отправки" src="${fileUrl}">
        ${canShare ? V.action('share', 'Отправить другу', 'ir-primary') : ''}
        ${inTelegram ? '' : `<a class="ir-btn" href="${fileUrl}" download="Glide.png">Скачать картинку</a>`}
        <p class="ir-note">${inTelegram ? 'Нажми и удерживай картинку, чтобы сохранить её.' : 'Или нажми и удерживай картинку, чтобы сохранить её.'}</p><div id="ir-notice" role="status"></div>`;
    } catch {
      if (!signal.aborted) box.textContent = 'Не получилось сделать картинку. Попробуй ещё раз.';
    }
  }

  function locate() {
    return new Promise((resolve, reject) => {
      const geo = root.CatalogGeoModel;
      if (!geo) return reject(new Error('error'));
      // На первый системный запрос даём время ответить, дальше ждём сам замер.
      const timeout = setTimeout(() => reject(new Error('error')), 60000);
      try {
        geo.requestLocation({
          navigator, telegram: tg(), maximumAgeMs: 0, enableHighAccuracy: true, timeoutMs: 15000,
          requireAccuracy: true, maxAccuracy: M.MAX_ACCURACY,
        }, fix => {
          clearTimeout(timeout);
          resolve(fix);
        });
      } catch {
        clearTimeout(timeout);
        reject(new Error('error'));
      }
    });
  }

  async function freshFix() {
    let fix = await locate();
    if (fix.status === 'granted' && M.isStale(fix, Date.now())) fix = await locate();
    if (fix.status === 'granted' && M.isStale(fix, Date.now())) throw new Error('stale_location');
    return fix;
  }

  const REFRESH_ON = ['no_active_session', 'session_already_counted', 'training_already_counted', 'unknown_arena'];
  const GPS_ERRORS = ['outside_rink', 'poor_accuracy', 'stale_location', 'denied', 'unavailable', 'error', 'ambiguous_arena'];

  async function check(page, r, session) {
    if (busy || !r) return;
    busy = true;
    // Даже во время запроса GPS старый GET не должен заменять карточку под чекином.
    ++loadId;
    const mode = page.mode;
    page.notice = '';
    const notice = dialog.querySelector('#ir-notice');
    notice.classList.remove('is-error');
    notice.textContent = 'Определяем, где ты…';
    const controls = dialog.querySelectorAll('.ir-body .ir-btn');
    controls.forEach(b => { b.disabled = true; });
    let fix;
    try {
      fix = await freshFix();
      if (page !== current()) return;
      const body = M.checkin(r, mode, session, fix, offset);
      notice.textContent = 'Отмечаем визит…';
      const result = await api('ice-route/checkin', body);
      if (!rinks?.includes(r)) {
        if (meChanged) refreshMe(meChanged);
        if (arenaId) { arenaRink = undefined; mountArena(arenaId); }
        return;
      }
      M.applyResult(r, result);
      updateEntries();
      page.success = result.status === 'pending' ? 'Первый замер сохранён' : 'Визит засчитан!';
      if (page !== current()) return;
      if (result.new_badge) push('badge', { id: r.rink_id, threshold: result.new_badge.threshold, won: true });
      else paint();
    } catch (err) {
      if (page !== current()) return;
      const text = M.errors[err.message] || 'Не получилось отметить визит. Попробуй ещё раз.';
      if (REFRESH_ON.includes(err.message)) {
        page.notice = text;
        page.success = '';
        await reload();
        return;
      }
      notice.classList.add('is-error');
      notice.textContent = text;
      if (GPS_ERRORS.includes(err.message)) notice.insertAdjacentHTML('beforeend', V.supportLink());
      if (fix?.canOpenSettings && fix.status === 'denied') {
        notice.insertAdjacentHTML('beforeend', V.action('settings', 'Открыть настройки'));
      }
    } finally {
      controls.forEach(b => { b.disabled = false; });
      busy = false;
    }
  }

  function go(path) {
    close();
    if (root.ClientShell?.navigate) root.ClientShell.navigate(path);
    else location.href = path;
  }

  function setInvite(value) {
    const r = find(current().id);
    dialog.querySelector('#ir-message').value = M.invitation(r, value) + '\n' + r.url;
    for (const chip of dialog.querySelectorAll('.ir-chip')) {
      const slot = r.sessions.find(s => 'slot:' + s.session_id === chip.dataset.ir);
      chip.setAttribute('aria-pressed', String(!!slot && M.localInput(slot.starts_at) === value));
    }
  }

  async function click(event) {
    const target = event.target.closest('[data-ir]');
    if (!target) return;
    const [key, arg, level] = target.dataset.ir.split(':');
    const page = current();
    const r = find(page.id);
    const notice = dialog.querySelector('#ir-notice');
    switch (key) {
      case 'back': return back();
      case 'close': return close();
      case 'reload': page.notice = ''; return reload();
      case 'retry-game': clubsTried = false; return loadHockey();
      case 'route':
      case 'awards': {
        const index = stack.findIndex(p => p.screen === key);
        if (index < 0) return push(key);
        stack.length = index + 1;
        return paint(current().scroll);
      }
      case 'game': clubsTried = false; // повторный заход на вкладку пробует догрузить клубы после сетевой ошибки
      case 'album': page.tab = key; return paint();
      case 'play': return go('kto-kogo');
      case 'arena': return r?.arena_id ? go('arena?ref=' + encodeURIComponent(r.arena_id)) : undefined;
      case 'slot': {
        const slot = r.sessions.find(s => s.session_id === Number(arg));
        if (!slot) return;
        const input = dialog.querySelector('#ir-date');
        input.value = M.localInput(slot.starts_at);
        return setInvite(input.value);
      }
      case 'toggle': page.list = !page.list; return paint(dialog.scrollTop);
      case 'group': {
        const ids = arg.split(',').map(Number);
        return ids.length === 1 ? push('rink', { id: ids[0] }) : push('group', { ids });
      }
      case 'rink': {
        const previous = stack[stack.length - 2];
        if (previous?.screen === 'rink' && previous.id === Number(arg)) return back();
        return push('rink', { id: Number(arg) });
      }
      case 'badge': return push('badge', { id: Number(arg), threshold: Number(level) });
      case 'mass':
      case 'training': page.mode = key; page.success = page.notice = ''; return paint(dialog.scrollTop);
      case 'check': return check(page, r, Number(arg));
      case 'settings': return root.CatalogGeoModel.openLocationSettings(tg());
      case 'support': event.preventDefault(); return go('client-support');
      case 'invite': return push('invite', { id: page.id });
      case 'copy': return share.copy();
      case 'export': return push('export', { id: page.id, threshold: page.threshold });
      case 'send':
      case 'share':
        try {
          if (key === 'send') await share.invite(r, dialog.querySelector('#ir-date').value);
          else await navigator.share({ files: [file] });
        } catch (err) {
          if (err.name !== 'AbortError') notice.textContent = key === 'send' ? 'Не получилось отправить. Скопируй текст и отправь его вручную.' : 'Не получилось отправить. Сохрани картинку и отправь её вручную.';
        }
    }
  }

  document.addEventListener('visibilitychange', () => {
    if (!document.hidden && !busy && ['route', 'rink'].includes(current()?.screen)) reload();
  });
  root.addEventListener('pageshow', event => {
    if (!event.persisted) return;
    if (dialog) root.MiniAppBack?.set(back);
    else if (arenaId) { arenaRink = undefined; mountArena(arenaId); }
  });

  root.IceRoute = { entries: () => V.entries(summary, profile, clubs), refreshMe, mountArena, open };
})(window);
