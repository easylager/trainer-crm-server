/* Один экран поверх «Я» и карточки арены. В памяти только последний ответ API. */
(function (root) {
  'use strict';
  const M = root.IceRouteModel;
  const V = root.IceRouteViews;
  const share = root.IceRouteShare;
  const E = root.IceRouteEntry;
  if (!M || !V || !share || !E) return;
  const { credential, state: entry, refreshMe, mountArena, renderArena } = E;
  const tg = () => root.Telegram?.WebApp;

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

  const titles = {
    route: 'Ледовый маршрут', awards: 'Награды', rink: 'Каток', group: 'Катки рядом',
    badge: 'Награда', invite: 'Приглашение', export: 'Поделиться',
  };
  let dialog, stack, rinks, offset, loadId = 0, timer, busy = false;
  let renderJob, fileUrl, file;
  const current = () => stack?.[stack.length - 1];
  const now = () => Date.now() + offset;
  const find = id => rinks?.find(r => r.rink_id === id);
  const rewardFor = (r, page) => r.rewards.find(b => b.threshold === page.threshold);

  let homeCity = 'Минск';
  let linkedRink = null;
  const cityKey = city => String(city || '').trim().toLowerCase().replace(/ё/g, 'е');

  function open(screen, id, city) {
    if (dialog) return;
    if (city) homeCity = city;
    stack = [{ screen, id, tab: 'album', city: homeCity }];
    linkedRink = screen === 'checkin' ? id : null;
    if (screen === 'checkin') {
      stack = [{ screen: 'route', tab: 'album', city: homeCity }, { screen: 'rink', id, mode: 'mass', tab: 'album', city: homeCity }];
    }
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
      current().slot = null;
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
    if (mapCleanup) { mapCleanup(); mapCleanup = null; }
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
    near = hint = null;
    silentTried = false;
    const btn = document.getElementById('btnBack');
    if (entry.arenaId && btn) root.MiniAppBack?.set(() => btn.click());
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
    if (entry.meChanged) {
      const stats = M.stats(rinks);
      const preview = rinks.filter(r => r.badges.length)
        .sort((a, b) => Date.parse(b.badges[b.badges.length - 1].awarded_at) - Date.parse(a.badges[a.badges.length - 1].awarded_at))
        .map(r => ({ file: r.badges[r.badges.length - 1].file, visits: r.visits }));
      E.setSummary({ ...stats, preview });
    }
    if (entry.arenaId) {
      entry.arenaRink = rinks.find(r => r.arena_id === entry.arenaId);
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
      // По ссылке из бота «Назад» ведёт к городу этого катка.
      const linked = linkedRink == null ? null : find(linkedRink);
      linkedRink = null;
      // Город из профиля может не совпасть с городами маршрута: тогда показываем всю Беларусь.
      const match = linked || rinks.find(r => cityKey(r.city) === cityKey(homeCity));
      const resolved = match ? match.city : '';
      for (const page of stack) if (page.city === homeCity) page.city = resolved;
      homeCity = resolved;
      updateEntries();
      silentHint();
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
      entry.profile = data;
      entry.meChanged?.();
    }).catch(() => { hockeyError = true; })];
    if (!entry.clubs) {
      clubsTried = true;
      jobs.push(api('hockey/clubs').then(data => { entry.clubs = data.items || []; }).catch(() => {}));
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
        if ((!entry.profile && !hockeyError) || (!entry.clubs && !clubsTried)) loadHockey();
        return tabs + (entry.profile ? V.game(entry.profile, entry.clubs) : hockeyError
          ? V.card('Не удалось загрузить награды.' + V.action('retry-game', 'Повторить') + V.action('play', 'Открыть игру'))
          : '<p class="ir-loading">Загружаем награды…</p>');
      }
    }
    if (loadError) return tabs + V.card(loadError + V.action('reload', 'Повторить'));
    if (!rinks) return tabs + '<p class="ir-loading">Загружаем катки…</p>';
    const r = find(page.id);
    switch (page.screen) {
      case 'route': return V.route(rinks, { ...page, near, hint }, now());
      case 'group': return V.list(rinks.filter(item => page.ids.includes(item.rink_id)));
      case 'awards': return tabs + V.album(rinks);
      case 'export': return '<div id="ir-preview" role="status">Готовим картинку…</div>';
      case 'invite': return V.invitation(r, now());
      case 'badge': {
        const previous = stack[stack.length - 2];
        return V.badge(r, rewardFor(r, page), page.won, previous?.screen === 'rink' && previous.id === r.rink_id);
      }
      case 'rink':
        if (!r || (stack.length === 1 && r.arena_id !== entry.arenaId)) return V.card('Каток пока недоступен.');
        if (!page.mode) page.mode = M.training(r, now()) === 'start' ? 'mass' : 'training';
        page.onArena = !!entry.arenaId && r.arena_id === entry.arenaId;
        return V.rink(r, page, now());
    }
  }


  let mapCleanup = null;
  function mountMap(page) {
    if (mapCleanup) { mapCleanup(); mapCleanup = null; }
    const stage = dialog?.querySelector('.ir-map-stage');
    if (!stage || typeof stage.querySelector !== 'function' || !rinks) return;
    const rows = rinks.filter(r => !page.city || r.city === page.city);
    const isCountry = !page.city;
    const tilesEl = stage.querySelector('.ir-map-tiles');
    const pinsEl = stage.querySelector('.ir-map-pins');
    const resetBtn = stage.querySelector('[data-map-act="reset"]');
    const rect = () => ({ width: stage.clientWidth || 358, height: stage.clientHeight || 316 });
    const { width: w0, height: h0 } = rect();
    let fit = M.fitMapBounds(rows, w0, h0, isCountry);
    let view = { ...fit, width: w0, height: h0, cluster: isCountry };
    let moved = false;

    const tileCache = new Map();
    for (const img of tilesEl.querySelectorAll('img[data-tile]')) {
      img.addEventListener('error', () => { img.style.opacity = '0'; }, { once: true });
      tileCache.set(img.dataset.tile, img);
    }

    function draw() {
      const tiles = M.visibleTiles(view);
      const keep = new Set();
      for (const t of tiles) {
        keep.add(t.key);
        let img = tileCache.get(t.key);
        if (!img) {
          img = document.createElement('img');
          img.className = 'ir-map-tile';
          img.dataset.tile = t.key;
          img.alt = '';
          img.draggable = false;
          img.decoding = 'async';
          img.src = t.url;
          img.addEventListener('error', () => { img.style.opacity = '0'; }, { once: true });
          tilesEl.appendChild(img);
          tileCache.set(t.key, img);
        }
        img.style.left = t.left.toFixed(1) + 'px';
        img.style.top = t.top.toFixed(1) + 'px';
        img.style.width = t.size.toFixed(1) + 'px';
        img.style.height = t.size.toFixed(1) + 'px';
      }
      for (const [k, img] of tileCache) {
        if (!keep.has(k)) { img.remove(); tileCache.delete(k); }
      }
      pinsEl.innerHTML = V.renderMapPins(rows, view);
      if (resetBtn) resetBtn.classList.toggle('is-hidden', !moved);
    }

    function zoomAt(nextZoom, px, py) {
      const z = Math.max(M.MAP_MIN_ZOOM, Math.min(M.MAP_MAX_ZOOM, nextZoom));
      if (Math.abs(z - view.zoom) < 0.001) return;
      const before = M.latLonToWorld(view.lat, view.lon, view.zoom);
      const focusGeo = M.worldToLatLon(before.x + (px - view.width / 2), before.y + (py - view.height / 2), view.zoom);
      const after = M.latLonToWorld(focusGeo.lat, focusGeo.lon, z);
      const nextCenter = M.worldToLatLon(after.x - (px - view.width / 2), after.y - (py - view.height / 2), z);
      view.lat = nextCenter.lat;
      view.lon = nextCenter.lon;
      view.zoom = z;
      moved = true;
      draw();
    }

    function panBy(dx, dy) {
      const c = M.latLonToWorld(view.lat, view.lon, view.zoom);
      const next = M.worldToLatLon(c.x - dx, c.y - dy, view.zoom);
      view.lat = Math.max(48, Math.min(60, next.lat));
      view.lon = Math.max(18, Math.min(38, next.lon));
      moved = true;
      draw();
    }

    const pointers = new Map();
    let dragDist = 0, lastPinch = 0, suppressClick = false;

    const onDown = e => {
      if (e.target.closest('.ir-map-zoom')) return;
      pointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
      if (pointers.size === 1) dragDist = 0;
      if (pointers.size === 2) {
        const [a, b] = [...pointers.values()];
        lastPinch = Math.hypot(b.x - a.x, b.y - a.y);
      }
      if (e.pointerType !== "mouse" && stage.setPointerCapture) {
        try { stage.setPointerCapture(e.pointerId); } catch {}
      }
    };
    const onMove = e => {
      if (!pointers.has(e.pointerId)) return;
      const prev = pointers.get(e.pointerId);
      const dx = e.clientX - prev.x, dy = e.clientY - prev.y;
      pointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
      if (pointers.size === 1) {
        dragDist += Math.hypot(dx, dy);
        if (dragDist > 4) {
          if (!suppressClick && stage.setPointerCapture) {
            try { stage.setPointerCapture(e.pointerId); } catch {}
          }
          suppressClick = true;
          panBy(dx, dy);
        }
      } else if (pointers.size === 2) {
        const [a, b] = [...pointers.values()];
        const dist = Math.hypot(b.x - a.x, b.y - a.y);
        if (lastPinch > 0 && dist > 0) {
          const box = stage.getBoundingClientRect();
          zoomAt(view.zoom + Math.log2(dist / lastPinch), (a.x + b.x) / 2 - box.left, (a.y + b.y) / 2 - box.top);
          suppressClick = true;
        }
        lastPinch = dist;
      }
    };
    const onUp = e => {
      pointers.delete(e.pointerId);
      if (pointers.size < 2) lastPinch = 0;
      if (suppressClick) setTimeout(() => { suppressClick = false; }, 0);
    };
    const onClickCapture = e => {
      if (suppressClick) { e.preventDefault(); e.stopPropagation(); }
    };
    const onWheel = e => {
      e.preventDefault();
      const box = stage.getBoundingClientRect();
      zoomAt(view.zoom + (e.deltaY < 0 ? 0.65 : -0.65), e.clientX - box.left, e.clientY - box.top);
    };
    const onZoomClick = e => {
      const clusterEl = e.target.closest('[data-ir^="group:"]');
      if (clusterEl && view.zoom < M.MAP_MAX_ZOOM - 0.6) {
        const ids = clusterEl.dataset.ir.slice(6).split(',').map(Number).filter(Number.isFinite);
        const groupRows = rows.filter(r => ids.includes(r.rink_id));
        if (groupRows.length > 1) {
          const target = M.fitMapBounds(groupRows, view.width, view.height, false);
          const nextZoom = Math.min(M.MAP_MAX_ZOOM, Math.max(view.zoom + 1.8, target.zoom));
          if (nextZoom > view.zoom + 0.25) {
            e.preventDefault();
            e.stopPropagation();
            view.lat = target.lat;
            view.lon = target.lon;
            view.zoom = nextZoom;
            moved = true;
            draw();
            return;
          }
        }
      }
      const btn = e.target.closest('[data-map-act]');
      if (!btn) return;
      e.stopPropagation();
      const act = btn.dataset.mapAct;
      if (act === 'in') zoomAt(view.zoom + 0.9, view.width / 2, view.height / 2);
      else if (act === 'out') zoomAt(view.zoom - 0.9, view.width / 2, view.height / 2);
      else if (act === 'reset') {
        const { width, height } = rect();
        fit = M.fitMapBounds(rows, width, height, isCountry);
        view = { ...fit, width, height, cluster: isCountry };
        moved = false;
        draw();
      }
    };

    stage.addEventListener('pointerdown', onDown);
    stage.addEventListener('pointermove', onMove);
    stage.addEventListener('pointerup', onUp);
    stage.addEventListener('pointercancel', onUp);
    stage.addEventListener('click', onClickCapture, true);
    stage.addEventListener('wheel', onWheel, { passive: false });
    stage.addEventListener('click', onZoomClick);

    let ro = null;
    if (typeof ResizeObserver === 'function') {
      ro = new ResizeObserver(() => {
        const { width, height } = rect();
        if (width < 40 || height < 40 || (width === view.width && height === view.height)) return;
        view.width = width;
        view.height = height;
        if (!moved) {
          fit = M.fitMapBounds(rows, width, height, isCountry);
          view.lat = fit.lat; view.lon = fit.lon; view.zoom = fit.zoom;
        }
        draw();
      });
      ro.observe(stage);
    }

    draw();
    mapCleanup = () => {
      ro?.disconnect();
      stage.removeEventListener('pointerdown', onDown);
      stage.removeEventListener('pointermove', onMove);
      stage.removeEventListener('pointerup', onUp);
      stage.removeEventListener('pointercancel', onUp);
      stage.removeEventListener('click', onClickCapture, true);
      stage.removeEventListener('wheel', onWheel);
      stage.removeEventListener('click', onZoomClick);
    };
  }

  function paint(scroll = 0) {
    clean();
    const page = current();
    const native = root.MiniAppBack?.isNative?.();
    const prev = stack.length > 1 && !native ? V.action('back', '‹', 'ir-round', 'aria-label="Назад"') : '<span></span>';
    const shown = page.screen === 'rink' ? (find(page.id) || (entry.arenaRink?.rink_id === page.id ? entry.arenaRink : null)) : null;
    const title = shown
      ? `<h2 id="ir-title" class="ir-title--rink" tabindex="-1"><span>${V.esc(shown.name)}</span><small>${V.esc([shown.city, shown.address].filter(Boolean).join(' · '))}</small></h2>`
      : `<h2 id="ir-title" tabindex="-1">${titles[page.screen]}</h2>`;
    dialog.innerHTML = `<div class="ir-top">${prev}${title}
      ${V.action('close', '×', 'ir-round', 'aria-label="Закрыть"')}</div><div class="ir-body">${content(page)}</div>`;
    dialog.querySelector('h2').focus({ preventScroll: true });
    dialog.scrollTop = scroll;
    if (page.screen === 'route' && rinks && !loadError) mountMap(page);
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
        if (entry.meChanged) refreshMe(entry.meChanged);
        if (entry.arenaId) { entry.arenaRink = undefined; mountArena(entry.arenaId); }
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

  // «Я на катке»: итог последнего поиска и тихая подсказка живут, пока открыт маршрут.
  let near = null, hint = null, silentTried = false;

  function repaintRoute() {
    if (dialog && current()?.screen === 'route') paint(dialog.scrollTop);
  }

  async function silentHint() {
    if (silentTried || !rinks) return;
    silentTried = true;
    const fix = await M.silentFix({ telegram: tg(), navigator: root.navigator });
    if (!fix || !dialog || near) return;
    const [first] = M.nearestRinks(rinks, fix.lat, fix.lon);
    if (!first || first.metres > M.AT_RINK_M) return;
    hint = first.rink.rink_id;
    repaintRoute();
  }

  async function locateHere() {
    if (near?.status === 'busy' || !rinks) return;
    near = { status: 'busy' };
    hint = null;
    repaintRoute();
    let fix;
    try {
      fix = await locate();
    } catch (err) {
      fix = { status: err.message };
    }
    if (!dialog) return;
    if (fix.status !== 'granted' || !Number.isFinite(fix.lat) || !Number.isFinite(fix.lon)) {
      near = { status: 'done', kind: 'error', support: fix.status !== 'denied' };
      return repaintRoute();
    }
    const outcome = M.locateOutcome(rinks, fix.lat, fix.lon);
    if (outcome.kind === 'open') {
      near = null;
      if (current()?.screen === 'route') return push('rink', { id: outcome.rink.rink_id });
      return;
    }
    near = { status: 'done', ...outcome };
    repaintRoute();
  }

  function go(path) {
    close();
    const shell = root.ClientShell;
    if (!shell?.navigate) {
      location.href = path;
      return;
    }
    const hop = M.arenaHop(path, location.pathname, shell);
    if (hop) {
      location.href = hop;
      return;
    }
    shell.navigate(path);
  }

  function setInvite(value) {
    const page = current();
    const r = find(page.id);
    const picked = M.inviteSlot(r, value, page.slot);
    dialog.querySelector('#ir-message').value = M.invitation(r, value) + '\n' + M.inviteUrl(r, picked);
    for (const chip of dialog.querySelectorAll('.ir-chip')) {
      chip.setAttribute('aria-pressed', String(picked != null && chip.dataset.ir === 'slot:' + picked));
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
        page.slot = slot.session_id;
        return setInvite(input.value);
      }
      case 'toggle': page.list = !page.list; return paint(dialog.scrollTop);
      case 'locate': return locateHere();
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
          if (key === 'send') await share.invite(r, dialog.querySelector('#ir-date').value, page.slot);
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
    if (event.persisted && dialog) root.MiniAppBack?.set(back);
  });
  entry.onClubs = () => {
    if (current()?.screen === 'awards') paint(dialog.scrollTop);
  };

  root.IceRouteScreen = { open, isOpen: () => !!dialog };
})(window);
