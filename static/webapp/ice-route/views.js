(function (root) {
  'use strict';
  const M = root.IceRouteModel;
  if (!M || !root.IceRouteShare) return;
  const { asset } = root.IceRouteShare;
  const esc = value => String(value ?? '').replace(/[&<>"']/g, c =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]);
  const action = (key, label, style = '', attrs = '') =>
    `<button type="button" class="ir-btn ${style}" data-ir="${key}" ${attrs}>${label}</button>`;
  const card = html => `<section class="ir-card">${html}</section>`;
  const note = text => `<span class="ir-note">${text}</span>`;
  const picture = (reward, lazy = false) =>
    `<img src="${esc(asset(reward.file))}" alt="" ${lazy ? 'loading="lazy"' : ''} decoding="async">`;
  const chevron = '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="m9 5 7 7-7 7"/></svg>';
  const crown = '<svg width="32" height="32" viewBox="0 0 32 32" aria-hidden="true"><path fill="#ffbf32" stroke="#b86a00" stroke-linejoin="round" d="M5 23 2 8l8 6 6-10 6 10 8-6-3 15zM6 26h20v2H6z"/></svg>';

  function segments(items, selected) {
    return '<div class="ir-seg">' + items.map(([key, label]) =>
      action(key, label, '', `aria-pressed="${selected === key}"`)).join('') + '</div>';
  }

  const crownIcon = (size = 14) =>
    `<svg class="ir-crown" width="${size}" height="${size}" viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M3 18 1.5 6.5l5.5 4L12 3l5 7.5 5.5-4L21 18z"/><rect x="3" y="19.5" width="18" height="2" rx="1" fill="currentColor"/></svg>`;
  const pill = (n, crown = false) => `<span class="ir-pill">${crown ? crownIcon(12) : ''}${n}</span>`;
  const ledge = '<span class="ir-ledge" aria-hidden="true"></span>';

  // Медальоны в строке «Ачивки»: значки маршрута и клубы с коронами, как в «Моих наградах».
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
      ? (summary.visits ? `Катки ${summary.rinks_unlocked}/${summary.rinks_total} · ${M.visits(summary.visits)}`
        : 'Отметь первый визит на катке')
      : 'Выбери каток на карте';
    const earned = summary || profile ? ((summary && summary.badges_unlocked) || 0) + (profile ? M.hockeyCount(profile) : 0) : null;
    const total = earned == null ? '' : earned ? M.awards(earned) : 'Пока пусто';
    const hint = earned === 0
      ? '<span class="ir-awards-card__hint">Первый значок откроется за визит на каток, короны дают в «Кто кого».</span>'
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

  function rinkRow(r, catalog = false) {
    const tip = !r.center ? 'Уточняем координаты' : r.pending_training
      ? 'Тренировка · второй замер с ' + M.time(r.pending_training.confirm_from)
      : r.visits ? M.visits(r.visits) + ' · ' + M.next(r) : 'Отметь визит на катке';
    const title = catalog ? 'Ледовый маршрут' : esc(r.name);
    const mark = catalog && r.center && r.visits && !r.pending_training
      ? '<span class="ir-mark">Отметить визит</span>' : '';
    const sub = catalog ? tip : esc(r.city) + ' · ' + (r.visits ? M.visits(r.visits) : esc(r.address));
    return action('rink:' + r.rink_id, `${picture(r.badges[r.badges.length - 1] || r.rewards[0], !catalog)}
      <span><strong>${title}</strong>${note(sub)}${mark}</span>${chevron}`, 'ir-row' + (catalog ? ' ir-catalog' : ''));
  }

  // Позиции на иллюстрации map.svg (640 × 600). Ключи соответствуют рисункам, не GPS.
  const minsk = {
    0: [340, 218], 1: [293, 138], 2: [461, 292], 3: [86, 412], 4: [500, 438],
    5: [202, 50], 6: [313, 363], 7: [500, 112], 8: [162, 264], 9: [229, 485],
    10: [78, 159], 11: [304, 50], 12: [64, 50],
  };

  function cityMap(rows) {
    return '<div class="ir-map" aria-label="Схема Минска">' + rows.map((r, i) => {
      const xy = minsk[r.rink_id];
      if (!xy) return '';
      return action('rink:' + r.rink_id, String(i + 1), 'ir-pin' + (r.visits ? ' is-open' : ''),
        `style="left:${xy[0] / 6.4}%;top:${xy[1] / 6}%" aria-label="${i + 1}. ${esc(r.name)}"`);
    }).join('') + '</div>';
  }

  // Широта и долгота приходят из каталога. Близкие города открываются одним списком.
  function countryMap(rows) {
    const groups = [];
    for (const r of rows) {
      if (!r.center) continue;
      const [lat, lon] = r.center;
      const x = (lon - 22.5) * 100 / 10.8;
      const y = (56.55 - lat) * 100 / 5.75;
      if (x < 3 || x > 97 || y < 3 || y > 97) continue;
      let group = groups.find(g => Math.hypot(g.x - x, (g.y - y) * .9) < 11);
      if (!group) {
        group = { x, y, items: [] };
        groups.push(group);
      }
      group.items.push(r);
    }
    return '<div class="ir-map ir-map--by" aria-label="Схема Беларуси">' + groups.map(g => {
      const names = [...new Set(g.items.map(r => r.city))].join(', ');
      return action('group:' + g.items.map(r => r.rink_id).join(','), String(g.items.length),
        'ir-pin' + (g.items.some(r => r.visits) ? ' is-open' : ''),
        `style="left:${g.x}%;top:${g.y}%" aria-label="${esc(names)}"`);
    }).join('') + '</div>';
  }

  function route(rinks, page, now) {
    const s = M.stats(rinks);
    const cities = [...new Set(rinks.map(r => r.city))].sort((a, b) => a.localeCompare(b, 'ru'));
    const rows = rinks.filter(r => !page.city || r.city === page.city);
    const local = page.city === 'Минск';
    const showMap = !page.list && (local || !page.city);
    const pending = rinks.filter(r => M.training(r, now) !== 'start');
    return `<div class="ir-hero"><strong>Катки ${s.rinks_unlocked}/${s.rinks_total}</strong>
      ${M.visits(s.visits)} · ${M.awards(s.badges_unlocked)}</div>
      ${pending.map(r => action('rink:' + r.rink_id, 'Тренировка · ' + esc(r.name) + ' ' + chevron, 'ir-soft')).join('')}
      ${card('Выбери каток и отметь визит на месте. За первый визит получишь значок. Вернись ещё, чтобы собрать все пять.' +
        action('awards', 'Мои ачивки · ' + s.badges_unlocked + '/' + s.badges_total + chevron, 'ir-soft'))}
      <div class="ir-controls">
        <select aria-label="Город" id="ir-city"><option value="">Вся Беларусь</option>
        ${cities.map(c => `<option ${c === page.city ? 'selected' : ''}>${esc(c)}</option>`).join('')}</select>
        ${local || !page.city ? action('toggle', showMap ? 'Список' : 'Карта') : ''}
      </div>
      ${showMap ? (local ? cityMap(rows) : countryMap(rows)) +
        note(local ? 'Нажми на номер катка. Бирюзовым отмечены открытые.' : 'Цифра на метке показывает число катков рядом. В списке есть и катки без координат.') : ''}
      ${list(rows, local && showMap)}`;
  }

  function list(rows, numbered) {
    return card(rows.map((r, i) => `<div class="ir-line">${numbered ? '<b>' + (i + 1) + '</b>' : ''}${rinkRow(r)}</div>`).join(''));
  }

  function strip(r) {
    return '<div class="ir-strip">' + r.rewards.map(b => {
      const has = M.earned(r, b);
      return action(`badge:${r.rink_id}:${b.threshold}`, picture(b, true) + (has ? '✓ ' : '') + b.threshold,
        has ? 'is-open' : '', `aria-label="${esc(b.title)}, ${M.visits(b.threshold)}${has ? ', получено' : ''}"`);
    }).join('') + '</div>';
  }

  function album(rinks) {
    const s = M.stats(rinks);
    const tiles = M.collection(rinks).map(r => {
      const best = r.badges[r.badges.length - 1] || r.rewards[0];
      return action('rink:' + r.rink_id,
        `<span class="ir-medal${r.visits ? '' : ' is-dim'}">${picture(best, true)}${r.visits ? pill(r.visits) : ''}</span>
        <span class="ir-shelf__n">${esc(r.name)}</span>${ledge}`,
        'ir-shelf__tile', `aria-label="${esc(r.name)}, ${esc(r.city)}, ${M.visits(r.visits)}"`);
    }).join('');
    return `<div class="ir-stand__head"><strong>Значки · ${s.badges_unlocked}/${s.badges_total}</strong>
      ${note(s.badges_unlocked
        ? 'Цифра на значке: сколько раз ты был на этом катке. Бледные катки ждут первого визита. Нажми на каток, чтобы открыть его.'
        : 'Отметься на катке во время катания, и здесь появится первый значок.')}
      ${s.badges_unlocked ? action('export', 'Коллекция в PNG', 'ir-soft') : action('route', 'Выбрать каток', 'ir-primary')}</div>
      <div class="ir-sec"><span class="ir-lbl">КАТКИ</span><div class="ir-shelf">${tiles}</div></div>`;
  }

  // Тот же расчёт, что у стенда «Кто кого»: короны общей таблицы, лиг и клубов.
  function standModel(crowns, clubs) {
    const byClub = {};
    let overall = 0, leagues = 0;
    for (const c of crowns || []) {
      if (c.league_id || String(c.kind || '').startsWith('league_')) { leagues += 1; continue; }
      if (c.club) { (byClub[c.club] = byClub[c.club] || []).push(c.period || ''); continue; }
      overall += 1;
    }
    const list = (clubs || []).map(club => ({ club, count: (byClub[club.name] || []).length }));
    for (const name of Object.keys(byClub)) {
      if (!list.some(e => e.club.name === name)) list.push({ club: { name }, count: byClub[name].length });
    }
    return { total: (crowns || []).length, overall, leagues, clubs: list };
  }

  function plaque(title, n) {
    return `<span class="ir-plq${n ? '' : ' is-dim'}"><span class="ir-plq__crown">${crownIcon(40)}</span>
      <span class="ir-plq__t">${title}</span>${n ? pill(n, true) : '<span class="ir-note">ещё без короны</span>'}</span>`;
  }

  function seasonTitle(t) {
    const K = root.KtoKogoModel;
    const club = t.club ? (K ? K.clubGen(t.club) : t.club) : 'сезона';
    return 'Знаток ' + club + ' ' + t.season;
  }

  function game(p, clubs) {
    const m = standModel(p.crowns, clubs);
    const count = M.hockeyCount(p);
    const tiles = m.clubs.map(e => `<div class="ir-shelf__tile">
      <span class="ir-medal${e.count ? '' : ' is-dim'}">${clubDisc(e.club, 64)}${e.count ? pill(e.count, true) : ''}</span>
      <span class="ir-shelf__n">${esc(root.KtoKogoModel ? root.KtoKogoModel.clubName(e.club.name) : e.club.name)}</span>${ledge}</div>`).join('');
    const titles = (p.titles || []).map(t =>
      `<div class="ir-line">${crownIcon(20)}<span><strong>${esc(seasonTitle(t))}</strong>${note('Звание сезона')}</span></div>`).join('');
    const empty = count ? '' : `<div class="ir-empty">${note('Первая корона твоя, если займёшь первое место за месяц в клубе. Нужно хотя бы три хода от тебя и очки у трёх игроков.')}</div>`;
    return `<div class="ir-stand__count">${count ? M.awards(count) : 'Пока без корон'}</div>
      <div class="ir-plqs">${plaque('Общая таблица', m.overall)}${plaque('Лиги', m.leagues)}</div>${ledge}
      ${empty}
      <div class="ir-sec"><span class="ir-lbl">КЛУБЫ</span><div class="ir-shelf">${tiles}</div></div>
      ${note('Цифра на наклейке: сколько корон этого клуба у тебя. Бледные клубы ждут твоей короны.')}
      ${titles ? `<div class="ir-sec"><span class="ir-lbl">ЗВАНИЯ СЕЗОНА</span><div class="ir-card">${titles}</div></div>` : ''}
      ${action('play', 'Играть в «Кто кого»', 'ir-primary')}`;
  }

  function slotLabel(s) {
    return M.when(s.starts_at) + '–' + M.time(s.ends_at) +
      (s.kind === 'open_ice' ? ' · Свободный лёд' : '') + (s.hall ? ' · ' + esc(s.hall) : '');
  }

  function checkin(r, page, now) {
    if (!r.arena_id || !r.center) return card(note(M.errors.missing_coordinates));
    const slots = M.active(r, now);
    const phase = M.training(r, now);
    const training = page.mode === 'training';
    const tabs = segments([['mass', 'Массовое катание'], ['training', 'Тренировка']], page.mode);
    let body;
    if (training) {
      const p = r.pending_training;
      body = phase === 'start'
        ? 'Отметься на катке дважды: сначала в начале тренировки, потом ещё раз перед уходом. Второй раз можно через 30 минут после первого, но не позже чем через 3 часа. Если не успеешь, визит не засчитается.'
        : phase === 'wait'
          ? `Первый замер есть. Второй раз отметься на этом катке с ${M.when(p.confirm_from)} до ${M.when(p.expires_at)} по Минску, перед уходом с тренировки. Glide можно закрыть и вернуться позже.`
          : `Пора подтвердить визит: отметься на этом катке ещё раз до ${M.when(p.expires_at)} по Минску. После этого визит засчитается.`;
      body = note(body) + (phase === 'wait' ? '' : action('check', phase === 'start' ? 'Начать тренировку' : 'Подтвердить тренировку', 'ir-primary'));
    } else {
      body = slots.length
        ? slots.map(s => action('check:' + s.session_id, 'Отметить визит · ' + slotLabel(s), 'ir-primary')).join('')
        : note('Сейчас нет сеанса. Вернись во время катания или выбери «Тренировка», если занимаешься отдельно.');
    }
    const canCheck = training ? phase !== 'wait' : slots.length > 0;
    return card(tabs + body + (canCheck ? note('По нажатию проверим геопозицию. Координаты не сохраняем.') : '') +
      '<div id="ir-notice" role="status"></div>');
  }

  function rink(r, page, now) {
    const sessions = r.sessions.filter(s => Date.parse(s.ends_at) > now);
    const lines = sessions.map(s =>
      `<div class="ir-line">${slotLabel(s)}${Date.parse(s.starts_at) <= now ? '<b>Сейчас</b>' : ''}</div>`);
    const schedule = lines.slice(0, 4).join('') + (lines.length > 4
      ? `<details><summary>Все сеансы · ${lines.length}</summary>${lines.slice(4).join('')}</details>` : '');
    return card(`<h3>${esc(r.name)}</h3>${note([r.city, r.address].filter(Boolean).map(esc).join(' · '))}
      ${strip(r)}${note(M.visits(r.visits) + ' · ' + M.next(r))}`) +
      (page.success ? card(`<strong role="status">${esc(page.success)}</strong>`) : '') +
      checkin(r, page, now) +
      card(`<h3>Сеансы на 7 дней</h3>${note('Время по Минску')}
        ${action('invite', 'Позвать друга', 'ir-soft')}
        ${schedule || note('Пока нет расписания. Уточни время на катке.')}
        ${action('reload', 'Обновить расписание')}
        <a class="ir-btn" href="${esc(r.url)}" target="_blank" rel="noopener">Открыть в Glide ↗</a>`) +
      action('awards', 'Все ачивки', 'ir-soft');
  }

  function badge(r, reward, won) {
    const has = M.earned(r, reward);
    return card(`<div class="ir-empty">${won ? '<strong>Новая награда!</strong>' : ''}
      ${picture(reward)}<h3>${esc(reward.title)}</h3>
      ${note(esc(r.city) + ' · ' + esc(r.name))}
      ${has ? 'За ' + M.visits(reward.threshold) : 'До награды ещё ' + M.visits(reward.threshold - r.visits)}
      ${has ? action('export', 'Сохранить или отправить PNG', 'ir-primary') : ''}
      ${action('rink:' + r.rink_id, 'К катку', 'ir-soft')}</div>`);
  }

  function invitation(r) {
    return card(`<h3>${esc(r.name)}</h3>
      <label>Когда встречаемся? Время по Минску<input id="ir-date" type="datetime-local"></label>
      <textarea aria-label="Приглашение" id="ir-message" rows="6" readonly>${esc(M.invitation(r, '') + '\n' + r.url)}</textarea>
      ${action('send', 'Позвать друга', 'ir-primary')}${action('copy', 'Скопировать текст')}
      ${note('Сверь время с расписанием. Приглашение не бронирует сеанс.')}
      <div id="ir-notice" role="status"></div>`);
  }

  root.IceRouteViews = { action, card, entries, standModel, rinkRow, segments, route, list, album, game, rink, badge, invitation };
})(window);
