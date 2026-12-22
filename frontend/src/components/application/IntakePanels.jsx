import React, { useRef, useState } from 'react'
import { Button } from '../ui/index.js'
import Pill from '../Pill.jsx'
import FactsReview from '../FactsReview.jsx'
import { JURISDICTIONS, OCCUPANCIES, factLabel, isPlanFact } from '../../planFacts.js'
import { formatTime } from '../../data.js'
import { plural } from '../../applicationStages.js'
import { Notice, Panel, SelectField } from './common.jsx'

export function StartPanel({ app, isCurrent, busy, onSaveFacts }) {
  const [jurisdiction, setJurisdiction] = useState(app.facts.jurisdiction || '')
  const [occupancy, setOccupancy] = useState(app.facts.occupancy || '')
  const submit = (e) => {
    e.preventDefault()
    onSaveFacts({ jurisdiction: jurisdiction || null, occupancy: occupancy || null }, isCurrent)
  }
  return (
    <Panel icon="drafting-compass" title="Which rules apply">
      <form onSubmit={submit} className="space-y-4">
        <p className="text-xs text-ink-2">
          The local body decides which rulebook applies; the occupancy group decides the limits in it.
        </p>
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          <SelectField
            id="start-jurisdiction"
            label="Local body"
            value={jurisdiction}
            onChange={setJurisdiction}
            options={JURISDICTIONS}
          />
          <SelectField
            id="start-occupancy"
            label="Occupancy group"
            value={occupancy}
            onChange={setOccupancy}
            options={OCCUPANCIES}
          />
        </div>
        <Button type="submit" size="md" loading={busy === 'facts'} disabled={!jurisdiction || !occupancy}>
          {isCurrent ? 'SAVE AND CONTINUE' : 'SAVE'}
        </Button>
      </form>
    </Panel>
  )
}

const DOCUMENT_KIND = {
  plan_drawing: ['pill-info', 'PLAN DRAWING'],
  supporting: ['pill-info', 'SUPPORTING'],
}

export function DocumentsPanel({ app, isCurrent, busy, onUpload, onAdvance }) {
  const planRef = useRef(null)
  const supportRef = useRef(null)
  const hasDrawing = app.documents.some((d) => d.kind === 'plan_drawing')
  const pick = (kind) => (e) => {
    const file = e.target.files?.[0]
    e.target.value = ''
    if (file) onUpload(kind, file)
  }
  return (
    <Panel icon="files" title="Files" aside={plural(app.documents.length, 'DOCUMENT', 'DOCUMENTS')}>
      <p className="text-xs text-ink-2">
        The plan drawing (PDF) is read for its area statement and dimensions. You review everything it
        states in the next stage. Files are not kept: the application records only the name, size and
        checksum, so keep your originals.
      </p>
      <input ref={planRef} type="file" accept=".pdf" className="hidden" onChange={pick('plan_drawing')} data-testid="plan-file" />
      <input
        ref={supportRef}
        type="file"
        accept=".pdf,.png,.jpg,.jpeg"
        className="hidden"
        onChange={pick('supporting')}
        data-testid="supporting-file"
      />
      <div className="flex flex-wrap gap-2">
        <Button
          variant={hasDrawing ? 'outline' : 'primary'}
          icon="upload"
          loading={busy === 'plan_drawing'}
          disabled={Boolean(busy)}
          onClick={() => planRef.current?.click()}
        >
          {busy === 'plan_drawing' ? 'READING DRAWING…' : hasDrawing ? 'ADD ANOTHER DRAWING' : 'ADD PLAN DRAWING (PDF)'}
        </Button>
        <Button
          variant="outline"
          icon="plus"
          loading={busy === 'supporting'}
          disabled={Boolean(busy)}
          onClick={() => supportRef.current?.click()}
        >
          ADD SUPPORTING DOCUMENT
        </Button>
      </div>

      {app.documents.length > 0 && (
        <ul className="divide-y divide-line border-y border-line" aria-label="Documents">
          {app.documents.map((d) => {
            const read = Object.keys(d.extracted?.values || {}).filter(isPlanFact)
            const skipped = Object.entries(d.extracted?.skipped || {})
            const [kind, label] = DOCUMENT_KIND[d.kind] || DOCUMENT_KIND.supporting
            return (
              <li key={d.id} className="py-3 text-xs">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="font-semibold text-ink break-all">{d.filename}</span>
                  <Pill kind={kind}>{label}</Pill>
                </div>
                <div className="text-[11px] text-ink-3 mt-1">
                  {(d.size_bytes / 1024).toFixed(1)} KB · {formatTime(d.created_at)} · SHA-256{' '}
                  {d.sha256.slice(0, 12)}…
                </div>
                {d.kind === 'plan_drawing' && (
                  <div className="text-[11px] text-ink-2 mt-1">
                    {read.length
                      ? `States ${read.map(factLabel).join(', ')}.`
                      : 'No facts could be read from it. Enter them in the next stage.'}
                  </div>
                )}
                {skipped.map(([field, reason]) => (
                  <div key={field} className="text-[11px] text-warn mt-1">
                    {factLabel(field)} was left out: {reason}
                  </div>
                ))}
              </li>
            )
          })}
        </ul>
      )}

      {isCurrent && (
        <div className="pt-4 border-t border-line">
          <Button
            variant={hasDrawing ? 'primary' : 'outline'}
            iconRight="arrow-right"
            loading={busy === 'advance'}
            disabled={Boolean(busy)}
            onClick={() => onAdvance(hasDrawing ? {} : { manual_entry: true })}
          >
            {hasDrawing ? 'CONTINUE' : 'ENTER THE FACTS BY HAND'}
          </Button>
        </div>
      )}
    </Panel>
  )
}

export function FactsPanel({ app, isCurrent, busy, onSaveFacts }) {
  const needed = app.latest_result?.evaluation?.missing_facts || []
  return (
    <div className="space-y-4">
      {app.missing_required_facts.length > 0 && (
        <Notice tone="warn" title="Needed before scrutiny">
          {app.missing_required_facts.map(factLabel).join(', ')}
        </Notice>
      )}
      <FactsReview
        key={app.application_id + JSON.stringify(app.facts)}
        facts={app.facts}
        sources={app.fact_sources}
        needed={needed}
        checking={busy === 'facts'}
        submitLabel={isCurrent ? 'SAVE AND CONTINUE' : 'SAVE FACTS'}
        busyLabel="SAVING…"
        onSubmit={({ facts }) => onSaveFacts(facts, isCurrent)}
      />
    </div>
  )
}
