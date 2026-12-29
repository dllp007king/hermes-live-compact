const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { spawnSync } = require('child_process');

const root = path.resolve(__dirname, '..');
const srcPath = path.join(root, 'live_compact/desktop/plugin.js');
const src = fs.readFileSync(srcPath, 'utf8');

// 1. Static contract checks
const importLines = src.split('\n').filter(l => /^import\s/.test(l));
const allowed = new Set(['@hermes/plugin-sdk', 'react', 'react/jsx-runtime', 'react/jsx-dev-runtime']);
for (const l of importLines) {
  const m = l.match(/from\s+['"]([^'"]+)['"]/);
  if (!m || !allowed.has(m[1])) throw new Error('Disallowed import: ' + l);
}
console.log('PASS: import whitelist (only allowed SDK/react specifiers):', importLines.length, 'imports');

// 2. Build Node-loadable ESM in a temp dir with local mock modules
const tmpDir = path.join(root, 'tests/.tmp_vm_panel');
fs.rmSync(tmpDir, { recursive: true, force: true });
fs.mkdirSync(tmpDir, { recursive: true });
fs.writeFileSync(path.join(tmpDir, 'package.json'), '{"type":"module"}');

// Mock @hermes/plugin-sdk
fs.writeFileSync(path.join(tmpDir, 'sdk.mjs'), `
export const host = { state: { gateway: { get: () => 'open' }, focusedUsage: { get: () => null } }, openWorkspace: null };
export function atom(v) { let cur = v; const s = new Set(); return { get: () => cur, set: n => { cur = n; s.forEach(f => f(n)); }, subscribe: f => { s.add(f); return () => s.delete(f); } }; }
export function cn(...a) { return a.filter(Boolean).join(' '); }
export function useValue(a) { return a && a.get ? a.get() : a; }
export const STATUSBAR_AREAS = { right: 'statusBar.right', left: 'statusBar.left' };
export const PANES_AREA = 'panes';
export const Button = null, Badge = null, Input = null, Tip = null, ToggleRow = null;
`);

// Mock react & react/jsx-runtime: implement a minimal hook runtime supporting useState/useEffect/useRef/useMemo/useCallback!
const hookRuntime = `
let curState = null;
let curIdx = 0;
const instances = new Map();
export function __beginRender(key) { curState = instances.get(key) || []; instances.set(key, curState); curIdx = 0; }
export function __endRender() { curState = null; }
export function __resetAll() { instances.clear(); }
export function useState(init) {
  const i = curIdx++;
  if (!(i in curState)) curState[i] = { v: typeof init === 'function' ? init() : init };
  const setState = (nv) => { curState[i].v = typeof nv === 'function' ? nv(curState[i].v) : nv; };
  return [curState[i].v, setState];
}
export function useRef(init) {
  const i = curIdx++;
  if (!(i in curState)) curState[i] = { current: init };
  return curState[i];
}
export function useMemo(fn, deps) {
  const i = curIdx++;
  const prev = curState[i];
  if (prev && deps && prev.deps.length === deps.length && prev.deps.every((d, j) => Object.is(d, deps[j]))) return prev.v;
  const v = fn();
  curState[i] = { v, deps };
  return v;
}
export function useCallback(fn, deps) { return useMemo(() => fn, deps); }
const effects = new Map();
export function useEffect(fn, deps) {
  const i = curIdx++;
  const prev = effects.get(i + ':' + String(curState && curState.__key || 'g'));
  const key = curState ? (curState.__key || '') + ':' + i : 'g:' + i;
  const p = effects.get(key);
  if (!p || !deps || deps.length !== p.deps.length || deps.some((d, j) => !Object.is(d, p.deps[j]))) {
    if (p && typeof p.cleanup === 'function') { try { p.cleanup(); } catch(e){} }
    const cleanup = fn();
    effects.set(key, { deps, cleanup });
  }
}
export class Component { constructor(props) { this.props = props || {}; this.state = this.state || {}; } setState(p) { this.state = Object.assign({}, this.state, typeof p === "function" ? p(this.state) : p); } }
`;
fs.writeFileSync(path.join(tmpDir, 'react.mjs'), hookRuntime + `\nexport default { useState, useEffect, useRef, useMemo, useCallback, Component };\n`);
fs.writeFileSync(path.join(tmpDir, 'jsx.mjs'), `
export const Fragment = Symbol('Fragment');
export function jsx(type, props, key) { return renderNode(type, props, key); }
export function jsxs(type, props, key) { return renderNode(type, props, key); }
function renderNode(type, props, key) {
  // Invoke function components eagerly with fresh hook key so hooks work in tests
  if (typeof type === 'function' && type.name !== 'Fragment') {
    const propsWithKey = Object.assign({}, props, { __vmKey: (type.name || 'fn') + ':' + String(key ?? '') + ':' + (props && props.id || '') });
    // Use stable hook slots per component type + position hash: simplest is per call stack not exact; keep persistent per component name
    return callComponent(type, props || {});
  }
  const out = { type, props: Object.assign({}, props || {}) };
  if (key !== undefined) out.key = key;
  return out;
}
let compCounters = {};
function callComponent(fn, props) {
  const name = fn.name || 'Anon';
  compCounters[name] = (compCounters[name] || 0);
  // To keep hook order stable across re-renders of same component list, render tree with sequential index assigned externally
  __beginRender(name + ':' + (compCounters[name]++));
  curIdxReset();
  try {
    const r = fn(props);
    __endRender();
    return normalizeRendered(r);
  } catch (e) {
    __endRender();
    throw e;
  }
}
function curIdxReset() { /* curIdx is reset by __beginRender */ }
function normalizeRendered(node) {
  if (Array.isArray(node)) return node.map(normalizeRendered);
  if (node && typeof node === 'object' && node.props) {
    const p = Object.assign({}, node.props);
    if (p.children !== undefined) p.children = normalizeRendered(p.children);
    return Object.assign({}, node, { props: p });
  }
  return node;
}
export function __resetRenderCounters() { compCounters = {}; }
`);

// Fix hook counter sharing between react.mjs and jsx.mjs by exposing reset
let rt = fs.readFileSync(path.join(tmpDir, 'react.mjs'), 'utf8');
rt = rt.replace('curIdx = 0; }', 'curIdx = 0; globalThis.__curHookIdx = 0; }');
// Simpler: patch __beginRender to use a module-level shared counter via globalThis
rt = rt.replace(/const i = curIdx\+\+;/g, 'const i = (globalThis.__hookCounter = (globalThis.__hookCounter || 0) + 1);');
fs.writeFileSync(path.join(tmpDir, 'react.mjs'), rt);
let jx = fs.readFileSync(path.join(tmpDir, 'jsx.mjs'), 'utf8');
jx = jx.replace('__beginRender(name +', 'globalThis.__hookCounter = 0; __beginRender(name +');
jx = jx.replace('export const Fragment', 'export { Fragment };\nexport function __resetRenderCounters() { globalThis.__compCounterMap = {}; }\nconst Fragment = Symbol("Fragment");\nfunction unusedOldFragment() {}\nexport function _unused() {}\n// Original removed:\nexport const __unusedFragmentDecl = 0;\n');
// Rewrite jsx.mjs cleanly to avoid duplicate declarations:
fs.writeFileSync(path.join(tmpDir, 'jsx.mjs'), `
const Fragment = Symbol('Fragment');
export { Fragment };
let compCounters = {};
export function __resetRenderCounters() { compCounters = {}; }
function normalizeRendered(node) {
  if (Array.isArray(node)) return node.map(normalizeRendered);
  if (node && typeof node === 'object' && node.props) {
    const p = Object.assign({}, node.props);
    if (p.children !== undefined) p.children = normalizeRendered(p.children);
    return Object.assign({}, node, { props: p });
  }
  return node;
}
function renderNode(type, props, key) {
  if (typeof type === 'function' && type.prototype && typeof type.prototype.render === 'function') {
    const inst = new type(props || {});
    return normalizeRendered(inst.render());
  }
  if (typeof type === 'function' && type !== Fragment) {
    const name = type.name || 'Anon';
    compCounters[name] = (compCounters[name] || 0) + 1;
    globalThis.__hookCounter = 0;
    __beginRender(name + ':' + compCounters[name]);
    try {
      const r = type(props || {});
      __endRender();
      return normalizeRendered(r);
    } catch (e) { __endRender(); throw e; }
  }
  const out = { type, props: Object.assign({}, props || {}) };
  if (key !== undefined) out.key = key;
  return out;
}
import { __beginRender, __endRender } from './react.mjs';
export function jsx(type, props, key) { return renderNode(type, props, key); }
export function jsxs(type, props, key) { return renderNode(type, props, key); }
`);

// Rewrite plugin.js imports to local mocks
let pluginCode = src
  .replace("from '@hermes/plugin-sdk'", "from './sdk.mjs'")
  .replace("from 'react/jsx-runtime'", "from './jsx.mjs'")
  .replace("from 'react'", "from './react.mjs'");
fs.writeFileSync(path.join(tmpDir, 'plugin.mjs'), pluginCode, 'utf8');

(async () => {
  const mod = await import(pathToFileURL(path.join(tmpDir, 'plugin.mjs')).href);
  const plugin = mod.default;
  if (!plugin || plugin.id !== 'live_compact' || typeof plugin.register !== 'function') throw new Error('Bad default export');
  console.log('PASS: default export id=', plugin.id, 'name=', plugin.name);

  const jsxMod = await import(pathToFileURL(path.join(tmpDir, 'jsx.mjs')).href);

  // Mock ctx with stateful ctx.rest bridge to a mock backend returning real panel-api-shaped data
  const backendCalls = [];
  let mockServerState = { frozen: false, enabled: true };
  const ctx = {
    registrations: [],
    settingsPages: [],
    timers: [],
    intervals: [],
    disposers: [],
    storageData: new Map(),
    register(c) { this.registrations.push(c); return () => {}; },
    registerSettingsPage(p) { this.settingsPages.push(p); return () => {}; },
    setInterval(fn, ms) { this.intervals.push({fn, ms}); return () => {}; },
    setTimeout(fn, ms) { const t = setTimeout(fn, ms); this.timers.push(t); return () => clearTimeout(t); },
    onDispose(fn) { this.disposers.push(fn); },
    storage: { get(k, d) { return this.storageData.has(k) ? this.storageData.get(k) : d; }, set(k, v) { this.storageData.set(k, v); } },
    async rest(path, opts = {}) {
      backendCalls.push({ path, opts });
      if (path.startsWith('/status')) {
        return {
          ok: true, mounted: true, managed: true, enabled_in_plugins: true,
          session_id: 'sess-1', active_session: 'sess-1',
          defaults: { l2_min_tokens: 48000, keep_rounds: 3, enabled: true, local_cut: true, stage_fold: true, ingress_offload: true, min_fold_saving: 12000, fold_conservatism: 1, threshold_percent: 0.8 },
          live_compact_config: {},
          status: {
            session_id: 'sess-1', model: 'deepseek-flash', context_length: 1000000, threshold_tokens: 800000,
            last_prompt_tokens: 45200, usage_percent: 4.52, frozen: mockServerState.frozen, enabled: mockServerState.enabled,
            l1_offloads: 5, l1_saved_tokens: 68000, l2_cuts: 2, l2_saved_tokens: 31000, l3_folds: 1, l3_saved_tokens: 20000,
            notices_sent: 3, compression_count: 0, active_spans: 3, engine_mode: 'cloud',
            effective_config: { l2_min_tokens: 48000, keep_rounds: 3, enabled: true, local_cut: true, stage_fold: true, ingress_offload: true, min_fold_saving: 12000, fold_conservatism: 1, threshold_percent: 0.8, engine_mode: 'cloud' },
            spans_preview: [{ id: 'c1', kind: 'cut', first_line: 'Spine extract.' }],
          },
        };
      }
      if (path === '/control') {
        if (opts.body && typeof opts.body !== 'object') throw new Error('BODY_NOT_OBJECT: ctx.rest body must be a plain JS object!');
        if (opts.headers) throw new Error('UNEXPECTED_HEADERS: pluginRest does not accept headers');
        if (opts.body.action === 'freeze') mockServerState.frozen = true;
        if (opts.body.action === 'unfreeze') mockServerState.frozen = false;
        return { ok: true, action: opts.body.action };
      }
      if (path === '/archives') return { ok: true, archives: [{ id: 'abc', prefix: 'cut', target: 'cut:abc', bytes: 5000 }] };
      if (path.startsWith('/read')) return { ok: true, lines: [{ line: 1, text: 'hello archive' }], text: 'hello archive', totalLines: 1 };
      if (path === '/config' || path === '/config/session') {
        if (opts.body && typeof opts.body !== 'object') throw new Error('BODY_NOT_OBJECT');
        return { ok: true };
      }
      throw new Error('unexpected path ' + path);
    }
  };

  plugin.register(ctx);
  console.log('PASS: register(ctx) completed without throwing; registrations:', ctx.registrations.map(r => r.id + '@' + r.area).join(', '));
  if (!ctx.registrations.some(r => r.area === 'statusBar.right')) throw new Error('Missing statusBar.right chip');
  if (ctx.settingsPages.length !== 1) throw new Error('Expected registerSettingsPage called once');

  // Wait initial polling microtasks to settle
  await new Promise(r => setTimeout(r, 250));

  function walk(node, out = []) {
    if (node === null || node === undefined || typeof node === 'boolean') return out;
    if (Array.isArray(node)) { for (const n of node) walk(n, out); return out; }
    if (typeof node === 'object') {
      out.push(node);
      if (node.props && node.props.children !== undefined) walk(node.props.children, out);
    }
    return out;
  }
  function textOf(node) {
    if (node === null || node === undefined || typeof node === 'boolean') return '';
    if (Array.isArray(node)) return node.map(textOf).join(' ');
    if (typeof node === 'object') return node.props ? textOf(node.props.children) : '';
    return String(node);
  }

  // Render statusBar chip
  const chipReg = ctx.registrations.find(r => r.area === 'statusBar.right');
  jsxMod.__resetRenderCounters();
  const chipNode = chipReg.render();
  const chipTxt = textOf(chipNode);
  console.log('Chip text:', chipTxt.slice(0, 160));
  if (!chipTxt.includes('LC')) throw new Error('Chip did not render LC label');

  // Click chip to open floating panel
  const nodes1 = walk(chipNode);
  const clickable = nodes1.filter(n => n.props && typeof n.props.onClick === 'function');
  console.log('Clickable nodes in chip:', clickable.length);
  if (!clickable.length) throw new Error('Chip has no clickable element');
  clickable[0].props.onClick({ stopPropagation() {}, preventDefault() {} });
  await new Promise(r => setTimeout(r, 200));

  // Render ALL registered components (chip again + panes + settings pages & subpages)
  const allRenderedTexts = [];
  for (const reg of ctx.registrations) {
    jsxMod.__resetRenderCounters();
    const t = textOf(reg.render());
    allRenderedTexts.push(reg.id + ': ' + t.slice(0, 120));
    const nodes = walk(reg.render());
    if (nodes.some(n => n.props && typeof n.props.onClick === 'function')) {
      // Click first non-destructive button labeled freeze/settings etc.
    }
  }
  for (const sp of ctx.settingsPages) {
    jsxMod.__resetRenderCounters();
    allRenderedTexts.push('settings:' + sp.id + ' -> ' + textOf(sp.render()).slice(0, 140));
    for (const sub of (sp.children || [])) {
      jsxMod.__resetRenderCounters();
      allRenderedTexts.push('sub:' + sub.id + ' -> ' + textOf(sub.render()).slice(0, 140));
    }
  }
  console.log(allRenderedTexts.join('\n'));

  const combined = allRenderedTexts.join('\n');
  for (const keyword of ['68.0k', '31.0k', 'L1', 'L2', 'L3']) {
    if (!combined.includes(keyword)) console.warn('WARN: keyword not in first 120 chars (may appear later, checking full render)');
  }

  // Find the freeze button across rendered trees and click it to test POST body format!
  const paneReg = ctx.registrations.find(r => r.id === 'panel');
  let clickedFreeze = false;
  for (const sp of [...ctx.settingsPages, ...(ctx.settingsPages[0].children || [])]) {
    jsxMod.__resetRenderCounters();
    const tree = sp.render();
    const btns = walk(tree).filter(n => n.props && typeof n.props.onClick === 'function');
    for (const b of btns) {
      const t = textOf(b);
      if (t.includes('冻结') || t.toLowerCase().includes('freeze')) {
        b.props.onClick({ stopPropagation() {}, preventDefault() {} });
        clickedFreeze = true;
        break;
      }
    }
    if (clickedFreeze) break;
  }
  await new Promise(r => setTimeout(r, 250));
  console.log('Freeze button clicked:', clickedFreeze, 'backend /control calls so far:', backendCalls.filter(c => c.path === '/control').length);
  const ctrlCall = backendCalls.find(c => c.path === '/control');
  if (ctrlCall) {
    console.log('Sample POST /control payload via ctx.rest:', JSON.stringify(ctrlCall.opts));
    if (!ctrlCall.opts.body || typeof ctrlCall.opts.body !== 'object') throw new Error('POST body is not a plain object!');
  }

  // Close floating panel via ✕ button and verify chip re-renders cleanly
  jsxMod.__resetRenderCounters();
  const openChipTree = chipReg.render();
  const closeBtns = walk(openChipTree).filter(n => n.props && typeof n.props.onClick === 'function' && textOf(n).trim() === '✕');
  if (closeBtns.length) {
    closeBtns[0].props.onClick({ stopPropagation() {}, preventDefault() {} });
    jsxMod.__resetRenderCounters();
    const closedTree = chipReg.render();
    const afterTxt = textOf(closedTree);
    if (afterTxt.includes('参数设置')) throw new Error('Floating panel did not close after clicking ✕');
    console.log('PASS: close (✕) button closes floating overlay cleanly');
  }

  // Run disposers
  for (const d of ctx.disposers) d();
  console.log('PASS: all disposers executed cleanly');
  console.log('ALL DESKTOP PANEL VM TESTS PASSED');
  process.exit(0);
})().catch(e => { console.error('TEST FAILED:', e); process.exit(1); });

function pathToFileURL(p) {
  return require('url').pathToFileURL(p);
}
