import React from 'react'
import { Card, CardHeader, CardTitle, CardContent } from '../ui/index.js'
import Icon from '../Icon.jsx'
import { formatTime, engineStatusMeta } from '../../data.js'
import { factLabel, isPlanFact } from '../../planFacts.js'
import { plural, stageLabel } from '../../applicationStages.js'

const names = (facts) => (facts || []).filter(isPlanFact).map(factLabel).join(', ')

// One line for an event; unknown types fall back to their own name.
export function eventText({ type, detail = {} }) {
  switch (type) {
    case 'created':
      return ['Application created', null]
    case 'facts_changed':
      return ['Facts changed', names(detail.facts)]
    case 'facts_read': {
      const skipped = Object.keys(detail.skipped || {})
      const read = names(detail.facts) || 'No new facts'
      return [
        'Drawing read',
        skipped.length ? `${read}. Left out because they contradict other facts: ${names(skipped)}` : read,
      ]
    }
    case 'document_added':
      return [detail.kind === 'plan_drawing' ? 'Plan drawing added' : 'Document added', detail.filename]
    case 'stage_changed':
      return [
        `Moved to ${stageLabel(detail.to)}`,
        detail.acknowledged_open_queries
          ? 'Open queries acknowledged'
          : detail.acknowledged_unconfirmed_items
            ? 'Unconfirmed documents acknowledged'
            : null,
      ]
    case 'scrutiny_run':
      return [
        `Scrutiny run ${detail.run}: ${engineStatusMeta(detail.status)?.label || detail.status}`,
        `${plural((detail.opened || []).length, 'new query', 'new queries')}, ${(detail.resolved || []).length} resolved`,
      ]
    case 'query_answered':
      return ['Query answered', detail.facts?.length ? `Facts changed: ${names(detail.facts)}` : null]
    case 'checklist_changed': {
      const n = (detail.confirmed || []).length
      const m = (detail.cleared || []).length
      return [
        'Checklist changed',
        [n && `${n} confirmed`, m && `${m} cleared`].filter(Boolean).join(', '),
      ]
    }
    default:
      return [String(type).replace(/_/g, ' '), null]
  }
}

export default function Timeline({ events }) {
  return (
    <Card>
      <CardHeader>
        <CardTitle>
          <Icon name="clock" />
          <span>Timeline</span>
        </CardTitle>
      </CardHeader>
      <CardContent>
        <ol className="space-y-3 max-h-[28rem] overflow-y-auto" aria-label="Timeline, newest first" tabIndex={0}>
          {[...events].reverse().map((e) => {
            const [title, note] = eventText(e)
            return (
              <li key={e.id} className="border-l-2 border-line-strong pl-3">
                <div className="text-xs font-semibold text-ink">{title}</div>
                {note && <div className="text-[11px] text-ink-2 mt-0.5 break-words">{note}</div>}
                <div className="text-[10px] text-ink-3 mt-0.5">{formatTime(e.created_at)}</div>
              </li>
            )
          })}
        </ol>
      </CardContent>
    </Card>
  )
}
