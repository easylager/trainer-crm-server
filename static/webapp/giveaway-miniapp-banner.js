/* Баннер «Розыгрыш коньков» в Mini App. Живёт только внутри #giveawayMiniappBannerMount.
   Грузится с defer после основного экрана. Любая ошибка: блок остаётся hidden. */
(function () {
  'use strict';
  var mount = document.getElementById('giveawayMiniappBannerMount');
  if (!mount) return;

  function ticketsWord(n) {
    var a = Math.abs(n) % 100;
    var b = a % 10;
    if (a > 10 && a < 20) return 'билетов';
    if (b === 1) return 'билет';
    if (b >= 2 && b <= 4) return 'билета';
    return 'билетов';
  }

  function subtitle(data) {
    if (data.joined !== true) return 'Сертификат 400 BYN · до 22 января';
    var n = data.tickets_count;
    if (typeof n !== 'number' || !isFinite(n) || n < 0) return 'Ты участвуешь · до 22 января';
    n = Math.floor(n);
    return 'Ты участвуешь · ' + n + ' ' + ticketsWord(n) + ' · до 22 января';
  }

  function render(data) {
    mount.innerHTML =
      '<div class="gwm-in">' +
        '<a class="gwm-link" href="/webapp/giveaway?from=home">' +
          '<img class="gwm-thumb" src="/static/webapp/giveaway-thumb.jpg?v=1" width="40" height="40" alt="" decoding="async">' +
          '<span class="gwm-txt">' +
            '<span class="gwm-title">Розыгрыш коньков</span>' +
            '<span class="gwm-sub"></span>' +
          '</span>' +
          '<span class="gwm-arrow" aria-hidden="true">›</span>' +
        '</a>' +
      '</div>';
    mount.querySelector('.gwm-sub').textContent = subtitle(data);
    var end = Date.parse(data.ends_at || '');
    if (end && Date.now() > end) return;
    mount.hidden = false;
  }

  function start() {
    var ctrl = typeof AbortController === 'function' ? new AbortController() : null;
    var timer = ctrl ? setTimeout(function () { ctrl.abort(); }, 6000) : null;
    var headers = {};
    try {
      var tg = window.Telegram && window.Telegram.WebApp;
      if (tg && tg.initData) headers['X-Telegram-Init-Data'] = tg.initData;
    } catch (e) { /* без Telegram: баннер как для нового человека */ }
    fetch('/api/webapp/client/giveaway/banner', {
      cache: 'no-store',
      credentials: 'same-origin',
      headers: headers,
      signal: ctrl ? ctrl.signal : undefined,
    }).then(function (r) {
      if (!r.ok) return null;
      return r.json();
    }).then(function (data) {
      if (timer) clearTimeout(timer);
      if (!data || data.visible !== true) return;
      render(data);
    }).catch(function () {
      if (timer) clearTimeout(timer);
    });
  }

  if (document.readyState === 'complete') start();
  else window.addEventListener('load', start, { once: true });
})();
