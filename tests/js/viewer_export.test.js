// Viewer export: fetch failures abort, click handlers never reject, file names are safe.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const html = fs.readFileSync(path.join(__dirname, '../../src/n6705c_seq/analysis/web/viewer.html'), 'utf8');
function slice(from, to, ctx, expose = '') {
  const start = html.indexOf(from), end = html.indexOf(to, start);
  assert.ok(start >= 0 && end > start, `markers not found: ${from} .. ${to}`);
  return vm.runInContext(html.slice(start, end) + `\n;({ ${expose} })`, ctx);
}
const fail = () => { throw new Error('HTTP 503'); };

// Real data layer (ensureRawWindow / serverBuckets / prepareExportData) with a failing or fake apiFetch.
function dataLayer({ buckets = false, apiFetch = async () => fail(), markers = false } = {}) {
  const trace = { key: 'v1', kind: 'V', ch: 1, visible: true };
  const ctx = vm.createContext({
    console: { error: () => {} },
    state: { offsetMode: false, offsetMaxLimit: 0, traces: [trace], markers: [], handle: 'h', nRecords: 10, tint: 1,
      marker1: markers ? 2 : null, marker2: null },
    apiFetch, splitBinary: x => x, f32View: () => new Float32Array(1),
    useBuckets: () => false, nKeysOfHandle: () => 2, handleOf: () => 'h',
    scheduleRedraw: () => {}, flashMessage: () => {}, T: k => k, lastStatsSig: null,
    refreshStats: async () => true, N_BUCKETS: 1,
  });
  ctx.computeViewBuckets = () => buckets ? ctx.serverBuckets(trace, 0, 9, 1, 0) : ctx.ensureRawWindow('h', 10, 0, 9);
  return { ctx, ...slice('function qs(params){', 'function showParseProgress(', ctx, 'ensureExportData') };
}

for (const [name, opt] of [['ensureRawWindow', {}], ['serverBuckets', { buckets: true }], ['marker point', { markers: true }]]) {
  test(`export preparation rejects when the ${name} fetch fails`, async () => {
    await assert.rejects(dataLayer(opt).ensureExportData(), /HTTP 503/);
  });
}

test('a failure of a request made under old settings is retried, not reported', async () => {
  let calls = 0;
  let t;
  t = dataLayer({ apiFetch: async () => {
    if (++calls === 1) { t.ctx.state.offsetMode = true; fail(); }
    return { meta: { lo: 0, hi: 9, layout: [] } };
  } });
  assert.equal(await t.ensureExportData(), true);
  assert.equal(calls, 2);
});

const HANDLERS = {
  exportImageBtn: '// HTML 報告匯出',
  exportReportBtn: '// 滑鼠停留在左／右軸邊界時',
  exportJsonBtn: '// CSV 匯出：依所選區間',
};
// Runs the real click handler; `over` replaces any collaborator.
async function click(id, over = {}, canvas = {}) {
  const saves = [], flashes = [];
  let handler;
  const off = { width: 10, height: 10, toBlob: cb => cb(new Blob(['png'])), toDataURL: () => 'data:image/png;base64,AA==', ...canvas };
  const ctx = vm.createContext({
    Blob,
    state: { loaded: true, markers: [] },
    document: { getElementById: x => ({ value: 'normal', addEventListener: (_, fn) => { if (x === id) handler = fn; } }) },
    ensureExportData: async () => true,
    renderExportCanvasFull: () => off, renderChartForExport: () => off,
    EXPORT_THEMES: { normal: { labelKey: 'themeNormal' } },
    buildReportHtml: () => '<html></html>', printColor: c => c, invertHex: c => c,
    markerValues: () => ({}), exportBaseName: () => 'x',
    saveBlob: async (...args) => { saves.push(args); return true; },
    flashMessage: msg => flashes.push(msg), T: k => k,
    ...over,
  });
  slice(`document.getElementById('${id}').addEventListener`, HANDLERS[id], ctx);
  await handler();
  await new Promise(resolve => setImmediate(resolve));
  return { saves, flashes };
}

for (const id of Object.keys(HANDLERS)) {
  test(`${id}: saves on success`, async () => {
    assert.equal((await click(id)).saves.length, 1);
  });
  test(`${id}: a preparation failure is shown and nothing is saved`, async () => {
    const r = await click(id, { ensureExportData: async () => fail() });
    assert.deepEqual(r.flashes, ['exportFailedPrefixHTTP 503']);
    assert.equal(r.saves.length, 0);
  });
  test(`${id}: an exception after preparation is shown, not thrown`, async () => {
    const r = await click(id, { exportBaseName: fail });
    assert.deepEqual(r.flashes, ['exportFailedPrefixHTTP 503']);
    assert.equal(r.saves.length, 0);
  });
}

for (const id of ['exportImageBtn', 'exportReportBtn']) {
  test(`${id}: a blank data:, canvas is refused`, async () => {
    // What browsers return for a zero-sized or over-limit canvas.
    const r = await click(id, {}, { toDataURL: () => 'data:,', toBlob: cb => cb(null) });
    assert.deepEqual(r.flashes, ['msgImageExportFailed']);
    assert.equal(r.saves.length, 0);
  });
}

function baseName(fileName, caseName = '') {
  const ctx = vm.createContext({ state: { fileName, caseName } });
  return slice('function exportBaseName(){', 'function hexToRgb(', ctx, 'exportBaseName').exportBaseName();
}

test('exportBaseName replaces every / \\ : and other unsafe characters in both parts', () => {
  assert.equal(baseName('a:b/c\\d.dlog'), 'a_b_c_d');
  assert.equal(baseName('r:1.dlog', ' x//y\\\\z::*?"<>|\n\u0000 '), 'x__y__z' + '_'.repeat(10) + '_r_1'); // 10 replaced characters, then the separator
  assert.equal(baseName('run.DLOG', '案件'), '案件_run');
  assert.equal(baseName(''), 'dlog');
});

test('exportBaseName truncates to 120 code points without splitting surrogate pairs', () => {
  for (const ch of ['a', '案', '😀', '𠮷']) {
    assert.equal(baseName('run.dlog', ch.repeat(300)), ch.repeat(120));
    assert.equal(baseName(ch.repeat(300) + '.dlog'), ch.repeat(120));
  }
  const mixed = baseName('run.dlog', 'a' + '😀'.repeat(200));
  assert.equal(Array.from(mixed).length, 120);
  assert.ok(mixed.isWellFormed());
});
