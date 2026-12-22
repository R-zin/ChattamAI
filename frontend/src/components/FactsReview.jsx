import React, { useState } from 'react'
import Icon from './Icon.jsx'
import Pill from './Pill.jsx'
import { Button, Card, CardHeader, CardTitle, CardContent } from './ui/index.js'
import {
  BUILDING,
  JURISDICTIONS,
  NUMERIC,
  OCCUPANCIES,
  REQUIRED_FACTS,
  SELECTS,
  SUBTYPES,
  YARDS,
  parseFacts,
  yardField,
} from '../planFacts.js'

// Review and correct the facts a check runs on. A blank field means "not
// stated": it is sent as null and the engine reports the checks that need it,
// so nothing here ever fills in a value the user did not give.

const SOURCE = {
  'area statement': ['pill-ok', 'FROM DRAWING'],
  'title block': ['pill-ok', 'FROM DRAWING'],
  OCR: ['pill-info', 'FROM OCR'],
  'vision model': ['pill-warn', 'READ BY AI: CHECK'],
  'title block keyword': ['pill-warn', 'GUESSED: CONFIRM'],
  entered: ['pill-info', 'ENTERED'],
}

const toText = (value) => {
  if (value === null || value === undefined) return ''
  if (Array.isArray(value)) return value.join(', ')
  return String(value)
}

function initialValues(facts) {
  const values = {}
  for (const field of [...REQUIRED_FACTS, 'panchayat_category', 'occupancy_subtype', ...Object.keys(NUMERIC)]) {
    values[field] = toText(facts?.[field])
  }
  values.adjoining_owner_consent =
    facts?.adjoining_owner_consent === true ? 'yes' : facts?.adjoining_owner_consent === false ? 'no' : ''
  return values
}

function SourceTag({ source, missing, required }) {
  if (missing) {
    return required ? <Pill kind="pill-danger">REQUIRED</Pill> : <Pill kind="pill-insufficient">NOT STATED</Pill>
  }
  const [kind, label] = SOURCE[source] || []
  return kind ? <Pill kind={kind}>{label}</Pill> : null
}

const inputClass = (bad) =>
  `w-full bg-inset border px-3 py-2 text-xs mono text-ink placeholder-ink-3 focus:outline-none focus:border-ink ${
    bad ? 'border-danger' : 'border-line-strong'
  }`

export default function FactsReview({
  facts,
  sources = {},
  needed = [],
  message = null,
  checking = false,
  submitLabel = 'CHECK WITH THESE FACTS',
  busyLabel = 'CHECKING…',
  onSubmit,
  onCancel,
}) {
  const [values, setValues] = useState(() => initialValues(facts))
  const [src, setSrc] = useState(() => ({ ...sources }))
  const [openings, setOpenings] = useState(() => ({
    stated: Array.isArray(facts?.yards_without_openings),
    walls: new Set(facts?.yards_without_openings || []),
  }))
  const [errors, setErrors] = useState({})
  const neededSet = new Set(needed)

  const set = (field, value) => {
    setValues((v) => ({ ...v, [field]: value }))
    setSrc((s) => ({ ...s, [field]: 'entered' }))
    setErrors((e) => ({ ...e, [field]: undefined }))
  }

  const submit = (e) => {
    e.preventDefault()
    const passthrough = {}
    for (const key of ['source_pdf_page', 'bounding_boxes']) {
      if (facts?.[key] != null) passthrough[key] = facts[key]
    }
    const parsed = parseFacts(values, openings, passthrough)
    const bad = Object.fromEntries(Object.entries(parsed.errors).filter(([, v]) => v))
    setErrors(bad)
    if (Object.keys(bad).length) return
    const factSources = {}
    for (const [field, value] of Object.entries(parsed.facts)) {
      if (value !== null && value !== undefined && src[field]) factSources[field] = src[field]
    }
    if (openings.stated && src.yards_without_openings) factSources.yards_without_openings = 'entered'
    onSubmit?.({ facts: parsed.facts, factSources })
  }

  const field = (name, label, control, { required = false } = {}) => {
    const missing = !String(values[name] ?? '').trim()
    const id = `fact-${name}`
    return (
      <div key={name} className="space-y-1">
        <div className="flex items-center justify-between gap-2">
          <label htmlFor={id} className="text-[10px] mono uppercase text-ink-2 font-semibold">
            {label}
            {neededSet.has(name) && missing && !required && (
              <span className="text-warn normal-case font-normal"> · needed by a check</span>
            )}
          </label>
          <SourceTag source={src[name]} missing={missing} required={required} />
        </div>
        {control(id)}
        {errors[name] && (
          <div className="text-[10px] mono text-danger" role="alert">
            {errors[name]}
          </div>
        )}
      </div>
    )
  }

  const numberInput = (name, unit) => (id) => (
    <div className="flex items-center gap-2">
      <input
        id={id}
        inputMode="decimal"
        value={values[name]}
        placeholder="Not stated"
        onChange={(e) => set(name, e.target.value)}
        className={inputClass(errors[name])}
      />
      {unit && <span className="text-[10px] mono text-ink-3 w-6">{unit}</span>}
    </div>
  )

  const select = (name, options, blank) => (id) => (
    <select
      id={id}
      value={values[name]}
      onChange={(e) => set(name, e.target.value)}
      className={inputClass(errors[name])}
    >
      <option value="">{blank}</option>
      {options.map(([v, l]) => (
        <option key={v} value={v}>
          {l}
        </option>
      ))}
    </select>
  )

  const subtypes = SUBTYPES[values.occupancy] || []

  return (
    <Card>
      <CardHeader>
        <CardTitle>
          <Icon name="file-check-2" />
          <span>Review Plan Facts</span>
        </CardTitle>
        <span className="text-[9px] mono text-ink-3">BLANK = NOT STATED</span>
      </CardHeader>
      <CardContent>
        <form onSubmit={submit} className="space-y-6" aria-label="Review plan facts">
          <p className="text-xs text-ink-2">
            {message ||
              'Correct anything the drawing was misread on and fill in what it does not state. Leave a field blank if you do not know it: the checks that need it will say so instead of assuming a value.'}
          </p>

          <fieldset className="grid grid-cols-1 md:grid-cols-2 gap-4">
            <legend className="sr-only">Rulebook and occupancy</legend>
            {field(
              'jurisdiction',
              'Local body',
              select(
                'jurisdiction',
                JURISDICTIONS,
                'Not stated'
              ),
              { required: true }
            )}
            {field('occupancy', 'Occupancy group', select('occupancy', OCCUPANCIES, 'Not stated'), {
              required: true,
            })}
            {values.jurisdiction === 'panchayat' &&
              field(
                'panchayat_category',
                'Panchayat category',
                select(
                  'panchayat_category',
                  SELECTS.panchayat_category,
                  'Not stated'
                )
              )}
            {subtypes.length > 0 &&
              field(
                'occupancy_subtype',
                'Kind of building',
                select('occupancy_subtype', subtypes, 'None of these / not stated')
              )}
          </fieldset>

          <fieldset className="grid grid-cols-1 md:grid-cols-2 gap-4 pt-4 border-t border-line">
            <legend className="text-[10px] mono uppercase text-ink-3 font-semibold mb-2">Building</legend>
            {BUILDING.map(([name, label, , unit]) =>
              field(name, label, numberInput(name, unit), { required: REQUIRED_FACTS.includes(name) })
            )}
          </fieldset>

          <fieldset className="pt-4 border-t border-line space-y-3">
            <legend className="text-[10px] mono uppercase text-ink-3 font-semibold mb-2">
              Yards (open space to the plot boundary)
            </legend>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              {YARDS.flatMap(([yard, label]) => [
                field(yardField(yard, false), `${label}: narrowest`, numberInput(yardField(yard, false), 'm')),
                field(yardField(yard, true), `${label}: average`, numberInput(yardField(yard, true), 'm')),
              ])}
            </div>

            <div className="space-y-2">
              <label className="flex items-center gap-2 text-xs text-ink">
                <input
                  type="checkbox"
                  checked={openings.stated}
                  onChange={(e) => {
                    setOpenings((o) => ({ ...o, stated: e.target.checked }))
                    setSrc((s) => ({ ...s, yards_without_openings: 'entered' }))
                  }}
                />
                I know which rear and side walls have no doors or windows
                {neededSet.has('yards_without_openings') && !openings.stated && (
                  <span className="text-warn text-[10px] mono">· needed by a check</span>
                )}
              </label>
              {openings.stated && (
                <div className="flex flex-wrap gap-4 pl-6" role="group" aria-label="Walls with no openings">
                  {YARDS.filter(([y]) => y !== 'front').map(([yard, label]) => (
                    <label key={yard} className="flex items-center gap-2 text-xs text-ink-2">
                      <input
                        type="checkbox"
                        checked={openings.walls.has(yard)}
                        onChange={(e) => {
                          setOpenings((o) => {
                            const walls = new Set(o.walls)
                            if (e.target.checked) walls.add(yard)
                            else walls.delete(yard)
                            return { ...o, walls }
                          })
                        }}
                      />
                      {label} wall has no openings
                    </label>
                  ))}
                </div>
              )}
            </div>

            <div className="md:w-1/2">
              {field(
                'adjoining_owner_consent',
                'Written consent of the adjoining owner',
                select(
                  'adjoining_owner_consent',
                  SELECTS.adjoining_owner_consent,
                  'Not stated'
                )
              )}
            </div>
          </fieldset>

          <div className="flex flex-wrap gap-2 pt-4 border-t border-line">
            <Button type="submit" variant="primary" size="sm" loading={checking} icon="check-circle">
              {checking ? busyLabel : submitLabel}
            </Button>
            {onCancel && (
              <Button type="button" variant="outline" size="sm" onClick={onCancel} icon="x">
                CANCEL
              </Button>
            )}
          </div>
        </form>
      </CardContent>
    </Card>
  )
}
