// Executes the compiled component callbacks with controlled hooks and deferred API calls.
// This is a component-logic regression suite, not a browser/DOM test.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import test from 'node:test';
import { transformSync } from 'esbuild';

const source = fs.readFileSync(new URL('../src/pages/AutomationCenter.jsx', import.meta.url), 'utf8');
const compiled = transformSync(source, { loader: 'jsx', format: 'cjs', jsx: 'automatic' }).code;
const tick = () => new Promise(resolve => setImmediate(resolve));
const deferred = () => {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
};
const same = (a, b) => a && b && a.length === b.length && a.every((x, i) => Object.is(x, b[i]));

function harness() {
  const slots = [], effects = [], calls = [];
  let index = 0, tree, props, intercept = () => undefined, closed = false, writesAfterClose = 0;
  const hooks = {
    useState(initial) {
      const at = index++;
      slots[at] ??= { value: initial };
      return [slots[at].value, next => {
        if (closed) writesAfterClose++;
        slots[at].value = typeof next === 'function' ? next(slots[at].value) : next;
      }];
    },
    useRef(initial) {
      const at = index++;
      slots[at] ??= { current: initial };
      return slots[at];
    },
    useCallback(fn, deps) {
      const at = index++;
      if (!slots[at] || !same(slots[at].deps, deps)) slots[at] = { value: fn, deps };
      return slots[at].value;
    },
    useEffect(fn, deps) {
      const at = index++;
      if (!slots[at] || !same(slots[at].deps, deps)) {
        const prior = slots[at];
        slots[at] = { deps, cleanup: prior?.cleanup };
        effects.push(() => { slots[at].cleanup?.(); slots[at].cleanup = fn(); });
      }
    },
  };
  async function api(path, options) {
    const call = { path, ...options };
    calls.push(call);
    const custom = intercept(call);
    if (custom !== undefined) return await custom;
    if (path.endsWith('/templates')) return [{ template: 'clock_cases', version: 1, enabled: true }];
    if (path.endsWith('/followups')) return {
      items: [{ id: options.token === 'A' ? 1 : 2, source_id: options.token === 'A' ? 101 : 202,
        template: 'clock_cases', stage: 'open', checked_at: '2026-11-08T10:00:00Z' }],
      next_cursor: options.token === 'A' ? 42 : null,
    };
    return {};
  }
  const jsx = (type, properties) => ({ type, props: properties });
  const module = { exports: {} };
  const require = name => {
    if (name === 'react') return hooks;
    if (name === 'react/jsx-runtime') return { jsx, jsxs: jsx, Fragment: 'fragment' };
    if (name === 'react-router-dom') return { Link: 'link' };
    if (name.includes('LangContext')) return { useLang: () => ({ lang: 'zh' }) };
    if (name.endsWith('/api.js')) return { api };
    if (name.endsWith('/locale.js')) return { formatDateTime: String, formatNumber: String };
    if (name.endsWith('/uiText.js')) return { uiText: value => value };
    // T-20 canvas: icons and the stylesheet are presentation only
    if (name === 'lucide-react') return new Proxy({}, { get: (_, icon) => icon });
    if (name.endsWith('.css')) return {};
    throw Error('Unexpected import: ' + name);
  };
  vm.runInNewContext(`(function(require,module,exports){${compiled}\n})`, {})(require, module, module.exports);
  function render(next = props) {
    props = next;
    index = 0;
    tree = module.exports.default(props);
    effects.splice(0).forEach(fn => fn());
    return tree;
  }
  function nodes(node = tree, result = []) {
    if (Array.isArray(node)) node.forEach(x => nodes(x, result));
    else if (node && typeof node === 'object') {
      result.push(node);
      if (node.props?.children !== undefined) nodes(node.props.children, result);
    }
    return result;
  }
  return {
    render, calls, nodes,
    intercept(fn) { intercept = fn; },
    button(label) { return nodes().find(x => x.type === 'button' && x.props.children === label).props; },
    card() { return nodes().find(x => x.type?.name === 'WorkflowCard').props; },
    ids() { return nodes().filter(x => x.type?.name === 'FollowupCard').map(x => x.props.item.id); },
    unmount() { slots.forEach(x => x?.cleanup?.()); closed = true; },
    get writesAfterClose() { return writesAfterClose; },
  };
}
const account = token => ({ token, user: { id: token === 'A' ? 1 : 2 } });
async function loaded(h, token) { h.render(account(token)); await tick(); h.render(); }

test('late page from previous account never appends to current account', async () => {
  const h = harness(), wait = deferred();
  await loaded(h, 'A');
  h.intercept(c => c.path.includes('?after=') ? wait.promise : undefined);
  const pending = h.button('加载更多').onClick();
  await loaded(h, 'B');
  wait.resolve({ items: [{ id: 999 }], next_cursor: 77 });
  await pending;
  h.render();
  assert.deepEqual(h.ids(), [2]);
  assert.equal(h.nodes().some(x => x.type === 'button' && x.props.children === '加载更多'), false);
});

test('late mutation cannot start an old-account refresh or replace new-account records', async () => {
  const h = harness(), wait = deferred();
  await loaded(h, 'A');
  h.intercept(c => c.method === 'PUT' ? wait.promise : undefined);
  const pending = h.card().onToggle(h.card().rule);
  await loaded(h, 'B');
  wait.resolve({});
  await pending;
  h.render();
  assert.deepEqual(h.ids(), [2]);
  assert.equal(h.calls.filter(c => c.token === 'A' && c.path.endsWith('/templates')).length, 1);
});

test('late page failure cannot show an error on another account', async () => {
  const h = harness(), wait = deferred();
  await loaded(h, 'A');
  h.intercept(c => c.path.includes('?after=') ? wait.promise : undefined);
  const pending = h.button('加载更多').onClick();
  await loaded(h, 'B');
  wait.reject(Error('old account request failed'));
  await pending;
  h.render();
  assert.equal(h.nodes().some(x => x.props?.role === 'alert'), false);
});

test('late initial-load failure cannot affect a newly loaded account', async () => {
  const h = harness(), wait = deferred();
  h.intercept(c => c.token === 'A' && c.path.endsWith('/templates') ? wait.promise : undefined);
  h.render(account('A'));
  await loaded(h, 'B');
  wait.reject(Error('old initial load failed'));
  await tick();
  h.render();
  assert.deepEqual(h.ids(), [2]);
  assert.equal(h.nodes().some(x => x.props?.role === 'alert'), false);
});

test('unmounted mutation failure never writes component state', async () => {
  const h = harness(), wait = deferred();
  await loaded(h, 'A');
  h.intercept(c => c.method === 'PUT' ? wait.promise : undefined);
  const pending = h.card().onToggle(h.card().rule);
  h.unmount();
  wait.reject(Error('after unmount'));
  await pending;
  assert.equal(h.writesAfterClose, 0);
});

test('same-account pagination and mutation still update the current view', async () => {
  const h = harness();
  await loaded(h, 'A');
  h.intercept(c => c.path.includes('?after=') ? { items: [{ id: 3 }], next_cursor: null } : undefined);
  await h.button('加载更多').onClick();
  h.render();
  assert.deepEqual(h.ids(), [1, 3]);
  await h.card().onToggle(h.card().rule);
  h.render();
  assert.deepEqual(h.ids(), [1]);
  assert.equal(h.card().busy, false);
});

test('old operation completion never clears a new account busy state', async () => {
  const h = harness(), old = deferred(), current = deferred();
  await loaded(h, 'A');
  h.intercept(c => c.method === 'PUT' ? (c.token === 'A' ? old.promise : current.promise) : undefined);
  const pendingOld = h.card().onToggle(h.card().rule);
  await loaded(h, 'B');
  assert.equal(h.card().busy, false);
  const pendingCurrent = h.card().onToggle(h.card().rule);
  h.render();
  assert.equal(h.card().busy, true);
  old.resolve({});
  await pendingOld;
  h.render();
  assert.equal(h.card().busy, true);
  current.resolve({});
  await pendingCurrent;
  h.render();
  assert.equal(h.card().busy, false);
});

test('account render hides previous records before effects finish loading', async () => {
  const h = harness();
  await loaded(h, 'A');
  h.render(account('B'));
  assert.deepEqual(h.ids(), []);
  await tick();
  h.render();
  assert.deepEqual(h.ids(), [2]);
});

test('user-id changes invalidate responses even when token value is unchanged', async () => {
  const h = harness(), wait = deferred();
  await loaded(h, 'A');
  h.intercept(c => c.path.includes('?after=') ? wait.promise : undefined);
  const pending = h.button('加载更多').onClick();
  h.render({ token: 'A', user: { id: 2 } });
  await tick();
  h.render();
  wait.resolve({ items: [{ id: 999 }], next_cursor: null });
  await pending;
  h.render();
  assert.deepEqual(h.ids(), [1]);
});
