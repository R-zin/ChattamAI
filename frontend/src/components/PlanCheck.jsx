import React, { useEffect, useState } from 'react'
import Icon from './Icon.jsx'
import Pill from './Pill.jsx'
import { toast } from './Toast.jsx'
import { Button, Card, CardHeader, CardTitle, CardContent, Slider } from './ui/index.js'
import { evaluatePlanFactsV2 } from '../data.js'

// Results of one engine run. Every limit shown here comes from the backend
// engine (app/rules), which reads the sourced KPBR / KMBR tables. Nothing here
// hard-codes a rule.

export const RESULT = {
  pass: {
    title: 'NO ISSUES FOUND IN THE CHECKS RUN',
    icon: 'check',
    box: 'bg-surface border-ink',
    badge: 'border-ink bg-accent text-on-accent',
    pill: ['pill-ok', 'NO ISSUES'],
  },
  fail: {
    title: 'ISSUES FOUND: REVISE BEFORE APPLYING',
    icon: 'alert-triangle',
    box: 'bg-danger/10 border-danger/40',
    badge: 'border-danger bg-danger/10 text-danger',
    pill: ['pill-danger', 'ISSUES'],
  },
  incomplete: {
    title: 'INCOMPLETE: MORE INFORMATION NEEDED',
    icon: 'info',
    box: 'bg-warn/10 border-warn/40',
    badge: 'border-warn bg-warn/10 text-warn',
    pill: ['pill-warn', 'INCOMPLETE'],
  },
}

const CHECK = {
  pass: ['pill-ok', 'PASS'],
  fail: ['pill-danger', 'ISSUE'],
  needs_input: ['pill-warn', 'NEEDS INPUT'],
  not_applicable: ['pill-info', 'N/A'],
}

export const statusOf = (ev) =>
  ev?.status || (ev ? (ev.is_compliant ? 'pass' : 'fail') : null)

export function formatValue(value, unit) {
  if (value === null || value === undefined) return '—'
  if (unit === 'ratio') return Number(value).toFixed(2)
  if (unit === '%') return `${Number(value).toFixed(1)} %`
  return `${value} ${unit || ''}`.trim()
}

export function requirementText(check) {
  if (check.status === 'not_applicable') return 'Does not apply'
  if (check.required_value === null || check.required_value === undefined) return 'See note'
  const word = check.comparison === 'min' ? 'Min' : 'Max'
  return `${word} ${formatValue(check.required_value, check.unit)}`
}

const checkById = (ev, id) => (ev?.checks || []).find((c) => c.id === id)

function minBaseline(ev, id) {
  const c = checkById(ev, id)
  return c && c.required_value != null && c.status !== 'not_applicable'
    ? `Min: ${c.required_value} m`
    : null
}


export function ChecksTable({ evaluation }) {
  const checks = evaluation?.checks || []
  return (
    <Card>
      <CardHeader>
        <CardTitle>
          <Icon name="file-check" />
          <span>Checks Run</span>
        </CardTitle>
        <span className="text-[9px] font-mono text-ink-3">
          {evaluation?.rules_version || ''}
        </span>
      </CardHeader>
      <div className="overflow-x-auto" tabIndex={0} role="region" aria-label="Checks table">
        <table className="w-full text-left text-xs border-collapse">
          <thead className="bg-surface-2 text-ink-3 font-mono text-[9px] uppercase border-b border-line">
            <tr>
              <th className="py-2.5 px-4">Check</th>
              <th className="py-2.5 px-3">Plan</th>
              <th className="py-2.5 px-3">Requirement</th>
              <th className="py-2.5 px-4 text-right">Status</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-line">
            {checks.map((c) => {
              const [kind, label] = CHECK[c.status] || CHECK.not_applicable
              const explain =
                c.status === 'fail' ||
                c.status === 'needs_input' ||
                (c.status === 'pass' && c.required_value == null)
              return (
                <React.Fragment key={c.id}>
                  <tr className="hover:bg-surface-2 transition-colors">
                    <td className="py-2.5 px-4 font-semibold text-ink">
                      {c.parameter}
                      <div className="text-[9px] mono text-ink-3 font-normal mt-0.5">
                        {c.rule_reference}
                      </div>
                    </td>
                    <td className="py-2.5 px-3 text-ink-2 mono">
                      {formatValue(c.actual_value, c.unit)}
                    </td>
                    <td className="py-2.5 px-3 text-ink-2 mono">{requirementText(c)}</td>
                    <td className="py-2.5 px-4 text-right">
                      <Pill kind={kind}>{label}</Pill>
                    </td>
                  </tr>
                  {explain && c.detail && (
                    <tr>
                      <td colSpan="4" className="pb-2.5 px-4 text-[11px] text-ink-2">
                        {c.detail}
                      </td>
                    </tr>
                  )}
                </React.Fragment>
              )
            })}
            {checks.length === 0 && (
              <tr>
                <td colSpan="4" className="py-6 text-center text-ink-2 mono text-xs">
                  The backend returned no checks for this plan.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
      {evaluation?.not_checked?.length > 0 && (
        <CardContent className="border-t border-line">
          <div className="text-ink-3 text-[9px] uppercase mono mb-1.5 font-semibold">
            Not checked
          </div>
          <ul className="text-[11px] text-ink-2 space-y-0.5 list-disc pl-4">
            {evaluation.not_checked.map((item) => (
              <li key={item}>{item}</li>
            ))}
          </ul>
        </CardContent>
      )}
    </Card>
  )
}

export function ProvisionsApplied({ evaluation }) {
  const applied = evaluation?.applied_concessions || []
  const eligible = evaluation?.concessions_eligible || []
  return (
    <Card>
      <CardHeader>
        <CardTitle>
          <Icon name="shield-check" />
          <span>Provisions Applied</span>
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-2">
        {applied.length > 0 ? (
          applied.map((c, i) => (
            <div
              key={i}
              className="text-xs p-2.5 bg-surface-2 border border-line text-ink flex items-center gap-2 mono"
            >
              <Icon name="check" className="text-ink shrink-0" />
              <span>{c}</span>
            </div>
          ))
        ) : (
          <div className="text-xs text-ink-3 italic mono">
            General limits applied; no relaxation used.
          </div>
        )}
        {eligible.map((c, i) => (
          <div key={`e${i}`} className="text-xs p-2.5 border border-line text-ink-2">
            May also apply: {c}
          </div>
        ))}
      </CardContent>
    </Card>
  )
}

export function SuggestedChanges({ remediations }) {
  if (!remediations?.length) return null
  return (
    <Card>
      <CardHeader>
        <CardTitle>
          <Icon name="settings" />
          <span>Suggested Changes</span>
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-3">
        {remediations.map((r, i) => (
          <div key={i} className="p-3 bg-surface-2 border border-line space-y-1.5">
            <div className="flex items-center justify-between text-xs font-semibold text-ink mono">
              <span>{r.parameter}</span>
              <span className="text-[9px] mono text-danger">{r.deficit_summary}</span>
            </div>
            <p className="text-xs text-ink-2 leading-relaxed">{r.action}</p>
            {r.target_value && (
              <div className="text-[10px] mono text-ink pt-1">
                Target: {r.target_value}
              </div>
            )}
          </div>
        ))}
      </CardContent>
    </Card>
  )
}

const SIM_FIELDS = [
  'front_setback_m',
  'rear_setback_m',
  'side_setback_1_m',
  'side_setback_2_m',
  'building_height_m',
  'ground_coverage_sqm',
]

// What-if simulator: every change is re-evaluated by the backend; nothing is
// saved to the application.
export function WhatIfSimulator({ facts, evaluation }) {
  const [simFacts, setSimFacts] = useState(facts)
  const [simEvaluation, setSimEvaluation] = useState(evaluation)
  const [simulating, setSimulating] = useState(false)
  useEffect(() => {
    setSimFacts(facts)
    setSimEvaluation(evaluation)
  }, [facts, evaluation])
  const simStatus = statusOf(simEvaluation)

  const updateSimParam = async (param, value) => {
    const updated = { ...simFacts, [param]: parseFloat(value) }
    setSimFacts(updated)
    setSimulating(true)
    try {
      setSimEvaluation(await evaluatePlanFactsV2(updated))
    } catch (err) {
      toast(err.message || 'Could not evaluate these values', 'danger')
    } finally {
      setSimulating(false)
    }
  }

  const resetSimulation = () => {
    setSimFacts(facts)
    setSimEvaluation(evaluation)
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>
          <Icon name="activity" />
          <span>What-If Simulator</span>
        </CardTitle>
        <div className="flex items-center gap-2">
          {simStatus && (
            <Pill kind={RESULT[simStatus].pill[0]}>
              {simulating ? 'CHECKING…' : RESULT[simStatus].pill[1]}
            </Pill>
          )}
          <Button
            variant="ghost"
            size="sm"
            onClick={resetSimulation}
            icon="refresh-cw"
            aria-label="Reset simulation parameters"
          >
            RESET
          </Button>
        </div>
      </CardHeader>
      <CardContent className="space-y-5">
        <div className="grid grid-cols-1 md:grid-cols-2 gap-5">
          {[
            ['Front Setback', 'front_setback_m', 'front_yard', 0, 12],
            ['Rear Setback', 'rear_setback_m', 'rear_yard', 0, 8],
            ['Side Setback 1', 'side_setback_1_m', 'side_yard_1', 0, 8],
            ['Side Setback 2', 'side_setback_2_m', 'side_yard_2', 0, 8],
          ]
            .filter(([, field]) => simFacts[field] != null)
            .map(([label, field, id, min, max]) => (
            <Slider
              key={field}
              label={label}
              value={simFacts[field]}
              min={min}
              max={max}
              step={0.1}
              unit="m"
              baseline={minBaseline(simEvaluation, id)}
              onChange={(v) => updateSimParam(field, v)}
            />
          ))}
          {simFacts.building_height_m != null && (
            <Slider
              label="Building Height"
              value={simFacts.building_height_m}
              min={3}
              max={40}
              step={0.5}
              unit="m"
              onChange={(v) => updateSimParam('building_height_m', v)}
            />
          )}
          {simFacts.ground_coverage_sqm != null && (
            <Slider
              label="Ground Coverage"
              value={simFacts.ground_coverage_sqm}
              min={10}
              max={Math.max(simFacts.plot_area_sqm, simFacts.ground_coverage_sqm)}
              step={1}
              unit="m²"
              baseline={
                simEvaluation?.max_coverage_percent != null
                  ? `Max: ${simEvaluation.max_coverage_percent} %`
                  : null
              }
              onChange={(v) => updateSimParam('ground_coverage_sqm', v)}
            />
          )}
        </div>
        {SIM_FIELDS.some((f) => simFacts[f] == null) && (
          <p className="text-[11px] text-ink-3">
            Facts the plan does not state are not simulated. Enter them in
            the facts review first.
          </p>
        )}

        <div className="pt-3 border-t border-line grid grid-cols-3 gap-3 text-center">
          <div className="p-2.5 bg-surface-2 border border-line">
            <div className="text-[9px] mono text-ink-3 uppercase">Coverage</div>
            <div className="text-xs font-bold mono text-ink mt-0.5">
              {formatValue(simEvaluation?.coverage_percent, '%')}
            </div>
          </div>
          <div className="p-2.5 bg-surface-2 border border-line">
            <div className="text-[9px] mono text-ink-3 uppercase">FSI</div>
            <div className="text-xs font-bold mono text-ink mt-0.5">
              {formatValue(simEvaluation?.fsi_actual, 'ratio')}
            </div>
          </div>
          <div className="p-2.5 bg-surface-2 border border-line">
            <div className="text-[9px] mono text-ink-3 uppercase">Issues</div>
            <div
              className={`text-xs font-bold mono mt-0.5 ${
                simEvaluation?.violations?.length > 0 ? 'text-danger' : 'text-ink'
              }`}
            >
              {simEvaluation?.violations?.length || 0}
            </div>
          </div>
        </div>
      </CardContent>
    </Card>
  )
}
