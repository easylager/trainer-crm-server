(function (root) {
  'use strict';
  const M = root.IceRouteModel;
  const me = document.currentScript;
  const version = me && /[?&]v=(\d+)/.exec(me.getAttribute('src') || me.getAttribute('data-file') || '');
  const stamp = version ? '?v=' + version[1] : '';
  const asset = file => '/static/webapp/ice-route/' + file + stamp;

  function invite(rink, date, picked) {
    const text = M.invitation(rink, date);
    const url = M.inviteUrl(rink, M.inviteSlot(rink, date, picked));
    const tg = root.Telegram?.WebApp;
    if (tg?.initData && tg.openTelegramLink) {
      tg.openTelegramLink('https://t.me/share/url?' + new URLSearchParams({ url, text }));
    } else if (navigator.share) {
      return navigator.share({ text, url });
    } else {
      return copy();
    }
  }

  async function copy() {
    const message = document.getElementById('ir-message');
    const note = document.getElementById('ir-notice');
    try {
      await navigator.clipboard.writeText(message.value);
      note.textContent = 'Приглашение скопировано';
    } catch {
      message.select();
      note.textContent = 'Текст выделен, скопируй его вручную';
    }
  }

  // Рисуем только выданные сервером награды. Даже полная коллекция помещается в 8 Мп.
  async function png(rinks, reward, signal) {
    const rows = M.collection(rinks).filter(r => r.badges.length);
    const canvas = document.createElement('canvas');
    canvas.width = 800;
    canvas.height = reward ? 920 : 320 + rows.length * 188;
    const ctx = canvas.getContext('2d');
    const text = (line, y, size, color = '#fff', display = false) => {
      ctx.fillStyle = color;
      ctx.font = display ? `${size}px "Dela Gothic One", sans-serif` : `600 ${size}px "Golos Text", sans-serif`;
      ctx.fillText(line, 44, y, 712);
    };
    async function draw(badge, x, y, size) {
      if (signal.aborted) throw new DOMException('Closed', 'AbortError');
      const image = new Image();
      image.src = asset(badge.file);
      await image.decode();
      ctx.drawImage(image, x, y, size, size);
    }

    await document.fonts.ready;
    ctx.fillStyle = '#0d1b26';
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    text('Glide · Ледовый маршрут', 75, 36, '#7fd7d8', true);
    if (reward) {
      const r = rinks[0];
      await draw(reward, 175, 130, 450);
      text(reward.title, 665, 45, '#fff', true);
      text(r.city + ' · ' + r.name, 730, 34);
      text('За ' + M.visits(reward.threshold), 790, 30, '#ffd451');
    } else {
      const s = M.stats(rinks);
      text('Моя коллекция', 152, 46, '#fff', true);
      text(`${rows.length} из ${rinks.length} катков  ·  ${M.awards(s.badges_unlocked)}`, 215, 32, '#ffd451');
      for (const [i, rink] of rows.entries()) {
        const y = 242 + i * 188;
        ctx.fillStyle = '#1d3243';
        ctx.fillRect(28, y, 744, 176);
        text(rink.city + ' · ' + rink.name, y + 38, 27);
        await Promise.all(rink.badges.map((b, j) => draw(b, 50 + j * 147, y + 51, 112)));
      }
    }
    text('glideclub.by', canvas.height - 30, 24, '#c3d2dc');
    const blob = await new Promise(resolve => canvas.toBlob(resolve, 'image/png'));
    if (!blob) throw new Error('png');
    return new File([blob], 'Glide.png', { type: 'image/png' });
  }

  root.IceRouteShare = { invite, copy, png, asset };
})(window);
