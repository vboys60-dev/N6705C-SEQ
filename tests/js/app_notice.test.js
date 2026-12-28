// Loads the real app.js into a minimal fake DOM: the running notice must never block the Stop button.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const WEB = path.join(__dirname, '../../src/n6705c_seq/web');
const source = fs.readFileSync(path.join(WEB, 'app.js'), 'utf8');
const flush = () => new Promise(resolve => setImmediate(resolve));

class El {
  constructor(props = {}) {
    Object.assign(this, { dataset: {}, hidden: false, disabled: false, textContent: '', listeners: {} }, props);
  }
  set innerHTML(value) { throw new Error(`innerHTML is forbidden: ${value}`); }
  addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
  setAttribute() {}
  matches() { return false; }
  querySelectorAll() { return []; }
  click() { for (const fn of this.listeners.click || []) fn(); }
}

async function setup({ notice = true } = {}) {
  const els = {};
  for (const id of ['result-title', 'result-text', 'btn-lang', 'btn-off', 'btn-test', 'btn-scan', 'pick-0', 'pick-1',
    'res-0', 'res-1', 'chk-demo', 'tab-seq', 'tab-list']) els[id] = new El();
  if (notice) {
    els['run-notice'] = new El({ hidden: true });
    els['run-notice-text'] = new El();
    els['run-notice-close'] = new El();
  }
  const modals = [];
  const dialog = els['result-dialog'] = new El({
    open: false,
    showModal() { this.open = true; modals.push([this.dataset.kind, els['result-title'].textContent, els['result-text'].textContent]); },
    // Like the browser: `open` drops at once, the close event is delivered later.
    close() {
      if (!this.open) return;
      this.open = false;
      setImmediate(() => { for (const fn of this.listeners.close || []) fn(); });
    },
  });
  // Stands for the Stop button seq.js renders while running: a modal dialog makes it inert.
  let stops = 0;
  const stop = { click() { if (!dialog.open) stops++; } };
  const queue = [], timers = [];
  const ctx = {
    console, Promise, setImmediate,
    document: {
      documentElement: {}, title: '',
      getElementById: id => els[id] ?? null,
      querySelectorAll: () => [],
    },
    addEventListener: (type, fn) => { if (type === 'pywebviewready') ctx.boot = fn; },
    setTimeout: fn => timers.push(fn),
    matchMedia: () => ({ matches: false }),
    pywebview: { api: {
      poll: async () => queue.splice(0),
      strings: async () => ({ lang: 'en', strings: {} }),
      config: async () => ({ resources: ['', ''], demo: true }),
      selftest_report: async () => {},
    } },
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  vm.runInContext(source, ctx, { filename: 'app.js' });
  await ctx.boot();
  await flush();
  let seq = 0;
  return {
    els, dialog, modals, stop, App: ctx.App, window: ctx,
    stops: () => stops,
    state: name => ['state', { state: name, gen: 0, seq: seq++ }],
    async poll(...events) { queue.push(...events); await timers.shift()(); await flush(); },
  };
}

const result = (kind, title, text) => ['result', kind, title, text];

test('warnings during power accumulate in the notice and never open a modal', async () => {
  const t = await setup();
  await t.poll(t.state('power'), result('warning', 'Run', 'first'), result('warning', 'Run', 'second'));
  assert.equal(t.modals.length, 0);
  assert.equal(t.els['run-notice'].hidden, false);
  const text = t.els['run-notice-text'].textContent;
  assert.ok(text.indexOf('first') >= 0 && text.indexOf('second') > text.indexOf('first'), text);
  t.stop.click();
  assert.equal(t.stops(), 1);
});

test('an error while idle still opens the modal and queues behind it', async () => {
  const t = await setup();
  await t.poll(t.state('idle'), result('error', 'Run', 'boom'), result('error', 'Run', 'again'));
  assert.deepEqual(t.modals, [['error', 'Run', 'boom']]);
  assert.equal(t.els['run-notice'].hidden, true);
  t.dialog.close();
  await flush();
  assert.deepEqual(t.modals[1], ['error', 'Run', 'again']);
});

test('markup is shown as plain text', async () => {
  const t = await setup();
  await t.poll(t.state('power'), result('warning', '<b>Run</b>', '<img src=x onerror=alert(1)>'));
  assert.ok(t.els['run-notice-text'].textContent.includes('<b>Run</b>'));
  assert.ok(t.els['run-notice-text'].textContent.includes('<img src=x onerror=alert(1)>'));
});

test('without the notice element the modal is the fallback', async () => {
  const t = await setup({ notice: false });
  await t.poll(t.state('power'), result('warning', 'Run', 'careful'));
  assert.deepEqual(t.modals, [['warning', 'Run', 'careful']]);
});

test('entering power clears the old notice and closes the open modal', async () => {
  const t = await setup();
  await t.poll(t.state('idle'), result('warning', 'Run', 'stale'),
    result('info', 'Run', 'open'), result('info', 'Run', 'queued 1'), result('info', 'Run', 'queued 2'));
  assert.equal(t.dialog.open, true);
  await t.poll(t.state('power'));
  assert.equal(t.dialog.open, false);
  const text = t.els['run-notice-text'].textContent;
  assert.ok(!text.includes('stale'), text);
  // Unseen queued messages move to the notice instead of being stranded or reopening a modal.
  assert.ok(text.includes('queued 1') && text.includes('queued 2'), text);
  assert.equal(t.modals.length, 1);
  t.stop.click();
  assert.equal(t.stops(), 1);
  await t.poll(t.state('idle'), t.state('power'));
  assert.equal(t.els['run-notice-text'].textContent, '');
  assert.equal(t.els['run-notice'].hidden, true);
});

test('the close button hides and clears the notice', async () => {
  const t = await setup();
  await t.poll(t.state('power'), result('warning', 'Run', 'careful'));
  assert.equal(t.els['run-notice'].hidden, false);
  t.els['run-notice-close'].click();
  assert.equal(t.els['run-notice'].hidden, true);
  assert.equal(t.els['run-notice-text'].textContent, '');
});

// list.js only refits on width changes; the notice changes the panel height, so app.js must ask.
test('showing and closing the notice refits the List panel', async () => {
  const t = await setup();
  const fits = [];
  t.els['list-tab'] = new El();
  t.window.fitZoom = panel => fits.push([panel === t.els['list-tab'], t.els['run-notice'].hidden]);
  await t.poll(t.state('power'), result('warning', 'Run', 'careful'));
  assert.deepEqual(fits.at(-1), [true, false]);
  t.els['run-notice-close'].click();
  assert.deepEqual(fits.at(-1), [true, true]);
});
