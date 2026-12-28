// Loads the real app.js into a minimal fake DOM: poll backoff, per-event isolation and the List tab lock.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../../src/n6705c_seq/web/app.js'), 'utf8');
const flush = () => new Promise(resolve => setImmediate(resolve));

class El {
  constructor() { Object.assign(this, { dataset: {}, hidden: false, disabled: true, textContent: '', listeners: {} }); }
  addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
  setAttribute() {}
  matches() { return false; }
  querySelectorAll() { return []; }
}

// `polls` scripts the replies of api.poll() in order: an Error rejects, an array resolves.
async function setup({ polls = [], code = source } = {}) {
  const els = {};
  const get = id => els[id] ||= new El();
  const dialog = get('result-dialog');
  const notice = get('run-notice');
  notice.hidden = true;
  const timers = [];
  const ctx = {
    console, Promise,
    document: { documentElement: {}, title: '', getElementById: get, querySelectorAll: () => [] },
    addEventListener: (type, fn) => { if (type === 'pywebviewready') ctx.boot = fn; },
    setTimeout: (fn, ms) => timers.push({ fn, ms }),
    matchMedia: () => ({ matches: false }),
    pywebview: { api: {
      poll: async () => {
        const reply = polls.shift() ?? [];
        if (reply instanceof Error) throw reply;
        return reply;
      },
      strings: async () => ({ lang: 'en', strings: {} }),
      config: async () => ({ resources: ['', ''], demo: true }),
      selftest_report: async () => {},
    } },
  };
  ctx.window = ctx;
  dialog.open = false;
  dialog.shown = [];
  dialog.showModal = function () { this.open = true; this.shown.push(get('result-text').textContent); };
  dialog.close = function () { this.open = false; };
  vm.createContext(ctx);
  vm.runInContext(code, ctx, { filename: 'app.js' });
  await ctx.boot();
  await flush();
  return {
    App: ctx.App, els, dialog, polls,
    delay: () => timers.at(-1)?.ms,
    pending: () => timers.length,
    async tick() { await timers.shift().fn(); await flush(); },
  };
}

const dismiss = t => { t.dialog.open = false; };
const down = () => new Error('bridge gone');

test('failed polls back off from 100 ms to a 5 s cap and report once', async () => {
  const t = await setup({ polls: Array.from({ length: 10 }, down) });
  const delays = [t.delay()];
  for (let i = 0; i < 8; i++) {
    dismiss(t);
    await t.tick();
    delays.push(t.delay());
  }
  assert.deepEqual(delays, [100, 200, 400, 800, 1600, 3200, 5000, 5000, 5000]);
  assert.deepEqual(t.dialog.shown, ['bridge gone']);
  assert.equal(t.pending(), 1);
});

test('a successful poll resets the backoff and re-arms the error', async () => {
  const t = await setup({ polls: [down(), down(), [], down(), down()] });
  dismiss(t);
  await t.tick();
  await t.tick();
  assert.equal(t.delay(), 100);
  await t.tick();
  assert.equal(t.delay(), 100);
  await t.tick();
  assert.equal(t.delay(), 200);
  assert.deepEqual(t.dialog.shown, ['bridge gone', 'bridge gone']);
});

test('a throwing handler does not drop later events or stop polling', async () => {
  const t = await setup();
  const seen = [];
  t.App.on('boom', () => { throw new Error('handler failed'); });
  t.App.on('after', value => seen.push(value));
  t.polls.push([['boom'], ['after', 1]], [['after', 2]]);
  await t.tick();
  assert.deepEqual(seen, [1]);
  assert.deepEqual(t.dialog.shown, ['handler failed']);
  assert.equal(t.delay(), 100);
  await t.tick();
  assert.deepEqual(seen, [1, 2]);
});

test('the List tab follows LIST_VERIFIED once the bridge is ready', async () => {
  assert.equal((await setup()).els['tab-list'].disabled, false);
  const locked = source.replace('const LIST_VERIFIED = true', 'const LIST_VERIFIED = false');
  assert.notEqual(locked, source);
  assert.equal((await setup({ code: locked })).els['tab-list'].disabled, true);
});

test('unlocking at startup does not override an E36441A kind event', async () => {
  const t = await setup({ polls: [[['kind', 'E36441A']]] });
  assert.equal(t.els['tab-list'].disabled, true);
});
