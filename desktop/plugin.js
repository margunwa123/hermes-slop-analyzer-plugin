/**
 * Slop Analyzer — read-only Desktop page for inspecting past cron runs.
 *
 *   Top bar   a searchable "Select a run" picker (newest first) and breadcrumbs for the open chat.
 *   Middle    the selected chat's transcript: messages, collapsed tool calls, final response, and
 *             "Open subagent" controls on delegate_task calls (child and grandchild chats).
 *   Right     a metrics sidebar for the selected chat only.
 *
 * Everything shown comes from this plugin's own backend (dashboard/plugin_api.py), which opens the
 * authorised profile's state.db read-only. Nothing here writes, runs a tool, or calls a model.
 * Tool arguments and results are rendered as text nodes only — never as markup, never executed.
 *
 * Disk-plugin rules: plain ESM, no JSX, imports only @hermes/plugin-sdk / react / react/jsx-runtime,
 * colours only from --ui-* theme variables.
 */
import * as sdk from '@hermes/plugin-sdk'
import { jsx, jsxs, Fragment } from 'react/jsx-runtime'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'

const ID = 'slop-analyzer'
const ROUTE = '/slop-analyzer'
const NOT_RECORDED = 'Not recorded'

let rest = null // set in register(); ctx.rest is scoped to /api/plugins/slop-analyzer

// ---------------------------------------------------------------------------------------------
// Pure helpers (also exercised by tests/frontend.test.mjs)
// ---------------------------------------------------------------------------------------------

const pad = n => String(n).padStart(2, '0')
const MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December']

export function fmtDate(ts) {
  if (typeof ts !== 'number') return NOT_RECORDED
  const d = new Date(ts * 1000)
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
}
export function fmtTime(ts) {
  if (typeof ts !== 'number') return NOT_RECORDED
  const d = new Date(ts * 1000)
  return `${pad(d.getHours())}:${pad(d.getMinutes())}`
}
export function fmtDateTime(ts) {
  if (typeof ts !== 'number') return NOT_RECORDED
  const d = new Date(ts * 1000)
  return `${fmtDate(ts)} ${fmtTime(ts)}:${pad(d.getSeconds())}`
}
export function fmtDuration(sec) {
  if (typeof sec !== 'number') return NOT_RECORDED
  const s = Math.round(sec)
  if (s < 60) return `${s}s`
  const m = Math.floor(s / 60)
  if (m < 60) return `${m}m ${pad(s % 60)}s`
  return `${Math.floor(m / 60)}h ${pad(m % 60)}m ${pad(s % 60)}s`
}
export function fmtCount(v) {
  return typeof v === 'number' ? v.toLocaleString('en-US') : NOT_RECORDED
}

/** Everything a run can be found by: job name, ids, and several spellings of its date and time. */
export function runHaystack(run) {
  const ts = run.started_at
  const parts = [run.job_name, run.id, run.short_id, run.title || '']
  if (typeof ts === 'number') {
    const d = new Date(ts * 1000)
    const mon = MONTHS[d.getMonth()]
    parts.push(
      fmtDate(ts), fmtTime(ts), `${fmtDate(ts)} ${fmtTime(ts)}`,
      mon, mon.slice(0, 3), `${mon.slice(0, 3)} ${pad(d.getDate())}`, `${mon.slice(0, 3)} ${d.getDate()}`,
      `${d.getDate()} ${mon.slice(0, 3)}`, `${pad(d.getDate())}/${pad(d.getMonth() + 1)}`, `${pad(d.getMonth() + 1)}/${pad(d.getDate())}`
    )
  }
  return parts.join(' \n ').toLowerCase()
}
export function filterRuns(runs, query) {
  const tokens = query.toLowerCase().split(/\s+/).filter(Boolean)
  if (!tokens.length) return runs
  return runs.filter(r => {
    const hay = runHaystack(r)
    return tokens.every(t => hay.includes(t))
  })
}

function prettyJson(text) {
  if (typeof text !== 'string') return text
  const t = text.trim()
  if (!(t.startsWith('{') || t.startsWith('['))) return text
  try {
    return JSON.stringify(JSON.parse(t), null, 2)
  } catch {
    return text
  }
}

const STATUS_LABEL = { success: 'Success', failure: 'Failed', unknown: 'Unknown' }

// ---------------------------------------------------------------------------------------------
// Styles (scoped, theme variables only)
// ---------------------------------------------------------------------------------------------

const CSS = `
.sa-root{display:flex;flex-direction:column;height:100%;min-height:0;color:var(--ui-text-primary);font-size:.8125rem;line-height:1.45}
.sa-root *{box-sizing:border-box}
.sa-bar{display:flex;align-items:center;gap:.75rem;flex-wrap:wrap;padding:.5rem .875rem;border-bottom:1px solid var(--ui-stroke-tertiary)}
.sa-crumbs{display:flex;align-items:center;flex-wrap:wrap;gap:.125rem .375rem;padding:.375rem .875rem;border-bottom:1px solid var(--ui-stroke-tertiary);min-height:2rem;color:var(--ui-text-secondary)}
.sa-crumb{background:none;border:0;padding:.125rem .25rem;border-radius:.25rem;color:var(--ui-accent);cursor:pointer;font:inherit}
.sa-crumb:hover{background:var(--ui-bg-quinary)}
.sa-crumb-cur{color:var(--ui-text-primary);font-weight:600;padding:.125rem .25rem}
.sa-sep{color:var(--ui-text-quaternary)}
.sa-crumb-item{display:inline-flex;align-items:center;gap:.125rem}
.sa-copy{display:inline-flex;align-items:center;justify-content:center;width:1.25rem;height:1.25rem;padding:0;border:0;border-radius:.25rem;background:none;color:var(--ui-text-tertiary);cursor:pointer}
.sa-copy:hover,.sa-copy:focus-visible{background:var(--ui-bg-quinary);color:var(--ui-text-primary)}
.sa-copy[data-done=true]{color:var(--ui-accent)}
.sa-copy svg{width:.8125rem;height:.8125rem;fill:none;stroke:currentColor;stroke-width:1.6;stroke-linecap:round;stroke-linejoin:round}
.sa-body{flex:1;min-height:0;display:flex;gap:0}
.sa-main{flex:1;min-width:0;overflow:auto;padding:.875rem}
.sa-side{width:19rem;flex:none;overflow:auto;border-left:1px solid var(--ui-stroke-tertiary);padding:.875rem;background:var(--ui-bg-sidebar)}
@media (max-width:900px){.sa-body{flex-direction:column;overflow:auto}.sa-main{overflow:visible;flex:none}.sa-side{width:auto;border-left:0;border-top:1px solid var(--ui-stroke-tertiary);overflow:visible;flex:none}}
.sa-pick{position:relative}
.sa-pick-btn{display:inline-flex;align-items:center;gap:.5rem;min-width:18rem;max-width:34rem;padding:.3125rem .625rem;border:1px solid var(--ui-stroke-secondary);border-radius:.375rem;background:var(--ui-bg-quinary);color:var(--ui-text-primary);cursor:pointer;font:inherit;text-align:left}
.sa-pick-btn:hover{border-color:var(--ui-accent)}
.sa-pick-btn span.grow{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.sa-pop{position:fixed;z-index:1000;width:min(34rem,calc(100vw - 1.5rem));max-height:min(32rem,70vh);display:flex;flex-direction:column;border:1px solid var(--ui-stroke-secondary);border-radius:.5rem;background:var(--ui-bg-card);box-shadow:0 .5rem 1.5rem color-mix(in srgb,var(--ui-base) 25%,transparent)}
.sa-pop-search{padding:.5rem .625rem;border-bottom:1px solid var(--ui-stroke-tertiary)}
.sa-pop-search input{width:100%;background:transparent;border:0;outline:0;color:var(--ui-text-primary);font:inherit}
.sa-pop-list{overflow:auto;padding:.25rem}
.sa-run{display:flex;gap:.625rem;align-items:baseline;width:100%;padding:.375rem .5rem;border:0;border-radius:.375rem;background:none;color:inherit;cursor:pointer;font:inherit;text-align:left}
.sa-run:hover,.sa-run[data-active=true]{background:var(--ui-bg-quinary)}
.sa-run[aria-selected=true]{box-shadow:inset 2px 0 0 var(--ui-accent)}
.sa-run-name{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-weight:600}
.sa-run-when{color:var(--ui-text-secondary);font-variant-numeric:tabular-nums;white-space:nowrap}
.sa-mono{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:.75rem;color:var(--ui-text-tertiary)}
.sa-muted{color:var(--ui-text-tertiary)}
.sa-empty{padding:2.5rem 1rem;text-align:center;color:var(--ui-text-tertiary)}
.sa-err{margin:.875rem;padding:.625rem .75rem;border:1px solid var(--ui-red);border-radius:.375rem;color:var(--ui-red);white-space:pre-wrap}
.sa-msg{margin:0 0 .75rem;max-width:62rem}
.sa-role{font-size:.6875rem;text-transform:uppercase;letter-spacing:.04em;color:var(--ui-text-tertiary);margin-bottom:.1875rem;display:flex;gap:.5rem;align-items:baseline}
.sa-text{white-space:pre-wrap;overflow-wrap:anywhere}
.sa-user .sa-text{padding:.5rem .625rem;border:1px solid var(--ui-stroke-tertiary);border-radius:.375rem;background:var(--ui-bg-quinary)}
.sa-final{border:1px solid var(--ui-accent);border-radius:.5rem;padding:.625rem .75rem;background:color-mix(in srgb,var(--ui-accent) 8%,transparent)}
.sa-final .sa-role{color:var(--ui-accent)}
.sa-details>summary{cursor:pointer;color:var(--ui-text-secondary);padding:.125rem 0}
.sa-details pre{margin:.25rem 0 0}
.sa-tool{border:1px solid var(--ui-stroke-tertiary);border-radius:.375rem;margin:.25rem 0;background:var(--ui-bg-quinary)}
.sa-tool-head{display:flex;align-items:center;gap:.5rem;width:100%;padding:.3125rem .5rem;background:none;border:0;color:inherit;cursor:pointer;font:inherit;text-align:left}
.sa-tool-head:hover{background:color-mix(in srgb,var(--ui-base) 4%,transparent)}
.sa-chev{display:inline-block;width:.75rem;flex:none;color:var(--ui-text-tertiary)}
.sa-chev::before{content:'';display:inline-block;border:solid currentColor;border-width:0 1.5px 1.5px 0;padding:2.5px;transform:rotate(-45deg);transition:transform .12s}
.sa-chev[data-open=true]::before{transform:rotate(45deg)}
.sa-tool-name{font-weight:600;white-space:nowrap}
.sa-tool-prev{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--ui-text-tertiary);font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:.75rem}
.sa-chip{flex:none;padding:0 .4375rem;border-radius:999px;font-size:.6875rem;border:1px solid var(--ui-stroke-secondary);color:var(--ui-text-secondary);white-space:nowrap}
.sa-chip[data-s=success]{color:var(--ui-green);border-color:var(--ui-green)}
.sa-chip[data-s=failure]{color:var(--ui-red);border-color:var(--ui-red)}
.sa-chip[data-s=unknown]{color:var(--ui-text-tertiary)}
.sa-tool-body{padding:.25rem .5rem .5rem;border-top:1px solid var(--ui-stroke-tertiary)}
.sa-sec{display:flex;align-items:center;justify-content:space-between;margin:.375rem 0 .1875rem;font-size:.6875rem;text-transform:uppercase;letter-spacing:.04em;color:var(--ui-text-tertiary)}
.sa-pre{margin:0;padding:.5rem;border:1px solid var(--ui-stroke-tertiary);border-radius:.25rem;background:var(--ui-bg-card);white-space:pre-wrap;overflow-wrap:anywhere;overflow:auto;max-height:16rem;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:.75rem}
.sa-pre[data-big=true]{max-height:65vh}
.sa-link{background:none;border:0;padding:0;color:var(--ui-accent);cursor:pointer;font:inherit;font-size:.75rem}
.sa-link:hover{text-decoration:underline}
.sa-deleg{display:flex;flex-wrap:wrap;align-items:center;gap:.375rem;padding:.3125rem .5rem;border-top:1px dashed var(--ui-stroke-tertiary)}
.sa-open{display:inline-flex;align-items:center;gap:.375rem;padding:.1875rem .5rem;border:1px solid var(--ui-accent);border-radius:.375rem;background:none;color:var(--ui-accent);cursor:pointer;font:inherit}
.sa-open:hover{background:color-mix(in srgb,var(--ui-accent) 12%,transparent)}
.sa-unav{color:var(--ui-text-tertiary);font-style:italic}
.sa-dchat{margin:0 0 .875rem;padding:.5rem .625rem;border:1px solid var(--ui-stroke-tertiary);border-radius:.375rem}
.sa-dchat h3{margin:0 0 .375rem;font-size:.75rem;text-transform:uppercase;letter-spacing:.04em;color:var(--ui-text-tertiary);font-weight:600}
.sa-dchat .sa-open{margin:.125rem .375rem .125rem 0}
.sa-side h2{margin:0 0 .125rem;font-size:.875rem}
.sa-side h3{margin:.875rem 0 .25rem;font-size:.6875rem;text-transform:uppercase;letter-spacing:.04em;color:var(--ui-text-tertiary);font-weight:600}
.sa-scope{margin:0 0 .5rem;color:var(--ui-text-tertiary);font-size:.75rem}
.sa-kv{display:flex;justify-content:space-between;gap:.75rem;padding:.125rem 0;border-bottom:1px solid var(--ui-stroke-quaternary)}
.sa-kv dt{color:var(--ui-text-secondary)}
.sa-kv dd{margin:0;text-align:right;font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
.sa-nr{color:var(--ui-text-quaternary);font-style:italic}
.sa-load{padding:2rem;color:var(--ui-text-tertiary)}
`

// ---------------------------------------------------------------------------------------------
// Small components
// ---------------------------------------------------------------------------------------------

const h = (tag, props, ...children) => {
  const { key, ...rest } = props || {}
  return jsx(tag, { ...rest, children: children.length === 1 ? children[0] : children }, key)
}

function Icon({ name }) {
  return sdk.Codicon ? jsx(sdk.Codicon, { name }) : null
}

function Value({ v, fmt }) {
  if (v === null || v === undefined || v === '') return h('span', { className: 'sa-nr' }, NOT_RECORDED)
  return h('span', null, fmt ? fmt(v) : String(v))
}
function KV({ k, v, fmt }) {
  return jsxs('div', { className: 'sa-kv', role: 'group', children: [h('dt', null, k), h('dd', null, jsx(Value, { v, fmt }))] })
}

function Pre({ text, truncated, length }) {
  const [big, setBig] = useState(false)
  const body = prettyJson(text ?? '')
  const long = body.length > 900 || body.split('\n').length > 14
  return jsxs(Fragment, {
    children: [
      jsx('pre', { className: 'sa-pre', 'data-big': big, tabIndex: 0, children: body === '' ? '(empty)' : body }),
      long || truncated
        ? jsxs('div', {
            className: 'sa-sec',
            children: [
              h('span', null, truncated ? `Showing the first ${fmtCount(body.length)} of ${fmtCount(length)} characters` : `${fmtCount(body.length)} characters`),
              long ? h('button', { type: 'button', className: 'sa-link', onClick: () => setBig(b => !b) }, big ? 'Show less' : 'Show more') : null
            ]
          })
        : null
    ]
  })
}

function OpenButton({ child, onOpen }) {
  return jsxs('button', {
    type: 'button',
    className: 'sa-open',
    title: `Open ${child.label} (${child.id})`,
    onClick: () => onOpen(child.id),
    children: [jsx(Icon, { name: 'arrow-right' }), `Open subagent · ${child.label} (${child.short_id})`]
  })
}

function ToolCall({ call, onOpen }) {
  const [open, setOpen] = useState(false)
  const d = call.delegation
  return jsxs('div', {
    className: 'sa-tool',
    'data-status': call.status,
    children: [
      jsxs('button', {
        type: 'button',
        className: 'sa-tool-head',
        'aria-expanded': open,
        onClick: () => setOpen(o => !o),
        children: [
          h('span', { className: 'sa-chev', 'data-open': open, 'aria-hidden': 'true' }),
          h('span', { className: 'sa-tool-name' }, call.name),
          h('span', { className: 'sa-tool-prev' }, call.arguments_preview || '(no arguments)'),
          h('span', { className: 'sa-chip', 'data-s': call.status, title: call.status_evidence || '' }, STATUS_LABEL[call.status] || 'Unknown')
        ]
      }),
      d
        ? jsx('div', {
            className: 'sa-deleg',
            children:
              d.children.length > 0
                ? [
                    ...d.children.map(c => jsx(OpenButton, { child: c, onOpen }, c.id)),
                    d.missing > 0 ? h('span', { className: 'sa-unav', key: 'm' }, `Link unavailable for ${d.missing} more child chat(s).`) : null
                  ]
                : h('span', { className: 'sa-unav' }, `Link unavailable — ${d.reason || 'this call does not identify its child chats.'}`)
          })
        : null,
      open
        ? jsxs('div', {
            className: 'sa-tool-body',
            children: [
              h('div', { className: 'sa-sec' }, 'Arguments'),
              jsx(Pre, { text: call.arguments, truncated: call.arguments_truncated, length: call.arguments_length }),
              h('div', { className: 'sa-sec' }, 'Result'),
              call.has_result
                ? jsx(Pre, { text: call.result, truncated: call.result_truncated, length: call.result_length })
                : h('div', { className: 'sa-nr' }, 'No result recorded for this call.'),
              call.status_evidence ? h('div', { className: 'sa-muted sa-mono' }, `Status: ${STATUS_LABEL[call.status]} — ${call.status_evidence}`) : null
            ]
          })
        : null
    ]
  })
}

function Message({ item, onOpen }) {
  if (item.kind === 'tool_orphan') {
    return jsxs('div', {
      className: 'sa-msg',
      children: [
        h('div', { className: 'sa-role' }, `Tool result · ${item.name}`),
        jsx(Pre, { text: item.result, truncated: item.result_truncated, length: item.result_length })
      ]
    })
  }
  const role = item.kind === 'user' ? 'User' : item.kind === 'assistant' ? 'Assistant' : item.kind
  const when = item.timestamp ? fmtTime(item.timestamp) : ''
  const calls = item.tool_calls || []
  const text = item.content && item.content.trim() ? item.content : null
  const summaryTag = item.compressed_summary ? ' · compression summary' : ''
  return jsxs('div', {
    className: `sa-msg sa-${item.kind}${item.final ? ' sa-final' : ''}`,
    children: [
      jsxs('div', {
        className: 'sa-role',
        children: [h('span', null, item.final ? 'Final response — run summary' : `${role}${summaryTag}`), h('span', { className: 'sa-mono' }, when)]
      }),
      text ? jsxs(Fragment, { children: [h('div', { className: 'sa-text' }, text), item.content_truncated ? h('div', { className: 'sa-muted' }, `Truncated — first ${fmtCount(item.content.length)} of ${fmtCount(item.content_length)} characters shown.`) : null] }) : null,
      item.reasoning
        ? jsxs('details', { className: 'sa-details', children: [h('summary', null, 'Reasoning'), h('pre', { className: 'sa-pre' }, item.reasoning)] })
        : null,
      ...calls.map((c, i) => jsx(ToolCall, { call: c, onOpen }, c.id || `i${i}`)),
      !text && !calls.length && !item.reasoning ? h('div', { className: 'sa-nr' }, '(no content recorded)') : null
    ]
  })
}

function Sidebar({ m }) {
  const t = m.tokens
  const tc = m.tool_calls
  const tools = Object.entries(tc.by_tool || {}).sort((a, b) => b[1].total - a[1].total || a[0].localeCompare(b[0]))
  return jsxs('aside', {
    className: 'sa-side',
    'aria-label': 'Chat metrics',
    children: [
      h('h2', null, 'Metrics'),
      h('p', { className: 'sa-scope' }, 'These figures belong to the selected chat only, not the whole delegation tree.'),
      jsxs('dl', {
        children: [
          jsx(KV, { k: 'Model', v: m.model }),
          jsx(KV, { k: 'Provider', v: m.provider }),
          jsx(KV, { k: 'Started', v: m.started_at, fmt: fmtDateTime }),
          jsx(KV, { k: 'Duration', v: m.duration_seconds, fmt: fmtDuration }),
          jsx(KV, { k: 'End reason', v: m.end_reason })
        ]
      }),
      h('h3', null, 'Tokens (as recorded)'),
      jsxs('dl', {
        children: [
          jsx(KV, { k: 'Input', v: t.input_tokens, fmt: fmtCount }),
          jsx(KV, { k: 'Output', v: t.output_tokens, fmt: fmtCount }),
          jsx(KV, { k: 'Cache read', v: t.cache_read_tokens, fmt: fmtCount }),
          jsx(KV, { k: 'Cache write', v: t.cache_write_tokens, fmt: fmtCount }),
          jsx(KV, { k: 'Reasoning', v: t.reasoning_tokens, fmt: fmtCount })
        ]
      }),
      h('p', { className: 'sa-scope' }, 'Shown separately; not summed, because the store does not say how they relate.'),
      h('h3', null, 'Activity'),
      jsxs('dl', {
        children: [
          jsx(KV, { k: 'Messages', v: m.message_count, fmt: fmtCount }),
          jsx(KV, { k: 'API calls', v: m.api_call_count, fmt: fmtCount }),
          jsx(KV, { k: 'Tool calls', v: tc.total, fmt: fmtCount })
        ]
      }),
      h('h3', null, 'Tool call outcomes'),
      jsxs('dl', {
        children: [
          jsx(KV, { k: 'Success', v: tc.success, fmt: fmtCount }),
          jsx(KV, { k: 'Failure', v: tc.failure, fmt: fmtCount }),
          jsx(KV, { k: 'Unknown', v: tc.unknown, fmt: fmtCount })
        ]
      }),
      h('p', { className: 'sa-scope' }, 'Unknown = no recorded evidence of the outcome; it is not counted as success or failure.'),
      h('h3', null, 'By tool'),
      tools.length
        ? jsx('dl', {
            children: tools.map(([name, c]) =>
              jsx(KV, { k: name, v: `${c.total} (${c.success} success · ${c.failure} failed · ${c.unknown} unknown)` }, name)
            )
          })
        : h('div', { className: 'sa-nr' }, 'No tool calls recorded'),
      m.stored_message_count !== null && m.stored_message_count !== m.message_count
        ? h('p', { className: 'sa-scope' }, `The session record says ${fmtCount(m.stored_message_count)} messages; ${fmtCount(m.message_count)} are retained and shown.`)
        : null
    ]
  })
}

// ---------------------------------------------------------------------------------------------
// Run picker
// ---------------------------------------------------------------------------------------------

function RunPicker({ runs, loading, error, selectedId, onSelect }) {
  const [open, setOpen] = useState(false)
  const [query, setQuery] = useState('')
  const [active, setActive] = useState(0)
  const btnRef = useRef(null)
  const popRef = useRef(null)
  const [pos, setPos] = useState({ top: 0, left: 0 })
  const shown = useMemo(() => filterRuns(runs || [], query), [runs, query])
  const selected = (runs || []).find(r => r.id === selectedId)

  const place = useCallback(() => {
    const r = btnRef.current && btnRef.current.getBoundingClientRect()
    if (r) setPos({ top: r.bottom + 4, left: Math.max(8, Math.min(r.left, window.innerWidth - 8 - Math.min(544, window.innerWidth - 24))) })
  }, [])

  useEffect(() => {
    if (!open) return undefined
    place()
    const onDoc = e => {
      if (popRef.current && !popRef.current.contains(e.target) && btnRef.current && !btnRef.current.contains(e.target)) setOpen(false)
    }
    const onKey = e => {
      if (e.key === 'Escape') {
        setOpen(false)
        btnRef.current && btnRef.current.focus()
      }
    }
    document.addEventListener('mousedown', onDoc)
    document.addEventListener('keydown', onKey)
    window.addEventListener('resize', place)
    return () => {
      document.removeEventListener('mousedown', onDoc)
      document.removeEventListener('keydown', onKey)
      window.removeEventListener('resize', place)
    }
  }, [open, place])

  useEffect(() => setActive(0), [query, open])

  const choose = run => {
    setOpen(false)
    setQuery('')
    onSelect(run.id)
  }
  const onKeyDown = e => {
    if (e.key === 'ArrowDown') { e.preventDefault(); setActive(a => Math.min(a + 1, shown.length - 1)) }
    else if (e.key === 'ArrowUp') { e.preventDefault(); setActive(a => Math.max(a - 1, 0)) }
    else if (e.key === 'Enter' && shown[active]) { e.preventDefault(); choose(shown[active]) }
  }
  const label = selected ? `${selected.job_name} · ${fmtDate(selected.started_at)} ${fmtTime(selected.started_at)} · ${selected.short_id}` : 'Select a run'

  const search = sdk.SearchField
    ? jsx(sdk.SearchField, { placeholder: 'Search by job, date or session ID', value: query, onChange: setQuery, onKeyDown, 'aria-label': 'Search runs' })
    : jsx('input', { value: query, placeholder: 'Search by job, date or session ID', 'aria-label': 'Search runs', onChange: e => setQuery(e.target.value), onKeyDown })

  return jsxs('div', {
    className: 'sa-pick',
    children: [
      jsxs('button', {
        type: 'button',
        ref: btnRef,
        className: 'sa-pick-btn',
        'aria-haspopup': 'listbox',
        'aria-expanded': open,
        onClick: () => setOpen(o => !o),
        children: [h('span', { className: 'grow' }, label), jsx(Icon, { name: 'chevron-down' })]
      }),
      open
        ? jsxs('div', {
            ref: popRef,
            className: 'sa-pop',
            style: { top: pos.top, left: pos.left },
            children: [
              h('div', { className: 'sa-pop-search' }, search),
              jsx('div', {
                className: 'sa-pop-list',
                role: 'listbox',
                'aria-label': 'Retained cron runs, newest first',
                children: error
                  ? h('div', { className: 'sa-empty' }, error)
                  : loading
                    ? h('div', { className: 'sa-empty' }, 'Loading runs…')
                    : shown.length === 0
                      ? h('div', { className: 'sa-empty' }, runs && runs.length ? 'No run matches that search.' : 'No cron runs are retained.')
                      : shown.map((r, i) =>
                          jsxs(
                            'button',
                            {
                              type: 'button',
                              role: 'option',
                              className: 'sa-run',
                              'aria-selected': r.id === selectedId,
                              'data-active': i === active,
                              onMouseEnter: () => setActive(i),
                              onClick: () => choose(r),
                              children: [
                                h('span', { className: 'sa-run-name' }, r.job_name),
                                h('span', { className: 'sa-run-when' }, `${fmtDate(r.started_at)} ${fmtTime(r.started_at)}`),
                                h('span', { className: 'sa-mono' }, r.short_id)
                              ]
                            },
                            r.id
                          )
                        )
              })
            ]
          })
        : null
    ]
  })
}

// ---------------------------------------------------------------------------------------------
// Page
// ---------------------------------------------------------------------------------------------

const enc = encodeURIComponent
function describeError(e) {
  const msg = (e && (e.message || e.detail)) || String(e)
  if (/404|not found/i.test(msg) && /runs$|api\/plugins/i.test(msg))
    return `${msg}\n\nThe Slop Analyzer backend is not mounted. Add "slop-analyzer" to plugins.enabled in the profile's config.yaml and restart its gateway (see INSTALL.md).`
  return msg
}

// Desktop unmounts the page when you switch tabs. Keep what you were looking at in module memory
// (survives tab switches) and sessionStorage (survives a reload); both are per-viewer conveniences.
const KEEP_KEY = 'slop-analyzer:view'
const keep = { runs: null, runId: null, sessionId: null, chat: null, scroll: 0, fresh: null }
try {
  const saved = JSON.parse(sessionStorage.getItem(KEEP_KEY) || 'null')
  if (saved && saved.runId && saved.sessionId) { keep.runId = saved.runId; keep.sessionId = saved.sessionId }
} catch { /* storage unavailable: start empty */ }
function remember() {
  try { sessionStorage.setItem(KEEP_KEY, JSON.stringify({ runId: keep.runId, sessionId: keep.sessionId })) } catch { /* ignore */ }
}

async function copyText(text) {
  try { await navigator.clipboard.writeText(text); return true } catch { /* fall back below */ }
  try {
    const t = document.createElement('textarea')
    t.value = text; t.setAttribute('readonly', ''); t.style.position = 'fixed'; t.style.opacity = '0'
    document.body.appendChild(t); t.select()
    const ok = document.execCommand('copy'); t.remove(); return ok
  } catch { return false }
}

// Copies the full stored session ID (breadcrumbs only display the short one).
function CopyId({ id, label }) {
  const [done, setDone] = useState(false)
  const timer = useRef(0)
  useEffect(() => () => clearTimeout(timer.current), [])
  const onClick = async () => {
    if (await copyText(id)) { setDone(true); clearTimeout(timer.current); timer.current = setTimeout(() => setDone(false), 1400) }
  }
  const icon = done
    ? h('svg', { viewBox: '0 0 16 16', 'aria-hidden': 'true' }, h('path', { d: 'M3 8.5l3.2 3L13 4.5' }))
    : jsxs('svg', { viewBox: '0 0 16 16', 'aria-hidden': 'true', children: [h('rect', { key: 'a', x: 5.5, y: 5.5, width: 7.5, height: 7.5, rx: 1.5 }), h('path', { key: 'b', d: 'M10.5 5.5V4A1.5 1.5 0 009 2.5H4A1.5 1.5 0 002.5 4v5A1.5 1.5 0 004 10.5h1.5' })] })
  return h('button', { type: 'button', className: 'sa-copy', 'data-done': done, title: done ? 'Copied' : `Copy full session ID (${id})`, 'aria-label': done ? 'Copied' : `Copy session ID of ${label}`, onClick }, icon)
}

function Page() {
  const [runs, setRuns] = useState(keep.runs)
  const [runsErr, setRunsErr] = useState(null)
  const [runId, setRunId] = useState(keep.runId)
  const [sessionId, setSessionId] = useState(keep.sessionId)
  const [chat, setChat] = useState(keep.chat && keep.chat.session.id === keep.sessionId && keep.chat.run_id === keep.runId ? keep.chat : null)
  const [chatErr, setChatErr] = useState(null)
  const [loading, setLoading] = useState(false)
  const [nonce, setNonce] = useState(0) // bumps on every explicit run choice, so re-picking the open run reloads it
  const reqRef = useRef(0)
  const mainRef = useRef(null)
  const restored = useRef(chat !== null) // a chat came back from memory: don't refetch it on mount

  useEffect(() => { keep.runs = runs }, [runs])
  useEffect(() => { keep.runId = runId; keep.sessionId = sessionId; remember() }, [runId, sessionId])
  useEffect(() => { keep.chat = chat }, [chat])
  useEffect(() => { if (mainRef.current && restored.current) mainRef.current.scrollTop = keep.scroll }, [])

  useEffect(() => {
    let live = true
    rest('/runs').then(
      r => live && setRuns(r.runs),
      e => live && setRunsErr(describeError(e))
    )
    return () => { live = false }
  }, [])

  useEffect(() => {
    if (!runId || !sessionId) return undefined
    if (restored.current) { restored.current = false; return undefined }
    const n = ++reqRef.current
    setLoading(true)
    setChatErr(null)
    rest(`/runs/${enc(runId)}/sessions/${enc(sessionId)}`).then(
      c => { if (n === reqRef.current) { setChat(c); setLoading(false); if (mainRef.current) mainRef.current.scrollTop = 0; keep.scroll = 0 } },
      e => { if (n === reqRef.current) { setChat(null); setChatErr(describeError(e)); setLoading(false) } }
    )
    return undefined
  }, [runId, sessionId, nonce])

  // Choosing a run opens its root chat; breadcrumbs come back from the backend for that path only.
  const selectRun = useCallback(id => { setChat(null); setRunId(id); setSessionId(id); setNonce(n => n + 1) }, [])
  const openChat = useCallback(id => setSessionId(id), [])

  const picker = jsx(RunPicker, { runs, loading: runs === null && !runsErr, error: runsErr, selectedId: runId, onSelect: selectRun })
  const crumbs = chat ? chat.breadcrumbs : []
  const items = chat ? chat.transcript.items : []
  const unlinked = chat ? chat.transcript.unlinked_children : []

  return jsxs('div', {
    className: 'sa-root',
    children: [
      h('style', null, CSS),
      jsxs('div', {
        className: 'sa-bar',
        children: [
          picker,
          h('span', { className: 'sa-muted' }, runs ? `${runs.length} retained run${runs.length === 1 ? '' : 's'}, newest first` : '')
        ]
      }),
      crumbs.length
        ? jsx('nav', {
            className: 'sa-crumbs',
            'aria-label': 'Delegation path',
            children: crumbs.flatMap((b, i) => {
              const last = i === crumbs.length - 1
              const text = `${b.label} (${b.short_id})`
              return [
                i > 0 ? h('span', { className: 'sa-sep', key: `s${i}`, 'aria-hidden': 'true' }, '›') : null,
                jsxs('span', {
                  className: 'sa-crumb-item',
                  children: [
                    last
                      ? h('span', { className: 'sa-crumb-cur', key: 'c', 'aria-current': 'page' }, text)
                      : h('button', { type: 'button', className: 'sa-crumb', key: 'c', onClick: () => openChat(b.id) }, text),
                    h(CopyId, { key: 'k', id: b.id, label: text })
                  ]
                }, b.id)
              ]
            })
          })
        : null,
      chatErr ? h('div', { className: 'sa-err', role: 'alert' }, chatErr) : null,
      jsxs('div', {
        className: 'sa-body',
        children: [
          jsx('main', {
            ref: mainRef,
            onScroll: e => { keep.scroll = e.currentTarget.scrollTop },
            className: 'sa-main',
            'aria-busy': loading,
            children: !runId
              ? h('div', { className: 'sa-empty' }, runsErr ? '' : 'Select a run to inspect what happened in each chat.')
              : !chat
                ? loading ? h('div', { className: 'sa-load' }, 'Loading chat…') : null
                : jsxs(Fragment, {
                    children: [
                      chat.transcript.system_prompt
                        ? jsxs('details', {
                            className: 'sa-details sa-msg',
                            children: [h('summary', null, `System prompt (${fmtCount(chat.transcript.system_prompt.length)} characters)`), jsx(Pre, { text: chat.transcript.system_prompt.text, truncated: chat.transcript.system_prompt.truncated, length: chat.transcript.system_prompt.length })]
                          })
                        : null,
                      unlinked.length
                        ? jsxs('section', {
                            className: 'sa-dchat',
                            'aria-label': 'Delegations in this chat',
                            children: [
                              h('h3', null, 'Delegations in this chat'),
                              h('div', { className: 'sa-muted' }, 'These child chats belong to this chat, but no single call in the saved record identifies them.'),
                              ...unlinked.map(c => jsx(OpenButton, { child: c, onOpen: openChat }, c.id))
                            ]
                          })
                        : null,
                      chat.transcript.inactive_message_count
                        ? h('div', { className: 'sa-muted sa-msg' }, `${fmtCount(chat.transcript.inactive_message_count)} earlier message(s) were compacted out of this chat and are not shown.`)
                        : null,
                      items.length ? items.map(it => jsx(Message, { item: it, onOpen: openChat }, `${it.kind}-${it.message_id}`)) : h('div', { className: 'sa-empty' }, 'No messages are retained for this chat.')
                    ]
                  })
          }),
          chat ? jsx(Sidebar, { m: chat.metrics }) : null
        ]
      })
    ]
  })
}

// ---------------------------------------------------------------------------------------------

export default {
  id: ID,
  name: 'Slop Analyzer',
  register(ctx) {
    rest = (path, opts) => ctx.rest(path, opts)
    ctx.registerMany([
      { id: 'page', area: sdk.ROUTES_AREA, data: { path: ROUTE }, render: () => jsx(Page, {}) },
      { id: 'nav', area: sdk.SIDEBAR_NAV_AREA, data: { path: ROUTE, label: 'Slop Analyzer', codicon: 'search' } }
    ])
  }
}
