/**
 * Live Compact — Hermes Desktop 运行时磁盘插件（纯 ESM JS，无 JSX 语法）
 *
 * 部署位置（两种均兼容，后端挂载点恒为 /api/plugins/live_compact/）：
 *   1. ~/.hermes/plugins/live_compact/desktop/plugin.js（由宿主 materialize 到 desktop-plugins/live_compact/）
 *   2. ~/.hermes/desktop-plugins/live-compact-panel/plugin.js（手动拷贝；插件 id 固定为 live_compact，
 *      因此 ctx.rest 始终请求 /api/plugins/live_compact<path>）
 */

import * as SDK from '@hermes/plugin-sdk'
import { jsx, jsxs, Fragment } from 'react/jsx-runtime'
import { useState, useEffect, useMemo, useRef, useCallback, Component } from 'react'

const PLUGIN_ID = 'live_compact'
const API_PREFIX = '/api/plugins/live_compact'

/* -------------------------------------------------------------------------- */
/* SDK 安全解构与兜底组件（缺组件时绝不白屏）                                    */
/* -------------------------------------------------------------------------- */

const host = SDK.host || {}
const hostState = (host && host.state) || {}
const cn = typeof SDK.cn === 'function' ? SDK.cn : (...args) => args.filter(Boolean).join(' ')

function fallbackAtom(initial) {
  let value = initial
  const subs = new Set()
  return {
    get: () => value,
    set: next => {
      value = typeof next === 'function' ? next(value) : next
      subs.forEach(fn => {
        try { fn(value) } catch (_) { /* ignore */ }
      })
    },
    subscribe: fn => {
      subs.add(fn)
      try { fn(value) } catch (_) { /* ignore */ }
      return () => subs.delete(fn)
    }
  }
}

const makeAtom = typeof SDK.atom === 'function' ? SDK.atom : fallbackAtom
const EMPTY_ATOM = makeAtom(null)

function fallbackUseValue(atomLike) {
  const [val, setVal] = useState(() => {
    try { return atomLike && typeof atomLike.get === 'function' ? atomLike.get() : null } catch (_) { return null }
  })
  useEffect(() => {
    if (!atomLike) return undefined
    try {
      if (typeof atomLike.get === 'function') setVal(atomLike.get())
      if (typeof atomLike.subscribe === 'function') {
        const unsub = atomLike.subscribe(next => setVal(next))
        return typeof unsub === 'function' ? unsub : undefined
      }
    } catch (_) { /* ignore */ }
    return undefined
  }, [atomLike])
  return val
}

const useValue = typeof SDK.useValue === 'function' ? SDK.useValue : fallbackUseValue

function FallbackButton(props) {
  const { children, variant, size, className, style, onClick, disabled, title, type } = props
  const bg = variant === 'default' || variant === 'primary'
    ? 'var(--dt-accent, #4f46e5)'
    : variant === 'destructive'
      ? 'var(--dt-destructive, #dc2626)'
      : 'transparent'
  const fg = variant === 'default' || variant === 'primary' || variant === 'destructive'
    ? '#ffffff'
    : 'var(--dt-foreground, inherit)'
  return jsx('button', {
    type: type || 'button',
    title,
    disabled: !!disabled,
    onClick: e => {
      if (disabled) return
      if (onClick) onClick(e)
    },
    className: cn(
      'inline-flex items-center justify-center gap-1 rounded-md border border-border px-2 py-1 text-xs font-medium transition-colors',
      variant === 'ghost' && 'border-transparent hover:bg-accent/50',
      variant === 'outline' && 'bg-transparent hover:bg-accent/40',
      variant === 'secondary' && 'bg-muted/60 hover:bg-muted',
      className
    ),
    style: {
      background: bg,
      color: fg,
      opacity: disabled ? 0.5 : 1,
      cursor: disabled ? 'not-allowed' : 'pointer',
      minHeight: size === 'sm' ? 24 : 28,
      fontSize: size === 'sm' ? 11 : 12,
      ...(style || {})
    },
    children
  })
}

function FallbackBadge(props) {
  const { children, variant, className, style } = props
  const palette = {
    success: { bg: 'rgba(34,197,94,0.14)', fg: '#16a34a', bd: 'rgba(34,197,94,0.35)' },
    warn: { bg: 'rgba(245,158,11,0.16)', fg: '#d97706', bd: 'rgba(245,158,11,0.4)' },
    destructive: { bg: 'rgba(239,68,68,0.14)', fg: '#dc2626', bd: 'rgba(239,68,68,0.35)' },
    muted: { bg: 'rgba(148,163,184,0.14)', fg: 'inherit', bd: 'rgba(148,163,184,0.3)' },
    outline: { bg: 'transparent', fg: 'inherit', bd: 'rgba(148,163,184,0.35)' },
    default: { bg: 'var(--dt-accent, rgba(79,70,229,0.15))', fg: 'inherit', bd: 'transparent' }
  }
  const p = palette[variant] || palette.default
  return jsx('span', {
    className: cn('inline-flex items-center rounded-full px-1.5 py-0.5 text-[10px] font-medium leading-none', className),
    style: {
      background: p.bg,
      color: p.fg,
      border: `1px solid ${p.bd}`,
      ...(style || {})
    },
    children
  })
}

function FallbackInput(props) {
  const { className, style, ...rest } = props
  return jsx('input', {
    ...rest,
    className: cn('w-full rounded-md border border-border bg-background px-2 py-1 text-xs text-foreground outline-none', className),
    style: { minHeight: 26, ...(style || {}) }
  })
}

function FallbackTip(props) {
  return jsx(Fragment, { children: props.children })
}

function FallbackToggleRow(props) {
  const { label, description, checked, onChange } = props
  return jsxs('div', {
    className: 'flex items-center justify-between gap-3 py-1.5',
    children: [
      jsxs('div', {
        className: 'min-w-0 flex-1',
        children: [
          jsx('div', { className: 'text-xs font-medium text-foreground', children: label }),
          description ? jsx('div', { className: 'text-[11px] text-muted-foreground', children: description }) : null
        ]
      }),
      jsx(ToggleSwitch, { checked: !!checked, onChange: onChange || (() => {}), label: String(label || '') })
    ]
  })
}

const Btn = SDK.Button || FallbackButton
const Badge = SDK.Badge || FallbackBadge
const Input = SDK.Input || FallbackInput
const Tip = SDK.Tip || FallbackTip
const ToggleRow = SDK.ToggleRow || FallbackToggleRow

/* -------------------------------------------------------------------------- */
/* 通用小组件与格式化                                                           */
/* -------------------------------------------------------------------------- */

function ToggleSwitch(props) {
  const { checked, onChange, disabled, label } = props
  return jsx('button', {
    type: 'button',
    role: 'switch',
    'aria-checked': !!checked,
    'aria-label': label || '开关',
    disabled: !!disabled,
    title: label || '',
    onClick: e => {
      e.stopPropagation()
      if (!disabled && onChange) onChange(!checked)
    },
    style: {
      width: 30,
      height: 18,
      borderRadius: 999,
      border: '1px solid ' + (checked ? 'var(--dt-accent, #4f46e5)' : 'var(--dt-border, rgba(148,163,184,0.4))'),
      background: checked ? 'var(--dt-accent, #4f46e5)' : 'rgba(148,163,184,0.25)',
      position: 'relative',
      cursor: disabled ? 'not-allowed' : 'pointer',
      opacity: disabled ? 0.5 : 1,
      padding: 0,
      flexShrink: 0,
      transition: 'background 0.15s ease'
    },
    children: jsx('span', {
      style: {
        position: 'absolute',
        top: 1,
        left: checked ? 13 : 1,
        width: 14,
        height: 14,
        borderRadius: 999,
        background: '#ffffff',
        boxShadow: '0 1px 2px rgba(0,0,0,0.3)',
        transition: 'left 0.15s ease'
      }
    })
  })
}

function TextField(props) {
  const { label, hint, fieldKey, value, onChange } = props
  return jsxs('div', { className: 'rounded-md border border-border/70 bg-background/40 px-2.5 py-1.5 flex flex-col gap-1', children: [
    jsxs('div', { className: 'flex items-center gap-1.5 text-xs text-foreground', children: [
      jsx('span', { className: 'font-medium', children: label }),
      fieldKey ? jsx('code', { className: 'text-[10px] text-muted-foreground', children: fieldKey }) : null
    ]}),
    hint ? jsx('div', { className: 'text-[10px] text-muted-foreground leading-snug', children: hint }) : null,
    jsx(Input, {
      type: 'text',
      value: value === undefined || value === null ? '' : String(value),
      style: { width: '100%', fontSize: 12 },
      onChange: e => onChange(e && e.target ? e.target.value : e)
    })
  ]})
}

function ToggleField(props) {
  const { label, hint, fieldKey, checked, onChange, disabled } = props
  return jsxs('div', {
    className: 'flex items-center justify-between gap-3 rounded-md border border-border/70 bg-background/40 px-2.5 py-1.5',
    children: [
      jsxs('div', {
        className: 'min-w-0 flex-1',
        children: [
          jsxs('div', {
            className: 'flex items-center gap-1.5 text-xs text-foreground',
            children: [
              jsx('span', { className: 'font-medium', children: label }),
              fieldKey ? jsx('code', { className: 'text-[10px] text-muted-foreground', children: fieldKey }) : null
            ]
          }),
          hint ? jsx('div', { className: 'mt-0.5 text-[10px] text-muted-foreground leading-snug', children: hint }) : null
        ]
      }),
      jsx(ToggleSwitch, { checked: !!checked, onChange, disabled, label })
    ]
  })
}

function NumberField(props) {
  const { label, hint, fieldKey, value, onChange, min, max, step, unit } = props
  const showSlider = typeof min === 'number' && typeof max === 'number' && max - min <= 1000
  return jsxs('div', {
    className: 'rounded-md border border-border/70 bg-background/40 px-2.5 py-1.5',
    children: [
      jsxs('div', {
        className: 'flex items-center justify-between gap-2',
        children: [
          jsxs('div', {
            className: 'min-w-0',
            children: [
              jsxs('div', {
                className: 'flex items-center gap-1.5 text-xs text-foreground',
                children: [
                  jsx('span', { className: 'font-medium', children: label }),
                  fieldKey ? jsx('code', { className: 'text-[10px] text-muted-foreground', children: fieldKey }) : null
                ]
              }),
              hint ? jsx('div', { className: 'text-[10px] text-muted-foreground leading-snug', children: hint }) : null
            ]
          }),
          jsxs('div', {
            className: 'flex shrink-0 items-center gap-1',
            children: [
              jsx(Input, {
                type: 'number',
                value: value === undefined || value === null ? '' : String(value),
                min,
                max,
                step: step || 1,
                style: { width: 86, textAlign: 'right', fontVariantNumeric: 'tabular-nums' },
                onChange: e => {
                  const raw = e && e.target ? e.target.value : e
                  onChange(raw)
                }
              }),
              unit ? jsx('span', { className: 'text-[10px] text-muted-foreground', children: unit }) : null
            ]
          })
        ]
      }),
      showSlider
        ? jsx('input', {
            type: 'range',
            min,
            max,
            step: step || 1,
            value: clampNum(value, min, max),
            onChange: e => onChange(Number(e.target.value)),
            style: { width: '100%', marginTop: 6, accentColor: 'var(--dt-accent, #4f46e5)' }
          })
        : null
    ]
  })
}

function clampNum(v, min, max) {
  const n = Number(v)
  if (!Number.isFinite(n)) return min
  return Math.min(max, Math.max(min, n))
}

function safeGetAtom(atomLike, fallback) {
  try {
    return atomLike && typeof atomLike.get === 'function' ? atomLike.get() : fallback
  } catch (_) {
    return fallback
  }
}

function toNum(v, fallback = 0) {
  const n = Number(v)
  return Number.isFinite(n) ? n : fallback
}

function fmtCompact(n) {
  const v = Number(n)
  if (!Number.isFinite(v) || v === 0) return '0'
  const abs = Math.abs(v)
  if (abs >= 1000000) return (v / 1000000).toFixed(abs >= 10000000 ? 0 : 1).replace(/\.0$/, '') + 'M'
  if (abs >= 1000) return (v / 1000).toFixed(abs >= 100000 ? 0 : 1).replace(/\.0$/, '') + 'k'
  return String(Math.round(v))
}

function fmtInt(n) {
  const v = Number(n)
  return Number.isFinite(v) ? Math.round(v).toLocaleString('en-US') : '0'
}

function fmtBytes(b) {
  const n = Number(b)
  if (!Number.isFinite(n) || n <= 0) return '—'
  if (n >= 1048576) return (n / 1048576).toFixed(1) + ' MB'
  if (n >= 1024) return (n / 1024).toFixed(1) + ' KB'
  return Math.round(n) + ' B'
}

function fmtClock(epochSec) {
  if (!epochSec) return '—'
  const ms = Number(epochSec) > 1e12 ? Number(epochSec) : Number(epochSec) * 1000
  const d = new Date(ms)
  if (Number.isNaN(d.getTime())) return '—'
  const pad = x => String(x).padStart(2, '0')
  return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`
}

function fmtDateTime(epochSec) {
  if (!epochSec) return '—'
  const ms = Number(epochSec) > 1e12 ? Number(epochSec) : Number(epochSec) * 1000
  const d = new Date(ms)
  if (Number.isNaN(d.getTime())) return '—'
  const pad = x => String(x).padStart(2, '0')
  return `${d.getMonth() + 1}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`
}

function relativeAge(epochSec) {
  if (!epochSec) return ''
  const ms = Number(epochSec) > 1e12 ? Number(epochSec) : Number(epochSec) * 1000
  const diff = Math.max(0, Math.floor((Date.now() - ms) / 1000))
  if (diff < 60) return `${diff}秒前`
  if (diff < 3600) return `${Math.floor(diff / 60)}分钟前`
  return `${Math.floor(diff / 3600)}小时前`
}

function shortId(s, head = 10, tail = 6) {
  const str = String(s || '')
  if (!str) return '—'
  if (str.length <= head + tail + 1) return str
  return `${str.slice(0, head)}…${str.slice(-tail)}`
}

function errMessage(err) {
  if (!err) return '未知错误'
  if (typeof err === 'string') return err
  return String(err.message || err.detail || err)
    .replace(/^Error:\s*/, '')
    .slice(0, 240)
}

function notifyHost(kind, message) {
  try {
    if (host && typeof host.notify === 'function') {
      host.notify({ kind, message: String(message || '').slice(0, 300) })
      return
    }
  } catch (_) { /* ignore */ }
}

/* -------------------------------------------------------------------------- */
/* 参数 schema（15 个核心键 + 默认值兜底）                                      */
/* -------------------------------------------------------------------------- */

const FALLBACK_DEFAULTS = {
  "enabled": true,
  "engine_mode": "cloud",
  "ingress_offload": true,
  "ingress_preview_tokens": 650,
  "ingress_large_chars": 200000,
  "ingress_min_tokens": 0,
  "read_tools": ["read", "read_file", "view", "fs_read"],
  "exclude_tools": ["live_compact_context", "edit", "write", "todo_write"],
  "rewrite_over_cache_ratio": 4.0,
  "output_over_cache_ratio": 15.0,
  "local_cut": true,
  "l2_min_tokens": 48000,
  "l2_turn_end_min_tokens": 20000,
  "l2_mid_turn_min_gain": 8000,
  "l2_cooldown_calls": 4,
  "keep_rounds": 3,
  "keep_round_tokens": 32000,
  "chunk_min": 1000,
  "chunk_max": 32000,
  "l2_cross_user": false,
  "big_gate": 0,
  "usable_window_cap": 0,
  "stage_fold": true,
  "fold_conservatism": 1.0,
  "penro_preset": "latest",
  "active_work_hysteresis": 2.0,
  "rewrite_penalty_ratio": 0.45,
  "min_fold_saving": 12000,
  "fold_cooldown_calls": 8,
  "hard_urgent_margin_tokens": 0,
  "urgent_gap_calls": 4,
  "urgent_min_relief": 256,
  "braking_p90_mult": 2.0,
  "braking_padding_tokens": 400,
  "braking_min_tokens": 12000,
  "braking_max_tokens": 24000,
  "braking_max_fraction": 0.35,
  "l2_start_ratio": 0.3,
  "l2_start_ratio_cap": 0.55,
  "l2_start_floor": 48000,
  "fold_occupancy_floor": 16000,
  "fold_occupancy_ratio": 0.08,
  "fold_occupancy_cap": 96000,
  "fold_relief_ratio": 0.04,
  "fold_relief_cap_ratio": 0.2,
  "fold_relief_min": 12000,
  "fold_relief_max": 32000,
  "fold_self_pay_ratio": 0.1,
  "fold_min_self_pay": 4000,
  "fold_retry": true,
  "urgent_cooldown_calls": 4,
  "post_fold_gap_calls": 8,
  "fold_max_chars": 32000,
  "threshold_percent": 0.8,
  "threshold_tokens": 0,
  "context_length_default": 200000,
  "shadow_dir": "",
  "shadow_max_mb": 256,
  "restore_raw_for_official": true,
  "output_reserve_tokens": 0,
  "max_changes_econ": 4,
  "max_changes_urgent": 8,
  "billing_mode": "metered",
  "local_power_kw": 0.6,
  "local_kwh_price_usd": 0.085,
  "local_depreciation_usd_per_hour": 0.56,
  "local_prefill_tok_s": 2000,
  "local_decode_tok_s": 80,
  "cache_read_speed_ratio": 10.0,
  "cache_write_multiplier": 1.0,
  "penro_preset": "latest",
  "active_work_hysteresis": 2.0,
  "price_overrides": {},
}

const PARAM_GROUPS = [
  {
    id: "general",
    title: "通用与阈值",
    desc: "L4 与全局设置",
    fields: [
      {"key": "enabled", "kind": "bool", "label": "启用引擎", "hint": "总开关；关闭后不做任何投影，直接回传原消息。"},
      {"key": "threshold_percent", "kind": "float", "label": "L4 触发比例", "hint": "占用窗口的阈值比例，用于计算默认 threshold_tokens（默认 0.8）。", "min": 0.5, "max": 0.98, "step": 0.01},
      {"key": "threshold_tokens", "kind": "int", "label": "L4 绝对阈值", "hint": "显式 token 阈值；>0 时优先于比例。0 = 按比例计算。", "min": 0},
      {"key": "context_length_default", "kind": "int", "label": "默认窗口长度", "hint": "宿主未报告 context_length 时使用的默认值。", "min": 1000, "step": 1000},
      {"key": "output_reserve_tokens", "kind": "int", "label": "输出预留(token)", "hint": "usableWindow = min(窗口 − 该值, 阈值线, usable_window_cap)；0 = 不预留（保持原行为）。", "min": 0, "step": 1000},
      {"key": "restore_raw_for_official", "kind": "bool", "label": "L4 前还原原文", "hint": "交给官方压缩器前，把工具输出从 L1 归档还原为完整原文。"},
      {"key": "shadow_dir", "kind": "str", "label": "归档目录", "hint": "Shadow 归档根目录；留空使用默认 `<HERMES_HOME>/compaction-spine/shadow`。"},
      {"key": "shadow_max_mb", "kind": "int", "label": "归档容量上限(MB)", "hint": "Shadow 归档目录最大占用；超出后折叠/归档会被拒。", "min": 1},
    ]
  },
  {
    id: "l1",
    title: "L1 入站归档",
    desc: "超长工具输出 → 预览卡 + 原文落盘",
    fields: [
      {"key": "ingress_offload", "kind": "bool", "label": "L1 入站归档", "hint": "把超长工具输出替换为预览卡，原文落盘（可 read 回读）。"},
      {"key": "ingress_min_tokens", "kind": "int", "label": "L1 最小归档阈值", "hint": "输出的估算 token 小于该值不归档（0 = 用动态阈值）。", "min": 0, "step": 100},
      {"key": "ingress_preview_tokens", "kind": "int", "label": "预览卡预算(token)", "hint": "预览卡保留的 token 预算（默认 650）。", "min": 100, "step": 50},
      {"key": "ingress_large_chars", "kind": "int", "label": "超大输出阈值(字符)", "hint": "超过该字符数视为超大输出直接走归档。", "min": 1000, "step": 1000},
      {"key": "read_tools", "kind": "json", "label": "read 类工具名单", "hint": "JSON 字符串数组；这些工具的输出按“可重读”处理（更高的归档门槛）。"},
      {"key": "exclude_tools", "kind": "json", "label": "排除工具名单", "hint": "JSON 字符串数组；这些工具的调用/输出不参与归档与折叠。"},
    ]
  },
  {
    id: "econ",
    title: "缓存经济学系数",
    desc: "L1 阈值 / L3 c_fix 共用",
    fields: [
      {"key": "rewrite_over_cache_ratio", "kind": "float", "label": "重写/缓存比", "hint": "L1 动态阈值公式里的重写成本系数（k_rt）。", "min": 0.0, "max": 20.0, "step": 0.5},
      {"key": "output_over_cache_ratio", "kind": "float", "label": "输出/缓存比", "hint": "L1 阈值与 L3 c_fix 里的输出成本系数。", "min": 0.0, "max": 50.0, "step": 0.5},
    ]
  },
  {
    id: "l2",
    title: "L2 本地确定性小切",
    desc: "零模型调用，规则卡片",
    fields: [
      {"key": "local_cut", "kind": "bool", "label": "L2 本地小切", "hint": "零模型调用，把陈旧工具轮切成 Spine extract 卡片。"},
      {"key": "l2_min_tokens", "kind": "int", "label": "L2 起线(token)", "hint": "轮中触发阈值；已显式配置时覆盖窗口比例自动值。", "min": 0, "step": 1000},
      {"key": "l2_turn_end_min_tokens", "kind": "int", "label": "轮末 drain 阈值", "hint": "on_turn_complete 后的轮末连切阈值；显式配置时覆盖自动值。", "min": 0, "step": 1000},
      {"key": "l2_mid_turn_min_gain", "kind": "int", "label": "轮中最小净省", "hint": "轮中紧急档（total >= 起线）切割要求的最小净省 token。", "min": 0, "step": 500},
      {"key": "l2_cooldown_calls", "kind": "int", "label": "L2 轮中冷却(调用)", "hint": "轮中非 drain 小切的最小间隔调用次数。", "min": 0},
      {"key": "keep_rounds", "kind": "int", "label": "保留最近工具轮", "hint": "最近 N 个完整工具轮不切/不折。", "min": 0},
      {"key": "keep_round_tokens", "kind": "int", "label": "轮末停切目标(token)", "hint": "轮末 drain 切到 total <= 该值为止。", "min": 0, "step": 1000},
      {"key": "chunk_min", "kind": "int", "label": "最小切块(token)", "hint": "非轮中紧急态下的最小净省。", "min": 0, "step": 100},
      {"key": "chunk_max", "kind": "int", "label": "最大切块(token)", "hint": "单次贪心拼接工具轮的上限。", "min": 256, "step": 1000},
      {"key": "l2_cross_user", "kind": "bool", "label": "可跨用户消息切", "hint": "cloud 模式下是否允许越过最后一条真实 user 消息向左切。"},
      {"key": "big_gate", "kind": "int", "label": "L2 停切线", "hint": "0 = auto（跟可用窗口 usable，即一直工作到 L4 线前）；>0 显式绝对停切线。", "min": 0, "step": 1000},
      {"key": "usable_window_cap", "kind": "int", "label": "可用窗口封顶(上游 penroUsableWindow)", "hint": "0 = 不封顶；>0 时 usable=min(阈值线, cap)，L2/压力线/urgent/经济门槛一起提前，不改 L4 阈值。", "min": 0, "step": 1000},
      {"key": "l2_start_ratio", "kind": "float", "label": "L2 起线比例", "hint": "未显式配置 l2_min_tokens 时，起线 = max(min(floor, cap*usable), ratio*usable)。", "min": 0.05, "max": 0.6, "step": 0.01},
      {"key": "l2_start_ratio_cap", "kind": "float", "label": "起线小窗口封顶比例", "hint": "小窗口下 起线不超过 cap*usable。", "min": 0.2, "max": 1.0, "step": 0.05},
      {"key": "l2_start_floor", "kind": "int", "label": "起线绝对基准", "hint": "起线公式里的绝对基准（200k 窗口下 0.30*usable=48000）。", "min": 0, "step": 1000},
    ]
  },
  {
    id: "l3",
    title: "L3 阶段折叠",
    desc: "Penro 缓存经济学邀请",
    fields: [
      {"key": "stage_fold", "kind": "bool", "label": "L3 阶段折叠", "hint": "向模型发 <live_compact_notice> 邀请，在当前轮搭车提交自包含摘要。"},
      {"key": "max_changes_econ", "kind": "int", "label": "常规档单次折叠上限(段)", "hint": "常规（经济）档一次 fold 最多提交的段数（上游 MAX_ECON_FOLD_CHANGES）。", "min": 1, "max": 8},
      {"key": "max_changes_urgent", "kind": "int", "label": "紧急档单次折叠上限(段)", "hint": "urgent / cliff 档一次 fold 最多提交的段数；retry 继承原档上限（上游 MAX_FOLD_CHANGES）。", "min": 1, "max": 8},
      {"key": "min_fold_saving", "kind": "int", "label": "常规档最小净省", "hint": "显式配置时覆盖窗口比例公式；默认 12000（未显式配置时按 fold_relief_* 自动缩放）。", "min": 0, "step": 500},
      {"key": "fold_conservatism", "kind": "float", "label": "折叠保守度", "hint": "乘在 c_fix 上；越大越难发起邀请。", "min": 0.0, "max": 5.0, "step": 0.05},
      {"key": "penro_preset", "kind": "str", "label": "Penro 预设", "hint": "latest | paper-v1 | experimental：估计器/决策预设（latest 默认）。"},
      {"key": "active_work_hysteresis", "kind": "float", "label": "活跃工作滞后", "hint": "活跃工作折叠需要的租金倍数（rentActive >= hysteresis * activeTotalCost）。", "min": 0.0, "max": 10.0, "step": 0.1},
      {"key": "rewrite_penalty_ratio", "kind": "float", "label": "后缀重写惩罚系数", "hint": "c_fix = suffix_tokens*该值 + est_card_tok*output_over_cache_ratio*0.08。", "min": 0.0, "max": 2.0, "step": 0.01},
      {"key": "fold_cooldown_calls", "kind": "int", "label": "折叠邀请冷却(调用)", "hint": "基础冷却；被忽略后按 8*2^(n-1) 退避，封顶 32。", "min": 1},
      {"key": "fold_max_chars", "kind": "int", "label": "摘要最大字符数", "hint": "单段折叠摘要允许的最大字符数。", "min": 256, "step": 500},
      {"key": "fold_retry", "kind": "bool", "label": "拒绝/查询后重试邀请", "hint": "fold 校验失败或 find 命中后，下一轮发一次 scoped 复核邀请。"},
      {"key": "fold_occupancy_floor", "kind": "int", "label": "占位门槛基数", "hint": "常规档占位门槛 = min(0.45*usable, cap, 该值 + ratio*usable)。", "min": 0, "step": 1000},
      {"key": "fold_occupancy_ratio", "kind": "float", "label": "占位门槛比例", "hint": "占位门槛里的窗口比例项。", "min": 0.0, "max": 0.5, "step": 0.01},
      {"key": "fold_occupancy_cap", "kind": "int", "label": "占位门槛上限", "hint": "占位门槛硬上限。", "min": 0, "step": 1000},
      {"key": "fold_relief_ratio", "kind": "float", "label": "常规档净省比例", "hint": "minRelief = min(cap_ratio*usable, clamp(min, max, ratio*usable))。", "min": 0.0, "max": 0.3, "step": 0.01},
      {"key": "fold_relief_cap_ratio", "kind": "float", "label": "净省比例封顶", "hint": "净省 = 不超过 cap_ratio*usable。", "min": 0.0, "max": 0.6, "step": 0.01},
      {"key": "fold_relief_min", "kind": "int", "label": "净省下限(token)", "hint": "minRelief 的下限。", "min": 0, "step": 1000},
      {"key": "fold_relief_max", "kind": "int", "label": "净省上限(token)", "hint": "minRelief 的上限（比例项裁剪）。", "min": 0, "step": 1000},
      {"key": "fold_self_pay_ratio", "kind": "float", "label": "摘要自付比例", "hint": "每段须自付预期摘要成本（估算 est_card = max(300, span*该值)）。", "min": 0.0, "max": 0.5, "step": 0.01},
      {"key": "fold_min_self_pay", "kind": "int", "label": "小段自付下限", "hint": "≥4 条 summary 时允许的最小自付额度。", "min": 0, "step": 500},
    ]
  },
  {
    id: "urgent",
    title: "压力区 / urgent",
    desc: "上游 brakingMargin 与强制档",
    fields: [
      {"key": "hard_urgent_margin_tokens", "kind": "int", "label": "紧急余量(0=自动)", "hint": "0 = 上游 brakingMargin（自适应 12k~24k）；>0 固定绝对紧急余量。", "min": 0, "step": 1000},
      {"key": "braking_p90_mult", "kind": "float", "label": "brakingMargin p90 倍数", "hint": "margin = clamp(max(mult*gP90,gMax)+pad, min, min(frac*usable, max))。", "min": 0.0, "max": 10.0, "step": 0.5},
      {"key": "braking_padding_tokens", "kind": "int", "label": "brakingMargin padding", "hint": "用户轮抵达余量（token）。", "min": 0, "step": 100},
      {"key": "braking_min_tokens", "kind": "int", "label": "brakingMargin 下限", "hint": "紧急余量下限（= readHardCap）。", "min": 0, "step": 1000},
      {"key": "braking_max_tokens", "kind": "int", "label": "brakingMargin 上限", "hint": "紧急余量上限（= 2*readHardCap）。", "min": 0, "step": 1000},
      {"key": "braking_max_fraction", "kind": "float", "label": "brakingMargin 窗口比例封顶", "hint": "小窗口下余量不超过该比例*usable。", "min": 0.0, "max": 1.0, "step": 0.01},
      {"key": "urgent_gap_calls", "kind": "int", "label": "urgent 间隔(调用)", "hint": "两次 urgent 邀请最小间隔。", "min": 1},
      {"key": "urgent_cooldown_calls", "kind": "int", "label": "urgent 冷却(调用)", "hint": "urgent 邀请被忽略后的冷却。", "min": 1},
      {"key": "urgent_min_relief", "kind": "int", "label": "urgent 最小净省", "hint": "urgent/retry 档绕过经济门槛后的最小净省（上游 MIN_URGENT_RELIEF）。", "min": 0, "step": 64},
      {"key": "post_fold_gap_calls", "kind": "int", "label": "折叠后静默期(调用)", "hint": "fold 成功后常规档静默的调用数。", "min": 0},
    ]
  },
  {
    id: "penro",
    title: "计费与 Penro 经济学",
    desc: "价目 / 本地时间成本 / 预设",
    fields: [
      {"key": "billing_mode", "kind": "str", "label": "计费模式", "hint": "枚举：metered（按量计费，默认）/ local（本地时间成本）/ flat（包月，边际价 0）/ auto（自动判定）。"},
      {"key": "local_power_kw", "kind": "float", "label": "整机功耗", "hint": "本地模型整机功耗，用于把电费折算成 USD/1M。", "min": 0, "step": 0.05},
      {"key": "local_kwh_price_usd", "kind": "float", "label": "电价($/kWh)", "hint": "每千瓦时电价（美元）。", "min": 0, "step": 0.001},
      {"key": "local_depreciation_usd_per_hour", "kind": "float", "label": "折旧($/小时)", "hint": "硬件折旧每小时成本（美元），与电费一起构成本地小时成本。", "min": 0, "step": 0.01},
      {"key": "local_prefill_tok_s", "kind": "int", "label": "本地 prefill 速度", "hint": "本地模型 prefill 吞吐（tok/s），用于时间成本折算。", "min": 0, "step": 100},
      {"key": "local_decode_tok_s", "kind": "int", "label": "本地 decode 速度", "hint": "本地模型 decode 吞吐（tok/s），用于时间成本折算。", "min": 0, "step": 1},
      {"key": "cache_read_speed_ratio", "kind": "float", "label": "缓存读速度比", "hint": "缓存读相对 prefill 的速度倍数（S_cr = 该值 × S_pre）。", "min": 0, "step": 0.5},
      {"key": "cache_write_multiplier", "kind": "float", "label": "缓存写倍率", "hint": "缓存写入成本倍率（kIn = 该值 / c*）。", "min": 0, "step": 0.1},
      {"key": "penro_preset", "kind": "str", "label": "Penro 预设", "hint": "枚举：latest（默认）/ paper-v1 / experimental。"},
      {"key": "active_work_hysteresis", "kind": "float", "label": "活跃工作滞回", "hint": "active/done 工作状态切换的滞回阈值（倍数）。", "min": 0, "step": 0.1},
      {"key": "price_overrides", "kind": "json", "label": "价目覆盖(JSON 对象)", "hint": "JSON 对象：模型名 → [input, cache_read, output]（USD/1M）；{} = 不覆盖，使用内置价目。"},
    ]
  },
]

// 简介视图只展示这些常用项（其余在「开发者选项」里）
const SIMPLE_KEYS = new Set([
  'enabled', 'threshold_percent', 'ingress_offload', 'local_cut', 'stage_fold', 'usable_window_cap', 'billing_mode'
])

// 每个参数的展示单位（不是所有项都是 tok）
const UNIT_BY_KEY = {
  // tokens
  threshold_tokens: 'tok', context_length_default: 'tok', ingress_min_tokens: 'tok',
  ingress_preview_tokens: 'tok', l2_min_tokens: 'tok', l2_turn_end_min_tokens: 'tok',
  l2_mid_turn_min_gain: 'tok', keep_round_tokens: 'tok', chunk_min: 'tok', chunk_max: 'tok',
  big_gate: 'tok', usable_window_cap: 'tok', l2_start_floor: 'tok', min_fold_saving: 'tok',
  fold_relief_min: 'tok', fold_relief_max: 'tok', fold_min_self_pay: 'tok',
  fold_occupancy_floor: 'tok', fold_occupancy_cap: 'tok', hard_urgent_margin_tokens: 'tok',
  braking_padding_tokens: 'tok', braking_min_tokens: 'tok', braking_max_tokens: 'tok',
  urgent_min_relief: 'tok', output_reserve_tokens: 'tok',
  // 折叠批次上限（段数）
  max_changes_econ: '次', max_changes_urgent: '次',
  // 枚举 / JSON 对象：无单位
  billing_mode: '', penro_preset: '', price_overrides: '',
  // 本地时间成本与缓存倍率
  local_power_kw: 'kW', local_kwh_price_usd: '$', local_depreciation_usd_per_hour: '$',
  local_prefill_tok_s: 'tok/s', local_decode_tok_s: 'tok/s',
  cache_read_speed_ratio: '×', cache_write_multiplier: '×', active_work_hysteresis: '×',
  // 比例（0~1）
  threshold_percent: '比例', l2_start_ratio: '比例', l2_start_ratio_cap: '比例',
  fold_occupancy_ratio: '比例', fold_relief_ratio: '比例', fold_relief_cap_ratio: '比例',
  fold_self_pay_ratio: '比例', braking_max_fraction: '比例',
  // 倍率/系数
  rewrite_over_cache_ratio: '×', output_over_cache_ratio: '×', fold_conservatism: '×',
  rewrite_penalty_ratio: '×', braking_p90_mult: '×',
  // 其它量纲
  ingress_large_chars: '字符', fold_max_chars: '字符', shadow_max_mb: 'MB', keep_rounds: '轮',
  l2_cooldown_calls: '调用', fold_cooldown_calls: '调用', urgent_gap_calls: '调用',
  urgent_cooldown_calls: '调用', post_fold_gap_calls: '调用'
}

function paramUnit(f) {
  if (Object.prototype.hasOwnProperty.call(UNIT_BY_KEY, f.key)) return UNIT_BY_KEY[f.key]
  if (f.kind === 'int') return 'tok'
  if (f.kind === 'float') return '×'
  return ''
}

const ALL_PARAM_KEYS = ['engine_mode'].concat(PARAM_GROUPS.flatMap(g => g.fields.map(f => f.key)))

function coerceParam(key, raw) {
  const spec = PARAM_GROUPS.flatMap(g => g.fields).find(f => f.key === key)
  if (key === 'engine_mode') return raw === 'local' ? 'local' : 'cloud'
  if (!spec) return raw
  if (spec.kind === 'bool') return raw === true || raw === 'true' || raw === 1 || raw === '1'
  if (spec.kind === 'json') {
    if (raw !== null && typeof raw === 'object' && !Array.isArray(raw)) return { ...raw }
    if (Array.isArray(raw)) return raw.map(x => String(x).trim()).filter(Boolean)
    if (typeof raw === 'string') {
      const t = raw.trim()
      if (t.startsWith('{')) {
        try {
          const parsed = JSON.parse(t)
          if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) return parsed
        } catch (_) { /* fall through to CSV */ }
      }
      if (t.startsWith('[')) {
        try {
          const parsed = JSON.parse(t)
          if (Array.isArray(parsed)) return parsed.map(x => String(x).trim()).filter(Boolean)
        } catch (_) { /* fall through to CSV */ }
      }
      return t.split(/[\n,，]+/).map(x => x.trim()).filter(Boolean)
    }
    const fb = FALLBACK_DEFAULTS[key]
    return Array.isArray(fb) ? fb.slice() : (fb && typeof fb === 'object' ? { ...fb } : [])
  }
  if (spec.kind === 'str') return raw === undefined || raw === null ? '' : String(raw)
  const n = Number(raw)
  if (!Number.isFinite(n)) return Number(FALLBACK_DEFAULTS[key] || 0)
  if (spec.kind === 'int') return Math.max(spec.min !== undefined ? spec.min : 0, Math.round(n))
  let v = spec.min !== undefined ? Math.max(spec.min, n) : n
  if (spec.max !== undefined) v = Math.min(spec.max, v)
  return Math.round(v * 10000) / 10000
}

/* -------------------------------------------------------------------------- */
/* 后端通信封装：ctx.rest 优先 + SDK.fetchJSON / window.fetch 降级               */
/* -------------------------------------------------------------------------- */

function isNotFoundError(err) {
  const msg = errMessage(err)
  const st = err && err.status
  return st === 404 || /\b404\b|not found|Plugin not found|未挂载/i.test(msg)
}

function appendQuery(path, params) {
  const clean = {}
  Object.keys(params || {}).forEach(k => {
    const v = params[k]
    if (v !== undefined && v !== null && v !== '') clean[k] = String(v)
  })
  const qs = Object.keys(clean)
    .map(k => `${encodeURIComponent(k)}=${encodeURIComponent(clean[k])}`)
    .join('&')
  if (!qs) return path
  return path + (path.includes('?') ? '&' : '?') + qs
}

function activeProfileName() {
  const candidates = [hostState.gatewayProfile, hostState.profile]
  for (const atomLike of candidates) {
    const v = safeGetAtom(atomLike, '')
    if (typeof v === 'string' && v) return v
    if (v && typeof v === 'object' && typeof v.name === 'string') return v.name
  }
  return ''
}

function findSessionToken() {
  try {
    if (typeof window === 'undefined') return ''
    const direct = window.__HERMES_SESSION_TOKEN__
    if (typeof direct === 'string' && direct) return direct
    const keys = Object.keys(window).filter(k => /TOKEN/i.test(k) && k.startsWith('__'))
    for (const k of keys) {
      const v = window[k]
      if (typeof v === 'string' && v.length > 8 && v.length < 512) return v
    }
  } catch (_) { /* ignore */ }
  return ''
}

async function fetchJsonViaWindow(url, method, body, timeoutMs) {
  if (typeof window === 'undefined' || typeof window.fetch !== 'function') {
    throw new Error('window.fetch 不可用')
  }
  const headers = { Accept: 'application/json' }
  if (body !== undefined) headers['Content-Type'] = 'application/json'
  const token = findSessionToken()
  if (token) {
    headers['X-Hermes-Session-Token'] = token
    headers.Authorization = `Bearer ${token}`
  }
  const controller = typeof AbortController !== 'undefined' ? new AbortController() : null
  let timer = null
  if (controller && timeoutMs) {
    timer = setTimeout(() => {
      try { controller.abort() } catch (_) { /* ignore */ }
    }, timeoutMs)
  }
  try {
    const resp = await window.fetch(url, {
      method,
      headers,
      credentials: 'include',
      ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
      ...(controller ? { signal: controller.signal } : {})
    })
    let data = null
    try {
      data = await resp.json()
    } catch (_) {
      data = null
    }
    if (!resp.ok) {
      const err = new Error(`${resp.status}: ${(data && (data.detail || data.error)) || resp.statusText || 'HTTP error'}`)
      err.status = resp.status
      err.payload = data
      throw err
    }
    return data
  } finally {
    if (timer) clearTimeout(timer)
  }
}

/**
 * 调用后端 API，path 例如 '/status'（可自带 query 字符串）。
 * 优先 ctx.rest（原始 JS body 对象，Electron 主进程负责序列化与鉴权）；
 * 失败时降级 SDK.fetchJSON / window.fetch('/api/plugins/live_compact' + path)（附带 profile 参数与 token）。
 */
async function apiFetch(ctx, path, opts = {}) {
  const method = String(opts.method || 'GET').toUpperCase()
  const hasBody = opts.body !== undefined && opts.body !== null && method !== 'GET'
  const restPath = path.startsWith('/') ? path : `/${path}`
  let firstErr = null

  if (ctx && typeof ctx.rest === 'function') {
    try {
      const restOpts = { method, timeoutMs: opts.timeoutMs || 15000 }
      if (hasBody) restOpts.body = opts.body
      const res = await ctx.rest(restPath, restOpts)
      if (res !== undefined && res !== null) return res
      // ctx.rest 返回空：继续尝试 HTTP fallback
      firstErr = new Error('ctx.rest 返回空响应')
    } catch (err) {
      firstErr = err
    }
  } else {
    firstErr = new Error('ctx.rest 不可用')
  }

  // 降级 1：Webapp / 面板 SDK 注入的 fetchJSON（同源 + 自动鉴权）
  const globalSdk = (typeof window !== 'undefined' && window.__HERMES_PLUGIN_SDK__) || null
  if (globalSdk && typeof globalSdk.fetchJSON === 'function') {
    try {
      const fullPath = API_PREFIX + restPath
      const init = { method, headers: { Accept: 'application/json' } }
      if (hasBody) {
        init.headers['Content-Type'] = 'application/json'
        init.body = JSON.stringify(opts.body)
      }
      const res = await globalSdk.fetchJSON(fullPath, init)
      if (res !== undefined && res !== null) return res
    } catch (err2) {
      if (!firstErr) firstErr = err2
    }
  }

  // 降级 2：直接 fetch，带 profile 与 session token
  let basePath = ''
  try {
    if (typeof window !== 'undefined' && typeof window.__HERMES_BASE_PATH__ === 'string') {
      basePath = window.__HERMES_BASE_PATH__.replace(/\/$/, '')
    }
  } catch (_) { /* ignore */ }

  let finalPath = restPath
  const profile = activeProfileName()
  if (profile && !/[?&]profile=/.test(restPath)) {
    finalPath = appendQuery(restPath, { profile })
  }
  try {
    return await fetchJsonViaWindow(basePath + API_PREFIX + finalPath, method, hasBody ? opts.body : undefined, opts.timeoutMs || 15000)
  } catch (fallbackErr) {
    const e = fallbackErr instanceof Error ? fallbackErr : new Error(errMessage(fallbackErr))
    if (!e.status && firstErr) {
      if (isNotFoundError(firstErr)) e.status = 404
      e.firstError = errMessage(firstErr)
    }
    throw e
  }
}

/* -------------------------------------------------------------------------- */
/* Store：全局状态、轮询、动作                                                   */
/* -------------------------------------------------------------------------- */

let sharedStore = null

function createStore(ctx) {
  const storageGet = (key, def) => {
    try {
      if (ctx && ctx.storage && typeof ctx.storage.get === 'function') {
        const v = ctx.storage.get(key, def)
        return v === undefined || v === null ? def : v
      }
    } catch (_) { /* ignore */ }
    return def
  }
  const storageSet = (key, val) => {
    try {
      if (ctx && ctx.storage && typeof ctx.storage.set === 'function') ctx.storage.set(key, val)
    } catch (_) { /* ignore */ }
  }

  const store = {
    ctx,
    openAtom: makeAtom(false),
    chipVisibleAtom: makeAtom(!!storageGet('showChip', true)),
    tabAtom: makeAtom(storageGet('activeTab', 'overview') || 'overview'),
    dataAtom: makeAtom({
      loading: true,
      loaded: false,
      raw: null,
      error: null,
      notMounted: false,
      updatedAt: 0
    }),
    sidAtom: makeAtom(''),
    noticeAtom: makeAtom(null),
    busyActionAtom: makeAtom(''),
    pendingTargetAtom: makeAtom(''),
    setTab(tab) {
      store.tabAtom.set(tab)
      storageSet('activeTab', tab)
    },
    setChipVisible(v) {
      store.chipVisibleAtom.set(!!v)
      storageSet('showChip', !!v)
    },
    setOpen(v) {
      store.openAtom.set(!!v)
      if (v) store.refresh(true)
    },
    setNotice(kind, text, sticky = false) {
      store.noticeAtom.set({ kind, text: String(text || ''), ts: Date.now(), sticky })
      if (!sticky) {
        const ts = Date.now()
        const fn = () => {
          const cur = store.noticeAtom.get()
          if (cur && cur.ts === ts) store.noticeAtom.set(null)
        }
        try {
          if (ctx && typeof ctx.setTimeout === 'function') ctx.setTimeout(fn, 5000)
          else setTimeout(fn, 5000)
        } catch (_) {
          setTimeout(fn, 5000)
        }
      }
    },
    clearNotice() {
      store.noticeAtom.set(null)
    }
  }

  let inFlight = false
  let disposed = false

  function computeSessionId(raw) {
    if (!raw || typeof raw !== 'object') return ''
    const st = raw.status && typeof raw.status === 'object' ? raw.status : null
    return String(raw.session_id || (st && st.session_id) || raw.active_session || store.sidAtom.get() || '')
  }

  store.refresh = async function refresh(manual = false) {
    if (inFlight) return
    inFlight = true
    if (manual) {
      store.dataAtom.set({ ...store.dataAtom.get(), loading: true })
    }
    try {
      const knownSid = store.sidAtom.get()
      // 首次或手动刷新时不带 sid（由后端挑选最近活跃会话）；轮询时带已确认的 effectiveSid 跟踪同一会话
      const querySid = manual ? '' : knownSid
      let raw = await apiFetch(ctx, appendQuery('/status', querySid ? { session_id: querySid } : {}), { method: 'GET' })

      if (manual && raw && raw.session_fallback === false && raw.status === null && raw.active_session) {
        // 显式目录存在但无 panel-status.json：保持后端返回即可（信息真实）
      } else if (!manual && knownSid && raw && raw.status === null && raw.session_fallback === false) {
        // 跟踪的会话目录刚建立还没写 panel-status.json，不打扰；下次轮询再试
      }

      if (disposed) return
      if (raw && typeof raw === 'object' && raw.mounted === false) {
        store.dataAtom.set({
          loading: false,
          loaded: true,
          raw,
          error: '后端报告插件未挂载（mounted: false）',
          notMounted: true,
          updatedAt: Date.now()
        })
      } else {
        store.dataAtom.set({
          loading: false,
          loaded: true,
          raw: raw || null,
          error: raw && raw.ok === false && !raw.status ? (raw.error || raw.hint || null) : null,
          notMounted: false,
          updatedAt: Date.now()
        })
      }
      const nextSid = computeSessionId(raw)
      if (nextSid) store.sidAtom.set(nextSid)
    } catch (err) {
      if (disposed) return
      const prev = store.dataAtom.get()
      const nf = isNotFoundError(err)
      store.dataAtom.set({
        loading: false,
        loaded: true,
        raw: prev.raw,
        error: errMessage(err),
        notMounted: nf,
        updatedAt: Date.now()
      })
    } finally {
      inFlight = false
    }
  }

  /** POST /control（含 unknown_session_id 自动换 active_session 重试一次） */
  store.control = async function control(action, extraBody = {}) {
    const labelMap = {
      freeze: '冻结引擎',
      unfreeze: '解冻引擎',
      disable: '禁用引擎',
      enable: '启用引擎',
      force_fold_invite: '触发折叠邀请',
      reset_overrides: '重置热覆盖'
    }
    store.busyActionAtom.set(action)
    store.clearNotice()
    try {
      const sid = store.sidAtom.get()
      const body = { action, ...(extraBody || {}) }
      if (body.session_id === undefined && sid) body.session_id = sid
      if (body.session_id === '') delete body.session_id

      let res = await apiFetch(ctx, '/control', { method: 'POST', body })
      if (res && res.ok === false && res.code === 'unknown_session_id' && res.active_session) {
        store.sidAtom.set(String(res.active_session))
        const retryBody = { ...body, session_id: res.active_session }
        res = await apiFetch(ctx, '/control', { method: 'POST', body: retryBody })
      }
      if (!res || res.ok === false) {
        const msg = (res && (res.error || res.detail)) || `${labelMap[action] || action}失败`
        store.setNotice('error', msg)
        notifyHost('error', msg)
        return { ok: false, error: msg, raw: res }
      }
      const okMsg = (res.note || `${labelMap[action] || action}成功`)
      store.setNotice('success', okMsg)
      notifyHost('success', okMsg)
      await store.refresh(false)
      return { ok: true, raw: res }
    } catch (err) {
      const msg = `${labelMap[action] || action}失败：${errMessage(err)}`
      store.setNotice('error', msg)
      notifyHost('error', msg)
      return { ok: false, error: msg }
    } finally {
      store.busyActionAtom.set('')
    }
  }

  store.saveSessionConfig = async function saveSessionConfig(settings) {
    store.busyActionAtom.set('save_session')
    store.clearNotice()
    try {
      const sid = store.sidAtom.get()
      const body = { settings }
      if (sid) body.session_id = sid
      let res = await apiFetch(ctx, '/config/session', { method: 'POST', body })
      if (res && res.ok === false && res.code === 'unknown_session_id' && res.active_session) {
        store.sidAtom.set(String(res.active_session))
        res = await apiFetch(ctx, '/config/session', {
          method: 'POST',
          body: { settings, session_id: res.active_session }
        })
      }
      if (!res || res.ok === false) {
        const msg = (res && (res.error || res.detail)) || '热生效保存失败'
        store.setNotice('error', msg)
        notifyHost('error', msg)
        return { ok: false, error: msg }
      }
      const count = res.applied ? Object.keys(res.applied).length : Object.keys(settings).length
      const ignored = Array.isArray(res.ignored_keys) && res.ignored_keys.length ? `（忽略未识别键：${res.ignored_keys.join(', ')}）` : ''
      const msg = `已热生效 ${count} 项参数，下次请求立即生效！${ignored}`
      store.setNotice('success', msg)
      notifyHost('success', `Live Compact 已热生效 ${count} 项参数`)
      await store.refresh(false)
      return { ok: true, raw: res }
    } catch (err) {
      const msg = `热生效保存失败：${errMessage(err)}`
      store.setNotice('error', msg)
      notifyHost('error', msg)
      return { ok: false, error: msg }
    } finally {
      store.busyActionAtom.set('')
    }
  }

  store.savePersistentConfig = async function savePersistentConfig(settings, extra = {}) {
    store.busyActionAtom.set('save_persistent')
    store.clearNotice()
    try {
      const res = await apiFetch(ctx, '/config', {
        method: 'POST',
        body: { settings, ...(extra || {}) }
      })
      if (!res || res.ok === false) {
        const msg = (res && (res.error || res.detail || res.note)) || '写入 config.yaml 失败'
        store.setNotice('error', msg)
        notifyHost('error', msg)
        return { ok: false, error: msg, raw: res }
      }
      const msg = res.note || '已写入 config.yaml（已自动备份），重启 gateway 后全局完全生效'
      store.setNotice('success', msg, true)
      notifyHost('success', 'Live Compact 配置已写入 config.yaml（重启 gateway 后全局生效）')
      await store.refresh(false)
      return { ok: true, raw: res }
    } catch (err) {
      const msg = `写入 config.yaml 失败：${errMessage(err)}`
      store.setNotice('error', msg)
      notifyHost('error', msg)
      return { ok: false, error: msg }
    } finally {
      store.busyActionAtom.set('')
    }
  }

  store.tryOfficialCompact = async function tryOfficialCompact() {
    if (typeof window !== 'undefined' && typeof window.confirm === 'function') {
      const ok = window.confirm(
        'L4 官方压缩由 Hermes 宿主 stock compressor 执行。\n\n' +
          '推荐做法：直接在聊天输入框发送 /compact（最可靠，宿主会自动备份会话）。\n\n' +
          '是否尝试通过 gateway RPC（session.compress）立即触发一次？'
      )
      if (!ok) {
        store.setNotice('info', '请在聊天输入框输入 /compact 回车即可触发官方压缩（自动带会话备份）。', true)
        return
      }
    }
    store.busyActionAtom.set('compact')
    try {
      if (!host || typeof host.request !== 'function') {
        throw new Error('当前环境未暴露 host.request gateway 通道')
      }
      const runtimeSid = safeGetAtom(hostState.focusedSessionId, '') || safeGetAtom(hostState.activeSessionId, '') || ''
      const sid = runtimeSid || store.sidAtom.get()
      try {
        await host.request('session.compress', sid ? { session_id: sid } : {})
      } catch (e1) {
        await host.request('session.compress', sid ? { sessionId: sid } : {})
      }
      store.setNotice('success', '已向 gateway 发送压缩请求，请在聊天区查看压缩进度与结果。')
      notifyHost('success', '已请求 L4 官方压缩')
      setTimeout(() => store.refresh(false), 1500)
    } catch (err) {
      store.setNotice('info', `自动触发未成功（${errMessage(err)}）。请在聊天输入框直接输入 /compact 执行官方压缩（自动备份）。`, true)
    } finally {
      store.busyActionAtom.set('')
    }
  }

  // 立即首次拉取 + 每 3 秒轮询（随插件卸载自动清理）
  try {
    store.refresh(false)
  } catch (_) { /* ignore */ }
  if (ctx && typeof ctx.setInterval === 'function') {
    ctx.setInterval(() => {
      store.refresh(false)
    }, 3000)
  } else {
    const t = setInterval(() => {
      if (!disposed) store.refresh(false)
    }, 3000)
    if (ctx && typeof ctx.onDispose === 'function') {
      ctx.onDispose(() => clearInterval(t))
    }
  }
  if (ctx && typeof ctx.onDispose === 'function') {
    ctx.onDispose(() => {
      disposed = true
      sharedStore = null
    })
  }

  return store
}

function getStore(ctx) {
  if (!sharedStore) sharedStore = createStore(ctx)
  return sharedStore
}

/* -------------------------------------------------------------------------- */
/* 状态归一化                                                                   */
/* -------------------------------------------------------------------------- */

function normalizeStatus(dataState) {
  const raw = (dataState && dataState.raw) || null
  const st = raw && raw.status && typeof raw.status === 'object' ? raw.status : null
  const overridesWrap = (raw && raw.overrides) || {}
  const ovr = (overridesWrap && overridesWrap.overrides) || {}
  const cfg = (raw && raw.live_compact_config) || {}
  const defaults = { ...FALLBACK_DEFAULTS, ...((raw && raw.defaults) || {}) }
  const statsMirror = (raw && raw.stats) || {}
  const isConfigOnly = !!(raw && (raw.is_config_only || raw.config_only) && !st)

  const enabledVal = st && st.enabled !== undefined ? st.enabled : ovr.enabled !== undefined ? ovr.enabled : raw && raw.enabled !== undefined ? raw.enabled : cfg.enabled !== undefined ? cfg.enabled : defaults.enabled
  const enabled = enabledVal !== false
  const frozenVal = st && st.frozen !== undefined ? st.frozen : overridesWrap.freeze !== undefined ? overridesWrap.freeze : ovr.freeze !== undefined ? ovr.freeze : raw && raw.frozen !== undefined ? raw.frozen : false
  const frozen = !!frozenVal

  const effectiveConfig = {
    ...defaults,
    ...cfg,
    ...((st && st.effective_config && typeof st.effective_config === 'object' && st.effective_config) || {}),
    ...ovr
  }

  const promptTokens = toNum(st ? st.last_prompt_tokens : raw && raw.last_prompt_tokens, 0)
  const contextLength = toNum(st ? st.context_length : raw && raw.context_length, 0)
  const thresholdTokens = toNum(st ? st.threshold_tokens : raw && raw.threshold_tokens, 0)
  let usagePercent = st && st.usage_percent !== undefined && st.usage_percent !== null
    ? toNum(st.usage_percent, 0)
    : raw && raw.usage_percent !== undefined && raw.usage_percent !== null
      ? toNum(raw.usage_percent, 0)
      : contextLength > 0
        ? (promptTokens / contextLength) * 100
        : null

  const thresholdPercent = thresholdTokens > 0 && contextLength > 0
    ? (thresholdTokens / contextLength) * 100
    : toNum(st ? st.threshold_percent : effectiveConfig.threshold_percent, 0.8) * 100

  const l1Count = toNum(st ? st.l1_offloads : (statsMirror.l1 && statsMirror.l1.offloads), 0)
  const l1Saved = toNum(st ? st.l1_saved_tokens : (statsMirror.l1 && statsMirror.l1.saved_tokens), 0)
  const l2Count = toNum(st ? st.l2_cuts : (statsMirror.l2 && statsMirror.l2.cuts), 0)
  const l2Saved = toNum(st ? st.l2_saved_tokens : (statsMirror.l2 && statsMirror.l2.saved_tokens), 0)
  const l3Count = toNum(st ? st.l3_folds : (statsMirror.l3 && statsMirror.l3.folds), 0)
  const l3Saved = toNum(st ? st.l3_saved_tokens : (statsMirror.l3 && statsMirror.l3.saved_tokens), 0)
  // l3_fold_calls：fold 工具被接受的调用次数（与 l3_folds 的折叠范围数分开统计）；兼容 l3FoldCalls / fold_calls 拼写
  const l3FoldCallsRaw = st
    ? (st.l3_fold_calls !== undefined ? st.l3_fold_calls : st.l3FoldCalls)
    : (statsMirror.l3 && (statsMirror.l3.fold_calls !== undefined ? statsMirror.l3.fold_calls
      : (statsMirror.l3.l3_fold_calls !== undefined ? statsMirror.l3.l3_fold_calls : statsMirror.l3.l3FoldCalls)))
  const l3FoldCalls = toNum(l3FoldCallsRaw, 0)
  // 状态载荷里才有的展示项：预设 / 计费模式（不在 status 里则不展示）
  const penroPreset = (st && (st.penro_preset || st.preset)) || ''
  const billingMode = (st && st.billing_mode) || ''
  const notices = toNum(st ? st.notices_sent : (statsMirror.l3 && statsMirror.l3.notices_sent), 0)
  const l4Count = toNum(st ? st.compression_count : (statsMirror.l4 && statsMirror.l4.compression_count), 0)

  const sid = (raw && (raw.session_id || (st && st.session_id) || raw.active_session)) || ''
  const model = (st && st.model) || (raw && raw.model) || ''
  const engineMode = (st && st.engine_mode) || effectiveConfig.engine_mode || 'cloud'

  let tone = 'active'
  if (dataState.notMounted) tone = 'not_mounted'
  else if (!enabled) tone = 'disabled'
  else if (frozen) tone = 'frozen'
  else if (!st) tone = 'idle'

  return {
    raw,
    st,
    isConfigOnly,
    enabled,
    frozen,
    tone,
    model,
    engineMode,
    sid,
    activeSessionDir: (raw && raw.active_session) || '',
    sessionFallback: !!(raw && raw.session_fallback),
    sessionNote: (raw && raw.note) || '',
    enabledInPlugins: raw ? raw.enabled_in_plugins !== false : false,
    promptTokens,
    contextLength,
    thresholdTokens,
    usagePercent: usagePercent === null ? null : Math.max(0, Math.min(999, usagePercent)),
    thresholdPercent: Math.max(0, Math.min(100, thresholdPercent)),
    l1Count,
    l1Saved,
    l2Count,
    l2Saved,
    l3Count,
    l3Saved,
    l3FoldCalls,
    penroPreset,
    billingMode,
    notices,
    l4Count,
    totalSaved: l1Saved + l2Saved + l3Saved,
    activeSpans: toNum(st ? st.active_spans : 0, 0),
    spansPreview: st && Array.isArray(st.spans_preview) ? st.spans_preview : [],
    lastTimestamp: st ? st.timestamp : (overridesWrap.updated_at || 0),
    effectiveConfig,
    overridesMtime: st ? st.overrides_mtime : overridesWrap.updated_at
  }
}

/* -------------------------------------------------------------------------- */
/* 错误边界（任何子组件异常都不会拖垮状态栏 / 设置页）                            */
/* -------------------------------------------------------------------------- */

class PanelErrorBoundary extends Component {
  constructor(props) {
    super(props)
    this.state = { error: null }
  }

  static getDerivedStateFromError(error) {
    return { error: error || new Error('render error') }
  }

  render() {
    if (this.state.error) {
      return jsxs('div', {
        className: 'rounded-md border border-destructive/40 bg-destructive/10 p-3 text-xs text-foreground',
        children: [
          jsx('div', { className: 'font-medium', children: '面板局部渲染出错（不影响引擎运行）' }),
          jsx('div', { className: 'mt-1 text-[11px] text-muted-foreground', children: errMessage(this.state.error) }),
          jsx('button', {
            type: 'button',
            className: 'mt-2 rounded border border-border px-2 py-0.5 text-[11px]',
            onClick: () => this.setState({ error: null }),
            children: '重试渲染'
          })
        ]
      })
    }
    return this.props.children || null
  }
}

/* -------------------------------------------------------------------------- */
/* 底部状态栏胶囊                                                               */
/* -------------------------------------------------------------------------- */

const TONE_STYLE = {
  active: {
    color: 'var(--dt-green, #16a34a)',
    bg: 'rgba(34,197,94,0.10)',
    border: '1px solid rgba(34,197,94,0.35)',
    dot: '#22c55e'
  },
  frozen: {
    color: '#d97706',
    bg: 'rgba(245,158,11,0.13)',
    border: '1px solid rgba(245,158,11,0.45)',
    dot: '#f59e0b'
  },
  disabled: {
    color: 'var(--dt-muted-foreground, #94a3b8)',
    bg: 'rgba(148,163,184,0.10)',
    border: '1px solid rgba(148,163,184,0.28)',
    dot: '#94a3b8'
  },
  not_mounted: {
    color: '#ef4444',
    bg: 'rgba(239,68,68,0.09)',
    border: '1px dashed rgba(239,68,68,0.7)',
    dot: '#ef4444'
  },
  idle: {
    color: 'var(--dt-text-secondary, var(--dt-muted-foreground, #94a3b8))',
    bg: 'rgba(148,163,184,0.09)',
    border: '1px solid rgba(148,163,184,0.28)',
    dot: '#eab308'
  }
}

function StatusChip({ store }) {
  const visible = useValue(store.chipVisibleAtom)
  const open = useValue(store.openAtom)
  const dataState = useValue(store.dataAtom)
  const focusedUsage = useValue(hostState.focusedUsage || EMPTY_ATOM)
  const focusedModel = useValue(hostState.model || EMPTY_ATOM)

  if (!visible) return null

  const s = normalizeStatus(dataState)
  const ts = TONE_STYLE[s.tone] || TONE_STYLE.active
  const officialPct = focusedUsage && typeof focusedUsage === 'object'
    ? (focusedUsage.context_percent !== undefined ? toNum(focusedUsage.context_percent, NaN) : NaN)
    : NaN

  let pctText = s.usagePercent !== null ? `${s.usagePercent.toFixed(1)}%` : (Number.isFinite(officialPct) ? `${officialPct.toFixed(1)}%` : null)
  let label = 'LC …'
  if (s.tone === 'not_mounted') {
    label = 'LC 未挂载'
  } else if (s.tone === 'disabled') {
    label = pctText ? `LC ${pctText} 停` : 'LC 已禁用'
  } else if (s.tone === 'frozen') {
    label = pctText ? `LC ${pctText} ❄` : 'LC 已冻结'
  } else if (pctText) {
    label = `LC ${pctText}`
    if (s.totalSaved > 0) label += ` · 省${fmtCompact(s.totalSaved)}`
  }

  const modelText = s.model || (typeof focusedModel === 'string' ? focusedModel : '') || '—'
  const lines = [
    'Live Compact · 点击打开/收起详情面板',
    `状态：${s.tone === 'not_mounted' ? '后端 API 未挂载' : s.tone === 'disabled' ? '引擎已禁用' : s.tone === 'frozen' ? '已冻结（暂停压缩）' : s.tone === 'idle' ? '已配置，等待引擎首次上报' : '运行中'}`,
    `当前模型：${modelText}`,
    s.usagePercent !== null ? `上下文占用：${s.usagePercent.toFixed(1)}%（${fmtCompact(s.promptTokens)} / ${fmtCompact(s.contextLength)} tokens）` : Number.isFinite(officialPct) ? `官方聚焦会话占用参考：${officialPct.toFixed(1)}%` : null,
    s.tone === 'not_mounted' ? '提示：在 config.yaml 的 plugins.enabled 中加入 live_compact 并重启 Hermes' : null,
    s.totalSaved > 0 ? `累计节省：约 ${fmtCompact(s.totalSaved)} tokens` : null
  ].filter(Boolean).join('\n')

  return jsx(Tip, {
    label: jsx('div', { style: { whiteSpace: 'pre-line' }, children: lines }),
    children: jsxs('button', {
      type: 'button',
      'aria-label': 'Live Compact 面板',
      onClick: e => {
        e.preventDefault()
        e.stopPropagation()
        store.setOpen(!open)
      },
      className: 'inline-flex h-full items-center gap-1 px-1.5 text-[11px] font-medium leading-none tabular-nums cursor-pointer select-none transition-colors',
      style: {
        background: open ? ts.bg : 'transparent',
        color: ts.color,
        borderTop: ts.border,
        borderBottom: ts.border,
        borderLeft: ts.border,
        borderRight: ts.border,
        borderRadius: 4
      },
      children: [
        jsx('span', {
          style: {
            width: 6,
            height: 6,
            borderRadius: 999,
            background: ts.dot,
            display: 'inline-block',
            flexShrink: 0
          }
        }),
        jsx('span', { children: label })
      ]
    })
  })
}

/* -------------------------------------------------------------------------- */
/* 浮层定位提示：挂载到 document.body 以避免祖先 transform / backdrop-filter     */
/* 影响 fixed 定位（用 DOM 节点搬移宿主占位容器，不依赖 react-dom createPortal）  */
/* -------------------------------------------------------------------------- */

function BodyFixedMount({ children }) {
  // Keep React's DOM tree ownership intact: never move React-managed child nodes
  // across parents (doing so causes NotFoundError on removeChild during unmount).
  // position: fixed on the child itself already escapes normal flex layout flow.
  return jsx('div', { style: { display: 'contents' }, children })
}

/* -------------------------------------------------------------------------- */
/* 概览 Tab                                                                    */
/* -------------------------------------------------------------------------- */

function ProgressBar({ percent, thresholdPercent }) {
  const w = Math.max(0, Math.min(100, Number(percent) || 0))
  const th = Math.max(0, Math.min(100, Number(thresholdPercent) || 80))
  const barColor = percent >= th ? '#ef4444' : percent >= th - 12 ? '#f59e0b' : '#22c55e'
  return jsxs('div', {
    className: 'relative mt-2 w-full',
    children: [
      jsxs('div', {
        className: 'relative h-2.5 w-full rounded-full bg-muted/70 overflow-hidden',
        style: { background: 'rgba(148,163,184,0.2)' },
        children: [
          jsx('div', {
            style: {
              width: `${w}%`,
              height: '100%',
              background: barColor,
              borderRadius: 999,
              transition: 'width 0.35s ease, background 0.35s ease'
            }
          }),
          jsx('div', {
            title: `阈值 ${th.toFixed(0)}%`,
            style: {
              position: 'absolute',
              left: `${th}%`,
              top: 0,
              bottom: 0,
              width: 2,
              background: 'var(--dt-foreground, #ffffff)',
              opacity: 0.85
            }
          })
        ]
      }),
      jsxs('div', {
        className: 'mt-1 flex justify-between text-[10px] text-muted-foreground',
        children: [
          jsx('span', { children: '0%' }),
          jsx('span', { style: { color: 'var(--dt-foreground, inherit)', fontWeight: 600 }, children: `阈值线 ${th.toFixed(1)}%` }),
          jsx('span', { children: '100%' })
        ]
      })
    ]
  })
}

function StatBox({ title, count, countUnit, saved, extra, accent }) {
  return jsxs('div', {
    className: 'rounded-lg border border-border bg-background/60 p-2.5',
    style: accent ? { borderColor: accent } : undefined,
    children: [
      jsx('div', { className: 'text-[11px] font-medium text-muted-foreground', children: title }),
      jsxs('div', {
        className: 'mt-1 flex items-baseline gap-1',
        children: [
          jsx('span', { className: 'text-base font-semibold text-foreground tabular-nums', children: fmtInt(count) }),
          jsx('span', { className: 'text-[10px] text-muted-foreground', children: countUnit || '次' })
        ]
      }),
      saved !== undefined && saved !== null
        ? jsxs('div', {
            className: 'mt-0.5 text-[11px] font-medium',
            style: { color: '#16a34a' },
            children: [`节省 ${fmtCompact(saved)}`, jsx('span', { className: 'text-[10px] font-normal text-muted-foreground', children: ' tok' })]
          })
        : null,
      extra ? jsx('div', { className: 'mt-0.5 text-[10px] text-muted-foreground', children: extra }) : null
    ]
  })
}

function ActionButton({ label, onClick, disabled, primary, danger, title }) {
  return jsx(Btn, {
    variant: primary ? 'default' : danger ? 'destructive' : 'outline',
    size: 'sm',
    title: title || '',
    disabled: !!disabled,
    onClick: e => {
      if (e && e.preventDefault) e.preventDefault()
      if (!disabled) onClick(e)
    },
    className: 'justify-center w-full',
    style: { fontSize: 11, minHeight: 28, padding: '4px 8px', whiteSpace: 'nowrap' },
    children: label
  })
}

function OverviewContent({ store, wide }) {
  const dataState = useValue(store.dataAtom)
  const busy = useValue(store.busyActionAtom)
  const focusedUsage = useValue(hostState.focusedUsage || EMPTY_ATOM)
  const focusedModel = useValue(hostState.model || EMPTY_ATOM)

  const s = normalizeStatus(dataState)
  const modelText = s.model || (typeof focusedModel === 'string' ? focusedModel : '') || '—'
  const officialUsed = focusedUsage && typeof focusedUsage === 'object' ? focusedUsage.context_used : undefined
  const officialMax = focusedUsage && typeof focusedUsage === 'object' ? focusedUsage.context_max : undefined
  const officialPct = focusedUsage && typeof focusedUsage === 'object' && focusedUsage.context_percent !== undefined
    ? toNum(focusedUsage.context_percent, null)
    : null

  const stateBadge = (() => {
    if (s.tone === 'not_mounted') return jsx(Badge, { variant: 'destructive', children: '后端未挂载' })
    if (s.tone === 'disabled') return jsx(Badge, { variant: 'muted', children: '引擎已禁用' })
    if (s.tone === 'frozen') return jsx(Badge, { variant: 'warn', children: '❄ 已冻结' })
    if (s.tone === 'idle') return jsx(Badge, { variant: 'outline', children: '等待首次上报' })
    return jsx(Badge, { variant: 'success', children: '● 运行中' })
  })()

  const canControl = !s.notMounted && busy === ''
  const pctDisplay = s.usagePercent !== null ? s.usagePercent : officialPct
  const usedDisplay = s.contextLength > 0 || s.promptTokens > 0 ? s.promptTokens : toNum(officialUsed, 0)
  const maxDisplay = s.contextLength > 0 ? s.contextLength : toNum(officialMax, 0)

  return jsxs('div', {
    className: cn('flex flex-col gap-2.5', wide && 'max-w-3xl'),
    children: [
      !s.st
        ? jsxs('div', {
            className: 'rounded-md border border-border bg-muted/20 px-2.5 py-1.5 text-[11px] text-muted-foreground leading-relaxed',
            children: [
              jsx('div', {
                className: 'text-foreground font-medium',
                children: s.isConfigOnly ? '引擎尚未上报运行快照（当前为配置态）' : '正在等待引擎状态上报…'
              }),
              jsx('div', {
                children: '向当前会话发送一条消息后引擎会自动开始统计并写入 panel-status.json；下方已同步展示当前生效配置与官方占用参考。'
              })
            ]
          })
        : null,

      // 模型、会话与状态卡片
      jsxs('div', {
        className: 'rounded-lg border border-border bg-background/60 p-2.5 flex flex-col gap-1.5',
        children: [
          jsxs('div', {
            className: 'flex items-center justify-between gap-2',
            children: [
              jsxs('div', {
                className: 'flex items-center gap-1.5 min-w-0',
                children: [
                  jsx('span', { className: 'text-xs font-semibold text-foreground', children: '当前状态' }),
                  stateBadge
                ]
              }),
              jsx(Badge, {
                variant: s.engineMode === 'cloud' ? 'default' : 'outline',
                children: s.engineMode === 'cloud' ? 'KV: cloud' : `KV: ${s.engineMode}`
              })
            ]
          }),
          jsxs('div', {
            className: 'flex items-center justify-between gap-2 text-[11px]',
            children: [
              jsx('span', { className: 'text-muted-foreground shrink-0', children: '模型' }),
              jsx('span', { className: 'font-medium text-foreground truncate text-right', title: modelText, children: modelText })
            ]
          }),
          jsxs('div', {
            className: 'flex items-center justify-between gap-2 text-[11px]',
            children: [
              jsx('span', { className: 'text-muted-foreground shrink-0', children: '会话 ID' }),
              jsx('button', {
                type: 'button',
                title: `${s.sid || '未获取'}（点击复制）`,
                onClick: () => {
                  try {
                    if (navigator && navigator.clipboard && s.sid) {
                      navigator.clipboard.writeText(s.sid)
                      store.setNotice('success', '会话 ID 已复制')
                    }
                  } catch (_) { /* ignore */ }
                },
                className: 'font-mono text-foreground truncate hover:underline cursor-pointer bg-transparent border-0 p-0 text-right',
                children: shortId(s.sid || dataState.raw && dataState.raw.active_session, 16, 8)
              })
            ]
          }),
          s.sessionFallback
            ? jsx('div', { className: 'text-[10px] text-amber-500', children: '当前展示的为最近活跃会话（与当前聚焦 runtime 会话不直接对应）。' })
            : null,
          s.penroPreset
            ? jsxs('div', {
                className: 'flex items-center justify-between gap-2 text-[11px]',
                children: [
                  jsx('span', { className: 'text-muted-foreground shrink-0', children: '预设 (penro_preset)' }),
                  jsx('span', { className: 'font-medium text-foreground truncate text-right', children: s.penroPreset })
                ]
              })
            : null,
          s.billingMode
            ? jsxs('div', {
                className: 'flex items-center justify-between gap-2 text-[11px]',
                children: [
                  jsx('span', { className: 'text-muted-foreground shrink-0', children: '计费模式 (billing_mode)' }),
                  jsx('span', { className: 'font-medium text-foreground truncate text-right', children: s.billingMode })
                ]
              })
            : null
        ]
      }),

      // 上下文占用进度条
      jsxs('div', {
        className: 'rounded-lg border border-border bg-background/60 p-2.5',
        children: [
          jsxs('div', {
            className: 'flex items-baseline justify-between gap-2',
            children: [
              jsx('span', { className: 'text-xs font-medium text-foreground', children: '上下文 Token 占用' }),
              jsxs('span', {
                className: 'text-xs font-semibold tabular-nums text-foreground',
                children: [
                  `${fmtCompact(usedDisplay)} / ${maxDisplay > 0 ? fmtCompact(maxDisplay) : '—'}`,
                  pctDisplay !== null && pctDisplay !== undefined ? jsx('span', { className: 'ml-1.5 text-muted-foreground font-normal', children: `${pctDisplay.toFixed(1)}%` }) : null
                ]
              })
            ]
          }),
          jsx(ProgressBar, { percent: pctDisplay || 0, thresholdPercent: s.thresholdPercent }),
          jsxs('div', {
            className: 'mt-1 flex flex-wrap justify-between gap-2 text-[10px] text-muted-foreground',
            children: [
              jsx('span', {
                children: s.thresholdTokens > 0
                  ? `阈值刻度：${fmtInt(s.thresholdTokens)} tokens（配置 ${(s.thresholdPercent).toFixed(0)}%）`
                  : `阈值比例：${(s.thresholdPercent).toFixed(0)}%`
              }),
              s.st && s.thresholdTokens > 0 && s.promptTokens > 0
                ? jsx('span', {
                    style: { color: s.thresholdTokens - s.promptTokens < 0 ? '#ef4444' : '#16a34a' },
                    children: s.thresholdTokens - s.promptTokens >= 0
                      ? `距阈值余量 ${fmtCompact(s.thresholdTokens - s.promptTokens)} tok`
                      : `已超阈值 ${fmtCompact(s.promptTokens - s.thresholdTokens)} tok`
                  })
                : null
            ]
          })
        ]
      }),

      // L1-L4 统计网格
      jsxs('div', {
        className: 'grid grid-cols-2 gap-2',
        style: wide ? { gridTemplateColumns: 'repeat(4, minmax(0, 1fr))' } : undefined,
        children: [
          jsx(StatBox, { title: 'L1 入站归档', count: s.l1Count, saved: s.l1Saved }),
          jsx(StatBox, { title: 'L2 本地小切', count: s.l2Count, saved: s.l2Saved }),
          jsx(StatBox, { title: 'L3 阶段折叠', count: s.l3Count, saved: s.l3Saved, extra: `折叠调用 l3_fold_calls：${s.l3FoldCalls} 次 · 折叠邀请 notice：${s.notices} 次` }),
          jsx(StatBox, { title: 'L4 官方压缩', count: s.l4Count, extra: 'Hermes 官方压缩器执行' })
        ]
      }),

      // 活跃折叠卡片与引擎模式
      jsxs('div', {
        className: 'grid grid-cols-2 gap-2 text-[11px]',
        children: [
          jsxs('div', {
            className: 'rounded-md border border-border bg-background/40 px-2.5 py-1.5',
            children: [
              jsx('div', { className: 'text-[10px] text-muted-foreground', children: '当前活跃折叠卡片 (active_spans)' }),
              jsx('div', { className: 'mt-0.5 text-sm font-semibold text-foreground tabular-nums', children: `${s.activeSpans} 张` })
            ]
          }),
          jsxs('div', {
            className: 'rounded-md border border-border bg-background/40 px-2.5 py-1.5',
            children: [
              jsx('div', { className: 'text-[10px] text-muted-foreground', children: 'KV 前缀策略 (engine_mode)' }),
              jsx('div', { className: 'mt-0.5 text-sm font-semibold text-foreground', children: s.engineMode === 'cloud' ? 'cloud · 云端前缀' : `${s.engineMode}` })
            ]
          })
        ]
      }),

      jsxs('div', {
        className: 'flex items-center justify-between text-[10px] text-muted-foreground px-0.5',
        children: [
          jsx('span', { children: `累计 L1+L2+L3 节省 ≈ ${fmtCompact(s.totalSaved)} tokens` }),
          jsx('span', {
            title: s.lastTimestamp ? String(s.lastTimestamp) : '',
            children: `最后活跃：${fmtClock(s.lastTimestamp)}${s.lastTimestamp ? `（${relativeAge(s.lastTimestamp)}）` : ''}`
          })
        ]
      }),

      // 快捷控制操作
      jsxs('div', {
        className: 'rounded-lg border border-border bg-background/50 p-2.5 flex flex-col gap-1.5',
        children: [
          jsxs('div', {
            className: 'flex items-center justify-between',
            children: [
              jsx('span', { className: 'text-xs font-semibold text-foreground', children: '快捷操作' }),
              busy ? jsx('span', { className: 'text-[10px] text-muted-foreground', children: '执行中…' }) : null
            ]
          }),
          jsxs('div', {
            className: 'grid grid-cols-2 gap-1.5',
            children: [
              jsx(ActionButton, {
                label: s.frozen ? '▶️ 解冻引擎' : '❄️ 冻结引擎',
                disabled: !canControl,
                primary: s.frozen,
                title: '冻结后暂停 L1/L2/L3 投影改动，便于观察或调试当前上下文',
                onClick: () => store.control(s.frozen ? 'unfreeze' : 'freeze')
              }),
              jsx(ActionButton, {
                label: s.enabled ? '⏸ 禁用引擎' : '▶️ 启用引擎',
                disabled: !canControl,
                danger: false,
                title: '立即对当前会话启用/禁用 Live Compact（写入会话覆盖，热生效）',
                onClick: () => store.control(s.enabled ? 'disable' : 'enable')
              }),
              jsx(ActionButton, {
                label: '🔄 立即触发折叠邀请',
                disabled: !canControl,
                title: '强制引擎在下一轮生成一次 L3 折叠邀请（force_fold_invite）',
                onClick: () => store.control('force_fold_invite')
              }),
              jsx(ActionButton, {
                label: '🗜 立即官方压缩(L4)',
                disabled: busy !== '',
                title: 'L4 依赖宿主 stock compressor，推荐在聊天框输入 /compact（点此可尝试 RPC 触发）',
                onClick: () => store.tryOfficialCompact()
              })
            ]
          }),
          jsx('div', {
            className: 'text-[10px] text-muted-foreground leading-snug',
            children: '💡 L4 官方压缩由 Hermes 宿主 stock compressor 完成并自动备份，最稳妥方式是在聊天输入框直接发送 /compact。'
          })
        ]
      })
    ]
  })
}

/* -------------------------------------------------------------------------- */
/* 参数设置 Tab                                                                */
/* -------------------------------------------------------------------------- */

function buildFormFromConfig(cfg) {
  const form = {}
  form.engine_mode = cfg.engine_mode === 'local' ? 'local' : 'cloud'
  for (const key of ALL_PARAM_KEYS) {
    if (key === 'engine_mode') continue
    const spec = PARAM_GROUPS.flatMap(g => g.fields).find(f => f.key === key)
    const raw = cfg[key] !== undefined && cfg[key] !== null ? cfg[key] : FALLBACK_DEFAULTS[key]
    form[key] = (spec.kind === 'bool' || spec.kind === 'json' || spec.kind === 'str') ? coerceParam(key, raw) : Number(raw)
  }
  return form
}

function ParamsContent({ store, wide }) {
  const dataState = useValue(store.dataAtom)
  const busy = useValue(store.busyActionAtom)
  const s = normalizeStatus(dataState)
  const cfgKey = JSON.stringify(
    ALL_PARAM_KEYS.map(k => (s.effectiveConfig[k] === undefined ? FALLBACK_DEFAULTS[k] : s.effectiveConfig[k]))
  )

  const [form, setForm] = useState(() => buildFormFromConfig(s.effectiveConfig))
  const [baseline, setBaseline] = useState(() => buildFormFromConfig(s.effectiveConfig))
  const syncedRef = useRef(cfgKey)
  const [localMsg, setLocalMsg] = useState(null)
  const [paramMode, setParamMode] = useState('simple') // 'simple' 简介 | 'dev' 开发者选项

  // 后端有效配置发生变化（例如外部修改或重置热覆盖后）且本地无未保存编辑时自动同步
  useEffect(() => {
    if (syncedRef.current === cfgKey) return
    const next = buildFormFromConfig(s.effectiveConfig)
    setBaseline(prevBaseline => {
      const dirtyNow = ALL_PARAM_KEYS.some(k => !paramEqual(k, form[k], prevBaseline[k]))
      if (!dirtyNow) {
        setForm(next)
        syncedRef.current = cfgKey
        return next
      }
      // 用户正在编辑：更新基线中非 dirty 的项，保留用户改过的项
      const merged = { ...form }
      const newBase = { ...prevBaseline }
      for (const k of ALL_PARAM_KEYS) {
        if (paramEqual(k, form[k], prevBaseline[k])) {
          merged[k] = next[k]
          newBase[k] = next[k]
        }
      }
      setForm(merged)
      syncedRef.current = cfgKey
      return newBase
    })
  }, [cfgKey])

  const changedSettings = useMemo(() => {
    const diff = {}
    for (const k of ALL_PARAM_KEYS) {
      if (!paramEqual(k, form[k], baseline[k])) {
        diff[k] = coerceParam(k, form[k])
      }
    }
    return diff
  }, [form, baseline])

  const changedCount = Object.keys(changedSettings).length
  const setField = (key, val) => {
    setForm(prev => ({ ...prev, [key]: val }))
  }

  const handleSaveSession = async () => {
    setLocalMsg(null)
    const settings = {}
    for (const k of Object.keys(changedSettings)) settings[k] = coerceParam(k, changedSettings[k])
    if (Object.keys(settings).length === 0) {
      store.setNotice('info', '当前参数与已生效配置一致，没有需要保存的改动。')
      return
    }
    const res = await store.saveSessionConfig(settings)
    if (res && res.ok) {
      const applied = (res.raw && res.raw.applied) || settings
      setBaseline(prev => {
        const nb = { ...prev }
        for (const k of Object.keys(settings)) {
          nb[k] = coerceParam(k, applied[k] !== undefined ? applied[k] : settings[k])
        }
        return nb
      })
      setForm(prev => {
        const nf = { ...prev }
        for (const k of Object.keys(settings)) {
          nf[k] = coerceParam(k, applied[k] !== undefined ? applied[k] : settings[k])
        }
        return nf
      })
    }
  }

  const handleSavePersistent = async () => {
    setLocalMsg(null)
    const settings = {}
    for (const k of Object.keys(changedSettings)) settings[k] = coerceParam(k, changedSettings[k])
    if (Object.keys(settings).length === 0) {
      store.setNotice('info', '当前参数与已生效配置一致，没有需要写入的改动。')
      return
    }
    if (typeof window !== 'undefined' && typeof window.confirm === 'function') {
      const ok = window.confirm(
        `将把 ${Object.keys(settings).length} 项修改写入 config.yaml 的 context.live_compact（自动创建备份）。\n\n` +
          '注意：当前正在运行的 gateway/CLI 进程不会重读 config.yaml，重启后对所有会话完全生效；若想立刻对当前会话生效，请用「保存为热生效」。\n\n继续写入？'
      )
      if (!ok) return
    }
    const res = await store.savePersistentConfig(settings)
    if (res && res.ok) {
      setBaseline(prev => ({ ...prev, ...settings }))
    }
  }

  const handleResetOverrides = async () => {
    if (typeof window !== 'undefined' && typeof window.confirm === 'function') {
      const ok = window.confirm('确定重置当前会话的热覆盖参数（panel-overrides.json 中的 overrides）吗？将恢复为 config.yaml 配置。')
      if (!ok) return
    }
    const res = await store.control('reset_overrides')
    if (res && res.ok) {
      const fresh = normalizeStatus(store.dataAtom.get())
      const nf = buildFormFromConfig(fresh.effectiveConfig)
      setForm(nf)
      setBaseline(nf)
    }
  }

  const disabledAll = s.tone === 'not_mounted' || busy !== ''

  return jsxs('div', {
    className: cn('flex flex-col gap-3', wide && 'max-w-3xl'),
    children: [
      // 生效来源与操作说明
      jsxs('div', {
        className: 'rounded-md border border-border bg-muted/20 px-2.5 py-2 text-[11px] text-muted-foreground leading-relaxed flex flex-col gap-1',
        children: [
          jsxs('div', {
            className: 'flex items-center justify-between gap-2',
            children: [
              jsx('span', {
                className: 'text-foreground font-medium',
                children: changedCount > 0 ? `已修改 ${changedCount} 项未保存` : '参数与当前生效配置一致'
              }),
              jsx('button', {
                type: 'button',
                className: 'text-[11px] text-muted-foreground hover:text-foreground underline cursor-pointer bg-transparent border-0 p-0',
                onClick: () => {
                  const nf = buildFormFromConfig(s.effectiveConfig)
                  setForm(nf)
                  setBaseline(nf)
                  store.setNotice('info', '已重新从后端载入当前生效参数。')
                },
                children: '重新载入'
              })
            ]
          }),
          jsx('div', {
            children: '「热生效」写入当前会话 panel-overrides.json，引擎下次请求毫秒级加载；「写入 config.yaml」永久保存（重启 gateway 后全局生效）。'
          })
        ]
      }),

      s.tone === 'not_mounted'
        ? jsx('div', {
            className: 'rounded-md border border-amber-500/40 bg-amber-500/10 p-2 text-[11px] text-foreground',
            children: '后端 API 当前未挂载，参数面板暂只读展示默认值。请先启用插件后端（点击上方「一键启用」或按 README 配置后重启 Hermes）。'
          })
        : null,

      jsx(ToggleField, {
        fieldKey: 'engine_mode',
        label: 'KV 前缀策略模式',
        hint: `cloud = 云端前缀缓存友好模式（默认）；local = 本地模式（当前：${form.engine_mode}）`,
        checked: form.engine_mode === 'cloud',
        disabled: disabledAll,
        onChange: on => setField('engine_mode', on ? 'cloud' : 'local')
      }),

      jsxs('div', {
        className: 'flex items-center gap-1.5 flex-wrap',
        children: [
          jsx('span', { className: 'text-xs font-semibold text-foreground', children: '参数视图' }),
          ...['simple', 'dev'].map(m => jsx('button', {
            key: m,
            type: 'button',
            onClick: () => setParamMode(m),
            style: {
              fontSize: 11, padding: '4px 10px', borderRadius: 6, cursor: 'pointer',
              border: '1px solid var(--dt-border, rgba(127,127,127,0.35))',
              background: paramMode === m ? 'var(--dt-accent, rgba(127,127,127,0.25))' : 'transparent',
              color: 'inherit', fontWeight: paramMode === m ? 600 : 400
            },
            children: m === 'simple' ? '简介' : '开发者选项'
          }, m)),
          jsx('span', {
            className: 'text-[10px] text-muted-foreground',
            children: paramMode === 'simple'
              ? '只显示常用项，其余已折叠'
              : `全部 ${PARAM_GROUPS.reduce((n, g) => n + g.fields.length, 0)} 项`
          })
        ]
      }),

      ...PARAM_GROUPS.map(group => {
        const fields = paramMode === 'simple'
          ? group.fields.filter(f => SIMPLE_KEYS.has(f.key))
          : group.fields
        if (!fields.length) return null
        return jsxs('div', {
          key: group.title,
          className: 'flex flex-col gap-1.5',
          children: [
            jsx('div', { className: 'text-xs font-semibold text-foreground mt-0.5', children: group.title }),
            ...fields.map(f =>
              (f.kind === 'json' || f.kind === 'str')
                ? jsx(TextField, {
                    key: f.key,
                    fieldKey: f.key,
                    label: f.label,
                    hint: f.hint,
                    value: f.kind === 'json' ? JSON.stringify(form[f.key]) : String(form[f.key] === undefined ? '' : form[f.key]),
                    onChange: v => setField(f.key, coerceParam(f.key, v))
                  })
                : f.kind === 'bool'
                ? jsx(ToggleField, {
                    key: f.key,
                    fieldKey: f.key,
                    label: f.label,
                    hint: f.hint,
                    checked: !!form[f.key],
                    disabled: disabledAll,
                    onChange: v => setField(f.key, v)
                  })
                : jsx(NumberField, {
                    key: f.key,
                    fieldKey: f.key,
                    label: f.label,
                    hint: f.key === 'threshold_percent'
                      ? `${f.hint}（当前 ${(toNum(form[f.key], 0.8) * 100).toFixed(0)}%）`
                      : f.hint,
                    value: form[f.key],
                    min: f.min,
                    max: f.max,
                    step: f.step,
                    unit: paramUnit(f),
                    onChange: v => setField(f.key, v === '' || v === null || v === undefined ? 0 : Number(v))
                  })
            )
          ]
        })
      }),

      localMsg
        ? jsx('div', { className: 'text-[11px] text-muted-foreground', children: localMsg })
        : null,

      // 三个保存按钮
      jsxs('div', {
        className: 'sticky bottom-0 pt-1.5 pb-0.5 bg-card flex flex-col gap-1.5',
        style: { background: 'var(--dt-card, var(--dt-background, transparent))' },
        children: [
          jsx(ActionButton, {
            label: busy === 'save_session' ? '保存中…' : `💾 保存为热生效（当前会话）${changedCount ? ` (${changedCount})` : ''}`,
            primary: true,
            disabled: disabledAll,
            onClick: handleSaveSession
          }),
          jsxs('div', {
            className: 'grid grid-cols-2 gap-1.5',
            children: [
              jsx(ActionButton, {
                label: busy === 'save_persistent' ? '写入中…' : '📝 永久写入 config.yaml',
                disabled: disabledAll,
                onClick: handleSavePersistent
              }),
              jsx(ActionButton, {
                label: '🧹 重置热覆盖',
                disabled: disabledAll,
                onClick: handleResetOverrides
              })
            ]
          })
        ]
      })
    ]
  })
}

function paramEqual(key, a, b) {
  const spec = PARAM_GROUPS.flatMap(g => g.fields).find(f => f.key === key)
  if (key === 'engine_mode') return String(a) === String(b)
  if (spec && spec.kind === 'bool') return !!a === !!b
  if (spec && (spec.kind === 'json' || spec.kind === 'str')) return JSON.stringify(a) === JSON.stringify(b)
  return Number(a) === Number(b)
}

/* -------------------------------------------------------------------------- */
/* 归档记录 Tab                                                                */
/* -------------------------------------------------------------------------- */

function targetForSpan(sp) {
  if (!sp) return ''
  const rawId = String(sp.target || sp.id || '')
  if (!rawId) return ''
  if (rawId.includes(':')) return rawId
  const kind = String(sp.kind || 'fold')
  const prefix = kind.includes('cut') || kind === 'l2' ? 'cut' : 'fold'
  return `${prefix}:${rawId}`
}

function ArchivesContent({ store, wide, externalTarget }) {
  const sid = useValue(store.sidAtom)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [items, setItems] = useState([])
  const [prefixFilter, setPrefixFilter] = useState('all')
  const [selectedTarget, setSelectedTarget] = useState('')
  const [query, setQuery] = useState('')
  const [readState, setReadState] = useState({ loading: false, error: '', data: null, offset: 1, limit: 120 })
  const readReqId = useRef(0)
  const listReqId = useRef(0)

  const loadArchives = useCallback(async () => {
    const reqId = ++listReqId.current
    setLoading(true)
    setError('')
    try {
      const data = await apiFetch(store.ctx, appendQuery('/archives', { session_id: sid || undefined, limit: 40 }), { method: 'GET' })
      if (reqId !== listReqId.current) return
      const arr = (data && (data.items || data.archives || data.entries)) || []
      setItems(Array.isArray(arr) ? arr : [])
    } catch (err) {
      if (reqId !== listReqId.current) return
      setError(errMessage(err))
      setItems([])
    } finally {
      if (reqId === listReqId.current) setLoading(false)
    }
  }, [store.ctx, sid])

  useEffect(() => {
    loadArchives()
  }, [loadArchives])

  const readTarget = useCallback(async (target, offset = 1, queryText = '', limit = 120) => {
    if (!target) return
    const reqId = ++readReqId.current
    setSelectedTarget(target)
    setReadState(prev => ({ ...prev, loading: true, error: '', offset, limit }))
    try {
      const data = await apiFetch(
        store.ctx,
        appendQuery('/read', {
          target,
          offset,
          limit,
          query: queryText || undefined,
          session_id: sid || undefined
        }),
        { method: 'GET' }
      )
      if (reqId !== readReqId.current) return
      setReadState({ loading: false, error: '', data: data || null, offset, limit })
    } catch (err) {
      if (reqId !== readReqId.current) return
      setReadState({ loading: false, error: errMessage(err), data: null, offset, limit })
    }
  }, [store.ctx, sid])

  // 从概览卡片「查看原文」跳转过来时自动加载目标
  useEffect(() => {
    if (externalTarget) {
      readTarget(externalTarget, 1, '')
    }
  }, [externalTarget])

  const spansPreview = useMemo(() => {
    const d = store.dataAtom.get()
    const s = normalizeStatus(d)
    return s.spansPreview || []
  }, [store.dataAtom.get()?.updatedAt])

  const filtered = items.filter(it => {
    if (prefixFilter === 'all') return true
    const p = String(it.prefix || it.kind || '').toLowerCase()
    return p === prefixFilter
  })

  const r = readState.data
  const readLines = r
    ? Array.isArray(r.lines) && r.lines.length
      ? r.lines
      : String(r.text || r.content || '')
          .split('\n')
          .slice(0, 200)
          .map((t, i) => ({ line: (r.offset || readState.offset || 1) + i, text: t }))
    : []
  const totalLines = r ? toNum(r.totalLines || r.total_lines, 0) : 0
  const nextOffset = r ? (r.nextOffset !== undefined ? r.nextOffset : r.next_offset) : null
  const curOffset = r && r.offset ? toNum(r.offset, 1) : readState.offset

  const prefixBadgeVariant = p => (p === 'cut' ? 'default' : p === 'fold' ? 'warn' : 'success')
  const prefixLabel = p => (p === 'cut' ? 'cut·L2' : p === 'fold' ? 'fold·L3' : p === 'official' ? 'official·L4' : p || 'item')

  return jsxs('div', {
    className: cn('flex flex-col gap-2.5', wide && 'max-w-3xl'),
    children: [
      jsxs('div', {
        className: 'flex items-center justify-between gap-2',
        children: [
          jsxs('div', {
            className: 'flex items-center gap-1 flex-wrap',
            children: [
              ['all', '全部'], ['cut', 'cut'], ['fold', 'fold'], ['official', 'official']
            ].map(([id, label]) =>
              jsx('button', {
                key: id,
                type: 'button',
                onClick: () => setPrefixFilter(id),
                className: cn(
                  'rounded px-2 py-0.5 text-[11px] border cursor-pointer transition-colors',
                  prefixFilter === id ? 'bg-foreground text-background border-transparent font-semibold' : 'bg-transparent text-muted-foreground border-border hover:text-foreground'
                ),
                children: label
              })
            )
          }),
          jsxs('button', {
            type: 'button',
            onClick: loadArchives,
            disabled: loading,
            className: 'rounded border border-border bg-background px-2 py-0.5 text-[11px] text-foreground cursor-pointer',
            children: loading ? '刷新中…' : '⟳ 刷新列表'
          })
        ]
      }),

      spansPreview.length > 0
        ? jsxs('div', {
            className: 'rounded-md border border-border bg-background/40 p-2 flex flex-col gap-1',
            children: [
              jsx('div', { className: 'text-[11px] font-medium text-muted-foreground', children: `当前活跃折叠卡片（${spansPreview.length}）` }),
              jsxs('div', {
                className: 'flex flex-col gap-1 max-h-32 overflow-y-auto',
                children: spansPreview.slice(0, 12).map((sp, idx) => {
                  const t = targetForSpan(sp)
                  return jsxs('button', {
                    key: t || idx,
                    type: 'button',
                    onClick: () => readTarget(t, 1, ''),
                    className: 'flex items-center justify-between gap-2 text-left rounded px-1.5 py-1 hover:bg-muted/40 bg-transparent border-0 cursor-pointer text-foreground',
                    children: [
                      jsxs('div', {
                        className: 'min-w-0 flex-1',
                        children: [
                          jsx('div', { className: 'font-mono text-[10px] truncate', children: t }),
                          jsx('div', { className: 'text-[10px] text-muted-foreground truncate', children: sp.first_line || '(无摘要)' })
                        ]
                      }),
                      jsx('span', { className: 'shrink-0 text-[10px] text-emerald-500 tabular-nums', children: `省${fmtCompact(sp.saved)}` })
                    ]
                  })
                })
              })
            ]
          })
        : null,

      error
        ? jsxs('div', {
            className: 'rounded-md border border-destructive/40 bg-destructive/10 p-2 text-[11px] text-foreground',
            children: [
              jsx('div', { children: `拉取归档列表失败：${error}` }),
              jsx('button', {
                type: 'button',
                onClick: loadArchives,
                className: 'mt-1 underline text-[11px] bg-transparent border-0 p-0 cursor-pointer text-foreground',
                children: '重试'
              })
            ]
          })
        : null,

      !loading && !error && filtered.length === 0
        ? jsxs('div', {
            className: 'rounded-md border border-border bg-background/40 p-3 text-[11px] text-muted-foreground text-center leading-relaxed',
            children: [
              jsx('div', { children: '暂无归档条目。' }),
              jsx('div', { children: '当 L2 小切、L3 折叠或 L4 官方压缩产生归档后，会在这里按时间倒序列出。' })
            ]
          })
        : null,

      jsxs('div', {
        className: 'flex flex-col gap-1.5 max-h-64 overflow-y-auto pr-0.5',
        style: wide ? { maxHeight: 360 } : undefined,
        children: filtered.map((it, idx) => {
          const t = it.target || `${it.prefix || 'cut'}:${it.id}`
          const active = selectedTarget === t
          const bytes = it.bytes || it.size_bytes || it.size
          const tEst = it.tokens_est || it.tokens
          const ts = it.created_at || it.createdAt || it.mtime
          return jsxs('button', {
            key: `${t}-${idx}`,
            type: 'button',
            onClick: () => readTarget(t, 1, ''),
            className: cn(
              'w-full text-left rounded-md border px-2 py-1.5 transition-colors cursor-pointer',
              active ? 'border-foreground/50 bg-muted/50' : 'border-border bg-background/50 hover:bg-muted/30'
            ),
            children: [
              jsxs('div', {
                className: 'flex items-center justify-between gap-2',
                children: [
                  jsxs('div', {
                    className: 'flex items-center gap-1.5 min-w-0',
                    children: [
                      jsx(Badge, { variant: prefixBadgeVariant(it.prefix || it.kind), children: prefixLabel(it.prefix || it.kind) }),
                      jsx('code', { className: 'text-[11px] text-foreground truncate', title: t, children: t })
                    ]
                  }),
                  jsx('span', { className: 'shrink-0 text-[10px] text-muted-foreground tabular-nums', children: fmtDateTime(ts) })
                ]
              }),
              jsxs('div', {
                className: 'mt-1 text-[11px] text-muted-foreground truncate',
                title: it.first_line || it.summary || it.preview || '',
                children: it.first_line || it.summary || it.preview || '（点击读取原文）'
              }),
              jsxs('div', {
                className: 'mt-0.5 flex items-center gap-3 text-[10px] text-muted-foreground',
                children: [
                  jsx('span', { children: `大小 ${fmtBytes(bytes)}` }),
                  tEst ? jsx('span', { children: `≈${fmtCompact(tEst)} tok` }) : null
                ]
              })
            ]
          })
        })
      }),

      selectedTarget
        ? jsxs('div', {
            className: 'rounded-lg border border-border bg-background/80 flex flex-col overflow-hidden',
            children: [
              jsxs('div', {
                className: 'flex items-center justify-between gap-2 border-b border-border px-2.5 py-1.5 bg-muted/20',
                children: [
                  jsxs('div', {
                    className: 'min-w-0 flex-1',
                    children: [
                      jsx('div', { className: 'font-mono text-[11px] font-semibold text-foreground truncate', title: selectedTarget, children: selectedTarget }),
                      jsx('div', {
                        className: 'text-[10px] text-muted-foreground',
                        children: readState.loading
                          ? '读取中…'
                          : r
                            ? `共 ${totalLines || '?'} 行 · 当前第 ${curOffset} 行起 (${readLines.length} 行)`
                            : '尚未加载'
                      })
                    ]
                  }),
                  jsx('button', {
                    type: 'button',
                    onClick: () => {
                      setSelectedTarget('')
                      setReadState({ loading: false, error: '', data: null, offset: 1, limit: 120 })
                    },
                    className: 'text-xs text-muted-foreground hover:text-foreground bg-transparent border-0 cursor-pointer px-1',
                    title: '关闭原文',
                    children: '✕'
                  })
                ]
              }),

              // 搜索与分页工具栏
              jsxs('div', {
                className: 'flex items-center gap-1.5 px-2 py-1.5 border-b border-border/60',
                children: [
                  jsx(Input, {
                    value: query,
                    placeholder: '字面过滤关键字…',
                    style: { height: 24, minHeight: 24, fontSize: 11, flex: 1 },
                    onChange: e => setQuery(e && e.target ? e.target.value : ''),
                    onKeyDown: e => {
                      if (e && e.key === 'Enter') readTarget(selectedTarget, 1, query)
                    }
                  }),
                  jsx(Btn, {
                    variant: 'outline',
                    size: 'sm',
                    style: { minHeight: 24, fontSize: 11 },
                    disabled: readState.loading,
                    onClick: () => readTarget(selectedTarget, 1, query),
                    children: '过滤'
                  }),
                  query
                    ? jsx(Btn, {
                        variant: 'ghost',
                        size: 'sm',
                        style: { minHeight: 24, fontSize: 11 },
                        onClick: () => {
                          setQuery('')
                          readTarget(selectedTarget, 1, '')
                        },
                        children: '清除'
                      })
                    : null
                ]
              }),

              readState.error
                ? jsxs('div', {
                    className: 'p-2.5 text-[11px] text-foreground',
                    children: [
                      jsx('div', { style: { color: '#ef4444' }, children: `读取失败：${readState.error}` }),
                      jsx('div', { className: 'mt-1 text-muted-foreground text-[10px]', children: '若提示 404，可能对应归档已被清理或 target 拼写有误。' })
                    ]
                  })
                : jsxs('pre', {
                    className: 'm-0 overflow-auto bg-transparent text-foreground',
                    style: {
                      maxHeight: wide ? 340 : 230,
                      padding: '6px 8px',
                      fontSize: 11,
                      lineHeight: 1.45,
                      fontFamily: 'var(--font-mono, ui-monospace, SFMono-Regular, Menlo, Consolas, monospace)',
                      whiteSpace: 'pre-wrap',
                      wordBreak: 'break-word'
                    },
                    children: readLines.length
                      ? readLines.map(ln => {
                          const lnNo = typeof ln.line === 'number' ? ln.line : ln.line
                          const txt = typeof ln.text === 'string' ? ln.text : String(ln.text === undefined ? '' : ln.text)
                          return jsxs('div', {
                            style: { display: 'flex', gap: 8, alignItems: 'flex-start' },
                            children: [
                              jsx('span', {
                                style: {
                                  flexShrink: 0,
                                  minWidth: 32,
                                  textAlign: 'right',
                                  userSelect: 'none',
                                  color: 'var(--dt-muted-foreground, #94a3b8)',
                                  opacity: 0.7,
                                  fontVariantNumeric: 'tabular-nums'
                                },
                                children: lnNo
                              }),
                              jsx('span', { style: { flex: 1, minWidth: 0 }, children: txt || ' ' })
                            ]
                          }, String(lnNo))
                        })
                      : jsx('span', { className: 'text-muted-foreground', children: readState.loading ? '加载原文中…' : '（该片段为空）' })
                  }),

              jsxs('div', {
                className: 'flex items-center justify-between gap-2 border-t border-border px-2 py-1.5 bg-muted/10',
                children: [
                  jsx('button', {
                    type: 'button',
                    disabled: readState.loading || curOffset <= 1,
                    onClick: () => readTarget(selectedTarget, Math.max(1, curOffset - readState.limit), query, readState.limit),
                    className: 'rounded border border-border px-2 py-0.5 text-[11px] bg-background text-foreground cursor-pointer disabled:opacity-40',
                    children: '← 上一页'
                  }),
                  jsx('button', {
                    type: 'button',
                    onClick: () => {
                      try {
                        const plain = readLines.map(l => l.text || '').join('\n')
                        if (navigator && navigator.clipboard) {
                          navigator.clipboard.writeText(plain)
                          store.setNotice('success', '当前片段已复制到剪贴板')
                        }
                      } catch (_) { /* ignore */ }
                    },
                    className: 'rounded border border-border px-2 py-0.5 text-[11px] bg-background text-muted-foreground cursor-pointer',
                    children: '复制片段'
                  }),
                  jsx('button', {
                    type: 'button',
                    disabled: readState.loading || !nextOffset,
                    onClick: () => readTarget(selectedTarget, nextOffset || curOffset + readState.limit, query, readState.limit),
                    className: 'rounded border border-border px-2 py-0.5 text-[11px] bg-background text-foreground cursor-pointer disabled:opacity-40',
                    children: '下一页 →'
                  })
                ]
              })
            ]
          })
        : null
    ]
  })
}

/* -------------------------------------------------------------------------- */
/* 面板主体（浮层卡片 / panes / workspace / Settings 共用）                      */
/* -------------------------------------------------------------------------- */

function MountWarningBanner({ store, dataState, s }) {
  const [enabling, setEnabling] = useState(false)
  const [localMsg, setLocalMsg] = useState('')

  const handleOneClickEnable = async () => {
    setEnabling(true)
    setLocalMsg('')
    try {
      const res = await apiFetch(store.ctx, '/config', {
        method: 'POST',
        body: { settings: {}, enable_in_plugins: true }
      })
      if (res && res.ok !== false) {
        setLocalMsg('已写入 config.yaml 的 plugins.enabled（含 live_compact）！请重启 Hermes 使后端路由挂载生效。')
      } else {
        setLocalMsg(`写入失败：${(res && (res.error || res.detail)) || '请手动编辑 config.yaml'}`)
      }
    } catch (err) {
      setLocalMsg('后端未挂载时无法通过 API 写入：请手动在 config.yaml 的 plugins.enabled 加入 live_compact 后重启 Hermes。')
    } finally {
      setEnabling(false)
    }
  }

  if (!dataState.notMounted && !dataState.error) return null

  return jsxs('div', {
    className: 'mx-3 mt-2 rounded-md border p-2 text-[11px] leading-relaxed',
    style: {
      borderColor: dataState.notMounted ? 'rgba(239,68,68,0.4)' : 'rgba(245,158,11,0.45)',
      background: dataState.notMounted ? 'rgba(239,68,68,0.08)' : 'rgba(245,158,11,0.1)',
      color: 'var(--dt-foreground, inherit)'
    },
    children: [
      dataState.notMounted
        ? jsx('div', {
            className: 'font-medium',
            children: '后端 API 未挂载：请在 config.yaml 的 plugins.enabled 中加入 live_compact 并重启 Hermes（详见 README）'
          })
        : jsx('div', {
            className: 'font-medium',
            children: `暂时无法连接 Live Compact 后端：${dataState.error}`
          }),
      dataState.notMounted && !s.enabledInPlugins
        ? jsxs('div', {
            className: 'mt-1.5 flex items-center gap-2 flex-wrap',
            children: [
              jsx('button', {
                type: 'button',
                disabled: enabling,
                onClick: handleOneClickEnable,
                className: 'rounded border border-border bg-background px-2 py-0.5 text-[11px] font-medium cursor-pointer text-foreground',
                children: enabling ? '写入中…' : '尝试一键写入 plugins.enabled'
              }),
              jsx('button', {
                type: 'button',
                onClick: () => store.refresh(true),
                className: 'rounded border border-border bg-background px-2 py-0.5 text-[11px] cursor-pointer text-foreground',
                children: '重新检测'
              })
            ]
          })
        : jsx('button', {
            type: 'button',
            onClick: () => store.refresh(true),
            className: 'mt-1.5 rounded border border-border bg-background px-2 py-0.5 text-[11px] cursor-pointer text-foreground',
            children: '立即重试'
          }),
      localMsg ? jsx('div', { className: 'mt-1.5 text-[11px] text-muted-foreground', children: localMsg }) : null
    ]
  })
}

function NoticeBanner({ store }) {
  const notice = useValue(store.noticeAtom)
  if (!notice || !notice.text) return null
  const borderColor = notice.kind === 'error' ? 'rgba(239,68,68,0.5)' : notice.kind === 'success' ? 'rgba(34,197,94,0.5)' : 'rgba(99,102,241,0.45)'
  const bg = notice.kind === 'error' ? 'rgba(239,68,68,0.1)' : notice.kind === 'success' ? 'rgba(34,197,94,0.1)' : 'rgba(99,102,241,0.1)'
  return jsxs('div', {
    className: 'mx-3 mt-2 flex items-start justify-between gap-2 rounded-md p-2 text-[11px] text-foreground leading-snug',
    style: { border: `1px solid ${borderColor}`, background: bg },
    children: [
      jsx('span', { style: { flex: 1 }, children: notice.text }),
      jsx('button', {
        type: 'button',
        onClick: () => store.clearNotice(),
        className: 'bg-transparent border-0 p-0 text-muted-foreground cursor-pointer text-xs leading-none',
        children: '✕'
      })
    ]
  })
}

function PanelBody({ store, mode }) {
  // mode: 'floating' | 'pane' | 'settings'
  const open = useValue(store.openAtom)
  const tab = useValue(store.tabAtom)
  const dataState = useValue(store.dataAtom)
  const pendingTarget = useValue(store.pendingTargetAtom)
  const s = normalizeStatus(dataState)
  const isFloating = mode === 'floating'
  const wide = mode !== 'floating'

  if (isFloating && !open) return null

  const tabs = [
    { id: 'overview', label: '概览' },
    { id: 'params', label: '参数设置' },
    { id: 'archives', label: '归档记录' }
  ]

  const handleOpenWorkspace = () => {
    try {
      if (host && typeof host.openWorkspace === 'function') {
        host.openWorkspace(`live_compact-panel-${Date.now()}`, {
          title: 'Live Compact',
          render: () => jsx(PanelErrorBoundary, { children: jsx(PanelBody, { store, mode: 'pane' }) }),
          dock: 'right',
          surface: 'tool-panel',
          minWidth: 380
        })
        store.setOpen(false)
      } else {
        store.setNotice('info', '当前版本不支持 openWorkspace，可在设置 ▸ 插件 ▸ Live Compact 中打开完整配置。')
      }
    } catch (err) {
      store.setNotice('info', `侧栏打开不可用：${errMessage(err)}`)
    }
  }

  const header = jsxs('div', {
    className: 'flex items-center justify-between gap-2 px-3 py-2 border-b border-border bg-card',
    children: [
      jsxs('div', {
        className: 'flex items-center gap-2 min-w-0',
        children: [
          jsx('span', { className: 'text-sm font-semibold text-foreground', children: '⚡ Live Compact' }),
          isFloating
            ? s.tone === 'frozen'
              ? jsx(Badge, { variant: 'warn', children: '冻结' })
              : s.tone === 'not_mounted'
                ? jsx(Badge, { variant: 'destructive', children: '未挂载' })
                : s.tone === 'disabled'
                  ? jsx(Badge, { variant: 'muted', children: '已禁用' })
                  : s.tone === 'active'
                    ? jsx(Badge, { variant: 'success', children: '运行中' })
                    : jsx(Badge, { variant: 'outline', children: '待上报' })
            : null
        ]
      }),
      jsxs('div', {
        className: 'flex items-center gap-1',
        children: [
          isFloating && host && typeof host.openWorkspace === 'function'
            ? jsx('button', {
                type: 'button',
                title: '在工作区侧栏中打开',
                onClick: handleOpenWorkspace,
                className: 'rounded px-1.5 py-0.5 text-[11px] text-muted-foreground hover:text-foreground hover:bg-muted/40 bg-transparent border-0 cursor-pointer',
                children: '↗'
              })
            : null,
          jsx('button', {
            type: 'button',
            title: '立即刷新状态',
            onClick: () => store.refresh(true),
            className: 'rounded px-1.5 py-0.5 text-xs text-muted-foreground hover:text-foreground hover:bg-muted/40 bg-transparent border-0 cursor-pointer',
            children: dataState.loading ? '…' : '⟳'
          }),
          isFloating
            ? jsx('button', {
                type: 'button',
                title: '关闭面板',
                onClick: () => store.setOpen(false),
                className: 'rounded px-1.5 py-0.5 text-xs text-muted-foreground hover:text-foreground hover:bg-muted/40 bg-transparent border-0 cursor-pointer',
                children: '✕'
              })
            : null
        ]
      })
    ]
  })

  const tabBar = jsxs('div', {
    className: 'grid grid-cols-3 gap-1 px-3 pt-2 pb-1.5 bg-card border-b border-border/60',
    children: tabs.map(t =>
      jsx('button', {
        key: t.id,
        type: 'button',
        onClick: () => store.setTab(t.id),
        className: cn(
          'rounded-md py-1 text-xs transition-colors cursor-pointer border',
          tab === t.id
            ? 'bg-foreground text-background border-transparent font-semibold'
            : 'bg-transparent text-muted-foreground border-transparent hover:text-foreground hover:bg-muted/30'
        ),
        children: t.label
      })
    )
  })

  const content = jsxs('div', {
    className: cn('flex-1 overflow-y-auto p-3', isFloating ? 'min-h-0' : ''),
    style: isFloating ? { maxHeight: 'min(580px, calc(100vh - 165px))' } : undefined,
    children: [
      tab === 'overview'
        ? jsx(OverviewContent, { store, wide })
        : tab === 'params'
          ? jsx(ParamsContent, { store, wide })
          : jsx(ArchivesContent, { store, wide, externalTarget: pendingTarget })
    ]
  })

  const footer = isFloating
    ? jsxs('div', {
        className: 'flex items-center justify-between gap-2 px-3 py-1.5 border-t border-border text-[10px] text-muted-foreground bg-card',
        children: [
          jsx('span', { className: 'truncate', title: s.sid || '', children: s.sid ? `会话 ${shortId(s.sid, 12, 4)}` : '未绑定会话' }),
          jsx('span', { children: dataState.updatedAt ? `更新于 ${fmtClock(dataState.updatedAt / 1000)}` : '—' })
        ]
      })
    : null

  return jsxs(PanelErrorBoundary, {
    children: [
      header,
      dataState.notMounted || dataState.error ? jsx(MountWarningBanner, { store, dataState, s }) : null,
      jsx(NoticeBanner, { store }),
      tabBar,
      content,
      footer
    ]
  })
}

function FloatingOverlay({ store }) {
  const open = useValue(store.openAtom)
  if (!open) return null

  return jsx(BodyFixedMount, {
    children: jsx('div', {
      className: 'rounded-xl border border-border bg-card text-foreground shadow-2xl flex flex-col overflow-hidden',
      style: {
        position: 'fixed',
        bottom: '40px',
        right: '16px',
        width: '380px',
        maxWidth: 'calc(100vw - 24px)',
        zIndex: 9999,
        maxHeight: 'calc(100vh - 64px)',
        boxShadow: '0 12px 36px rgba(0,0,0,0.28), 0 2px 8px rgba(0,0,0,0.16)'
      },
      onClick: e => {
        // 阻止点击冒泡触发状态栏的其它全局监听
        if (e && e.stopPropagation) e.stopPropagation()
      },
      children: jsx(PanelBody, { store, mode: 'floating' })
    })
  })
}

function StatusBarContribution({ store }) {
  return jsxs(Fragment, {
    children: [
      jsx(StatusChip, { store }),
      jsx(FloatingOverlay, { store })
    ]
  })
}

/* -------------------------------------------------------------------------- */
/* Settings ▸ Plugins 页面组件                                                 */
/* -------------------------------------------------------------------------- */

function SettingsOverviewSwitch({ store }) {
  const visible = useValue(store.chipVisibleAtom)
  const dataState = useValue(store.dataAtom)

  return jsxs('div', {
    className: 'flex flex-col gap-4',
    children: [
      jsx(ToggleRow, {
        label: '在底部状态栏显示 Live Compact 胶囊',
        description: '显示实时上下文占用率与节省 tokens；点击胶囊弹出实时详情面板。',
        checked: !!visible,
        onChange: on => store.setChipVisible(on)
      }),

      dataState.notMounted || dataState.error ? jsx(MountWarningBanner, { store, dataState, s: normalizeStatus(dataState) }) : null,
      jsx(NoticeBanner, { store }),

      jsx(OverviewContent, { store, wide: true }),

      jsx('div', { className: 'border-t border-border pt-3' }),
      jsx('div', { className: 'text-xs font-semibold text-foreground', children: '常用开关（直接作用于当前会话，立即热生效）' }),
      jsxs('div', {
        className: 'grid grid-cols-1 md:grid-cols-2 gap-2 mt-1',
        children: [
          jsx(ToggleField, {
            fieldKey: 'enabled',
            label: '引擎启用（当前会话）',
            hint: '关闭后请求不再做 Live Compact 投影，相当于热禁用',
            checked: normalizeStatus(dataState).enabled,
            disabled: dataState.notMounted,
            onChange: on => store.control(on ? 'enable' : 'disable')
          }),
          jsx(ToggleField, {
            fieldKey: 'ingress_offload',
            label: 'L1 入站归档总开关（持久配置见参数设置）',
            hint: '切换并点下方按钮写入热覆盖，立即生效',
            checked: normalizeStatus(dataState).effectiveConfig.ingress_offload !== false,
            disabled: dataState.notMounted,
            onChange: on => store.saveSessionConfig({ ingress_offload: on })
          }),
          jsx(ToggleField, {
            fieldKey: 'local_cut',
            label: 'L2 本地小切开关（热生效）',
            hint: '立即写入当前会话热覆盖',
            checked: normalizeStatus(dataState).effectiveConfig.local_cut !== false,
            disabled: dataState.notMounted,
            onChange: on => store.saveSessionConfig({ local_cut: on })
          }),
          jsx(ToggleField, {
            fieldKey: 'stage_fold',
            label: 'L3 阶段折叠开关（热生效）',
            hint: '立即写入当前会话热覆盖',
            checked: normalizeStatus(dataState).effectiveConfig.stage_fold !== false,
            disabled: dataState.notMounted,
            onChange: on => store.saveSessionConfig({ stage_fold: on })
          })
        ]
      })
    ]
  })
}

function SettingsThresholds({ store }) {
  const dataState = useValue(store.dataAtom)
  return jsxs('div', {
    className: 'flex flex-col gap-3',
    children: [
      dataState.notMounted || dataState.error ? jsx(MountWarningBanner, { store, dataState, s: normalizeStatus(dataState) }) : null,
      jsx(NoticeBanner, { store }),
      jsx(ParamsContent, { store, wide: true })
    ]
  })
}

function SettingsAbout({ store }) {
  const dataState = useValue(store.dataAtom)
  const s = normalizeStatus(dataState)
  return jsxs('div', {
    className: 'flex flex-col gap-3 text-xs text-foreground max-w-3xl',
    children: [
      jsxs('div', {
        className: 'rounded-lg border border-border p-3 flex flex-col gap-1.5',
        children: [
          jsx('div', { className: 'font-semibold text-sm', children: 'Live Compact · 四层上下文压缩引擎' }),
          jsx('div', {
            className: 'text-muted-foreground leading-relaxed',
            children: '面向长任务的上下文压缩引擎：在不牺牲关键信息可回溯性的前提下，通过分层归档与折叠降低上下文占用、保护模型 KV 前缀缓存。'
          })
        ]
      }),
      jsxs('div', {
        className: 'grid grid-cols-1 md:grid-cols-2 gap-2',
        children: [
          jsxs('div', {
            className: 'rounded-md border border-border p-2.5',
            children: [
              jsx('div', { className: 'font-semibold', children: 'L1 · 入站归档 (ingress_offload)' }),
              jsx('div', { className: 'text-muted-foreground mt-1 text-[11px] leading-relaxed', children: '超大工具输出在进入上下文时即归档到磁盘 raw 文件，仅保留预览；需要细节时通过回读接口按需读取。' })
            ]
          }),
          jsxs('div', {
            className: 'rounded-md border border-border p-2.5',
            children: [
              jsx('div', { className: 'font-semibold', children: 'L2 · 本地小切 (local_cut)' }),
              jsx('div', { className: 'text-muted-foreground mt-1 text-[11px] leading-relaxed', children: '用确定性规则对旧轮次中的冗长工具片段做小切替换（cut: 归档），保留近几轮完整对话不动。' })
            ]
          }),
          jsxs('div', {
            className: 'rounded-md border border-border p-2.5',
            children: [
              jsx('div', { className: 'font-semibold', children: 'L3 · 阶段折叠 (stage_fold)' }),
              jsx('div', { className: 'text-muted-foreground mt-1 text-[11px] leading-relaxed', children: '把已经完结的工作阶段折叠为精简卡片（fold: 归档），通过 notice 邀请模型在需要时自行回读原文。' })
            ]
          }),
          jsxs('div', {
            className: 'rounded-md border border-border p-2.5',
            children: [
              jsx('div', { className: 'font-semibold', children: 'L4 · 官方压缩兜底' }),
              jsx('div', { className: 'text-muted-foreground mt-1 text-[11px] leading-relaxed', children: '接近阈值时由 Hermes 官方 stock compressor 执行压缩（也可随时在聊天框发送 /compact），自动备份。' })
            ]
          })
        ]
      }),
      jsxs('div', {
        className: 'rounded-lg border border-border p-3 flex flex-col gap-1 text-[11px] leading-relaxed text-muted-foreground',
        children: [
          jsx('div', { className: 'text-xs font-semibold text-foreground', children: '安装与后端挂载说明' }),
          jsx('div', { children: '· 引擎后端：~/.hermes/plugins/live_compact/（agent 插件）+ 同目录 dashboard/manifest.json 与 dashboard/plugin_api.py（REST 路由）。' }),
          jsx('div', { children: '· 桌面面板：~/.hermes/plugins/live_compact/desktop/plugin.js（宿主自动 materialize 到 ~/.hermes/desktop-plugins/live_compact/），或直接放到 ~/.hermes/desktop-plugins/live-compact-panel/plugin.js。' }),
          jsx('div', { children: '· 后端 API 路径：/api/plugins/live_compact/（status / control / config / config/session / archives / read）。' }),
          jsx('div', { children: '· 后端需挂载：在 config.yaml 的 plugins.enabled 列表中加入 live_compact，并重启 Hermes。面板脚本本身无论放在哪个目录都不影响 API 路径。' }),
          jsxs('div', {
            className: 'pt-1 text-foreground',
            children: [
              `当前后端状态：${s.tone === 'not_mounted' ? '未挂载' : dataState.loaded ? '已连接' : '检测中'}`,
              ` · plugins.enabled：${dataState.raw && dataState.raw.enabled_in_plugins !== undefined ? String(!!dataState.raw.enabled_in_plugins) : '—'}`
            ]
          })
        ]
      })
    ]
  })
}

/* -------------------------------------------------------------------------- */
/* 插件入口                                                                     */
/* -------------------------------------------------------------------------- */

export default {
  id: 'live_compact',
  name: 'Live Compact',
  description: '四层上下文压缩引擎面板（L1/L2/L3/L4 实时统计与参数配置）',
  defaultEnabled: true,

  register(ctx) {
    try {
      const store = getStore(ctx)

      // 1) 底部状态栏胶囊 + 右下角浮层详情卡片
      try {
        ctx.register({
          id: 'chip',
          area: 'statusBar.right',
          order: 105,
          title: 'Live Compact',
          render: () => jsx(StatusBarContribution, { store })
        })
      } catch (e) {
        notifyHost('error', `Live Compact 状态栏胶囊注册失败：${errMessage(e)}`)
      }

      // 2) 兼容 panes 区域：用户在面板/Panes 列表中也能打开完整视图
      try {
        ctx.register({
          id: 'panel',
          area: 'panes',
          order: 105,
          title: 'Live Compact',
          render: () =>
            jsx('div', {
              className: 'h-full w-full flex flex-col overflow-hidden bg-background text-foreground',
              children: jsx(PanelBody, { store, mode: 'pane' })
            })
        })
      } catch (_) {
        // 某些版本 panes 区域常量或渲染方式不同：忽略，浮层与 Settings 页面仍完整可用
      }

      // 3) Settings ▸ Plugins ▸ Live Compact（含三个子页）
      if (ctx && typeof ctx.registerSettingsPage === 'function') {
        try {
          ctx.registerSettingsPage({
            id: 'settings',
            title: 'Live Compact',
            icon: 'zap',
            render: () => jsx(SettingsOverviewSwitch, { store }),
            children: [
              {
                id: 'overview',
                title: '概览与开关',
                render: () => jsx(SettingsOverviewSwitch, { store })
              },
              {
                id: 'thresholds',
                title: '阈值参数',
                render: () => jsx(SettingsThresholds, { store })
              },
              {
                id: 'about',
                title: '关于',
                render: () => jsx(SettingsAbout, { store })
              }
            ]
          })
        } catch (e) {
          notifyHost('error', `Live Compact 设置页注册失败：${errMessage(e)}`)
        }
      }
    } catch (fatal) {
      try {
        notifyHost('error', `Live Compact 插件初始化异常：${errMessage(fatal)}`)
      } catch (_) { /* ignore */ }
    }
  }
}
