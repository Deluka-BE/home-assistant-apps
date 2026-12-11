/* Offline DOM/fetch simulation: stale responses must never restore cleared logs. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

function node() {
  return {
    value: '', textContent: '', className: '', disabled: false, children: [],
    append(child) { this.children.push(child); },
    replaceChildren(...children) { this.children = children; },
    showModal() { this.open = true; }, close() { this.open = false; },
    set innerHTML(_) { throw Error('Log text must never use innerHTML'); },
  };
}
const ids = ['logs', 'status', 'active', 'filter', 'confirm', 'refresh', 'clear', 'cancel', 'erase'];
const nodes = Object.fromEntries(ids.map(id => ['#' + id, node()]));
nodes['#filter'].value = 'debug';
const pending = [];
const context = vm.createContext({
  document: { hidden: false, querySelector: id => nodes[id], createElement: node },
  AbortController,
  fetch(url, options) {
    return new Promise((resolve, reject) => pending.push({ url, options, resolve, reject }));
  },
  setInterval() {},
});
const html = fs.readFileSync(path.join(__dirname, '..', 'logs.html'), 'utf8');
const script = html.match(/<script nonce="__NONCE__">([\s\S]*?)<\/script>/)[1];
vm.runInContext(script.replaceAll('__CSRF__', 'synthetic-csrf'), context);
const snapshot = records => ({ records, active_level: 'info', timezone: 'UTC' });
const respond = (request, data) => request.resolve({ ok: true, json: async () => data });
const flush = () => new Promise(resolve => setImmediate(resolve));
const texts = () => JSON.stringify(nodes['#logs'].children);

(async () => {
  // The initial GET is deliberately held open, ignoring its aborted signal.
  assert.equal(pending.length, 1);
  const oldGet = pending[0];
  const clearing = nodes['#erase'].onclick();
  assert.equal(oldGet.options.signal.aborted, true);
  assert.equal(pending[1].url, 'api/logs/clear');
  assert.equal(pending[1].options.method, 'POST');
  assert.equal(pending[1].options.headers['X-CalDav-CSRF'], 'synthetic-csrf');
  respond(pending[1], { cleared: true });
  await clearing;
  assert.equal(pending[2].url, 'api/logs?level=debug');
  respond(pending[2], snapshot([]));
  await flush();
  respond(oldGet, snapshot([{ timestamp: 'old', level: 'INFO', message: 'OLD PRIVATE LOG' }]));
  await flush();
  assert.equal(texts().includes('OLD PRIVATE LOG'), false);

  // New records remain visible as text, including HTML-shaped input.
  const loading = context.load();
  const literal = '<img src=x onerror=alert(1)>';
  respond(pending[3], snapshot([{ timestamp: '2026-12-08 20:00:00+01:00', level: 'WARN', message: literal }]));
  await loading;
  assert.equal(nodes['#logs'].children[0].children[2].textContent, literal);

  // Runtime severity changes use a CSRF-protected POST and restore the selector.
  nodes['#active'].value = 'error';
  const changing = nodes['#active'].onchange();
  assert.equal(pending[4].url, 'api/log-level');
  assert.equal(JSON.parse(pending[4].options.body).level, 'error');
  assert.equal(pending[4].options.headers['X-CalDav-CSRF'], 'synthetic-csrf');
  respond(pending[4], { active_level: 'error' });
  await changing;
  respond(pending[5], { ...snapshot([]), active_level: 'error' });
  await flush();
  assert.equal(nodes['#active'].disabled, false);
  assert.equal(nodes['#active'].value, 'error');
  console.log('Log UI: clear race, safe text rendering and runtime severity PASS');
})().catch(error => { console.error(error); process.exitCode = 1; });
