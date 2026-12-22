// Stage names and guidance for an application. The order comes from the backend
// (`stages` in every application), never from here.

export const STAGES = {
  start: { label: 'Start', title: 'Local body and occupancy' },
  documents: { label: 'Documents', title: 'Plan drawing and documents' },
  facts_review: { label: 'Facts review', title: 'Review the plan facts' },
  scrutiny: { label: 'Scrutiny', title: 'Run the rule checks' },
  queries: { label: 'Queries', title: 'Answer the queries' },
  fee_estimate: { label: 'Fee estimate', title: 'Estimate the fees' },
  inspection_readiness: { label: 'Inspection readiness', title: 'Documents and inspection' },
  ready_to_submit: { label: 'Ready to submit', title: 'Take the package to the local body' },
}

export const stageLabel = (stage) => STAGES[stage]?.label || String(stage).replace(/_/g, ' ')

// done | current | upcoming, with the label and glyph shown beside the colour.
export const STAGE_STATE = {
  done: { label: 'DONE', glyph: '✓', text: 'text-ok' },
  current: { label: 'CURRENT', glyph: '●', text: 'text-accent' },
  upcoming: { label: 'TO DO', glyph: '○', text: 'text-ink-3' },
}

export function stageState(stages, current, stage) {
  const at = stages.indexOf(current)
  const i = stages.indexOf(stage)
  return i < at ? 'done' : i === at ? 'current' : 'upcoming'
}

export const QUERY_STATUS = {
  open: ['pill-danger', 'OPEN'],
  answered: ['pill-warn', 'ANSWERED: RE-CHECK'],
  resolved: ['pill-ok', 'RESOLVED'],
}

export const rupees = (amount) =>
  `Rs ${Number(amount).toLocaleString('en-IN', { maximumFractionDigits: 2 })}`

export const plural = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`
