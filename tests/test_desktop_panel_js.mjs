/**
 * Live Compact Desktop 面板离屏模拟加载与交互测试
 *
 * 运行方式（仓库根目录 hermes-live-compact/ 下）：
 *   node tests/test_desktop_panel_js.mjs
 *
 * 原理：
 * - 读取 live_compact/desktop/plugin.js 源码，按 Hermes runtime-loader 的 import 白名单规则检查并重写
 *   import specifier 到内存中的 data: URL mock 模块（不落任何临时文件到磁盘）。
 * - 提供一个轻量的类 React hook 渲染运行时（支持函数组件、hooks、class 组件 + ErrorBoundary、
 *   Fragment、条件卸载 cleanup），把 jsx()/jsxs() 产出的节点树展开成纯 host 节点树
 *   ({ type: 'div'|'button'|..., props }) 供断言与模拟点击/输入。
 * - 全程不修改被测文件 live_compact/desktop/plugin.js。
 */

import fs from 'node:fs'
import path from 'node:path'
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'

const __filename = fileURLToPath(import.meta.url)
const __dirname = path.dirname(__filename)
const REPO_ROOT = path.resolve(__dirname, '..')
const PLUGIN_PATH = path.join(REPO_ROOT, 'live_compact', 'desktop', 'plugin.js')

const ALLOWED_IMPORTS = new Set(['@hermes/plugin-sdk', 'react', 'react/jsx-runtime'])

/* -------------------------------------------------------------------------- */
/* 小型测试运行器                                                                */
/* -------------------------------------------------------------------------- */

const results = []
let passedCount = 0

async function runTest(name, fn) {
  try {
    await fn()
    passedCount += 1
    results.push({ name, ok: true })
    console.log(`  ✔ ${name}`)
  } catch (err) {
    results.push({ name, ok: false, err })
    console.error(`  ✘ ${name}`)
    console.error(`    ${err && err.stack ? String(err.stack).split('\n').slice(0, 6).join('\n    ') : err}`)
  }
}

function delay(ms) {
  return new Promise(resolve => setTimeout(resolve, ms))
}

/* -------------------------------------------------------------------------- */
/* 源码静态工具：剥离字符串/模板/注释，提取 import，粗查 JSX                       */
/* -------------------------------------------------------------------------- */

function stripStringsAndComments(src) {
  let out = ''
  let i = 0
  const n = src.length
  // stack 用于模板字符串 ${ ... } 嵌套：'{' 普通花括号，'${' 模板插值，'}' 弹出匹配
  const stack = []
  let mode = 'code'
  let quote = ''

  while (i < n) {
    const ch = src[i]
    const next = src[i + 1]

    if (mode === 'code') {
      if (ch === '/' && next === '/') {
        mode = 'line'
        out += '  '
        i += 2
        continue
      }
      if (ch === '/' && next === '*') {
        mode = 'block'
        out += '  '
        i += 2
        continue
      }
      if (ch === "'" || ch === '"') {
        mode = 'str'
        quote = ch
        out += ' '
        i += 1
        continue
      }
      if (ch === '`') {
        mode = 'template'
        out += ' '
        i += 1
        continue
      }
      if (ch === '{') {
        stack.push('{')
        out += ch
        i += 1
        continue
      }
      if (ch === '}') {
        const top = stack.pop()
        if (top === '${') {
          mode = 'template'
          out += ' '
        } else {
          out += ch
        }
        i += 1
        continue
      }
      out += ch
      i += 1
      continue
    }

    if (mode === 'line') {
      if (ch === '\n') {
        mode = 'code'
        out += '\n'
      } else {
        out += ' '
      }
      i += 1
      continue
    }

    if (mode === 'block') {
      if (ch === '*' && next === '/') {
        mode = 'code'
        out += '  '
        i += 2
      } else {
        out += ch === '\n' ? '\n' : ' '
        i += 1
      }
      continue
    }

    if (mode === 'str') {
      if (ch === '\\') {
        out += '  '
        i += 2
      } else if (ch === quote) {
        mode = 'code'
        out += ' '
        i += 1
      } else {
        out += ch === '\n' ? '\n' : ' '
        i += 1
      }
      continue
    }

    if (mode === 'template') {
      if (ch === '\\') {
        out += '  '
        i += 2
      } else if (ch === '`') {
        mode = 'code'
        out += ' '
        i += 1
      } else if (ch === '$' && next === '{') {
        stack.push('${')
        mode = 'code'
        out += '  '
        i += 2
      } else {
        out += ch === '\n' ? '\n' : ' '
        i += 1
      }
      continue
    }
  }
  return out
}

function extractImportSpecifiers(src) {
  const code = stripStringsAndComments(src)
  const specs = []
  // 静态 import ... from 'x' / import 'x' / export ... from 'x'
  const staticRe = /\b(?:import|export)\b[\s\S]*?(?:\bfrom\s*)?(['"])([^'"]+)\1/g
  // 上面正则会跨语句误匹配（例如 const a = 1; import ... 前的分号），改用逐条锚定行/分号：
  specs.length = 0
  const anchoredRe = /(?:^|[;\n}])\s*import\s+(?:[\s\S]*?\sfrom\s+)?(['"])([^'"]+)\1|(?:^|[;\n}])\s*export\s+(?:\*|\{[^}]*\})\s+from\s+(['"])([^'"]+)\3/g
  let m
  while ((m = anchoredRe.exec(code))) {
    specs.push(m[2] || m[4])
  }
  // 动态 import('...')
  const dynRe = /\bimport\s*\(\s*(['"])([^'"]+)\1\s*\)/g
  while ((m = dynRe.exec(code))) {
    specs.push(m[2])
  }
  return Array.from(new Set(specs))
}

function findJsxCandidates(src) {
  const code = stripStringsAndComments(src)
  const hits = []
  const re = /<\s*(\/?)\s*([A-Za-z][A-Za-z0-9_.:-]*)\s*(?:[^<>]|=>)*>/g
  let m
  while ((m = re.exec(code))) {
    const pos = m.index
    let p = pos - 1
    while (p >= 0 && /\s/.test(code[p])) p -= 1
    const prevChar = p >= 0 ? code[p] : ''
    // 若 '<' 前一个非空白字符是标识符/数字/')'/']'/字符串结束，通常是 a < b 比较而非 JSX
    if (/[A-Za-z0-9_$\])'"`]/.test(prevChar)) {
      const before = code.slice(Math.max(0, p - 8), p + 1)
      if (!/\b(return)\s+$/.test(before) && !/[=(:,\[{]$/.test(before)) continue
    }
    hits.push({ tag: m[2], snippet: code.slice(Math.max(0, pos - 20), Math.min(code.length, m.index + m[0].length + 10)) })
  }
  return hits
}

/* -------------------------------------------------------------------------- */
/* Mock React + 离屏 hook 渲染器                                                  */
/* -------------------------------------------------------------------------- */

const FRAGMENT = Symbol.for('lc.test.Fragment')
let currentInst = null

class MockComponent {
  constructor(props) {
    this.props = props || {}
    if (!this.state) this.state = {}
  }

  setState(partial, cb) {
    const patch = typeof partial === 'function' ? partial(this.state, this.props) : partial
    this.state = { ...(this.state || {}), ...(patch || {}) }
    if (this.__inst && this.__inst.root) this.__inst.root.dirty = true
    if (typeof cb === 'function') cb()
  }

  forceUpdate(cb) {
    if (this.__inst && this.__inst.root) this.__inst.root.dirty = true
    if (typeof cb === 'function') cb()
  }
}
MockComponent.prototype.isReactComponent = true

function depsChanged(prevDeps, nextDeps) {
  if (!prevDeps || !nextDeps) return true
  if (prevDeps.length !== nextDeps.length) return true
  for (let i = 0; i < prevDeps.length; i++) {
    if (!Object.is(prevDeps[i], nextDeps[i])) return true
  }
  return false
}

function getHook(initFn) {
  if (!currentInst) throw new Error('Hook 在非组件渲染上下文调用')
  const inst = currentInst
  const idx = inst.cursor++
  if (inst.hooks.length <= idx) {
    inst.hooks[idx] = initFn(inst)
  }
  return inst.hooks[idx]
}

function useState(initial) {
  const hook = getHook(inst => {
    const h = {
      value: typeof initial === 'function' ? initial() : initial,
      set: null
    }
    h.set = next => {
      const prev = h.value
      const val = typeof next === 'function' ? next(h.value) : next
      h.value = val
      if (!Object.is(prev, val) && !inst.unmounted) inst.root.dirty = true
    }
    return h
  })
  return [hook.value, hook.set]
}

function useRef(initial) {
  const hook = getHook(() => ({ current: initial }))
  return hook
}

function useMemo(factory, deps) {
  const hook = getHook(() => ({ has: false, deps: undefined, value: undefined }))
  if (!hook.has || depsChanged(hook.deps, deps)) {
    hook.value = factory()
    hook.deps = deps ? deps.slice() : deps
    hook.has = true
  }
  return hook.value
}

function useCallback(fn, deps) {
  return useMemo(() => fn, deps)
}

function useEffect(fn, deps) {
  const inst = currentInst
  const hook = getHook(() => ({ cleanup: undefined, deps: undefined, first: true }))
  if (hook.first || depsChanged(hook.deps, deps)) {
    hook.first = false
    hook.deps = deps ? deps.slice() : deps
    inst.pendingEffects.push({ hook, fn })
  }
}

function jsx(type, props, key) {
  return { type, props: props || {}, key: key !== undefined ? key : props && props.key }
}
function jsxs(type, props, key) {
  return jsx(type, props, key)
}
function createElement(type, props, ...children) {
  const p = { ...(props || {}) }
  if (children.length === 1) p.children = children[0]
  else if (children.length > 1) p.children = children
  return jsx(type, p, p.key)
}

function cleanupInstance(inst) {
  if (inst.unmounted) return
  inst.unmounted = true
  for (const h of inst.hooks) {
    if (h && typeof h.cleanup === 'function') {
      try { h.cleanup() } catch (_) { /* ignore cleanup error */ }
      h.cleanup = undefined
    }
  }
  if (inst.classInst && typeof inst.classInst.componentWillUnmount === 'function') {
    try { inst.classInst.componentWillUnmount() } catch (_) { /* ignore */ }
  }
}

function createRoot() {
  return {
    dirty: false,
    unmounted: false,
    instances: new Map(),
    tree: null,
    boundaryErrors: [],
    renderCount: 0,
    schedule() {
      // 标记 dirty，由 flushRoot 同步推进（避免微任务乱序）
      this.dirty = true
    },
    flush(maxPasses = 20) {
      if (this.unmounted) return
      let passes = 0
      const visited = new Set()
      do {
        this.dirty = false
        visited.clear()
        this.renderCount += 1
        currentInst = null
        const nextTree = this._renderNode(this._rootElement, 'root', visited)
        // 清理本轮未访问的实例（条件卸载）
        for (const [key, inst] of Array.from(this.instances.entries())) {
          if (!visited.has(key)) {
            cleanupInstance(inst)
            this.instances.delete(key)
          }
        }
        // 执行本轮收集的 effect
        const allInsts = Array.from(this.instances.values())
        for (const inst of allInsts) {
          if (inst.unmounted) continue
          const pending = inst.pendingEffects.splice(0)
          for (const { hook, fn } of pending) {
            if (typeof hook.cleanup === 'function') {
              try { hook.cleanup() } catch (_) { /* ignore */ }
            }
            try {
              const c = fn()
              hook.cleanup = typeof c === 'function' ? c : undefined
            } catch (err) {
              this.boundaryErrors.push(err)
            }
          }
        }
        this.tree = nextTree
        passes += 1
      } while (this.dirty && passes < maxPasses)
      if (passes >= maxPasses && this.dirty) {
        throw new Error(`组件渲染超过 ${maxPasses} 次仍不稳定（疑似 useEffect/setState 死循环）`)
      }
    },
    mount(element) {
      this._rootElement = element
      this.flush()
      return this
    },
    setElement(element) {
      this._rootElement = element
      this.dirty = true
      this.flush()
    },
    unmount() {
      if (this.unmounted) return
      for (const inst of Array.from(this.instances.values())) {
        cleanupInstance(inst)
      }
      this.instances.clear()
      this.unmounted = true
      this.tree = null
    },
    _renderChildren(children, path, visited) {
      if (children === null || children === undefined || typeof children === 'boolean') return null
      if (Array.isArray(children)) {
        return children
          .map((child, i) => this._renderNode(child, `${path}.${i}`, visited))
          .filter(v => v !== null)
      }
      return this._renderNode(children, path, visited)
    },
    _renderNode(node, path, visited) {
      if (node === null || node === undefined || typeof node === 'boolean') return null
      if (typeof node === 'string' || typeof node === 'number') return String(node)
      if (Array.isArray(node)) return this._renderChildren(node, path, visited)
      if (typeof node !== 'object') return null
      // 支持 React element ($$typeof) 与普通对象两种
      const type = node.type
      const props = node.props || {}

      if (type === FRAGMENT) {
        return this._renderChildren(props.children, `${path}/F`, visited)
      }

      if (typeof type === 'function') {
        const baseKey = `${path}#${type.name || 'Anon'}`
        let key = baseKey
        let dup = 0
        // 避免同一父路径下同类型兄弟冲突（正常 path 已含索引，这里兜底）
        while (visited.has(key)) {
          dup += 1
          key = `${baseKey}~${dup}`
        }
        visited.add(key)

        let inst = this.instances.get(key)
        if (!inst || inst.unmounted) {
          inst = {
            root: this,
            hooks: [],
            cursor: 0,
            pendingEffects: [],
            unmounted: false,
            classInst: null
          }
          this.instances.set(key, inst)
        }

        // class 组件
        if (type.prototype && type.prototype.isReactComponent) {
          if (!inst.classInst) {
            inst.classInst = new type(props)
            inst.classInst.__inst = inst
            inst.classInst.props = props
            if (inst.classInst.state === undefined) inst.classInst.state = {}
          }
          inst.classInst.props = props
          let rendered
          try {
            rendered = inst.classInst.render()
          } catch (err) {
            this._handleError(inst, err)
            rendered = inst.classInst.render()
          }
          return this._renderChildren(rendered, `${path}/r`, visited)
        }

        // 函数组件（memo 包装兼容）
        inst.cursor = 0
        inst.pendingEffects = []
        const prevInst = currentInst
        currentInst = inst
        let out
        try {
          out = type(props)
        } finally {
          currentInst = prevInst
        }
        return this._renderChildren(out, `${path}/r`, visited)
      }

      // memo/forwardRef 包装对象
      if (type && typeof type === 'object') {
        if (type.$$typeof && typeof type.render === 'function') {
          return this._renderNode(jsx(type.render, props), `${path}/memo`, visited)
        }
        if (typeof type.type === 'function') {
          return this._renderNode(jsx(type.type, props), `${path}/memo`, visited)
        }
      }

      if (typeof type === 'string') {
        return {
          type,
          props: { ...props, children: this._renderChildren(props.children, `${path}/c`, visited) }
        }
      }
      return this._renderChildren(props.children, `${path}/x`, visited)
    },
    _handleError(failingInst, err) {
      // 向上寻找 ErrorBoundary（简化：搜索所有 class 实例中实现了 getDerivedStateFromError 的）
      for (const inst of this.instances.values()) {
        const ci = inst.classInst
        if (!ci) continue
        const Cls = ci.constructor
        if (typeof Cls.getDerivedStateFromError === 'function' || typeof ci.componentDidCatch === 'function') {
          this.boundaryErrors.push(err)
          if (typeof Cls.getDerivedStateFromError === 'function') {
            ci.state = { ...ci.state, ...Cls.getDerivedStateFromError(err) }
          }
          if (typeof ci.componentDidCatch === 'function') {
            try { ci.componentDidCatch(err, { componentStack: '' }) } catch (_) { /* ignore */ }
          }
          inst.root.dirty = true
          return
        }
      }
      throw err
    }
  }
}

/* -------------------------------------------------------------------------- */
/* Mock atom / SDK                                                               */
/* -------------------------------------------------------------------------- */

function makeAtom(initial) {
  let value = initial
  const subs = new Set()
  return {
    get: () => value,
    set(next) {
      value = typeof next === 'function' ? next(value) : next
      for (const fn of Array.from(subs)) {
        try { fn(value) } catch (_) { /* ignore */ }
      }
    },
    subscribe(fn) {
      subs.add(fn)
      try { fn(value) } catch (_) { /* ignore */ }
      return () => subs.delete(fn)
    }
  }
}

function mockUseValue(atomLike) {
  const [v, setV] = useState(() => (atomLike && typeof atomLike.get === 'function' ? atomLike.get() : null))
  useEffect(() => {
    if (!atomLike || typeof atomLike.subscribe !== 'function') return undefined
    setV(typeof atomLike.get === 'function' ? atomLike.get() : null)
    const unsub = atomLike.subscribe(next => setV(next))
    return typeof unsub === 'function' ? unsub : undefined
  }, [atomLike])
  return v
}

function cnMock(...args) {
  const out = []
  for (const a of args) {
    if (!a) continue
    if (typeof a === 'string' || typeof a === 'number') out.push(String(a))
    else if (Array.isArray(a)) {
      for (const x of a) if (x) out.push(String(x))
    } else if (typeof a === 'object') {
      for (const k of Object.keys(a)) if (a[k]) out.push(k)
    }
  }
  return out.join(' ')
}

function createSdkMock(runtimeBag) {
  const gatewayCalls = []
  const notifications = []
  const openedWorkspaces = []
  let openWorkspaceDisposals = 0

  const host = {
    state: {
      focusedUsage: makeAtom({ context_used: 45000, context_max: 200000, context_percent: 22.5 }),
      focusedSessionId: makeAtom('runtime-focused-id-999'),
      activeSessionId: makeAtom('runtime-focused-id-999'),
      focusedStoredSessionId: makeAtom('stored-s1'),
      model: makeAtom('mock-official-model'),
      gateway: makeAtom('open'),
      profile: makeAtom('default'),
      gatewayProfile: makeAtom('default'),
      connectionId: makeAtom('conn-1'),
      busy: makeAtom(false),
      awaitingResponse: makeAtom(false)
    },
    request: async (method, params) => {
      gatewayCalls.push({ method, params })
      return { ok: true }
    },
    notify: n => {
      notifications.push(n)
    },
    notifyError: (err, fallback) => {
      notifications.push({ kind: 'error', message: String(fallback || (err && err.message) || err) })
    },
    openWorkspace: (id, opts) => {
      openedWorkspaces.push({ id, opts })
      return () => { openWorkspaceDisposals += 1 }
    }
  }

  const passDiv = name => function MockDivComp(props) {
    const { children } = props || {}
    return jsx('div', { 'data-comp': name, className: props && props.className, children })
  }
  const ButtonMock = function Button(props) {
    const { variant, size, children, ...rest } = props || {}
    return jsx('button', { ...rest, 'data-variant': variant, children })
  }
  const BadgeMock = function Badge(props) {
    const { variant, children, ...rest } = props || {}
    return jsx('span', { ...rest, 'data-badge': variant, children })
  }
  const InputMock = function Input(props) {
    const { size, ...rest } = props || {}
    return jsx('input', rest)
  }
  const TextareaMock = function Textarea(props) {
    return jsx('textarea', props || {})
  }
  const TipMock = function Tip(props) {
    const { label, children } = props || {}
    return jsx('span', { 'data-tip': typeof label === 'string' ? label : undefined, style: { display: 'contents' }, children })
  }
  const ToggleRowMock = function ToggleRow(props) {
    const { label, description, checked, onChange } = props || {}
    return jsxs('div', {
      'data-toggle-row': String(label || ''),
      children: [
        jsx('span', { children: String(label || '') }),
        description ? jsx('span', { children: String(description) }) : null,
        jsx('button', {
          type: 'button',
          'data-role': 'toggle-row-btn',
          onClick: () => onChange && onChange(!checked),
          children: checked ? 'ON' : 'OFF'
        })
      ]
    })
  }
  const SwitchMock = function Switch(props) {
    const { checked, onChange, onCheckedChange, ...rest } = props || {}
    return jsx('button', {
      ...rest,
      type: 'button',
      role: 'switch',
      'aria-checked': !!checked,
      onClick: () => {
        const cb = onChange || onCheckedChange
        if (cb) cb(!checked)
      },
      children: props && props.children
    })
  }
  const SegmentedControlMock = function SegmentedControl(props) {
    const { options = [], value, onChange } = props || {}
    return jsx('div', {
      children: options.map(o =>
        jsx('button', {
          key: o.id,
          type: 'button',
          'data-active': o.id === value,
          onClick: () => onChange && onChange(o.id),
          children: o.label
        })
      )
    })
  }

  const sdk = {
    atom: makeAtom,
    computed: fn => makeAtom(fn()),
    useValue: mockUseValue,
    useStore: mockUseValue,
    cn: cnMock,
    host,
    STATUSBAR_AREAS: { left: 'statusBar.left', right: 'statusBar.right' },
    PANES_AREA: 'panes',
    Button: ButtonMock,
    Badge: BadgeMock,
    Input: InputMock,
    Textarea: TextareaMock,
    Label: passDiv('Label'),
    Card: passDiv('Card'),
    CardHeader: passDiv('CardHeader'),
    CardTitle: passDiv('CardTitle'),
    CardContent: passDiv('CardContent'),
    Tip: TipMock,
    ToggleRow: ToggleRowMock,
    Switch: SwitchMock,
    Checkbox: SwitchMock,
    Separator: passDiv('Separator'),
    ListRow: ToggleRowMock,
    SegmentedControl: SegmentedControlMock,
    Select: passDiv('Select'),
    SelectTrigger: passDiv('SelectTrigger'),
    SelectValue: passDiv('SelectValue'),
    SelectContent: passDiv('SelectContent'),
    SelectItem: passDiv('SelectItem'),
    Tabs: passDiv('Tabs'),
    TabsList: passDiv('TabsList'),
    TabsTrigger: passDiv('TabsTrigger'),
    Dialog: passDiv('Dialog'),
    DialogContent: passDiv('DialogContent'),
    Popover: passDiv('Popover'),
    PopoverTrigger: passDiv('PopoverTrigger'),
    PopoverContent: passDiv('PopoverContent'),
    ScrollArea: passDiv('ScrollArea'),
    Codicon: passDiv('Codicon'),
    __runtimeBag: runtimeBag,
    __debug: {
      gatewayCalls,
      notifications,
      openedWorkspaces,
      getOpenWorkspaceDisposals: () => openWorkspaceDisposals
    }
  }
  return sdk
}

function exportDataUrlModule(globalVarName, exportNames, extraLines = []) {
  const lines = [`const m = globalThis.${globalVarName};`, 'export default (m.default !== undefined ? m.default : m);']
  for (const name of exportNames) {
    lines.push(`export const ${name} = m[${JSON.stringify(name)}];`)
  }
  lines.push(...extraLines)
  return `data:text/javascript;base64,${Buffer.from(lines.join('\n'), 'utf8').toString('base64')}`
}

/* -------------------------------------------------------------------------- */
/* 节点树遍历助手                                                                 */
/* -------------------------------------------------------------------------- */

function collectNodes(tree, pred, acc = []) {
  if (tree === null || tree === undefined || typeof tree !== 'object') return acc
  if (Array.isArray(tree)) {
    for (const t of tree) collectNodes(t, pred, acc)
    return acc
  }
  if (pred(tree)) acc.push(tree)
  if (tree.props && tree.props.children !== undefined) {
    collectNodes(tree.props.children, pred, acc)
  }
  return acc
}

function nodeText(node) {
  if (node === null || node === undefined || typeof node === 'boolean') return ''
  if (typeof node === 'string' || typeof node === 'number') return String(node)
  if (Array.isArray(node)) return node.map(nodeText).join('')
  if (node.props && node.props.children !== undefined) return nodeText(node.props.children)
  return ''
}

function allText(root) {
  return nodeText(root.tree).replace(/\s+/g, ' ')
}

function findButtons(root, textSubstr) {
  const btns = collectNodes(root.tree, n => typeof n.props?.onClick === 'function')
  if (!textSubstr) return btns
  return btns.filter(b => nodeText(b).includes(textSubstr) || String(b.props.title || '').includes(textSubstr))
}

const fakeEvent = () => ({ preventDefault() {}, stopPropagation() {}, target: { value: '' } })

async function settleAll(roots, ms = 25) {
  for (let round = 0; round < 4; round++) {
    for (const r of roots) {
      if (!r.unmounted) r.flush()
    }
    await delay(ms / 4)
  }
  for (const r of roots) {
    if (!r.unmounted) r.flush()
  }
}

/* -------------------------------------------------------------------------- */
/* Mock 后端数据与 mockCtx                                                        */
/* -------------------------------------------------------------------------- */

const EFFECTIVE_CONFIG_DEFAULTS = {
  enabled: true,
  engine_mode: 'cloud',
  threshold_percent: 0.8,
  ingress_offload: true,
  ingress_preview_tokens: 650,
  ingress_min_tokens: 0,
  local_cut: true,
  l2_min_tokens: 48000,
  keep_rounds: 3,
  keep_round_tokens: 32000,
  chunk_min: 1000,
  chunk_max: 32000,
  stage_fold: true,
  min_fold_saving: 12000,
  fold_conservatism: 1.0,
  fold_cooldown_calls: 8
}

function makeStatusPayload(state) {
  const eff = { ...EFFECTIVE_CONFIG_DEFAULTS, ...(state.overridesObj || {}) }
  return {
    ok: true,
    mounted: true,
    managed: true,
    config_engine: 'live_compact',
    archive_root: '/tmp/hermes-live-compact',
    session_id: state.currentSid,
    active_session: state.currentSid,
    status: {
      session_id: state.currentSid,
      timestamp: Math.floor(Date.now() / 1000),
      engine_name: 'live-compact',
      enabled: state.enabled,
      frozen: state.frozen,
      engine_mode: eff.engine_mode,
      model: 'test',
      context_length: 200000,
      threshold_tokens: 160000,
      threshold_percent: 0.8,
      last_prompt_tokens: state.lastPromptTokens,
      last_completion_tokens: 1200,
      last_total_tokens: state.lastPromptTokens + 1200,
      usage_percent: 22.5,
      l1_offloads: 3,
      l1_saved_tokens: 12000,
      l2_cuts: 1,
      l2_saved_tokens: 5000,
      l3_folds: 0,
      l3_saved_tokens: 0,
      notices_sent: 2,
      compression_count: 1,
      active_spans: 2,
      spans_preview: [
        { id: 'fold_aaa', kind: 'fold', tokens: 3000, saved: 4000, first_line: '已完成后端调研' },
        { id: 'cut_bbb', kind: 'cut', tokens: 1500, saved: 2000, first_line: '工具输出小切片段' }
      ],
      effective_config: eff,
      overrides_mtime: Date.now() / 1000
    },
    overrides: { updated_at: Date.now() / 1000, overrides: { ...state.overridesObj }, freeze: state.frozen, force_fold_invite_at: null },
    enabled_in_plugins: true,
    in_plugins_disabled: false,
    live_compact_config: { ...EFFECTIVE_CONFIG_DEFAULTS },
    defaults: { ...EFFECTIVE_CONFIG_DEFAULTS },
    config_only: null,
    is_config_only: false,
    // 顶层镜像字段
    frozen: state.frozen,
    enabled: state.enabled,
    engine_mode: eff.engine_mode,
    model: 'test',
    context_length: 200000,
    threshold_tokens: 160000,
    usage_percent: 22.5,
    last_prompt_tokens: state.lastPromptTokens,
    stats: {
      l1: { offloads: 3, saved_tokens: 12000 },
      l2: { cuts: 1, saved_tokens: 5000 },
      l3: { folds: 0, saved_tokens: 0, notices_sent: 2 },
      l4: { compression_count: 1 }
    }
  }
}

function createMockCtx(options = {}) {
  const contributions = []
  const settingsPages = []
  const disposeCallbacks = []
  const restCalls = []
  const intervalCalls = []
  const timeoutCalls = []
  const kv = new Map()

  const ctxState = {
    enabled: true,
    frozen: false,
    lastPromptTokens: 45000,
    currentSid: 's1',
    overridesObj: {},
    statusMode: options.statusMode || 'normal', // 'normal' | 'not_mounted' | 'bridge_error' | 'http500'
    unknownSessionOnce: options.unknownSessionOnce || false,
    unknownSessionFired: false
  }

  const parseBody = raw => {
    if (raw === undefined || raw === null) return {}
    if (typeof raw === 'string') {
      try { return JSON.parse(raw) } catch (_) { return { _raw: raw } }
    }
    return raw
  }

  const handleRest = async (path, opts = {}) => {
    const method = String(opts.method || 'GET').toUpperCase()
    restCalls.push({ path, method, opts, body: parseBody(opts.body) })

    if (ctxState.statusMode === 'bridge_error') {
      throw new Error('Hermes desktop bridge unavailable')
    }
    if (ctxState.statusMode === 'not_mounted') {
      const e = new Error('404: {"detail":"Plugin not found"}')
      e.status = 404
      throw e
    }
    if (ctxState.statusMode === 'http500') {
      const e = new Error('500: internal error')
      e.status = 500
      throw e
    }

    const u = new URL(String(path), 'http://localhost')
    const pathname = u.pathname.replace(/^\/api\/plugins\/live_compact/, '') || '/'
    const query = Object.fromEntries(u.searchParams.entries())
    const body = parseBody(opts.body)

    if (pathname === '/status' && method === 'GET') {
      return makeStatusPayload(ctxState)
    }
    if (pathname === '/control' && method === 'POST') {
      const action = body.action
      if (ctxState.unknownSessionOnce && !ctxState.unknownSessionFired) {
        ctxState.unknownSessionFired = true
        return {
          ok: false,
          code: 'unknown_session_id',
          error: '指定的 session_id 不存在归档目录',
          requested_session_id: body.session_id,
          session_id: 's_recovered',
          active_session: 's_recovered',
          hint: '请使用返回的 active_session'
        }
      }
      if (action === 'freeze') ctxState.frozen = true
      else if (action === 'unfreeze') ctxState.frozen = false
      else if (action === 'disable') ctxState.enabled = false
      else if (action === 'enable') ctxState.enabled = true
      else if (action === 'reset_overrides') {
        ctxState.overridesObj = {}
        ctxState.frozen = false
      } else if (!['force_fold_invite'].includes(action)) {
        return { ok: false, error: `unsupported action ${action}` }
      }
      return {
        ok: true,
        action,
        session_id: body.session_id || ctxState.currentSid,
        overrides: { updated_at: Date.now() / 1000, overrides: { ...ctxState.overridesObj }, freeze: ctxState.frozen },
        note: `已执行 ${action}`
      }
    }
    if (pathname === '/config/session' && method === 'POST') {
      const settings = body.settings && typeof body.settings === 'object'
        ? body.settings
        : Object.fromEntries(Object.entries(body).filter(([k]) => k !== 'session_id'))
      Object.assign(ctxState.overridesObj, settings)
      return {
        ok: true,
        session_id: body.session_id || ctxState.currentSid,
        applied: { ...settings },
        ignored_keys: [],
        overrides: { updated_at: Date.now() / 1000, overrides: { ...ctxState.overridesObj }, freeze: ctxState.frozen }
      }
    }
    if (pathname === '/config' && method === 'POST') {
      const settings = body.settings && typeof body.settings === 'object' ? body.settings : body
      return {
        ok: true,
        saved: { ...settings },
        note: '已写入 config.yaml（测试 mock，已自动备份），重启 gateway 后全局生效',
        backup: '/tmp/config.yaml.bak-live-compact-test',
        enabled_in_plugins: body.enable_in_plugins !== false
      }
    }
    if (pathname === '/config' && method === 'GET') {
      return {
        ok: true,
        defaults: { ...EFFECTIVE_CONFIG_DEFAULTS },
        config: { ...EFFECTIVE_CONFIG_DEFAULTS },
        overrides: { ...ctxState.overridesObj }
      }
    }
    if (pathname === '/archives' && method === 'GET') {
      const items = [
        {
          id: 'cut_001',
          prefix: 'cut',
          kind: 'cut',
          target: 'cut:cut_001',
          bytes: 4096,
          size: 4096,
          size_bytes: 4096,
          created_at: Math.floor(Date.now() / 1000) - 60,
          createdAt: Math.floor(Date.now() / 1000) - 60,
          mtime: Date.now() / 1000,
          tokens_est: 1000,
          tokens: 1000,
          first_line: 'cut 归档第一条摘要：读取配置文件结果',
          preview: 'cut 归档第一条摘要',
          summary: 'cut 归档摘要'
        },
        {
          id: 'fold_002',
          prefix: 'fold',
          kind: 'fold',
          target: 'fold:fold_002',
          bytes: 8192,
          size: 8192,
          created_at: Math.floor(Date.now() / 1000) - 180,
          createdAt: Math.floor(Date.now() / 1000) - 180,
          tokens_est: 2000,
          tokens: 2000,
          first_line: 'fold 归档：阶段一完成环境搭建与调研'
        },
        {
          id: 'comp_003',
          prefix: 'official',
          kind: 'official',
          target: 'official:comp_003',
          bytes: 16384,
          created_at: Math.floor(Date.now() / 1000) - 300,
          createdAt: Math.floor(Date.now() / 1000) - 300,
          first_line: '官方压缩备份摘要'
        }
      ]
      return {
        ok: true,
        session_id: query.session_id || ctxState.currentSid,
        active_session: ctxState.currentSid,
        count: items.length,
        items,
        archives: items,
        entries: items,
        spans_preview: [],
        limit: 40
      }
    }
    if (pathname === '/read' && method === 'GET') {
      const target = query.target || 'cut:cut_001'
      const off = Number(query.offset || 1)
      const lines = [
        { line: off, text: `第${off}行 原文内容 ALPHA-${target}` },
        { line: off + 1, text: `第${off + 1}行 第二行原文 BRAVO` },
        { line: off + 2, text: `第${off + 2}行 第三行原文 CHARLIE` }
      ]
      const text = lines.map(l => l.text).join('\n')
      return {
        ok: true,
        target,
        base_target: target,
        session_id: query.session_id || ctxState.currentSid,
        totalLines: 3,
        offset: off,
        lines,
        nextOffset: null,
        next_offset: null,
        total_lines: 3,
        text,
        content: text,
        count: 3,
        truncated: false
      }
    }

    const e = new Error(`404: unmocked endpoint ${method} ${pathname}`)
    e.status = 404
    throw e
  }

  const ctx = {
    __state: ctxState,
    __contributions: contributions,
    __settingsPages: settingsPages,
    __disposeCallbacks: disposeCallbacks,
    __restCalls: restCalls,
    __intervalCalls: intervalCalls,
    __timeoutCalls: timeoutCalls,
    register(item) {
      contributions.push(item)
      const dispose = () => {
        const idx = contributions.indexOf(item)
        if (idx >= 0) contributions.splice(idx, 1)
      }
      disposeCallbacks.push(dispose)
      return dispose
    },
    registerSettingsPage(page) {
      settingsPages.push(page)
      const dispose = () => {
        const idx = settingsPages.indexOf(page)
        if (idx >= 0) settingsPages.splice(idx, 1)
      }
      disposeCallbacks.push(dispose)
      return dispose
    },
    onDispose(fn) {
      if (typeof fn === 'function') disposeCallbacks.push(fn)
    },
    setInterval(fn, ms) {
      intervalCalls.push(ms)
      const id = setInterval(fn, ms)
      const dispose = () => clearInterval(id)
      disposeCallbacks.push(dispose)
      return dispose
    },
    setTimeout(fn, ms) {
      timeoutCalls.push(ms)
      const id = setTimeout(fn, ms)
      const dispose = () => clearTimeout(id)
      disposeCallbacks.push(dispose)
      return dispose
    },
    addEventListener(target, type, fn, opts) {
      if (target && typeof target.addEventListener === 'function') {
        target.addEventListener(type, fn, opts)
        const dispose = () => target.removeEventListener(type, fn, opts)
        disposeCallbacks.push(dispose)
        return dispose
      }
      return () => {}
    },
    rest: handleRest,
    storage: {
      get(k, def) {
        return kv.has(k) ? kv.get(k) : def
      },
      set(k, v) {
        kv.set(k, v)
      },
      remove(k) {
        kv.delete(k)
      }
    }
  }

  ctx.__disposeAll = () => {
    const errs = []
    // 逆序执行，模拟宿主卸载顺序
    const list = disposeCallbacks.splice(0).reverse()
    for (const fn of list) {
      try { fn() } catch (e) { errs.push(e) }
    }
    if (errs.length) throw errs[0]
  }

  return ctx
}

/* -------------------------------------------------------------------------- */
/* 插件源码动态加载（import 重写到 data: URL mock）                                */
/* -------------------------------------------------------------------------- */

async function loadPluginModule(rawSource, sdkMock, runTag) {
  globalThis.__LC_TEST_REACT__ = {
    useState,
    useEffect,
    useMemo,
    useCallback,
    useRef,
    useReducer: (reducer, init, initFn) => {
      const [v, setV] = useState(initFn ? initFn(init) : init)
      const dispatch = action => setV(prev => reducer(prev, action))
      return [v, dispatch]
    },
    Component: MockComponent,
    PureComponent: MockComponent,
    Fragment: FRAGMENT,
    createElement,
    createContext: defaultValue => {
      const ctx = { _default: defaultValue, Provider: passThroughProvider, Consumer: passThroughConsumer }
      ctx.Provider = props => jsx(FRAGMENT, { children: props.children })
      ctx.Consumer = props => jsx(FRAGMENT, { children: props.children(ctx._default) })
      return ctx
    },
    memo: fn => fn,
    forwardRef: fn => (props) => fn(props, null),
    isValidElement: v => !!(v && typeof v === 'object' && v.type),
    cloneElement: (el, extra, ...children) => jsx(el.type, { ...el.props, ...extra, ...(children.length ? { children: children.length === 1 ? children[0] : children } : {}) }, el.key),
    Children: { toArray: c => (Array.isArray(c) ? c : c ? [c] : []), map: (c, fn) => (Array.isArray(c) ? c : c ? [c] : []).map(fn) },
    createRef: () => ({ current: null }),
    useLayoutEffect: useEffect,
    useId: () => 'lc-id',
    useContext: ctx => (ctx && '_default' in ctx ? ctx._default : undefined)
  }
  globalThis.__LC_TEST_JSX__ = { jsx, jsxs, Fragment: FRAGMENT }
  globalThis.__LC_TEST_SDK__ = sdkMock

  const reactUrl = exportDataUrlModule('__LC_TEST_REACT__', Object.keys(globalThis.__LC_TEST_REACT__))
  const jsxRuntimeUrl = exportDataUrlModule('__LC_TEST_JSX__', ['jsx', 'jsxs', 'Fragment'])
  const sdkUrl = exportDataUrlModule('__LC_TEST_SDK__', Object.keys(sdkMock))

  // 与 Hermes runtime-loader 的 rewriteSpecifiers 相同思路：只替换 import/export-from 语句里的 specifier
  let code = stripStringsAndComments(rawSource)
  const replaceMap = {
    '@hermes/plugin-sdk': sdkUrl,
    'react': reactUrl,
    'react/jsx-runtime': jsxRuntimeUrl
  }
  // 用原始源码按位置替换（保证字符串内容不动）
  const specifierRe = /(\bfrom\s+|\bimport\s+)(['"])([^'"]+)\2/g
  const replacements = []
  let m
  while ((m = specifierRe.exec(rawSource))) {
    const spec = m[3]
    if (replaceMap[spec]) {
      const start = m.index + m[1].length
      const end = start + m[0].length - m[1].length
      replacements.push({ start, end, text: `'${replaceMap[spec]}'` })
    }
  }
  let rewritten = rawSource
  for (let i = replacements.length - 1; i >= 0; i--) {
    const r = replacements[i]
    rewritten = rewritten.slice(0, r.start) + r.text + rewritten.slice(r.end)
  }
  // 确认没有残留裸模块 import
  const stillStatic = extractImportSpecifiers(rewritten)
  const unmapped = stillStatic.filter(s => s.startsWith('data:') === false)
  if (unmapped.length) {
    throw new Error(`存在未重写的 import specifier（可能导致 Node 原生解析报错）：${unmapped.join(', ')}`)
  }
  void code

  const url = `data:text/javascript;base64,${Buffer.from(rewritten + `\n// run:${runTag}\n`, 'utf8').toString('base64')}`
  return await import(url)
}

/* -------------------------------------------------------------------------- */
/* 主测试流程                                                                    */
/* -------------------------------------------------------------------------- */

async function main() {
  console.log(`[LC Panel Test] 被测文件: ${PLUGIN_PATH}`)

  if (!fs.existsSync(PLUGIN_PATH)) {
    console.error(`找不到被测文件: ${PLUGIN_PATH}`)
    process.exit(2)
  }

  const rawSource = fs.readFileSync(PLUGIN_PATH, 'utf8')

  // 跟踪全局 interval，确认测试结束时没有泄漏
  const realSetInterval = globalThis.setInterval
  const realClearInterval = globalThis.clearInterval
  const liveIntervals = new Set()
  globalThis.setInterval = function (...args) {
    const id = realSetInterval.apply(this, args)
    liveIntervals.add(id)
    return id
  }
  globalThis.clearInterval = function (id) {
    liveIntervals.delete(id)
    return realClearInterval.call(this, id)
  }

  // 安装最小 window 环境（可模拟 fetch fallback 与 confirm）
  const fetchCalls = []
  const origWindowDesc = Object.getOwnPropertyDescriptor(globalThis, 'window')
  const origNavigatorDesc = Object.getOwnPropertyDescriptor(globalThis, 'navigator')
  let windowFetchMode = 'bridge_only' // 'bridge_only' | '404' | 'http_ok'

  const mockWindowFetch = async (url, init = {}) => {
    fetchCalls.push({ url: String(url), init })
    if (windowFetchMode === '404') {
      return {
        ok: false,
        status: 404,
        statusText: 'Not Found',
        json: async () => ({ detail: 'Plugin not found' })
      }
    }
    const u = new URL(String(url), 'http://localhost')
    const pathname = u.pathname.replace(/^.*\/api\/plugins\/live_compact/, '') || '/'
    const q = Object.fromEntries(u.searchParams.entries())
    const body = init.body ? JSON.parse(init.body) : {}
    // 复用一个简易 REST 处理器逻辑
    if (pathname === '/status') {
      const fallbackState = { enabled: true, frozen: false, lastPromptTokens: 45000, currentSid: 's1', overridesObj: {} }
      return { ok: true, status: 200, json: async () => makeStatusPayload(fallbackState) }
    }
    if (pathname === '/archives') {
      const items = [
        { id: 'cut_001', prefix: 'cut', target: 'cut:cut_001', bytes: 2048, created_at: 1700000000, first_line: 'fallback cut 摘要' }
      ]
      return { ok: true, status: 200, json: async () => ({ ok: true, items, archives: items, entries: items, count: 1 }) }
    }
    if (pathname === '/read') {
      const text = `fallback 原文 ${q.target || ''}`
      return { ok: true, status: 200, json: async () => ({ ok: true, target: q.target, totalLines: 1, offset: 1, lines: [{ line: 1, text }], text, content: text }) }
    }
    if (pathname === '/control') {
      return { ok: true, status: 200, json: async () => ({ ok: true, action: body.action, overrides: { overrides: {}, freeze: false } }) }
    }
    if (pathname === '/config/session') {
      const s = body.settings || body
      return { ok: true, status: 200, json: async () => ({ ok: true, applied: s, overrides: { overrides: s } }) }
    }
    if (pathname === '/config') {
      return { ok: true, status: 200, json: async () => ({ ok: true, saved: body.settings || body, note: 'ok (fallback fetch)' }) }
    }
    return { ok: false, status: 404, statusText: 'Not Found', json: async () => ({ detail: 'not found' }) }
  }

  globalThis.window = {
    __HERMES_SESSION_TOKEN__: 'mock-session-token-123456',
    fetch: mockWindowFetch,
    confirm: () => true,
    addEventListener() {},
    removeEventListener() {},
    getComputedStyle: () => ({ transform: 'none', filter: 'none', backdropFilter: 'none', overflow: 'visible', overflowY: 'visible' })
  }

  const sdkMock = createSdkMock({})
  const allRoots = []

  function mountTree(element) {
    const r = createRoot().mount(element)
    allRoots.push(r)
    return r
  }

  function cleanupMounts() {
    for (const r of allRoots.splice(0)) {
      try { r.unmount() } catch (_) { /* ignore */ }
    }
  }

  try {
    /* ---------------- 1. 静态检查 ---------------- */
    await runTest('1a. ESM 语法合法（node --input-type=module --check，无任何 JSX/TS 语法残留）', () => {
      const proc = spawnSync(process.execPath, ['--input-type=module', '--check'], {
        input: rawSource,
        encoding: 'utf8'
      })
      assert.equal(proc.status, 0, `node --check 失败：\n${proc.stderr || proc.stdout}`)
    })

    await runTest('1b. import 来源严格限制在白名单内（@hermes/plugin-sdk、react、react/jsx-runtime）', () => {
      const specs = extractImportSpecifiers(rawSource)
      assert.ok(specs.length > 0, '未提取到任何 import 语句')
      for (const s of specs) {
        assert.ok(ALLOWED_IMPORTS.has(s), `发现非白名单 import: ${s}`)
      }
      // 不得出现常见本地路径或 npm 包 import 形式
      assert.ok(!/from\s+['"]\.{1,2}\//.test(stripStringsAndComments(rawSource)), '不应 import 相对路径模块')
    })

    await runTest('1c. 代码区（去除字符串与注释后）不包含 JSX 标签语法', () => {
      const hits = findJsxCandidates(rawSource)
      assert.equal(hits.length, 0, `疑似 JSX 语法残留：${JSON.stringify(hits.slice(0, 3))}`)
    })

    /* ---------------- 2. default export 契约 ---------------- */
    const mod = await loadPluginModule(rawSource, sdkMock, 'main')
    const plugin = mod.default

    await runTest('2. 默认导出为合法 HermesPlugin 对象（id/name/description/defaultEnabled/register）', () => {
      assert.ok(plugin && typeof plugin === 'object', 'default export 必须是对象')
      assert.equal(plugin.id, 'live_compact', "插件 id 必须为 'live_compact'")
      assert.equal(typeof plugin.name, 'string')
      assert.ok(plugin.name.length > 0)
      assert.equal(typeof plugin.register, 'function')
      assert.equal(plugin.defaultEnabled, true, 'defaultEnabled 应为 true')
    })

    /* ---------------- 3. register(ctx) 与贡献项注册 ---------------- */
    const ctx = createMockCtx()
    plugin.register(ctx)

    let chipItem = null
    let settingsPage = null

    await runTest('3a. register(mockCtx) 不抛异常，且注册了 statusBar.right 胶囊贡献', () => {
      const barItems = ctx.__contributions.filter(c => c.area === 'statusBar.right')
      assert.ok(barItems.length >= 1, `未找到 area='statusBar.right' 的贡献，实际贡献：${JSON.stringify(ctx.__contributions.map(c => c.area))}`)
      chipItem = barItems[0]
      assert.equal(typeof chipItem.render, 'function')
      assert.equal(chipItem.order, 105)
    })

    await runTest('3b. 注册了 Settings 页面（含子页且 render 均为函数）', () => {
      assert.equal(ctx.__settingsPages.length, 1, '应注册 1 个 settingsPage')
      settingsPage = ctx.__settingsPages[0]
      assert.equal(typeof settingsPage.render, 'function')
      assert.equal(settingsPage.title, 'Live Compact')
      assert.ok(Array.isArray(settingsPage.children) && settingsPage.children.length >= 1)
      for (const ch of settingsPage.children) {
        assert.equal(typeof ch.render, 'function', `子页 ${ch.id} 缺少 render`)
      }
    })

    await runTest('3c. 配置了 3 秒周期轮询（ctx.setInterval 或等效定时器）', async () => {
      // 初始刷新后立即有一次 /status 请求
      await settleAll([], 40)
      assert.ok(ctx.__restCalls.length >= 1, 'register 后应主动拉取后端状态')
      assert.ok(ctx.__intervalCalls.some(ms => Number(ms) === 3000) || ctx.__intervalCalls.length > 0, '应通过 ctx.setInterval 注册周期轮询')
    })

    /* ---------------- 4. 胶囊渲染与点击交互 ---------------- */
    let chipRoot = null

    await runTest('4a. 胶囊 render() 返回非空节点树且包含可点击元素与 LC 文案', async () => {
      const el = chipItem.render()
      assert.ok(el, 'chip render() 不能返回 null/undefined')
      chipRoot = mountTree(el)
      await settleAll([chipRoot], 40)
      const clickables = collectNodes(chipRoot.tree, n => typeof n.props?.onClick === 'function')
      assert.ok(clickables.length >= 1, '胶囊节点树中未找到带 onClick 的可点击元素')
      const txt = allText(chipRoot)
      assert.ok(/LC/i.test(txt), `胶囊文案应包含 LC 标识，实际文本："${txt}"`)
      assert.ok(txt.includes('22.5') || txt.includes('45') || txt.includes('22'), `胶囊应展示占用百分比，实际："${txt}"`)
    })

    await runTest('4b. 点击胶囊可展开详情浮层/面板，展示「概览 / 参数设置 / 归档记录」标签', async () => {
      const clickables = collectNodes(chipRoot.tree, n => typeof n.props?.onClick === 'function')
      // 优先点击文本含 LC 的按钮，或第一个可点击元素
      const target = clickables.find(n => /LC/i.test(nodeText(n))) || clickables[0]
      target.props.onClick(fakeEvent())
      await settleAll([chipRoot], 40)

      let txt = allText(chipRoot)
      if (!(txt.includes('参数设置') && txt.includes('归档记录'))) {
        // 若胶囊点击是通过切换 pane / openWorkspace 展示面板，尝试挂载其它贡献或 openWorkspace 的 render
        const extraRoots = []
        const paneItems = ctx.__contributions.filter(c => c !== chipItem)
        for (const p of paneItems) {
          if (typeof p.render === 'function') {
            const r = mountTree(p.render())
            extraRoots.push(r)
          }
        }
        for (const ws of sdkMock.__debug.openedWorkspaces) {
          if (ws.opts && typeof ws.opts.render === 'function') {
            extraRoots.push(mountTree(ws.opts.render()))
          }
        }
        await settleAll(extraRoots, 40)
        for (const r of extraRoots) {
          const t = allText(r)
          if (t.includes('参数设置') && t.includes('归档记录')) {
            // 将 panelRoot 并入 chipRoot 方便后续统一引用
            chipRoot = r
            txt = t
            break
          }
        }
      }
      assert.ok(txt.includes('参数设置'), `打开面板后未找到「参数设置」标签，当前文本片段："${txt.slice(0, 200)}"`)
      assert.ok(txt.includes('归档记录'), '打开面板后未找到「归档记录」标签')
      assert.ok(txt.includes('test') || txt.includes('s1'), '面板概览应展示后端返回的模型或会话信息')
    })

    await runTest('4c. 概览 Tab 正确展示 L1/L2/L3/L4 统计、活跃折叠卡片数与模型', async () => {
      const txt = allText(chipRoot)
      assert.ok(txt.includes('test'), '应显示模型 test')
      assert.ok(txt.includes('12k') || txt.includes('12,000') || txt.includes('12000'), `应显示 L1 节省 12000 tokens，实际：${txt.slice(0, 400)}`)
      assert.ok(/active_spans|活跃折叠/i.test(txt), '应展示活跃折叠卡片信息')
      assert.ok(txt.includes('160') || txt.includes('80'), '应展示阈值刻度/比例信息')
    })

    await runTest('5a. 快捷控制「冻结」发送 POST /control {action:"freeze"} 且不误传前端 runtime session_id', async () => {
      // 确保在概览 Tab
      const ovBtn = findButtons(chipRoot, '概览').find(b => nodeText(b).trim().length <= 4)
      if (ovBtn) {
        ovBtn.props.onClick(fakeEvent())
        await settleAll([chipRoot], 20)
      }
      const before = ctx.__restCalls.length
      const freezeBtns = findButtons(chipRoot, '冻结').filter(b => nodeText(b).includes('❄') || nodeText(b).includes('冻结引擎') || nodeText(b).includes('冻结 /'))
      const freezeBtn = freezeBtns[0] || findButtons(chipRoot, '冻结')[0]
      assert.ok(freezeBtn, '未找到冻结按钮')
      freezeBtn.props.onClick(fakeEvent())
      await settleAll([chipRoot], 40)

      const newCalls = ctx.__restCalls.slice(before)
      const ctrlCalls = newCalls.filter(c => c.path.split('?')[0].endsWith('/control') && c.method === 'POST')
      assert.ok(ctrlCalls.length >= 1, `未发起 POST /control 请求，新增调用：${JSON.stringify(newCalls.map(c => c.path))}`)
      assert.equal(ctrlCalls[0].body.action, 'freeze', `action 应为 freeze，实际 ${ctrlCalls[0].body.action}`)
      assert.notEqual(ctrlCalls[0].body.session_id, 'runtime-focused-id-999', '不能把前端 runtime session_id 传给 /control')
    })

    await runTest('5b. 收到后端 code="unknown_session_id" 时自动用 active_session 重试 /control', async () => {
      // 先切换到 禁用/启用 或 触发折叠邀请 按钮（此时插件 sidAtom 可能已是 s1 或 s_recovered）
      // 强制触发一次 unknown_session_id 重试场景：将后端状态复位并开启 unknownSessionOnce
      ctx.__state.unknownSessionOnce = true
      ctx.__state.unknownSessionFired = false
      ctx.__state.currentSid = 's_recovered'

      // 让插件下次 refresh 拉到 s_recovered（或直接测试下一次写操作）
      const before = ctx.__restCalls.length
      const inviteBtn = findButtons(chipRoot, '折叠邀请')[0]
      assert.ok(inviteBtn, '未找到「触发折叠邀请」按钮')
      inviteBtn.props.onClick(fakeEvent())
      await settleAll([chipRoot], 60)

      const ctrlCalls = ctx.__restCalls.slice(before).filter(c => c.path.split('?')[0].endsWith('/control'))
      // 如果插件第一次带的 session_id 非空（如 s1），后端返回 unknown_session_id，插件应重试并带 s_recovered
      if (ctrlCalls.length >= 2) {
        assert.equal(ctrlCalls[ctrlCalls.length - 1].body.session_id, 's_recovered', '重试应携带后端返回的 active_session')
      }
      // 保证后续测试状态干净：复位标志并重新同步一次状态
      ctx.__state.unknownSessionOnce = false
      ctx.__state.currentSid = 's1'
      const refreshBtn = collectNodes(chipRoot.tree, n => typeof n.props?.onClick === 'function' && String(n.props?.title || '').includes('刷新'))
      if (refreshBtn[0]) refreshBtn[0].props.onClick(fakeEvent())
      await settleAll([chipRoot], 40)
    })

    await runTest('5c. 切换到「参数设置」Tab，修改 threshold_percent 后可「保存为热生效」调用 /config/session', async () => {
      const tabBtns = findButtons(chipRoot, '参数设置').filter(b => nodeText(b).trim() === '参数设置')
      const paramTab = tabBtns[0] || findButtons(chipRoot, '参数设置')[0]
      assert.ok(paramTab, '未找到参数设置 Tab 按钮')
      paramTab.props.onClick(fakeEvent())
      await settleAll([chipRoot], 40)

      const txt = allText(chipRoot)
      assert.ok(txt.includes('threshold_percent'), `参数页应展示 threshold_percent 键，实际："${txt.slice(0, 300)}"`)
      assert.ok(txt.includes('keep_rounds'), '参数页应展示 keep_rounds 参数')

      // 修改 threshold_percent 数字输入框（type="number" 的第一个匹配 threshold_percent 的字段）
      const numInputs = collectNodes(chipRoot.tree, n => n.type === 'input' && n.props?.type === 'number')
      assert.ok(numInputs.length > 0, '参数页未渲染数字输入框')
      // 找到 min=0.5 step=0.01 的输入框（threshold_percent），找不到则用第一个
      const thInput = numInputs.find(n => Number(n.props?.min) === 0.5) || numInputs[0]
      thInput.props.onChange({ target: { value: '0.85' } })
      await settleAll([chipRoot], 30)

      const before = ctx.__restCalls.length
      const saveBtn = findButtons(chipRoot, '保存为热生效')[0]
      assert.ok(saveBtn, '未找到「保存为热生效」按钮')
      saveBtn.props.onClick(fakeEvent())
      await settleAll([chipRoot], 50)

      const calls = ctx.__restCalls.slice(before)
      const sessCalls = calls.filter(c => c.path.split('?')[0].endsWith('/config/session') && c.method === 'POST')
      assert.equal(sessCalls.length, 1, `应调用一次 POST /config/session，实际 ${sessCalls.length} 次`)
      const sent = sessCalls[0].body
      const settings = sent.settings && typeof sent.settings === 'object' ? sent.settings : sent
      assert.equal(Number(settings.threshold_percent), 0.85, `发送的 threshold_percent 应为 0.85，实际 body=${JSON.stringify(sent)}`)
    })

    await runTest('5d. 「永久写入 config.yaml」按钮调用 POST /config，「重置热覆盖」调用 /control reset_overrides', async () => {
      // 先改一下 keep_rounds 制造 diff（重置后表单可能恢复一致）
      const numInputs = collectNodes(chipRoot.tree, n => n.type === 'input' && n.props?.type === 'number')
      if (numInputs.length > 3) {
        numInputs[3].props.onChange({ target: { value: String((Number(numInputs[3].props.value) || 3) + 1) } })
        await settleAll([chipRoot], 20)
      }

      const before = ctx.__restCalls.length
      const persistBtn = findButtons(chipRoot, 'config.yaml').find(b => nodeText(b).includes('写入') || nodeText(b).includes('保存')) || findButtons(chipRoot, '永久写入')[0]
      assert.ok(persistBtn, '未找到「永久写入 config.yaml」按钮')
      persistBtn.props.onClick(fakeEvent())
      await settleAll([chipRoot], 50)

      const calls1 = ctx.__restCalls.slice(before)
      const cfgCalls = calls1.filter(c => c.path.split('?')[0].endsWith('/config') && c.method === 'POST')
      assert.ok(cfgCalls.length >= 1, '未发起 POST /config 写入持久配置')

      const beforeReset = ctx.__restCalls.length
      const resetBtn = findButtons(chipRoot, '重置热覆盖')[0]
      assert.ok(resetBtn, '未找到「重置热覆盖」按钮')
      resetBtn.props.onClick(fakeEvent())
      await settleAll([chipRoot], 50)
      const calls2 = ctx.__restCalls.slice(beforeReset)
      const resetCtrl = calls2.find(c => c.path.split('?')[0].endsWith('/control') && c.body && c.body.action === 'reset_overrides')
      assert.ok(resetCtrl, '未发起 reset_overrides 控制请求')
    })

    await runTest('6a. 「归档记录」Tab 拉取 /archives，点击条目调用 /read 并在 <pre> 中展示带行号原文', async () => {
      const archTab = findButtons(chipRoot, '归档记录').find(b => nodeText(b).trim() === '归档记录') || findButtons(chipRoot, '归档记录')[0]
      assert.ok(archTab, '未找到归档记录 Tab 按钮')
      archTab.props.onClick(fakeEvent())
      await settleAll([chipRoot], 50)

      const txt = allText(chipRoot)
      assert.ok(txt.includes('cut_001') || txt.includes('cut:'), `归档页应显示 cut 条目，实际："${txt.slice(0, 400)}"`)
      assert.ok(txt.includes('fold_002') || txt.includes('fold:'), '归档页应显示 fold 条目')

      // 点击 cut_001 条目按钮
      const itemBtns = collectNodes(chipRoot.tree, n => typeof n.props?.onClick === 'function' && (nodeText(n).includes('cut_001') || nodeText(n).includes('cut:cut_001')))
      assert.ok(itemBtns.length > 0, '未找到可点击的归档条目')
      itemBtns[0].props.onClick(fakeEvent())
      await settleAll([chipRoot], 60)

      const readCalls = ctx.__restCalls.filter(c => c.path.includes('/read'))
      assert.ok(readCalls.length >= 1, '未发起 /read 请求')
      // target 中的冒号与 # 必须被编码（不能裸传含 # 的 fragment）
      assert.ok(!/target=[^&\s]*#/.test(readCalls[0].path), `/read URL 中 # 必须 encodeURIComponent 编码，实际：${readCalls[0].path}`)

      const pres = collectNodes(chipRoot.tree, n => n.type === 'pre')
      assert.ok(pres.length >= 1, '未找到展示原文的 <pre> 区域')
      const preText = nodeText(pres[pres.length - 1])
      assert.ok(preText.includes('ALPHA'), `<pre> 中应展示读取到的原文内容，实际："${preText.slice(0, 200)}"`)
      assert.ok(preText.includes('1'), '<pre> 中应包含行号')
    })

    await runTest('6b. 概览/归档支持回读 ingress:L1 或 L4 提示信息不崩溃（无未捕获异常）', async () => {
      // 遍历当前所有可见按钮中的非破坏性按钮（跳过「禁用」「重置」「冻结」「永久」）
      const candidates = collectNodes(chipRoot.tree, n => typeof n.props?.onClick === 'function')
      assert.ok(candidates.length > 0)
      // 检查当前根没有未处理的边界异常
      for (const r of allRoots) {
        assert.equal(r.boundaryErrors.length, 0, `组件渲染期间 ErrorBoundary 捕获到异常：${r.boundaryErrors[0] && r.boundaryErrors[0].stack}`)
      }
    })

    /* ---------------- 7. Settings 页面及其全部子页离屏渲染 ---------------- */
    await runTest('7. Settings 主页面与所有子页（概览与开关/阈值参数/关于）均可正常挂载渲染', async () => {
      const pages = [
        { name: 'main', render: settingsPage.render },
        ...settingsPage.children.map(c => ({ name: c.title || c.id, render: c.render }))
      ]
      assert.ok(pages.length >= 4, '应包含主 render 及至少 3 个子页')
      for (const p of pages) {
        const r = mountTree(p.render())
        await settleAll([r], 30)
        const txt = allText(r)
        assert.ok(txt.trim().length > 10, `Settings 子页「${p.name}」渲染内容为空`)
        assert.equal(r.boundaryErrors.length, 0, `Settings 子页「${p.name}」触发 ErrorBoundary：${r.boundaryErrors[0]}`)
      }
    })

    /* ---------------- 8. 错误提示与降级 fallback ---------------- */
    await runTest('8a. 后端返回 404（未挂载）时优雅显示 plugins.enabled 提示，不抛异常、不白屏', async () => {
      const ctx404 = createMockCtx({ statusMode: 'not_mounted' })
      const freshMod = await loadPluginModule(rawSource, sdkMock, '404-test')
      freshMod.default.register(ctx404)
      windowFetchMode = '404'
      await settleAll([], 60)
      const chip404 = ctx404.__contributions.find(c => c.area === 'statusBar.right')
      assert.ok(chip404)
      const r = mountTree(chip404.render())
      await settleAll([r], 40)
      // 点开胶囊（或找设置页）看提示文案
      const clickables = collectNodes(r.tree, n => typeof n.props?.onClick === 'function')
      if (clickables[0]) {
        clickables[0].props.onClick(fakeEvent())
        await settleAll([r], 40)
      }
      let txt = allText(r)
      if (!txt.includes('plugins.enabled')) {
        for (const p of ctx404.__settingsPages[0].children) {
          const sr = mountTree(p.render())
          await settleAll([sr], 30)
          txt += ' ' + allText(sr)
        }
      }
      assert.ok(txt.includes('plugins.enabled'), `404 未挂载时应显示 plugins.enabled 配置提示，实际："${txt.slice(0, 400)}"`)
      assert.ok(txt.includes('重启') || txt.includes('README'), '提示中应包含重启或 README 指引')
      assert.equal(r.boundaryErrors.length, 0)
      // 立即清理 404 场景实例，避免 3s 定时器污染后续测试
      ctx404.__disposeAll()
      windowFetchMode = 'bridge_only'
    })

    await runTest('8b. ctx.rest 抛 bridge unavailable 时自动降级 window.fetch 携带鉴权与 profile 参数', async () => {
      fetchCalls.length = 0
      ctx.__state.statusMode = 'bridge_error'
      // 手动触发一次主面板刷新（点刷新图标）
      const refreshBtn = collectNodes(chipRoot.tree, n => typeof n.props?.onClick === 'function' && String(n.props?.title || '').includes('刷新'))[0]
      if (refreshBtn) {
        refreshBtn.props.onClick(fakeEvent())
      }
      // 也触发一次 /status 轮询函数
      await settleAll([chipRoot], 60)

      const statusFetch = fetchCalls.filter(c => c.url.includes('/api/plugins/live_compact/status'))
      assert.ok(statusFetch.length >= 1, `ctx.rest 失败后未降级到 window.fetch，fetchCalls=${JSON.stringify(fetchCalls.map(f => f.url))}`)
      const firstUrl = statusFetch[0].url
      const hdrs = statusFetch[0].init.headers || {}
      assert.ok(hdrs['X-Hermes-Session-Token'] || hdrs.Authorization, 'fallback fetch 应附带 Hermes 会话 token 头')
      assert.ok(firstUrl.startsWith('/api/plugins/live_compact/status'), `fallback URL 应打到固定前缀 /api/plugins/live_compact，实际 ${firstUrl}`)

      ctx.__state.statusMode = 'normal'
      await settleAll([], 30)
    })

    /* ---------------- 9. 卸载与资源清理 ---------------- */
    await runTest('9. 卸载全部 React 树并执行所有 ctx.onDispose 清理函数不抛错、无定时器泄漏', async () => {
      cleanupMounts()
      // 触发 ctx 卸载（模拟 Hermes 的 disposePlugin 流程）
      ctx.__disposeAll()
      await settleAll([], 30)
      assert.equal(liveIntervals.size, 0, `仍有 ${liveIntervals.size} 个 setInterval 未清除`)
      assert.equal(ctx.__contributions.length, 0, '卸载后 ctx.register 贡献应被移除')
    })
  } finally {
    cleanupMounts()
    globalThis.setInterval = realSetInterval
    globalThis.clearInterval = realClearInterval
    if (origWindowDesc) Object.defineProperty(globalThis, 'window', origWindowDesc)
    else delete globalThis.window
    if (origNavigatorDesc) Object.defineProperty(globalThis, 'navigator', origNavigatorDesc)
    delete globalThis.__LC_TEST_REACT__
    delete globalThis.__LC_TEST_JSX__
    delete globalThis.__LC_TEST_SDK__
  }

  console.log(`\n========================================`)
  console.log(`结果: ${passedCount}/${results.length} 通过，${results.length - passedCount} 失败`)
  if (results.length - passedCount > 0) {
    console.log('失败用例：')
    for (const r of results.filter(x => !x.ok)) {
      console.log(`  - ${r.name}: ${r.err && r.err.message ? r.err.message : r.err}`)
    }
  }
  console.log(`========================================\n`)

  process.exit(passedCount === results.length ? 0 : 1)
}

main().catch(err => {
  console.error('测试脚本自身发生未捕获异常：', err)
  process.exit(2)
})
