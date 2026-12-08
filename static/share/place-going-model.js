/**
 * «Я иду» на странице катка: какое состояние карточки честно следует из ответа сервера.
 *
 * «Ты идёшь» — только confirmed на действии go. Возврат на вкладку, перезагрузка и
 * рост общего счётчика сюда не входят: их нет среди аргументов.
 *
 * Browser: window.GlidePlaceGoing. Node: module.exports.
 */
(function (root, factory) {
  'use strict';
  var api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.GlidePlaceGoing = api;
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';

  function viewForTicket(ticket) {
    var status = ticket && ticket.status;
    var action = ticket && ticket.action;
    if (status === 'pending') return 'pending';
    if (status === 'confirmed' && action === 'go') return 'done';
    return 'idle';
  }

  /**
   * Два билета по отдельности. Неподтверждённый ungo не закрывает уже подтверждённый go.
   */
  function viewForTickets(goTicket, ungoTicket) {
    if (ungoTicket && ungoTicket.status === 'confirmed') return 'idle';
    if (goTicket && goTicket.status === 'confirmed') return 'done';
    if ((goTicket && goTicket.status === 'pending') || (ungoTicket && ungoTicket.status === 'pending')) {
      return 'pending';
    }
    return 'idle';
  }

  /**
   * Подтверждённое «Ты идёшь» не переводим в ожидание повторным «Я иду».
   * «Передумал» по-прежнему можно нажать.
   */
  function keepConfirmedGo(stored, action, sessionId) {
    return !!(
      stored &&
      String(stored.sid) === String(sessionId) &&
      stored.settled === 'done' &&
      action === 'go'
    );
  }

  function viewBeforeStatus(stored) {
    if (!stored) return 'idle';
    if (stored.settled === 'done') return 'done';
    return 'pending';
  }

  var POLL_MS = 2000;
  var POLL_MAX_MS = 30000;
  var POLL_LIMIT_MS = 30 * 60 * 1000;

  function nextPollDelay(previous, failed) {
    if (!failed) return POLL_MS;
    var prev = previous || POLL_MS;
    return Math.min(prev * 2, POLL_MAX_MS);
  }

  function pollStillOpen(since, now, limit) {
    var cap = limit || POLL_LIMIT_MS;
    if (since === undefined || since === null) return true;
    return (now - since) < cap;
  }

  /**
   * Обычный клик уходит в этой вкладке. Cmd/Ctrl/Shift/Alt и средняя кнопка — как ссылка.
   */
  function opensInThisTab(event) {
    if (!event) return true;
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return false;
    if (event.button && event.button !== 0) return false;
    return true;
  }

  return {
    viewForTicket: viewForTicket,
    viewForTickets: viewForTickets,
    viewBeforeStatus: viewBeforeStatus,
    keepConfirmedGo: keepConfirmedGo,
    nextPollDelay: nextPollDelay,
    pollStillOpen: pollStillOpen,
    opensInThisTab: opensInThisTab,
  };
});
