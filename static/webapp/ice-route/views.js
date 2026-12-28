(function (root) {
  'use strict';
  const M = root.IceRouteModel;
  const E = root.IceRouteEntry;
  if (!M || !E || !root.IceRouteShare) return;
  const { esc, action, note, picture, chevron, crownIcon, pill, clubDisc, entries, rinkRow } = E;
  const card = html => `<section class="ir-card">${html}</section>`;

  function segments(items, selected) {
    return '<div class="ir-seg">' + items.map(([key, label]) =>
      action(key, label, '', `aria-pressed="${selected === key}"`)).join('') + '</div>';
  }

  const ledge = '<span class="ir-ledge" aria-hidden="true"></span>';

  // Позиции на иллюстрации map.svg (640 × 600). Ключи соответствуют рисункам, не GPS.
  const minsk = {
    0: [340, 218], 1: [293, 138], 2: [461, 292], 3: [86, 412], 4: [500, 438],
    5: [202, 50], 6: [388, 282], 7: [438, 178], 8: [218, 210], 9: [229, 485],
    10: [78, 159], 11: [214, 120], 12: [132, 62],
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


  const locateIcon = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><circle cx="12" cy="12" r="3"/><circle cx="12" cy="12" r="7.5"/><path d="M12 2v2.5M12 19.5V22M2 12h2.5M19.5 12H22"/></svg>';

  function locateButton(near) {
    const busy = !!near && near.status === 'busy';
    return `<div class="ir-locate">${action('locate', locateIcon + '<span>' + (busy ? 'Ищем каток...' : 'Я на катке') + '</span>',
      'ir-locate__btn', busy ? 'disabled aria-busy="true"' : '')}</div>`;
  }

  function nearRow(r, metres) {
    return action('rink:' + r.rink_id, `${picture(r.badges[r.badges.length - 1] || r.rewards[0], true)}
      <span><strong>${esc(r.name)}</strong>${note(esc(r.city) + ' · ' + M.formatDistance(metres))}</span>${chevron}`, 'ir-row');
  }

  // Итог «Я на катке» или тихая подсказка, если доступ к геопозиции уже был разрешён.
  function nearBlock(rinks, page) {
    const near = page.near;
    if (near && near.status === 'done') {
      if (near.kind === 'choice') {
        return card('<strong>Рядом несколько катков</strong>' + note('Выбери тот, на котором ты.') +
          near.items.map(item => `<div class="ir-line">${nearRow(item.rink, item.metres)}</div>`).join(''));
      }
      if (near.kind === 'near') {
        return card('<strong>Ближайший каток</strong>' + `<div class="ir-line">${nearRow(near.rink, near.metres)}</div>`);
      }
      if (near.kind === 'far') {
        return note(`Ближайший каток: ${esc(near.rink.name)} (${esc(near.rink.city)}), ${M.formatDistance(near.metres)}`);
      }
      if (near.kind === 'none') return note('Пока не получилось найти каток рядом');
      if (near.kind === 'error') {
        return `<div class="ir-near__status">${note('Включи геолокацию, чтобы определить каток рядом')}${near.support ? supportLink() : ''}</div>`;
      }
      return '';
    }
    const hint = page.hint == null ? null : rinks.find(r => r.rink_id === page.hint);
    if (!hint || (near && near.status === 'busy')) return '';
    return action('rink:' + hint.rink_id, `<span>Ты у катка «${esc(hint.name)}» · Отметиться</span>${chevron}`, 'ir-soft ir-link ir-here');
  }

  function route(rinks, page, now) {
    const s = M.stats(rinks);
    const cities = [...new Set(rinks.map(r => r.city))].sort((a, b) => a.localeCompare(b, 'ru'));
    const rows = rinks.filter(r => !page.city || r.city === page.city);
    const local = page.city === 'Минск';
    const showMap = !page.list && (local || !page.city);
    const pending = rinks.filter(r => M.training(r, now) !== 'start');
    const share = s.rinks_total ? Math.round(s.rinks_unlocked / s.rinks_total * 100) : 0;
    return `<div class="ir-hero"><strong>${s.rinks_unlocked} из ${s.rinks_total} катков</strong>
      <span>${s.visits ? M.visits(s.visits) + ' · ' + M.awards(s.badges_unlocked) : 'Отметься на катке и получи первый значок'}</span>
      <span class="ir-bar" aria-hidden="true"><i style="width:${share}%"></i></span></div>
      ${pending.map(r => action('rink:' + r.rink_id, '<span>Тренировка идёт · ' + esc(r.name) + '</span>' + chevron, 'ir-soft ir-link')).join('')}
      ${s.visits ? '' : note('Выбери каток и отметься, когда придёшь кататься. За первый визит получишь значок, а всего на каждом катке их пять.')}
      ${action('awards', '<span>Мои значки · ' + s.badges_unlocked + ' из ' + s.badges_total + '</span>' + chevron, 'ir-soft ir-link')}
      <div class="ir-controls">
        <select aria-label="Город" id="ir-city"><option value="">Вся Беларусь</option>
        ${cities.map(c => `<option ${c === page.city ? 'selected' : ''}>${esc(c)}</option>`).join('')}</select>
        ${local || !page.city ? action('toggle', showMap ? 'Скрыть карту' : 'Показать карту') : ''}
      </div>
      ${showMap ? (local ? cityMap(rows) : countryMap(rows)) +
        note(local ? 'Нажми на номер, чтобы открыть каток. Бирюзовым отмечены катки, где у тебя уже есть визиты.' : 'Цифра на метке показывает, сколько катков рядом.') : ''}
      ${locateButton(page.near)}
      ${nearBlock(rinks, page)}
      ${page.city ? list(rows, local && showMap, false) : byCity(rows)}`;
  }

  function list(rows, numbered, showCity = true) {
    if (!rows.length) return card(note('Здесь пока нет катков.'));
    return card(rows.map((r, i) => `<div class="ir-line">${numbered ? '<b class="ir-num">' + (i + 1) + '</b>' : ''}${rinkRow(r, false, showCity)}</div>`).join(''));
  }

  function byCity(rows) {
    const groups = new Map();
    for (const r of rows) {
      if (!groups.has(r.city)) groups.set(r.city, []);
      groups.get(r.city).push(r);
    }
    return [...groups].map(([city, items]) =>
      `<div class="ir-sec"><span class="ir-lbl">${esc(city.toUpperCase())}</span>${list(items, false, false)}</div>`).join('');
  }

  function strip(r) {
    return '<div class="ir-strip">' + r.rewards.map(b => {
      const has = M.earned(r, b);
      return action(`badge:${r.rink_id}:${b.threshold}`, picture(b) + (has ? '✓ ' : '') + b.threshold,
        has ? 'is-open' : '', `aria-label="${esc(b.title)}, ${M.visits(b.threshold)}${has ? ', получено' : ''}"`);
    }).join('') + '</div>';
  }

  function album(rinks) {
    const s = M.stats(rinks);
    const tiles = M.collection(rinks).map(r => {
      const best = r.badges[r.badges.length - 1] || r.rewards[0];
      return action('rink:' + r.rink_id,
        `<span class="ir-medal${r.visits ? '' : ' is-dim'}">${picture(best, true)}${r.visits ? pill(r.visits) : ''}</span>
        <span class="ir-shelf__n">${esc(r.name)}<small>${esc(r.city)}</small></span>${ledge}`,
        'ir-shelf__tile', `aria-label="${esc(r.name)}, ${esc(r.city)}, ${M.visits(r.visits)}"`);
    }).join('');
    return `<div class="ir-stand__head"><strong>Значки · ${s.badges_unlocked} из ${s.badges_total}</strong>
      ${note(s.badges_unlocked
        ? 'Цифра на значке показывает, сколько у тебя визитов на этом катке.'
        : 'Отметься на катке во время катания, и здесь появится первый значок.')}
      ${s.badges_unlocked ? action('export', 'Поделиться коллекцией', 'ir-soft') : action('route', 'Выбрать каток', 'ir-primary')}</div>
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
    const empty = count ? '' : `<div class="ir-empty">${note('Корону получает тот, кто займёт первое место за месяц в клубе. Для этого нужно сделать хотя бы три хода, а очки должны быть минимум у трёх игроков.')}</div>`;
    return `<div class="ir-stand__count">${count ? M.awards(count) : 'Пока без корон'}</div>
      <div class="ir-plqs">${plaque('Общая таблица', m.overall)}${plaque('Лиги', m.leagues)}</div>${ledge}
      ${empty}
      <div class="ir-sec"><span class="ir-lbl">КЛУБЫ</span><div class="ir-shelf">${tiles}</div></div>
      ${note('Цифра на наклейке показывает, сколько корон этого клуба у тебя. Бледные клубы ждут твоей короны.')}
      ${titles ? `<div class="ir-sec"><span class="ir-lbl">ЗВАНИЯ СЕЗОНА</span><div class="ir-card">${titles}</div></div>` : ''}
      ${action('play', 'Играть в «Кто кого»', 'ir-primary')}`;
  }

  // Поддержка клиентов в Mini App живёт на странице «Написать нам» (та же, что во вкладке «Я»).
  const supportLink = () =>
    '<a class="ir-support" href="/webapp/client-support" data-ir="support">На катке, а геопозиция не проходит? Написать в поддержку</a>';

  function slotExtra(s) {
    return (s.kind === 'open_ice' ? ' · Свободный лёд' : '') + (s.hall ? ' · ' + esc(s.hall) : '');
  }

  function checkin(r, page, now) {
    if (!r.arena_id) return card(note(M.errors.unknown_arena));
    if (!r.center) return card(note(M.errors.missing_coordinates));
    const slots = M.active(r, now);
    const open = slots.filter(s => !s.counted);
    const phase = M.training(r, now);
    const training = page.mode === 'training';
    const tabs = segments([['mass', 'Массовое катание'], ['training', 'Тренировка']], page.mode);
    let body, canCheck;
    if (training) {
      const p = r.pending_training;
      if (r.training_counted && phase === 'start') {
        body = `<strong class="ir-done">✓ Тренировка сегодня уже засчитана</strong>` + note('Следующую можно отметить завтра.');
        canCheck = false;
      } else {
        const text = phase === 'start'
          ? 'Для хоккея, фигурного и других занятий вне расписания. Отметься два раза: в начале и перед уходом, второй раз через 30 минут, но не позже чем через 3 часа.'
          : phase === 'wait'
            ? `Начало записали. Подтверди тренировку здесь же с ${M.time(p.confirm_from)} до ${M.until(p.confirm_from, p.expires_at)}. Glide пока можно закрыть.`
            : `Подтверди тренировку до ${M.until(new Date(now).toISOString(), p.expires_at)}, и визит засчитается.`;
        canCheck = phase !== 'wait';
        body = note(text) + (canCheck ? action('check', phase === 'start' ? 'Начать тренировку' : 'Подтвердить тренировку', 'ir-primary') : '');
      }
    } else {
      canCheck = open.length > 0;
      const done = slots.filter(s => s.counted).map(s =>
        `<strong class="ir-done">✓ Сеанс ${M.span(s)}${slotExtra(s)} засчитан</strong>`).join('');
      if (canCheck) {
        body = done + open.map(s => action('check:' + s.session_id,
          `<span>Отметить визит<small>Сеанс ${M.span(s)}${slotExtra(s)}</small></span>`, 'ir-primary ir-cta')).join('');
      } else {
        const next = r.sessions.find(s => Date.parse(s.starts_at) > now);
        body = done + note(done
          ? (next ? 'Следующий сеанс ' + M.when(next.starts_at) + '.' : 'Отметка на этом сеансе уже есть.')
          : next ? 'Сейчас катания нет. Следующий сеанс ' + M.when(next.starts_at) + '. Если ты на тренировке, переключись на «Тренировка».'
            : 'Сейчас катания нет. Если ты на тренировке, переключись на «Тренировка».');
      }
    }
    const notice = page.notice
      ? `<div id="ir-notice" class="is-error" role="status">${esc(page.notice)}</div>`
      : '<div id="ir-notice" role="status"></div>';
    return card(tabs + body + notice + (canCheck ? note('Проверим, что ты на катке. Геопозицию не сохраняем.') : ''));
  }

  function schedule(r, now) {
    const sessions = r.sessions.filter(s => Date.parse(s.ends_at) > now);
    if (!sessions.length) return card('<h3>Ближайшие сеансы</h3>' + note('Расписания на неделю пока нет. Время лучше уточнить на катке.'));
    const lines = sessions.map(s => {
      const live = Date.parse(s.starts_at) <= now;
      const tag = s.counted ? '<b>Засчитан</b>' : live ? '<b>Сейчас</b>' : '';
      return `<div class="ir-line ir-slot"><span>${M.day(s.starts_at)}</span><span>${M.span(s)}${slotExtra(s)}</span>${tag}</div>`;
    });
    const more = lines.length > 4
      ? `<details><summary>Показать ещё ${lines.length - 4}</summary>${lines.slice(4).join('')}</details>` : '';
    return card('<h3>Ближайшие сеансы</h3>' + lines.slice(0, 4).join('') + more);
  }

  function rink(r, page, now) {
    const reward = r.rewards.find(b => b.threshold > r.visits);
    const share = reward ? Math.round(r.visits / reward.threshold * 100) : 100;
    const here = page.onArena;
    const links = [];
    if (r.arena_id && !here) links.push(action('arena', '<span>Страница катка</span>' + chevron, 'ir-link'));
    if (r.arena_id && !here) links.push(action('invite', '<span>Позвать друга</span>' + chevron, 'ir-link'));
    if (here) links.push(action('route', '<span>Весь ледовый маршрут</span>' + chevron, 'ir-link'));
    return (page.success ? `<div class="ir-success" role="status">${esc(page.success)}</div>` : '') +
      checkin(r, page, now) +
      card(`<div class="ir-head"><h3>Значки катка</h3>${note(r.visits ? M.visits(r.visits) : 'Пока без визитов')}</div>
        ${strip(r)}
        <span class="ir-bar" aria-hidden="true"><i style="width:${share}%"></i></span>
        ${note(M.next(r))}`) +
      (here || !r.arena_id ? '' : schedule(r, now)) +
      (links.length ? `<div class="ir-links">${links.join('')}</div>` : '');
  }

  function badge(r, reward, won, fromRink) {
    const has = M.earned(r, reward);
    return card(`<div class="ir-empty${has ? '' : ' is-locked'}">${won ? '<strong class="ir-done">Новая награда!</strong>' : ''}
      ${picture(reward)}<h3>${esc(reward.title)}</h3>
      ${note(esc(r.name) + ' · ' + esc(r.city))}
      <span>${has ? 'За ' + M.visits(reward.threshold) : 'Чтобы получить, ' + M.needed(reward.threshold) + '. Осталось ещё ' + (reward.threshold - r.visits) + '.'}</span>
      ${has ? action('export', 'Поделиться', 'ir-primary') : ''}
      ${fromRink ? '' : action('rink:' + r.rink_id, 'Открыть каток', 'ir-soft')}</div>`);
  }

  function invitation(r, now) {
    const upcoming = (r.sessions || []).filter(s => Date.parse(s.starts_at) > now).slice(0, 6);
    const chips = upcoming.length
      ? `<div class="ir-chips">${upcoming.map(s => action('slot:' + s.session_id, M.when(s.starts_at), 'ir-chip', 'aria-pressed="false"')).join('')}</div>`
      : '';
    return card(`<div class="ir-head"><h3>${esc(r.name)}</h3>${note(esc(r.city))}</div>
      ${upcoming.length ? '<strong>Выбери сеанс</strong>' + chips : ''}
      ${upcoming.length
        ? '<details class="ir-custom"><summary>Другое время</summary><input id="ir-date" type="datetime-local" aria-label="Когда встречаемся?"></details>'
        : '<label>Когда встречаемся?<input id="ir-date" type="datetime-local"></label>'}
      <textarea aria-label="Приглашение" id="ir-message" rows="7" readonly>${esc(M.invitation(r, '') + '\n' + r.url)}</textarea>
      ${action('send', 'Отправить приглашение', 'ir-primary')}${action('copy', 'Скопировать')}
      <div id="ir-notice" role="status"></div>
      ${note('Это просто приглашение, билеты вы покупаете сами.')}`);
  }

  root.IceRouteViews = { action, card, esc, supportLink, entries, standModel, rinkRow, segments, route, list, album, game, rink, badge, invitation };
})(window);
