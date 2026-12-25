/**
 * Розыгрыш: забаненный участник видит «Участие приостановлено», ref из ссылки-приглашения
 * запоминается в localStorage до вступления, после успешного входа «Готово» не висит.
 * vm + заглушка DOM, jsdom в репозитории нет.
 * Run: node --test tests/js/giveaway-ban-and-ref.test.js
 */
'use strict';

const { describe, it } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const WEBAPP = path.join(__dirname, '../../static/webapp');
const html = fs.readFileSync(path.join(WEBAPP, 'giveaway.html'), 'utf8');
const code = fs.readFileSync(path.join(WEBAPP, 'giveaway.js'), 'utf8');
const REF_KEY = 'glide_giveaway_ref_v1';

function makeEl(id) {
  const cls = new Set();
  const listeners = {};
  return {
    id, hidden: false, textContent: '', value: '', disabled: false, style: {},
    classList: {
      add: (c) => cls.add(c), remove: (c) => cls.delete(c), contains: (c) => cls.has(c),
      toggle: (c, f) => { if (f === undefined ? !cls.has(c) : f) cls.add(c); else cls.delete(c); },
    },
    setAttribute() {}, getAttribute: () => null,
    addEventListener: (type, fn) => { (listeners[type] = listeners[type] || []).push(fn); },
    removeEventListener() {}, focus() {},
    dispatch(type, ev) { (listeners[type] || []).forEach((fn) => fn(ev || { preventDefault() {} })); },
  };
}

const tick = () => new Promise((r) => setImmediate(r));

/** opts: search, startParam, storage (объект), state (ответ GET), post (ответ POST). */
async function open(opts = {}) {
  const ids = [...html.matchAll(/\bid="([^"]+)"/g)].map((m) => m[1]);
  const els = {};
  ids.forEach((id) => { els[id] = makeEl(id); });
  [...html.matchAll(/<[^>]+\bid="([^"]+)"[^>]*>/g)].forEach((m) => {
    if (/\shidden(\s|>|=)/.test(m[0])) els[m[1]].hidden = true;
  });
  const store = Object.assign({}, opts.storage || {});
  const posts = [];
  const ok = (body) => Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(body) });
  const window = {
    Telegram: { WebApp: { initData: 'signed', initDataUnsafe: opts.startParam ? { start_param: opts.startParam } : {}, ready() {}, expand() {} } },
    localStorage: {
      getItem: (k) => (k in store ? store[k] : null),
      setItem: (k, v) => { store[k] = String(v); },
      removeItem: (k) => { delete store[k]; },
    },
    addEventListener() {},
  };
  const document = {
    getElementById: (id) => els[id] || null,
    body: makeEl('body'),
    addEventListener() {},
    hidden: false,
  };
  const ctx = {
    window, document, URLSearchParams,
    location: { search: opts.search || '', href: '' },
    history: { length: 1 },
    navigator: {},
    setInterval: () => 0, clearInterval() {},
    fetch: (url, init) => {
      if (init && init.method === 'POST') {
        posts.push(JSON.parse(init.body));
        return ok(opts.post || opts.state);
      }
      return ok(opts.state);
    },
  };
  ctx.globalThis = ctx;
  vm.createContext(ctx);
  vm.runInContext(code, ctx);
  await tick(); await tick();
  return { els, store, posts };
}

const openState = (over = {}) => Object.assign({
  phase: 'open', ended: false, registered: false, disqualified: false,
  starts_at: '2026-12-20T00:00:00+03:00', ends_at: '2099-01-22T23:59:59+03:00',
  can_edit_nick: true, chances: 1,
}, over);

async function submitNick(r, nick) {
  r.els.nickInput.value = nick;
  r.els.nickForm.dispatch('submit');
  await tick(); await tick(); await tick();
}

describe('розыгрыш: бан', () => {
  it('забаненный не видит «Ты в розыгрыше», шансы, задания, форму и рефералку', async () => {
    const r = await open({ state: openState({ registered: true, instagram: 'fan.one', disqualified: true, referral_link: 'https://t.me/x' }) });
    assert.equal(r.els.banCard.hidden, false);
    assert.equal(r.els.playCard.hidden, true);
    assert.equal(r.els.tasksCard.hidden, true);
    assert.equal(r.els.ideaCard.hidden, true);
    assert.equal(r.els.joinCard.hidden, true);
    assert.equal(r.els.summaryCard.hidden, true);
  });

  it('обычный участник блок бана не видит', async () => {
    const r = await open({ state: openState({ registered: true, instagram: 'fan.one' }) });
    assert.equal(r.els.banCard.hidden, true);
    assert.equal(r.els.playCard.hidden, false);
    assert.equal(r.els.statusBadge.textContent, 'Ты в розыгрыше');
  });

  it('тексты блока бана без длинного тире', () => {
    const block = /<section class="gw-card" id="banCard"[\s\S]*?<\/section>/.exec(html)[0];
    assert.match(block, /Участие приостановлено/);
    assert.match(block, /Этот аккаунт снят с розыгрыша\. Если думаешь, что это ошибка, напиши нам в/);
    assert.doesNotMatch(block, /—/);
  });
});

describe('розыгрыш: ref в localStorage', () => {
  it('?ref= сохраняется, и при вступлении позже без ref в адресе уходит сохранённый', async () => {
    const first = await open({ search: '?ref=7820123456', state: openState() });
    assert.equal(first.store[REF_KEY], '7820123456');
    const later = await open({ search: '?from=home', storage: first.store, state: openState(), post: openState({ registered: true, instagram: 'fan.two' }) });
    await submitNick(later, 'fan.two');
    assert.equal(later.posts.length, 1);
    assert.equal(later.posts[0].ref, '7820123456');
    assert.equal(later.store[REF_KEY], undefined);
    assert.equal(later.els.formStatus.textContent, '');
  });

  it('start_param giveaway_ref_ тоже сохраняется', async () => {
    const r = await open({ startParam: 'giveaway_ref_555', state: openState() });
    assert.equal(r.store[REF_KEY], '555');
  });

  it('ref из адреса важнее сохранённого', async () => {
    const r = await open({ search: '?ref=111', storage: { [REF_KEY]: '222' }, state: openState(), post: openState({ registered: true, instagram: 'fan.two' }) });
    await submitNick(r, 'fan.two');
    assert.equal(r.posts[0].ref, '111');
  });

  it('если человек уже вступил, сохранённый ref стирается', async () => {
    const r = await open({ storage: { [REF_KEY]: '222' }, state: openState({ registered: true, instagram: 'fan.one' }) });
    assert.equal(r.store[REF_KEY], undefined);
  });

  it('битый сохранённый ref не отправляется', async () => {
    const r = await open({ storage: { [REF_KEY]: 'abc' }, state: openState(), post: openState({ registered: true, instagram: 'fan.two' }) });
    await submitNick(r, 'fan.two');
    assert.equal('ref' in r.posts[0], false);
  });
});

describe('розыгрыш: тексты', () => {
  it('нет «конкурс», «билет», «Готово» в видимых текстах экрана', () => {
    const visible = html.replace(/<!--[\s\S]*?-->/g, '');
    assert.doesNotMatch(visible, /конкурс|билет/i);
    assert.doesNotMatch(visible, /—/);
    assert.doesNotMatch(code, /конкурс|билет|Готово/i);
  });

  it('шансы склоняются по-русски: 1 шанс, 3 шанса, 5 шансов, 11 шансов, 21 шанс', async () => {
    const cases = [[1, 'шанс'], [2, 'шанса'], [3, 'шанса'], [5, 'шансов'], [11, 'шансов'], [21, 'шанс'], [22, 'шанса']];
    for (const [n, word] of cases) {
      const r = await open({ state: openState({ registered: true, instagram: 'fan.one', chances: n }) });
      assert.equal(r.els.chancesOf.textContent, word, String(n));
    }
  });
});


describe('розыгрыш: идея для Glide', () => {
  it('до вступления видна подсказка, отправка недоступна', async () => {
    const r = await open({ state: openState() });
    assert.equal(r.els.ideaCard.hidden, false);
    assert.equal(r.els.ideaForm.hidden, true);
    assert.match(r.els.ideaHint.textContent, /Instagram/);
    r.els.ideaForm.dispatch('submit');
    assert.equal(r.posts.length, 0);
  });

  it('после отклонения можно отправить новую идею, двойной тап даёт один шанс', async () => {
    const member = { registered: true, instagram: 'fan.one', base_max_chances: 6 };
    const r = await open({
      state: openState({ ...member, base_chances: 5, chances: 10, tasks: { idea: { rejected: true } } }),
      post: openState({ ...member, base_chances: 6, chances: 11, tasks: { idea: { done: true } } }),
    });
    assert.equal(r.els.ideaForm.hidden, false);
    assert.match(r.els.ideaHint.textContent, /отклонили/);
    r.els.ideaInput.value = 'ок';
    r.els.ideaForm.dispatch('submit');
    assert.equal(r.posts.length, 0);
    assert.match(r.els.ideaError.textContent, /15/);
    r.els.ideaInput.value = '  Добавь  \n фильтр по цене  ';
    r.els.ideaForm.dispatch('submit');
    r.els.ideaForm.dispatch('submit');
    assert.equal(r.els.ideaSubmit.disabled, true);
    await tick();
    assert.deepEqual(r.posts, [{ idea: 'Добавь фильтр по цене' }]);
    assert.equal(r.els.ideaForm.hidden, true);
    assert.equal(r.els.ideaCheck.classList.contains('is-on'), true);
    assert.equal(r.els.chancesNum.textContent, '11');
    assert.equal(r.els.baseTasksLine.textContent, 'Задания: 6 из 6');
    assert.equal(r.els.chancesFill.style.width, '100%');
  });

  it('после дедлайна видно итог, форма скрыта', async () => {
    const r = await open({ state: openState({
      registered: true, phase: 'ended', ended: true, tasks: { idea: { done: true } },
    }) });
    assert.equal(r.els.ideaCard.hidden, true);
    assert.equal(r.els.sumIdea.textContent, 'Идея для Glide: засчитана');
  });

  it('админка показывает идею как текст и отклоняет только ту, которую видел админ', async () => {
    const page = fs.readFileSync(path.join(WEBAPP, 'admin-giveaway.html'), 'utf8');
    const shared = fs.readFileSync(path.join(WEBAPP, 'admin-analytics-shared.js'), 'utf8');
    const els = {};
    const document = { getElementById: (id) => (els[id] ||= makeEl(id)) };
    const window = { confirm: () => true };
    const item = {
      id: 1, instagram: 'fan.one', chances: 2, tasks: { idea: 1 },
      idea: { id: 7, text: '<img src=x onerror=alert(1)> & тест', active: true },
    };
    const posts = [];
    const ctx = vm.createContext({
      window, document,
      fetch: async (url, opts) => {
        if (opts.method === 'POST') {
          posts.push(url);
          return { ok: true, json: async () => ({
            item: { ...item, chances: 1, tasks: { idea: 0 }, idea: { ...item.idea, active: false } },
            notified: true,
          }) };
        }
        return { ok: true, json: async () => ({ items: [item] }) };
      },
    });
    vm.runInContext(shared, ctx);
    vm.runInContext(page.match(/<script>([\s\S]*?)<\/script>/)[1], ctx);
    await tick();
    assert.doesNotMatch(els.list.innerHTML, /<img/);
    assert.match(els.list.innerHTML, /&lt;img src=x onerror=alert\(1\)&gt; &amp; тест/);
    assert.match(els.list.innerHTML, /Отклонить идею/);
    const attrs = { 'data-id': '1', 'data-act': 'rejectIdea', 'data-idea': '7' };
    const button = { closest() { return this; }, getAttribute: (name) => attrs[name] };
    els.list.dispatch('click', { target: button });
    await tick();
    assert.deepEqual(posts, ['/api/webapp/admin/giveaway/1/ideas/7/reject']);
    assert.doesNotMatch(els.list.innerHTML, /Отклонить идею/);
    assert.match(els.list.innerHTML, /Идея отклонена/);
  });
});
