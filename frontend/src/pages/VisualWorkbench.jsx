import React, { useState, useRef } from 'react'
import { Header } from '../components/AppShell.jsx'
import { AppFooter } from '../components/Shared.jsx'
import Icon from '../components/Icon.jsx'
import { toast } from '../components/Toast.jsx'
import Pill from '../components/Pill.jsx'
import VerificationAuditBadge from '../components/VerificationAuditBadge.jsx'
import FactsReview from '../components/FactsReview.jsx'
import {
  Button,
  Card,
  CardHeader,
  CardTitle,
  CardContent,
  Modal,
  Slider,
  EmptyState,
} from '../components/ui/index.js'
import {
  checkPdfV2,
  checkFactsV2,
  exportFactsReportV2,
  exportKSmartV2,
  evaluatePlanFactsV2,
} from '../data.js'

// Every limit shown on this page comes from the backend engine (app/rules),
// which reads the sourced KPBR / KMBR tables. Nothing here hard-codes a rule.

const RESULT = {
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

const SIM_FIELDS = [
  'front_setback_m',
  'rear_setback_m',
  'side_setback_1_m',
  'side_setback_2_m',
  'building_height_m',
  'ground_coverage_sqm',
]

const checkById = (ev, id) => (ev?.checks || []).find((c) => c.id === id)

function minBaseline(ev, id) {
  const c = checkById(ev, id)
  return c && c.required_value != null && c.status !== 'not_applicable'
    ? `Min: ${c.required_value} m`
    : null
}

// Where a fact came from, when it was not read straight off the drawing.
const SOURCE_NOTE = {
  entered: 'entered',
  'vision model': 'read by AI',
  'title block keyword': 'guessed',
}

function Fact({ label, children, missing, source }) {
  const note = !missing && SOURCE_NOTE[source]
  return (
    <div className="p-3 bg-surface-2 border border-line">
      <div className="text-ink-3 text-[9px] uppercase mono">
        {label}
        {note && <span className="normal-case text-ink-2"> · {note}</span>}
      </div>
      <div className={`mt-1 mono ${missing ? 'text-ink-3 italic' : 'font-semibold text-ink'}`}>
        {missing ? 'Not stated' : children}
      </div>
    </div>
  )
}

const GROUP_NAMES = {
  panchayat: 'Grama panchayat (KPBR)',
  municipality: 'Municipality (KMBR)',
}

export default function VisualWorkbench() {
  const fileRef = useRef(null)
  const [file, setFile] = useState(null)
  const [drag, setDrag] = useState(false)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState(null)
  const [auditResult, setAuditResult] = useState(null)
  const [exportModal, setExportModal] = useState(null)
  // Facts review form: { facts, sources, needed, message } or null.
  const [review, setReview] = useState(null)
  const [checkingFacts, setCheckingFacts] = useState(false)

  // What-if simulator: every change is re-evaluated by the backend.
  const [simFacts, setSimFacts] = useState(null)
  const [simEvaluation, setSimEvaluation] = useState(null)
  const [simulating, setSimulating] = useState(false)

  const evaluation = auditResult?.evaluation || null
  const status = auditResult?.status || statusOf(evaluation)
  const facts = auditResult?.plan_facts || null
  const sources = auditResult?.fact_sources || {}

  const showResult = (res) => {
    setAuditResult(res)
    setSimFacts(res.plan_facts)
    setSimEvaluation(res.evaluation || null)
  }

  const handleFileDrop = (e) => {
    e.preventDefault()
    setDrag(false)
    const f = e.dataTransfer.files?.[0]
    if (f && /\.pdf$/i.test(f.name)) {
      setFile(f)
      setError(null)
    } else {
      setError('Please upload a valid architectural drawing PDF.')
    }
  }

  const handleFileSelect = (e) => {
    const f = e.target.files?.[0]
    if (f && /\.pdf$/i.test(f.name)) {
      setFile(f)
      setError(null)
    }
  }

  const runAudit = async () => {
    if (!file) return
    setLoading(true)
    setError(null)
    setReview(null)
    try {
      showResult(await checkPdfV2(file))
      toast('Plan checked.', 'ok')
    } catch (err) {
      const missing = err.status === 422 ? err.detail?.missing_facts : null
      if (Array.isArray(missing)) {
        // The drawing does not state something every check needs: ask for it.
        setAuditResult(null)
        setReview({
          facts: err.detail.extracted || {},
          sources: err.detail.fact_sources || {},
          needed: missing,
          message: err.message,
        })
        toast('Some facts are not on the drawing. Enter them to check the plan.', 'warn')
      } else {
        setError(err.message || 'Check failed')
        toast(`Check failed: ${err.message}`, 'danger')
      }
    } finally {
      setLoading(false)
    }
  }

  const openReview = () => {
    setReview(
      auditResult
        ? {
            facts: auditResult.plan_facts,
            sources,
            needed: evaluation?.missing_facts || [],
            message: null,
          }
        : { facts: {}, sources: {}, needed: [], message: null }
    )
  }

  const checkReviewedFacts = async ({ facts: reviewed, factSources }) => {
    setCheckingFacts(true)
    try {
      showResult(
        await checkFactsV2({ facts: reviewed, factSources, documentName: file?.name || null })
      )
      setReview(null)
      setError(null)
      toast('Checked with the reviewed facts.', 'ok')
    } catch (err) {
      toast(`Check failed: ${err.message}`, 'danger')
    } finally {
      setCheckingFacts(false)
    }
  }

  const handleDownloadPdf = async () => {
    if (!auditResult) return
    try {
      toast('Generating the self-assessment PDF…', 'ok')
      await exportFactsReportV2({
        facts: auditResult.plan_facts,
        factSources: sources,
        documentName: file?.name || null,
      })
      toast('Self-assessment PDF downloaded.', 'ok')
    } catch (err) {
      toast(err.message || 'Export error', 'danger')
    }
  }

  const handleExportJson = async () => {
    if (!auditResult || !evaluation) {
      toast('No evaluation to export.', 'danger')
      return
    }
    try {
      const res = await exportKSmartV2({
        facts: auditResult.plan_facts,
        evaluation,
        remediations: auditResult.remediations,
      })
      setExportModal(res)
    } catch (err) {
      toast(err.message || 'Export failed', 'danger')
    }
  }

  const updateSimParam = async (param, value) => {
    if (!simFacts) return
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
    if (!auditResult) return
    setSimFacts(auditResult.plan_facts)
    setSimEvaluation(evaluation)
    toast('Simulator reset to the checked values.', 'ok')
  }

  const handleDownloadJson = () => {
    if (!exportModal) return
    const blob = new Blob([JSON.stringify(exportModal, null, 2)], {
      type: 'application/json',
    })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `self-assessment-${file?.name?.replace(/\.pdf$/i, '') || 'plan'}.json`
    document.body.appendChild(a)
    a.click()
    document.body.removeChild(a)
    URL.revokeObjectURL(url)
    toast('JSON downloaded.', 'ok')
  }

  const meta = status ? RESULT[status] : null
  const simStatus = statusOf(simEvaluation)
  const checks = evaluation?.checks || []
  const applied = evaluation?.applied_concessions || auditResult?.applied_concessions || []
  const eligible = evaluation?.concessions_eligible || auditResult?.eligible_concessions || []

  return (
    <div className="min-h-screen flex flex-col bg-bg text-ink">
      <Header
        eyebrow="ARCHITECTURAL PDF CHECK"
        title="PDF Visual Workbench"
        subtitle="Reads the area statement and checks coverage, FSI, yards and parking against KPBR / KMBR 2019 as amended. Advisory self-assessment."
      />

      <div className="flex-1 p-6 md:p-8 max-w-7xl mx-auto w-full space-y-6">
        <Card>
          <CardContent>
            <div className="flex flex-col md:flex-row items-center gap-6">
              <div
                role="button"
                tabIndex={0}
                aria-label="Upload Architectural Drawing PDF"
                onDragOver={(e) => {
                  e.preventDefault()
                  setDrag(true)
                }}
                onDragLeave={() => setDrag(false)}
                onDrop={handleFileDrop}
                onClick={() => fileRef.current?.click()}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' || e.key === ' ') {
                    e.preventDefault()
                    fileRef.current?.click()
                  }
                }}
                className={`flex-1 w-full border-2 border-dashed p-6 flex flex-col items-center justify-center cursor-pointer transition-all focus-visible:ring-1 focus-visible:ring-accent focus-visible:outline-none relative overflow-hidden ${
                  drag ? 'border-ink bg-surface-2' : 'border-line hover:border-ink bg-inset'
                }`}
              >
                <input
                  ref={fileRef}
                  type="file"
                  accept=".pdf"
                  className="hidden"
                  onChange={handleFileSelect}
                  data-testid="workbench-file"
                />
                <div className="w-10 h-10 border border-line-strong bg-surface flex items-center justify-center mb-3">
                  <Icon name="file-text" className="text-xl text-ink" />
                </div>
                {file ? (
                  <div className="text-center relative z-10">
                    <div className="font-semibold text-ink text-sm mono">{file.name}</div>
                    <div className="text-xs text-ink-2 mono mt-1">
                      {(file.size / 1024).toFixed(1)} KB — READY TO CHECK
                    </div>
                  </div>
                ) : (
                  <div className="text-center relative z-10">
                    <div className="text-xs font-bold mono text-ink uppercase tracking-wider">
                      DROP ARCHITECTURAL DRAWING PDF HERE
                    </div>
                    <div className="text-[11px] mono text-ink-3 mt-1">
                      Supports A4/A3/A1/A0 sheets with an Area Statement schedule
                    </div>
                  </div>
                )}
              </div>

              <div className="flex flex-col gap-2.5 w-full md:w-64">
                <Button
                  variant="primary"
                  size="md"
                  fullWidth
                  loading={loading}
                  disabled={!file}
                  onClick={runAudit}
                  icon="check-circle"
                >
                  {loading ? 'Analyzing PDF...' : 'CHECK PLAN'}
                </Button>
                {file && (
                  <Button
                    variant="outline"
                    size="sm"
                    fullWidth
                    onClick={() => {
                      setFile(null)
                      setAuditResult(null)
                      setSimFacts(null)
                      setSimEvaluation(null)
                      setReview(null)
                    }}
                    icon="x"
                  >
                    CLEAR SELECTION
                  </Button>
                )}
                {!review && (
                  <Button variant="ghost" size="sm" fullWidth onClick={openReview} icon="plus-square">
                    {auditResult ? 'REVIEW FACTS' : 'ENTER FACTS BY HAND'}
                  </Button>
                )}
              </div>
            </div>

            {error && (
              <div
                role="alert"
                className="mt-4 p-3 bg-danger/10 border border-danger/40 text-danger text-xs mono flex items-center gap-2"
              >
                <Icon name="alert-triangle" className="text-base" />
                <span>{error}</span>
              </div>
            )}
          </CardContent>
        </Card>

        {review && (
          <FactsReview
            key={JSON.stringify(review.facts)}
            facts={review.facts}
            sources={review.sources}
            needed={review.needed}
            message={review.message}
            checking={checkingFacts}
            onSubmit={checkReviewedFacts}
            onCancel={() => setReview(null)}
          />
        )}

        {!auditResult && !loading && !review && (
          <EmptyState
            icon="drafting-compass"
            eyebrow="READY FOR ANALYSIS"
            title="Awaiting Architectural Blueprint"
            description="Upload an architectural drawing PDF with an Area Statement schedule to check coverage, FSI, yards and parking, and download an advisory self-assessment."
            actionLabel="SELECT PDF DRAWING"
            actionIcon="file-text"
            onAction={() => fileRef.current?.click()}
          />
        )}

        {auditResult && meta && (
          <div className="space-y-6">
            <div
              className={`p-5 border flex flex-col md:flex-row items-start md:items-center justify-between gap-4 text-ink ${meta.box}`}
            >
              <div className="flex items-center gap-3">
                <div
                  className={`w-9 h-9 border flex items-center justify-center shrink-0 ${meta.badge}`}
                >
                  <Icon name={meta.icon} className="text-lg" />
                </div>
                <div>
                  <h2 className="text-sm md:text-base font-bold mono tracking-tight uppercase">
                    {meta.title}
                  </h2>
                  <p className="text-xs text-ink-2 mt-0.5">{auditResult.executive_summary}</p>
                  {evaluation?.rules_version && (
                    <p className="text-[10px] mono text-ink-3 mt-1">
                      Rules: {evaluation.rules_version}. Advisory only; the local body decides
                      on the permit.
                    </p>
                  )}
                  {auditResult.verification && (
                    <div className="mt-3">
                      <VerificationAuditBadge verification={auditResult.verification} />
                    </div>
                  )}
                </div>
              </div>

              <div className="flex flex-wrap items-center gap-2 w-full md:w-auto">
                {status === 'incomplete' && !review && (
                  <Button variant="outline" size="sm" onClick={openReview} icon="plus-square">
                    ENTER MISSING FACTS
                  </Button>
                )}
                <Button variant="secondary" size="sm" onClick={handleDownloadPdf} icon="download">
                  DOWNLOAD PDF
                </Button>
                <Button variant="primary" size="sm" onClick={handleExportJson} icon="share-2">
                  JSON EXPORT
                </Button>
              </div>
            </div>

            <div className="grid grid-cols-1 lg:grid-cols-12 gap-6">
              <div className="lg:col-span-5 space-y-6">
                <Card>
                  <CardHeader>
                    <CardTitle>
                      <Icon name="layers" />
                      <span>Area Schedule Data</span>
                    </CardTitle>
                    <span className="text-[9px] mono text-ink-3">FACTS CHECKED</span>
                  </CardHeader>
                  <CardContent className="space-y-4">
                    <div className="grid grid-cols-2 gap-3 text-xs">
                      <Fact label="Local Body" source={sources.jurisdiction}>
                        {GROUP_NAMES[facts.jurisdiction] || facts.jurisdiction}
                      </Fact>
                      <Fact label="Occupancy" source={sources.occupancy}>
                        Group {facts.occupancy}
                        {facts.occupancy_subtype && (
                          <span className="text-ink-2 font-normal ml-1">
                            ({facts.occupancy_subtype.replace(/_/g, ' ')})
                          </span>
                        )}
                      </Fact>
                      <Fact label="Plot Extent" source={sources.plot_area_sqm}>
                        {facts.plot_area_sqm} m²
                        <span className="text-ink-2 font-normal ml-1">
                          ({(facts.plot_area_sqm / 40.4686).toFixed(2)} cents)
                        </span>
                      </Fact>
                      <Fact label="Built-up Area" source={sources.built_up_area_sqm}>
                        {facts.built_up_area_sqm} m²
                      </Fact>
                      <Fact
                        label="Total Floor Area"
                        missing={facts.total_floor_area_sqm == null}
                        source={sources.total_floor_area_sqm}
                      >
                        {facts.total_floor_area_sqm} m²
                      </Fact>
                      <Fact
                        label="Ground Coverage"
                        missing={facts.ground_coverage_sqm == null}
                        source={sources.ground_coverage_sqm}
                      >
                        {facts.ground_coverage_sqm} m²
                        <span className="text-ink-2 font-normal ml-1">
                          ({formatValue(evaluation?.coverage_percent, '%')})
                        </span>
                      </Fact>
                      <Fact label="FSI" missing={evaluation?.fsi_actual == null}>
                        {formatValue(evaluation?.fsi_actual, 'ratio')}
                        <span className="text-ink-2 font-normal ml-1">
                          {evaluation?.fsi_basis === 'built_up_area'
                            ? '(at most; from built-up area)'
                            : '(total floor area)'}
                        </span>
                      </Fact>
                      <Fact
                        label="Height"
                        missing={facts.building_height_m == null}
                        source={sources.building_height_m}
                      >
                        {facts.building_height_m} m
                      </Fact>
                      <Fact
                        label="Floors"
                        missing={facts.number_of_floors == null}
                        source={sources.number_of_floors}
                      >
                        {facts.number_of_floors}
                      </Fact>
                      {facts.jurisdiction === 'panchayat' && (
                        <Fact
                          label="Panchayat Category"
                          missing={!facts.panchayat_category}
                          source={sources.panchayat_category}
                        >
                          Category {facts.panchayat_category}
                        </Fact>
                      )}
                      <Fact
                        label="Dwelling Units"
                        missing={facts.dwelling_units == null}
                        source={sources.dwelling_units}
                      >
                        {facts.dwelling_units}
                      </Fact>
                      <Fact
                        label="Parking Provided"
                        missing={facts.parking_slots_provided == null}
                        source={sources.parking_slots_provided}
                      >
                        {facts.parking_slots_provided} spaces
                      </Fact>
                    </div>

                    <div className="pt-3 border-t border-line">
                      <div className="text-ink-3 text-[9px] uppercase mono mb-2 font-semibold">
                        Yards (narrowest distance)
                      </div>
                      <div className="grid grid-cols-4 gap-2 text-center text-xs">
                        {[
                          ['FRONT', facts.front_setback_m],
                          ['REAR', facts.rear_setback_m],
                          ['SIDE 1', facts.side_setback_1_m],
                          ['SIDE 2', facts.side_setback_2_m],
                        ].map(([label, value]) => (
                          <div key={label} className="p-2 bg-surface-2 border border-line">
                            <div className="text-[9px] mono text-ink-3">{label}</div>
                            {value == null ? (
                              <div className="text-ink-3 italic mt-0.5 mono">Not stated</div>
                            ) : (
                              <div className="font-bold text-ink mt-0.5 mono">{value} m</div>
                            )}
                          </div>
                        ))}
                      </div>
                    </div>
                  </CardContent>
                </Card>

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
              </div>

              <div className="lg:col-span-7 space-y-6">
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
                  <div className="overflow-x-auto">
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

                {auditResult.remediations?.length > 0 && (
                  <Card>
                    <CardHeader>
                      <CardTitle>
                        <Icon name="settings" />
                        <span>Suggested Changes</span>
                      </CardTitle>
                    </CardHeader>
                    <CardContent className="space-y-3">
                      {auditResult.remediations.map((r, i) => (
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
                )}

                {simFacts && (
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
                          Facts the plan does not state are not simulated. Enter them under
                          Review facts first.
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
                )}
              </div>
            </div>
          </div>
        )}

        <Modal
          isOpen={Boolean(exportModal)}
          onClose={() => setExportModal(null)}
          title="SELF-ASSESSMENT JSON EXPORT"
          subtitle="A structured copy of this self-assessment. Not an official K-SMART or Sanketham submission."
          footer={
            <>
              <Button variant="outline" size="sm" onClick={handleDownloadJson} icon="download">
                DOWNLOAD JSON
              </Button>
              <Button
                variant="primary"
                size="sm"
                onClick={() => {
                  navigator.clipboard.writeText(JSON.stringify(exportModal, null, 2))
                  toast('Copied the JSON to the clipboard.', 'ok')
                }}
                icon="files"
              >
                COPY JSON
              </Button>
              <Button variant="secondary" size="sm" onClick={() => setExportModal(null)}>
                CLOSE
              </Button>
            </>
          }
        >
          <div className="bg-bg p-4 border border-line font-mono text-[11px] text-ink max-h-96 overflow-auto">
            <pre>{JSON.stringify(exportModal, null, 2)}</pre>
          </div>
        </Modal>
      </div>

      <AppFooter />
    </div>
  )
}
