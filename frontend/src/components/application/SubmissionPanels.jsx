import React, { useState } from 'react'
import { Button } from '../ui/index.js'
import { factLabel } from '../../planFacts.js'
import { plural, rupees } from '../../applicationStages.js'
import { Verdict } from './ScrutinyPanels.jsx'
import { Acknowledge, Notice, Panel, Sources } from './common.jsx'

const range = (fees) =>
  fees.total_min === fees.total_max
    ? rupees(fees.total_max)
    : `${rupees(fees.total_min)} to ${rupees(fees.total_max)}`

const NotApplied = ({ items }) =>
  items?.length ? (
    <Notice tone="warn" title="Not reflected here">
      {items.map((t) => (
        <p key={t}>{t}</p>
      ))}
    </Notice>
  ) : null

const Heading = ({ children }) => (
  <h3 className="text-[10px] uppercase text-ink-3 font-semibold mb-2 tracking-wider">{children}</h3>
)

const Unavailable = () => (
  <Notice tone="warn">Complete the required facts in the facts review to see this.</Notice>
)

export function FeePanel({ app, isCurrent, busy, onAdvance, onEditFacts }) {
  const fees = app.fee_estimate
  if (!fees) return <Unavailable />
  return (
    <Panel icon="file-text" title="Fee estimate" aside={fees.rules_version} className="space-y-6">
      <div>
        <div className="text-3xl font-extrabold text-ink tabular-nums">{range(fees)}</div>
        <p className="text-xs text-ink-2 mt-1">
          Application fee plus permit fee for {fees.built_up_area_sqm} m² of built-up area. An estimate: the
          local body works out the fee it charges.
        </p>
      </div>
      {fees.missing_facts.length > 0 && (
        <Notice title="Whether a fee applies depends on facts not stated">
          <p className="mb-2">{fees.missing_facts.map(factLabel).join(', ')}. Both cases are shown.</p>
          <Button variant="outline" size="sm" onClick={onEditFacts}>
            ENTER THEM
          </Button>
        </Notice>
      )}
      <div className="overflow-x-auto" tabIndex={0} role="region" aria-label="Fee cases">
        <table className="w-full min-w-[520px] text-left text-xs border-collapse">
          <thead>
            <tr className="border-b-2 border-ink">
              {['Case', 'Application fee', 'Permit fee', 'Total'].map((h, i) => (
                <th key={h} scope="col" className={`py-2 pr-4 text-[10px] uppercase text-ink ${i ? 'text-right' : ''}`}>
                  {h}
                </th>
              ))}
            </tr>
          </thead>
          <tbody className="divide-y divide-line">
            {fees.scenarios.map((s) => (
              <tr key={s.id}>
                <th scope="row" className="py-3 pr-4 font-semibold text-ink">
                  {s.label}
                </th>
                <td className="py-3 pr-4 text-right text-ink-2 tabular-nums">
                  {s.exempt ? 'None' : rupees(s.application_fee)}
                  {!s.exempt && <div className="text-[10px] text-ink-3">{s.application_slab}</div>}
                </td>
                <td className="py-3 pr-4 text-right text-ink-2 tabular-nums">
                  {s.exempt ? 'None' : rupees(s.permit_fee)}
                  {!s.exempt && (
                    <div className="text-[10px] text-ink-3">
                      {rupees(s.permit_rate_per_sqm)} per m², {s.permit_slab}
                    </div>
                  )}
                </td>
                <td className="py-3 pr-4 text-right font-semibold text-ink tabular-nums whitespace-nowrap">{rupees(s.total)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <Sources sources={fees.sources} />
      <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
        <div>
          <Heading>The estimate assumes</Heading>
          <ul className="text-xs text-ink-2 space-y-2 list-disc pl-4">
            {fees.assumptions.map((a) => (
              <li key={a.text}>
                {a.text}
                <span className="block text-[10px] text-ink-3">{a.citation}</span>
              </li>
            ))}
          </ul>
        </div>
        <div>
          <Heading>Not included</Heading>
          <ul className="text-xs text-ink-2 space-y-2 list-disc pl-4">
            {fees.not_included.map((t) => (
              <li key={t}>{t}</li>
            ))}
          </ul>
        </div>
      </div>
      <NotApplied items={fees.not_applied} />
      {isCurrent && !app.scrutiny_stale && (
        <div className="pt-4 border-t border-line">
          <Button iconRight="arrow-right" loading={busy === 'advance'} disabled={Boolean(busy)} onClick={() => onAdvance({})}>
            CONTINUE TO INSPECTION READINESS
          </Button>
        </div>
      )}
    </Panel>
  )
}

export function InspectionPanel({ app, isCurrent, busy, onConfirm, onAdvance, onEditFacts }) {
  const [acknowledged, setAcknowledged] = useState(false)
  const sub = app.submission
  if (!sub) return <Unavailable />
  const locked = app.stage === 'ready_to_submit'
  const { route } = sub
  return (
    <div className="space-y-6">
      <Panel icon="file-check-2" title="Permit route" aside={sub.rules_version}>
        <div>
          <div className="text-sm font-semibold text-ink">
            {route.label}
            {route.conditions.length > 0 && ' is possible if:'}
          </div>
          {route.conditions.length > 0 && (
            <ul className="text-xs text-ink-2 list-disc pl-4 mt-2 space-y-1">
              {route.conditions.map((c) => (
                <li key={c}>{c}</li>
              ))}
            </ul>
          )}
          <p className="text-xs text-ink-2 mt-2">
            {route.id === 'self_certified'
              ? 'If a condition does not hold, the ordinary building permit applies.'
              : 'The plan is outside the low-risk and medium-risk classes that can be self-certified.'}
          </p>
          <Sources sources={route.sources} />
        </div>
      </Panel>

      <Panel
        icon="files"
        title="Documents to have ready"
        aside={sub.unconfirmed ? `${sub.unconfirmed} NOT CONFIRMED` : 'ALL CONFIRMED'}
      >
        <p className="text-xs text-ink-2">
          Tick each one when you have it, or when it does not apply. This is your own confirmation; nobody checks
          the documents here.
        </p>
        <ul className="divide-y divide-line">
          {sub.documents.map((d) => (
            <li key={d.id} className="py-3 first:pt-0">
              <label className="flex items-start gap-3 text-xs text-ink">
                <input
                  type="checkbox"
                  className="mt-0.5"
                  checked={d.confirmed}
                  disabled={locked || Boolean(busy)}
                  onChange={(e) => onConfirm(d.id, e.target.checked)}
                />
                <span>
                  {d.label}
                  {d.only_if && <span className="text-ink-2"> (only if {d.only_if})</span>}
                </span>
              </label>
              <div className="pl-7">
                {d.missing_facts.length > 0 && (
                  <button type="button" onClick={onEditFacts} className="text-[11px] text-accent underline mt-1">
                    Enter {d.missing_facts.map(factLabel).join(', ').toLowerCase()} to settle this
                  </button>
                )}
                <Sources sources={d.sources} />
              </div>
            </li>
          ))}
        </ul>
        <details className="border-t border-line pt-3">
          <summary className="text-xs font-semibold text-ink cursor-pointer">
            Clearances that depend on the site ({sub.clearances.length} to look through)
          </summary>
          <p className="text-xs text-ink-2 mt-2">
            The plan facts do not say where the plot is, so none of these is ruled in or out.
          </p>
          <ul className="divide-y divide-line mt-2">
            {sub.clearances.map((c) => (
              <li key={c.id} className="py-2 text-xs">
                <span className="text-ink">{c.when}</span>
                <span className="block text-ink-2">{c.authority}</span>
                <Sources sources={c.sources} />
              </li>
            ))}
          </ul>
        </details>
      </Panel>

      <Panel icon="eye" title="Site verification and plinth inspection">
        <div className="text-xs text-ink-2">
          {sub.site_verification.text}
          <Sources sources={sub.site_verification.sources} />
        </div>
        {sub.steps.length > 0 && (
          <ol className="divide-y divide-line border-t border-line">
            {sub.steps.map((s) => (
              <li key={s.route + s.text} className="py-3 text-xs text-ink">
                {route.id === 'self_certified' && s.route !== 'any' && (
                  <span className="font-semibold">
                    {s.route === 'permit' ? 'Ordinary permit: ' : 'Self-certified: '}
                  </span>
                )}
                {s.text}
                <Sources sources={s.sources} />
              </li>
            ))}
          </ol>
        )}
        {sub.gap && (
          <Notice tone="warn" title="Procedure not sourced">
            {sub.gap}
          </Notice>
        )}
        <NotApplied items={sub.not_applied} />
        {isCurrent && !app.scrutiny_stale && (
          <div className="space-y-3 pt-4 border-t border-line">
            {sub.unconfirmed > 0 && (
              <Acknowledge checked={acknowledged} onChange={setAcknowledged}>
                Continue with {plural(sub.unconfirmed, 'document')} not confirmed. The package says so.
              </Acknowledge>
            )}
            <Button
              variant={sub.unconfirmed ? 'outline' : 'primary'}
              iconRight="arrow-right"
              loading={busy === 'advance'}
              disabled={Boolean(busy) || (sub.unconfirmed > 0 && !acknowledged)}
              onClick={() => onAdvance({ acknowledge_unconfirmed_items: sub.unconfirmed > 0 })}
            >
              CONTINUE
            </Button>
          </div>
        )}
      </Panel>
    </div>
  )
}

export function ReadyPanel({ app, busy, onDownloadPackage, onDownloadPdf }) {
  const outstanding = app.queries.filter((q) => q.status !== 'resolved')
  const unconfirmed = (app.submission?.documents || []).filter((d) => !d.confirmed)
  return (
    <div className="space-y-6">
      <Verdict result={app.latest_result} reportId={app.latest_report_id} />
      <Panel icon="file-check" title="Take it to the local body">
        <p className="text-xs text-ink-2">
          This application stays here: nothing has been sent to K-SMART or the local body. Use the package while you
          fill in the official application. It is a self-assessment, and the local body decides on the permit.
        </p>
        {outstanding.length > 0 && (
          <Notice tone="warn" title={`${plural(outstanding.length, 'open query', 'open queries')} acknowledged`}>
            {outstanding.map((q) => q.parameter).join(', ')}
          </Notice>
        )}
        {unconfirmed.length > 0 && (
          <Notice tone="warn" title={`${plural(unconfirmed.length, 'document')} not confirmed`}>
            {unconfirmed.map((d) => d.label).join('; ')}
          </Notice>
        )}
        {app.fee_estimate && (
          <p className="text-xs text-ink">
            Estimated fees: <strong>{range(app.fee_estimate)}</strong>
          </p>
        )}
        <div className="flex flex-wrap gap-2">
          <Button
            icon="download"
            loading={busy === 'package'}
            disabled={Boolean(busy) || app.scrutiny_stale}
            onClick={onDownloadPackage}
          >
            DOWNLOAD PACKAGE (JSON)
          </Button>
          <Button
            variant="outline"
            icon="file-down"
            loading={busy === 'pdf'}
            disabled={Boolean(busy) || app.scrutiny_stale}
            onClick={onDownloadPdf}
          >
            DOWNLOAD REPORT (PDF)
          </Button>
        </div>
      </Panel>
    </div>
  )
}
