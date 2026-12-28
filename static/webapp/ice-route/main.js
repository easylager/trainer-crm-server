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
    const response = await fetch('/api/webapp/client/' + path, options);
    if (response.status === 401 || response.status === 403) throw new Error('auth');
    const result = await response.json();
    if (!response.ok) throw new Error(result.detail);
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

  function open(screen, id) {
    if (dialog) return;
    stack = [{ screen, id, tab: 'album', city: 'Минск' }];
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
      const r = find(current().id);
      dialog.querySelector('#ir-message').value = M.invitation(r, event.target.value) + '\n' + r.url;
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
    stack.push({ screen, tab: 'album', city: 'Минск', ...params });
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
          : 'Загружаю награды…');
      }
    }
    if (loadError) return tabs + V.card(loadError + V.action('reload', 'Повторить'));
    if (!rinks) return tabs + 'Загружаю катки…';
    const r = find(page.id);
    switch (page.screen) {
      case 'route': return V.route(rinks, page, now());
      case 'group': return V.list(rinks.filter(item => page.ids.includes(item.rink_id)));
      case 'awards': return tabs + V.album(rinks);
      case 'export': return '<div id="ir-preview" role="status">Готовлю PNG…</div>';
      case 'invite': return V.invitation(r);
      case 'badge': return V.badge(r, rewardFor(r, page), page.won);
      case 'rink':
        if (!r || (stack.length === 1 && r.arena_id !== arenaId)) return V.card('Каток пока недоступен.');
        if (!page.mode) page.mode = M.training(r, now()) === 'start' ? 'mass' : 'training';
        return V.rink(r, page, now());
    }
  }

  function paint(scroll = 0) {
    clean();
    const page = current();
    const prev = stack.length > 1 ? V.action('back', '‹', 'ir-round', 'aria-label="Назад"') : '<span></span>';
    dialog.innerHTML = `<div class="ir-top">${prev}<h2 id="ir-title" tabindex="-1">${titles[page.screen]}</h2>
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
        ${inTelegram ? '' : `<a class="ir-btn" href="${fileUrl}" download="Glide.png">Скачать PNG</a>`}
        <p class="ir-note">${inTelegram ? 'Удерживай картинку, чтобы сохранить её.' : 'Или удерживай картинку, чтобы сохранить её.'}</p><div id="ir-notice" role="status"></div>`;
    } catch {
      if (!signal.aborted) box.textContent = 'Не удалось создать картинку. Попробуй ещё раз.';
    }
  }

  function locate() {
    return new Promise((resolve, reject) => {
      const timeout = setTimeout(() => reject(new Error('error')), 25000);
      root.CatalogGeoModel.requestLocation({
        navigator, telegram: tg(), maximumAgeMs: 0, enableHighAccuracy: true, timeoutMs: 18000, requireAccuracy: true,
      }, fix => {
        clearTimeout(timeout);
        resolve(fix);
      });
    });
  }

  async function check(page, r, session) {
    if (busy) return;
    busy = true;
    // Даже во время запроса GPS старый GET не должен заменять карточку под чекином.
    ++loadId;
    const mode = page.mode;
    const notice = dialog.querySelector('#ir-notice');
    notice.textContent = 'Проверяю геопозицию…';
    const controls = dialog.querySelectorAll('.ir-card .ir-btn');
    controls.forEach(b => { b.disabled = true; });
    let fix;
    try {
      fix = await locate();
      if (page !== current()) return;
      const body = M.checkin(r, mode, session, fix, offset);
      notice.textContent = 'Проверяю визит…';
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
      notice.textContent = M.errors[err.message] || 'Не удалось проверить визит. Обнови расписание и попробуй ещё раз.';
      if (fix?.canOpenSettings && fix.status === 'denied') {
        notice.insertAdjacentHTML('beforeend', V.action('settings', 'Открыть настройки'));
      }
    } finally {
      controls.forEach(b => { b.disabled = false; });
      busy = false;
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
      case 'reload': return reload();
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
      case 'play':
        close();
        if (root.ClientShell?.navigate) root.ClientShell.navigate('kto-kogo');
        else location.href = 'kto-kogo';
        return;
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
      case 'training': page.mode = key; page.success = ''; return paint(dialog.scrollTop);
      case 'check': return check(page, r, Number(arg));
      case 'settings': return root.CatalogGeoModel.openLocationSettings(tg());
      case 'invite': return push('invite', { id: page.id });
      case 'copy': return share.copy();
      case 'export': return push('export', { id: page.id, threshold: page.threshold });
      case 'send':
      case 'share':
        try {
          if (key === 'send') await share.invite(r, dialog.querySelector('#ir-date').value);
          else await navigator.share({ files: [file] });
        } catch (err) {
          if (err.name !== 'AbortError') notice.textContent = 'Не удалось отправить. Сохрани и отправь вручную.';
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
