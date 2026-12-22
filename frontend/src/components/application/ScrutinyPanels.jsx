import React, { useState } from 'react'
import { Link } from 'react-router-dom'
import { Button, EmptyState } from '../ui/index.js'
import Icon from '../Icon.jsx'
import Pill from '../Pill.jsx'
import VerificationAuditBadge from '../VerificationAuditBadge.jsx'
import { ChecksTable, ProvisionsApplied, RESULT, SuggestedChanges, WhatIfSimulator } from '../PlanCheck.jsx'
import { SELECTS, SUBTYPES, factLabel, factText, factUnit, isPlanFact, parseNumber, NUMERIC } from '../../planFacts.js'
import { engineStatusMeta, formatTime } from '../../data.js'
import { QUERY_STATUS, plural } from '../../applicationStages.js'
import { Acknowledge, Notice, Panel, SelectField, inputClass } from './common.jsx'

export function Verdict({ result, reportId }) {
  const meta = RESULT[result?.status]
  if (!meta) return null
  return (
    <div className={`p-5 border flex items-start gap-3 text-ink ${meta.box}`}>
      <div className={`w-9 h-9 border flex items-center justify-center shrink-0 ${meta.badge}`}>
        <Icon name={meta.icon} className="text-lg" />
      </div>
      <div className="min-w-0">
        <h2 className="text-sm md:text-base font-bold tracking-tight uppercase">{meta.title}</h2>
        <p className="text-xs text-ink-2 mt-0.5">{result.executive_summary}</p>
        <p className="text-[10px] text-ink-3 mt-1">
          {result.evaluation?.rules_version && `Rules: ${result.evaluation.rules_version}. `}
          Advisory only; the local body decides on the permit.
          {reportId && (
            <>
              {' '}
              <Link to={`/results/${reportId}`} className="underline hover:text-ink">
                Saved report #{reportId}
              </Link>
            </>
          )}
        </p>
        {result.verification && (
          <div className="mt-3">
            <VerificationAuditBadge verification={result.verification} />
          </div>
        )}
      </div>
    </div>
  )
}

const DIFF = [
  ['resolved', 'pill-ok', 'RESOLVED'],
  ['opened', 'pill-danger', 'NEW'],
  ['reopened', 'pill-warn', 'STILL FAILING OR BACK'],
  ['unchanged', 'pill-info', 'UNCHANGED'],
]

// What each scrutiny run changed compared with the one before it.
export function RunHistory({ events, queries }) {
  const runs = events.filter((e) => e.type === 'scrutiny_run').reverse()
  if (!runs.length) return null
  const name = (id) => queries.find((q) => q.check_id === id)?.parameter || id.replace(/_/g, ' ')
  return (
    <Panel icon="refresh-cw" title="Scrutiny runs" aside={plural(runs.length, 'RUN', 'RUNS')}>
      <ol className="divide-y divide-line" aria-label="Scrutiny runs, newest first">
        {runs.map(({ id, detail, created_at }) => {
          const meta = engineStatusMeta(detail.status)
          const changed = (detail.changed_facts || []).filter((c) => isPlanFact(c.fact))
          const groups = DIFF.filter(([key]) => detail[key]?.length)
          return (
            <li key={id} className="py-3 first:pt-0 last:pb-0 space-y-2">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="text-xs font-semibold text-ink">
                  Run {detail.run} <span className="font-normal text-ink-3">· {formatTime(created_at)}</span>
                </span>
                {meta && <Pill kind={meta.pill}>{meta.label}</Pill>}
              </div>
              {changed.length > 0 && (
                <p className="text-[11px] text-ink-2">
                  Facts changed:{' '}
                  {changed
                    .map((c) => `${factLabel(c.fact)} (${factText(c.fact, c.from)} → ${factText(c.fact, c.to)})`)
                    .join('; ')}
                </p>
              )}
              {groups.length === 0 && <p className="text-[11px] text-ink-2">No queries raised.</p>}
              {groups.map(([key, kind, label]) => (
                <div key={key} className="flex flex-wrap items-baseline gap-x-3 text-[11px] text-ink-2">
                  <Pill kind={kind}>
                    {detail[key].length} {label}
                  </Pill>
                  <span>{detail[key].map(name).join(', ')}</span>
                </div>
              ))}
            </li>
          )
        })}
      </ol>
    </Panel>
  )
}

export function ScrutinyPanel({ app, isCurrent, busy, onScrutinise, onAdvance }) {
  const result = app.latest_result
  return (
    <div className="space-y-6">
      {(isCurrent || !result) && (
        <Panel icon="shield-check" title="Rule checks">
          <p className="text-xs text-ink-2">
            Checks coverage, FSI, yards, height and parking against the sourced rulebook. A check that needs a
            fact the plan does not state is raised as a query, never assumed.
          </p>
          <div className="flex flex-wrap gap-2">
            <Button icon="check-circle" loading={busy === 'scrutinise'} disabled={Boolean(busy)} onClick={onScrutinise}>
              {busy === 'scrutinise' ? 'CHECKING…' : result ? 'RUN SCRUTINY AGAIN' : 'RUN SCRUTINY'}
            </Button>
            {isCurrent && result && (
              <Button variant="outline" iconRight="arrow-right" disabled={Boolean(busy)} onClick={() => onAdvance({})}>
                CONTINUE WITH THE LAST RUN
              </Button>
            )}
          </div>
        </Panel>
      )}
      {result && (
        <>
          <Verdict result={result} reportId={app.latest_report_id} />
          <ChecksTable evaluation={result.evaluation} />
          <SuggestedChanges remediations={result.remediations} />
          <ProvisionsApplied evaluation={result.evaluation} />
          {!app.scrutiny_stale && <WhatIfSimulator facts={app.facts} evaluation={result.evaluation} />}
          <RunHistory events={app.events} queries={app.queries} />
        </>
      )}
    </div>
  )
}

const answerable = (field) => field in NUMERIC || field in SELECTS || field === 'occupancy_subtype'

function QueryItem({ query, app, busy, onAnswer, onEditFacts }) {
  const [response, setResponse] = useState(query.response || '')
  const [values, setValues] = useState({})
  const [errors, setErrors] = useState({})
  const [kind, label] = QUERY_STATUS[query.status] || QUERY_STATUS.open
  const fields = query.missing_facts.filter((f) => answerable(f) && app.facts[f] == null)
  const other = query.missing_facts.filter((f) => !answerable(f) && app.facts[f] == null)
  const set = (f, v) => {
    setValues((x) => ({ ...x, [f]: v }))
    setErrors((x) => ({ ...x, [f]: undefined }))
  }
  const typed = fields.some((f) => String(values[f] ?? '').trim())

  const submit = (e) => {
    e.preventDefault()
    const facts = {}
    const bad = {}
    for (const f of fields) {
      const raw = String(values[f] ?? '').trim()
      if (!raw) continue
      if (f in NUMERIC) {
        const { value, error } = parseNumber(f, raw)
        if (error) bad[f] = error
        else facts[f] = value
      } else facts[f] = f === 'adjoining_owner_consent' ? raw === 'yes' : raw
    }
    setErrors(bad)
    if (Object.keys(bad).length) return
    const entered = Object.entries(facts).map(([f, v]) => `${factLabel(f)}: ${factText(f, v)}`)
    onAnswer(query.id, { response: response.trim() || `Entered ${entered.join('; ')}`, facts })
  }

  return (
    <li className="py-4 first:pt-0 last:pb-0 space-y-3">
      <div>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="text-sm font-semibold text-ink">{query.parameter}</h3>
          <Pill kind={kind}>{label}</Pill>
        </div>
        <p className="text-xs text-ink-2 mt-1">{query.message}</p>
        <p className="text-[10px] text-ink-3 mt-1">
          {query.rule_reference && `${query.rule_reference} · `}Raised in run {query.opened_in_run}
          {query.resolved_in_run && ` · resolved in run ${query.resolved_in_run}`}
        </p>
      </div>
      {query.status !== 'open' && query.response && (
        <p className="text-xs text-ink border-l-2 border-line-strong pl-3">Your answer: {query.response}</p>
      )}
      {query.status === 'open' && (
        <form onSubmit={submit} aria-label={`Answer: ${query.parameter}`} className="space-y-3 bg-surface-2 border border-line p-3">
          {fields.length > 0 && (
            <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
              {fields.map((f) => {
                const id = `q${query.id}-${f}`
                const options =
                  SELECTS[f] || (f === 'occupancy_subtype' ? SUBTYPES[app.facts.occupancy] || [] : null)
                if (options) {
                  return (
                    <SelectField
                      key={f}
                      id={id}
                      label={factLabel(f)}
                      value={values[f] || ''}
                      onChange={(v) => set(f, v)}
                      options={options}
                    />
                  )
                }
                return (
                  <div key={f} className="space-y-1">
                    <label htmlFor={id} className="text-[10px] uppercase text-ink-2 font-semibold">
                      {factLabel(f)}
                      {factUnit(f) && ` (${factUnit(f)})`}
                    </label>
                    <input
                      id={id}
                      inputMode="decimal"
                      value={values[f] || ''}
                      placeholder="Not stated"
                      onChange={(e) => set(f, e.target.value)}
                      className={inputClass}
                    />
                    {errors[f] && (
                      <div role="alert" className="text-[10px] text-danger">
                        {errors[f]}
                      </div>
                    )}
                  </div>
                )
              })}
            </div>
          )}
          <div className="space-y-1">
            <label htmlFor={`q${query.id}-response`} className="text-[10px] uppercase text-ink-2 font-semibold">
              Your answer{fields.length > 0 && ' (optional when you enter a value)'}
            </label>
            <textarea
              id={`q${query.id}-response`}
              rows={2}
              maxLength={2000}
              value={response}
              onChange={(e) => setResponse(e.target.value)}
              className={inputClass}
            />
          </div>
          <div className="flex flex-wrap gap-2">
            <Button
              type="submit"
              size="sm"
              loading={busy === `answer-${query.id}`}
              disabled={Boolean(busy) || !(response.trim() || typed)}
            >
              SAVE ANSWER
            </Button>
            {(query.kind === 'fail' || other.length > 0) && (
              <Button variant="outline" size="sm" onClick={onEditFacts}>
                CHANGE THE FACTS
              </Button>
            )}
          </div>
        </form>
      )}
    </li>
  )
}

export function QueriesPanel({ app, isCurrent, busy, onAnswer, onScrutinise, onAdvance, onEditFacts, onSeeChecks }) {
  const [acknowledged, setAcknowledged] = useState(false)
  const outstanding = app.queries.filter((q) => q.status !== 'resolved')
  const resolved = app.queries.filter((q) => q.status === 'resolved')
  const answered = outstanding.some((q) => q.status === 'answered')
  const item = (q) => (
    // A new run may reopen a query: its form starts fresh.
    <QueryItem
      key={`${q.id}-${q.status}-${app.scrutiny_runs}`}
      query={q}
      app={app}
      busy={busy}
      onAnswer={onAnswer}
      onEditFacts={onEditFacts}
    />
  )
  return (
    <div className="space-y-6">
      <Verdict result={app.latest_result} reportId={app.latest_report_id} />
      <Panel
        icon="search"
        title="Queries"
        aside={`${outstanding.length} OPEN, ${resolved.length} RESOLVED`}
      >
        {app.queries.length === 0 ? (
          <EmptyState
            icon="check"
            eyebrow="NO QUERIES"
            title="Nothing to answer"
            description="No check failed or needed more information in the last run."
          />
        ) : (
          <>
            <p className="text-xs text-ink-2">
              An answer is recorded, but only a new scrutiny run closes a query. To clear one, correct or add the
              fact it is about and run scrutiny again.
            </p>
            {outstanding.length > 0 && (
              <ul className="divide-y divide-line" aria-label="Open queries">
                {outstanding.map(item)}
              </ul>
            )}
            {resolved.length > 0 && (
              <details className="border-t border-line pt-3">
                <summary className="text-xs font-semibold text-ink cursor-pointer">
                  {plural(resolved.length, 'resolved query', 'resolved queries')}
                </summary>
                <ul className="divide-y divide-line mt-3" aria-label="Resolved queries">
                  {resolved.map(item)}
                </ul>
              </details>
            )}
          </>
        )}
        <div className="flex flex-wrap gap-2 pt-4 border-t border-line">
          {answered && !app.scrutiny_stale && (
            <Button icon="refresh-cw" loading={busy === 'scrutinise'} disabled={Boolean(busy)} onClick={onScrutinise}>
              RUN SCRUTINY AGAIN
            </Button>
          )}
          <Button variant="outline" onClick={onSeeChecks}>
            SEE ALL CHECKS
          </Button>
        </div>
        {isCurrent && !app.scrutiny_stale && (
          <div className="space-y-3 pt-4 border-t border-line">
            {outstanding.length > 0 && (
              <Acknowledge checked={acknowledged} onChange={setAcknowledged}>
                Continue with {plural(outstanding.length, 'open query', 'open queries')}. They stay listed in the
                package.
              </Acknowledge>
            )}
            <Button
              variant={outstanding.length ? 'outline' : 'primary'}
              iconRight="arrow-right"
              loading={busy === 'advance'}
              disabled={Boolean(busy) || (outstanding.length > 0 && !acknowledged)}
              onClick={() => onAdvance({ acknowledge_open_queries: outstanding.length > 0 })}
            >
              CONTINUE TO FEE ESTIMATE
            </Button>
          </div>
        )}
      </Panel>
      <RunHistory events={app.events} queries={app.queries} />
    </div>
  )
}

export function StaleNotice({ busy, onScrutinise }) {
  return (
    <Notice tone="warn" title="The facts changed after the last scrutiny run">
      <p className="mb-2">The scrutiny results are for the earlier facts. Run scrutiny again before you continue.</p>
      <Button size="sm" loading={busy === 'scrutinise'} disabled={Boolean(busy)} onClick={onScrutinise}>
        RUN SCRUTINY AGAIN
      </Button>
    </Notice>
  )
}
