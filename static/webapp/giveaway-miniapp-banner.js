/* Баннер «Розыгрыш коньков» в Mini App. Живёт только внутри #giveawayMiniappBannerMount.
   Грузится с defer после основного экрана. Любая ошибка: блок остаётся hidden. */
(function () {
  'use strict';
  var DISMISS_KEY = 'glide_giveaway_miniapp_banner_dismissed_v1';
  var mount = document.getElementById('giveawayMiniappBannerMount');
  if (!mount) return;

  function dismissed() {
    try { return localStorage.getItem(DISMISS_KEY) === '1'; } catch (e) { return false; }
  }
  if (dismissed()) return;

  function render(endsAt) {
    mount.innerHTML =
      '<div class="gwm-in">' +
        '<a class="gwm-link" href="/webapp/giveaway">' +
          '<img class="gwm-thumb" src="/static/webapp/giveaway-thumb.jpg?v=1" width="40" height="40" alt="" decoding="async">' +
          '<span class="gwm-txt">' +
            '<span class="gwm-title">Розыгрыш коньков</span>' +
            '<span class="gwm-sub">Сертификат 400 BYN · до 22 января</span>' +
          '</span>' +
          '<span class="gwm-arrow" aria-hidden="true">›</span>' +
        '</a>' +
        '<button type="button" class="gwm-x" aria-label="Скрыть розыгрыш">×</button>' +
      '</div>';
    var x = mount.querySelector('.gwm-x');
    if (x) {
      x.addEventListener('click', function (ev) {
        ev.preventDefault();
        ev.stopPropagation();
        mount.hidden = true;
        try { localStorage.setItem(DISMISS_KEY, '1'); } catch (e) { /* без памяти скроется до перезагрузки */ }
      });
    }
    var end = Date.parse(endsAt || '');
    if (end && Date.now() > end) return;
    mount.hidden = false;
  }

  function start() {
    var ctrl = typeof AbortController === 'function' ? new AbortController() : null;
    var timer = ctrl ? setTimeout(function () { ctrl.abort(); }, 6000) : null;
    fetch('/api/webapp/client/giveaway/banner', {
      cache: 'no-store',
      credentials: 'same-origin',
      signal: ctrl ? ctrl.signal : undefined,
    }).then(function (r) {
      if (!r.ok) return null;
      return r.json();
    }).then(function (data) {
      if (timer) clearTimeout(timer);
      if (!data || data.visible !== true) return;
      render(data.ends_at);
    }).catch(function () {
      if (timer) clearTimeout(timer);
    });
  }

  if (document.readyState === 'complete') start();
  else window.addEventListener('load', start, { once: true });
})();
