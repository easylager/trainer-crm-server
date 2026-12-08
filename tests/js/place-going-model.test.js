/**
 * «Я иду»: состояние карточки следует только из ответа о токене.
 * Run: node --test tests/js/place-going-model.test.js
 */
'use strict';

const { describe, it } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('path');

const G = require('../../static/share/place-going-model.js');
const placeShare = fs.readFileSync(
  path.resolve(__dirname, '../../static/share/place-share.js'),
  'utf8',
);

describe('place going ticket', () => {
  it('stays idle until this visitor’s go ticket is confirmed', () => {
    assert.equal(G.viewForTicket(null), 'idle');
    assert.equal(G.viewForTicket({ status: 'absent' }), 'idle');
    assert.equal(G.viewForTicket({ status: 'pending', action: 'go' }), 'pending');
    assert.equal(G.viewForTicket({ status: 'expired', action: 'go' }), 'idle');
    assert.equal(G.viewForTicket({ status: 'confirmed', action: 'go' }), 'done');
  });

  it('undo stays on the wait state until the bot confirms, then returns to idle', () => {
    assert.equal(G.viewForTicket({ status: 'pending', action: 'ungo' }), 'pending');
    assert.equal(G.viewForTicket({ status: 'confirmed', action: 'ungo' }), 'idle');
    assert.equal(G.viewForTicket({ status: 'expired', action: 'ungo' }), 'idle');
  });

  it('does not take a public count or a focus event as confirmation', () => {
    assert.equal(G.viewForTicket({ status: 'pending', action: 'go', count: 4 }), 'pending');
    assert.equal(G.viewForTicket.length, 1);
    assert.doesNotMatch(placeShare, /confirmGoingBack/);
    assert.doesNotMatch(placeShare, /visibilitychange/);
    assert.doesNotMatch(placeShare, /countAt/);
    assert.match(placeShare, /going-tickets\/status/);
  });

  it('keeps a confirmed go until that ungo ticket is confirmed', () => {
    const go = { status: 'confirmed', action: 'go' };
    assert.equal(G.viewForTickets(go, { status: 'pending', action: 'ungo' }), 'done');
    assert.equal(G.viewForTickets(go, { status: 'absent' }), 'done');
    assert.equal(G.viewForTickets(go, { status: 'confirmed', action: 'ungo' }), 'idle');
    assert.equal(G.viewForTickets({ status: 'pending', action: 'go' }, null), 'pending');
  });

  it('does not drop a confirmed go back to waiting', () => {
    const done = { sid: '7', settled: 'done' };
    assert.equal(G.keepConfirmedGo(done, 'go', '7'), true);
    assert.equal(G.keepConfirmedGo(done, 'ungo', '7'), false);
    assert.equal(G.keepConfirmedGo({ sid: '7', settled: null }, 'go', '7'), false);
    assert.equal(G.keepConfirmedGo(done, 'go', '8'), false);
    assert.match(placeShare, /keepConfirmedGo/);
  });

  it('does not flash idle before the server answers a known card', () => {
    assert.equal(G.viewBeforeStatus(null), 'idle');
    assert.equal(G.viewBeforeStatus({ settled: 'done' }), 'done');
    assert.equal(G.viewBeforeStatus({ settled: null }), 'pending');
    assert.match(placeShare, /viewBeforeStatus/);
    assert.doesNotMatch(placeShare, /settled === 'done' \? 'idle'/);
    assert.doesNotMatch(placeShare, /status\?k=/);
    assert.match(placeShare, /X-Going-Go/);
  });

  it('backs off polling and stops after the wait window', () => {
    assert.equal(G.nextPollDelay(2000, false), 2000);
    assert.equal(G.nextPollDelay(2000, true), 4000);
    assert.equal(G.nextPollDelay(20000, true), 30000);
    assert.equal(G.pollStillOpen(0, 1000, 30 * 60 * 1000), true);
    assert.equal(G.pollStillOpen(0, 30 * 60 * 1000, 30 * 60 * 1000), false);
    assert.match(placeShare, /nextPollDelay/);
    assert.match(placeShare, /pollStillOpen/);
  });

  it('leaves modified clicks on the link', () => {
    assert.equal(G.opensInThisTab({ button: 0 }), true);
    assert.equal(G.opensInThisTab({ button: 0, metaKey: true }), false);
    assert.equal(G.opensInThisTab({ button: 0, ctrlKey: true }), false);
    assert.equal(G.opensInThisTab({ button: 1 }), false);
    assert.equal(G.opensInThisTab({ button: 0, shiftKey: true }), false);
    assert.match(placeShare, /opensInThisTab/);
    assert.match(placeShare, /auxclick/);
  });
});
