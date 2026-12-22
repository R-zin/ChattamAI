import React from 'react'
import { Card, CardHeader, CardTitle, CardContent } from '../ui/index.js'
import Icon from '../Icon.jsx'

export function Panel({ icon, title, aside, children, className = 'space-y-4' }) {
  return (
    <Card>
      <CardHeader>
        <CardTitle>
          <Icon name={icon} />
          <span>{title}</span>
        </CardTitle>
        {aside && <span className="text-[10px] mono text-ink-3">{aside}</span>}
      </CardHeader>
      <CardContent className={className}>{children}</CardContent>
    </Card>
  )
}

// Gazette citations, linked to the official copy.
export function Sources({ sources }) {
  if (!sources?.length) return null
  return (
    <span className="block text-[10px] text-ink-3 mt-1">
      {sources.map((s, i) => (
        <React.Fragment key={s.citation}>
          {i > 0 && '; '}
          <a
            href={s.url}
            target="_blank"
            rel="noreferrer"
            className="underline decoration-line-strong hover:text-ink"
          >
            {s.citation}
          </a>
        </React.Fragment>
      ))}
    </span>
  )
}

export function Notice({ tone = 'info', title, children }) {
  const box = { info: 'border-line bg-surface-2', warn: 'border-warn/40 bg-warn/10' }[tone]
  return (
    <div className={`border p-3 flex items-start gap-3 ${box}`}>
      <Icon
        name={tone === 'warn' ? 'alert-triangle' : 'info'}
        className={`mt-0.5 shrink-0 ${tone === 'warn' ? 'text-warn' : 'text-ink-2'}`}
      />
      <div className="text-xs text-ink-2 min-w-0 flex-1">
        {title && <div className="font-semibold text-ink mb-0.5">{title}</div>}
        {children}
      </div>
    </div>
  )
}

export const inputClass =
  'w-full bg-inset border border-line-strong px-3 py-2 text-xs text-ink placeholder-ink-3 focus:outline-none focus:border-ink'

export function SelectField({ id, label, value, onChange, options, blank = 'Not stated' }) {
  return (
    <div className="space-y-1">
      <label htmlFor={id} className="text-[10px] uppercase text-ink-2 font-semibold">
        {label}
      </label>
      <select id={id} value={value} onChange={(e) => onChange(e.target.value)} className={inputClass}>
        <option value="">{blank}</option>
        {options.map(([v, l]) => (
          <option key={v} value={v}>
            {l}
          </option>
        ))}
      </select>
    </div>
  )
}

export function Acknowledge({ checked, onChange, children }) {
  return (
    <label className="flex items-start gap-2 text-xs text-ink">
      <input type="checkbox" className="mt-0.5" checked={checked} onChange={(e) => onChange(e.target.checked)} />
      <span>{children}</span>
    </label>
  )
}
