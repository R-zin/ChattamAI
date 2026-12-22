// The plan facts the engine reads (app/rules/models.py PlanFacts): labels, choices
// and form parsing, shared by the facts review form, query answers and timeline.

export const JURISDICTIONS = [
  ['panchayat', 'Grama panchayat (KPBR 2019)'],
  ['municipality', 'Municipality / corporation (KMBR 2019)'],
]

// Rule 25 groups (labels from app/rules/models.py OccupancyGroup).
export const OCCUPANCIES = [
  ['A1', 'A1 Residential (houses, flats)'],
  ['A2', 'A2 Special residential (lodging houses, hostels)'],
  ['B', 'B Educational'],
  ['C', 'C Medical / hospital'],
  ['D', 'D Assembly'],
  ['D1', 'D1 Recreational'],
  ['E', 'E Office'],
  ['F', 'F Mercantile / commercial'],
  ['G1', 'G1 Industrial-I'],
  ['G2', 'G2 Industrial-II'],
  ['G3', 'G3 Livestock / poultry farms'],
  ['H', 'H Storage'],
  ['I', 'I Hazardous'],
  ['J', 'J Multiplex complex'],
]

// Distinctions inside a group that change a rule value (OccupancySubtype).
export const SUBTYPES = {
  A2: [
    ['hostel', 'Hostel'],
    ['hostel_reduced', 'Hostel with an educational building, old age home, seminary, orphanage'],
  ],
  B: [
    ['school', 'School up to higher secondary / ITI'],
    ['higher_education', 'Higher education / other'],
  ],
  D: [
    ['assembly_hall', 'Wedding, community or exhibition hall, auditorium, convention centre'],
    ['worship', 'Used only for worship'],
    ['other_assembly', 'Other assembly building'],
  ],
  E: [['it_park', 'IT park']],
  G1: [
    ['pcb_white_category', 'Pollution Control Board white category'],
    ['other_industry', 'Other industry'],
  ],
  G3: [
    ['livestock_birds', 'Farm for birds'],
    ['livestock_animals', 'Farm for animals'],
  ],
}

export const REQUIRED_FACTS = ['jurisdiction', 'occupancy', 'plot_area_sqm', 'built_up_area_sqm']

// [field, label, kind, unit]; kind: number | int | list
export const BUILDING = [
  ['plot_area_sqm', 'Plot area', 'number', 'm²'],
  ['built_up_area_sqm', 'Built-up area (all floors)', 'number', 'm²'],
  ['total_floor_area_sqm', 'Total floor area (FSI basis)', 'number', 'm²'],
  ['ground_coverage_sqm', 'Covered (ground floor) area', 'number', 'm²'],
  ['building_height_m', 'Building height', 'number', 'm'],
  ['number_of_floors', 'Number of floors', 'int', ''],
  ['dwelling_units', 'Dwelling units', 'int', ''],
  ['dwelling_unit_floor_areas_sqm', 'Floor area of each unit (comma separated)', 'list', 'm²'],
  ['road_width_m', 'Access road width', 'number', 'm'],
  ['parking_slots_provided', 'Car parking spaces provided', 'int', ''],
]

export const YARDS = [
  ['front', 'Front'],
  ['rear', 'Rear'],
  ['side_1', 'Side 1'],
  ['side_2', 'Side 2'],
]
export const yardField = (yard, avg) =>
  yard.startsWith('side') ? `side_setback_${yard.slice(5)}${avg ? '_avg' : ''}_m` : `${yard}_setback${avg ? '_avg' : ''}_m`

export const NUMERIC = Object.fromEntries([
  ...BUILDING.map(([f, , kind]) => [f, kind]),
  ...YARDS.flatMap(([y]) => [
    [yardField(y, false), 'number'],
    [yardField(y, true), 'number'],
  ]),
])

export const SELECTS = {
  panchayat_category: [
    ['I', 'Category I'],
    ['II', 'Category II'],
  ],
  adjoining_owner_consent: [
    ['yes', 'Yes'],
    ['no', 'No'],
  ],
}

const UNITS = Object.fromEntries(BUILDING.map(([f, , , unit]) => [f, unit]))
for (const [y] of YARDS) for (const avg of [false, true]) UNITS[yardField(y, avg)] = 'm'

const LABELS = {
  jurisdiction: 'Local body',
  occupancy: 'Occupancy group',
  panchayat_category: 'Panchayat category',
  occupancy_subtype: 'Kind of building',
  yards_without_openings: 'Walls with no openings',
  adjoining_owner_consent: 'Written consent of the adjoining owner',
  ...Object.fromEntries(BUILDING.map(([f, label]) => [f, label])),
  ...Object.fromEntries(
    YARDS.flatMap(([y, label]) => [
      [yardField(y, false), `${label} yard, narrowest`],
      [yardField(y, true), `${label} yard, average`],
    ])
  ),
}

// Bookkeeping the backend stores beside the facts, not something a plan states.
export const isPlanFact = (field) => field !== 'source_pdf_page' && !field.startsWith('bounding_box')

export const factLabel = (field) => LABELS[field] || field.replace(/_/g, ' ')
export const factUnit = (field) => UNITS[field] || ''

const CHOICES = {
  jurisdiction: JURISDICTIONS,
  occupancy: OCCUPANCIES,
  panchayat_category: SELECTS.panchayat_category,
}

export function factText(field, value) {
  if (value === null || value === undefined) return 'not stated'
  if (typeof value === 'boolean') return value ? 'yes' : 'no'
  if (Array.isArray(value)) return value.length ? value.join(', ').replace(/_/g, ' ') : 'none'
  const choice = (CHOICES[field] || Object.values(SUBTYPES).flat()).find(([v]) => v === value)
  if (choice && typeof value === 'string') return choice[1]
  return `${value} ${factUnit(field)}`.trim()
}

// Parse one typed number (or list). Returns { value } or { error }.
export function parseNumber(field, text) {
  const kind = NUMERIC[field]
  const raw = String(text ?? '').trim()
  if (!raw) return { value: null }
  if (kind === 'list') {
    const parts = raw.split(/[,\s]+/).filter(Boolean).map(Number)
    return parts.some((n) => !Number.isFinite(n) || n <= 0) ? { error: 'Enter positive numbers' } : { value: parts }
  }
  const n = Number(raw)
  if (!Number.isFinite(n) || n < 0) return { error: 'Enter a number' }
  if (kind === 'int' && !Number.isInteger(n)) return { error: 'Enter a whole number' }
  return { value: n }
}

// Parse the form into PlanFacts (null = not stated) or return field errors.
export function parseFacts(values, openings, base = {}) {
  const facts = { ...base }
  const errors = {}
  for (const field of REQUIRED_FACTS) {
    if (!String(values[field] ?? '').trim()) errors[field] = 'Required'
  }
  for (const field of Object.keys(NUMERIC)) {
    const { value, error } = parseNumber(field, values[field])
    if (error) errors[field] = error
    else facts[field] = value
  }
  facts.jurisdiction = values.jurisdiction || null
  facts.occupancy = values.occupancy || null
  facts.panchayat_category =
    values.jurisdiction === 'panchayat' ? values.panchayat_category || null : null
  const subtypes = SUBTYPES[values.occupancy] || []
  facts.occupancy_subtype = subtypes.some(([v]) => v === values.occupancy_subtype)
    ? values.occupancy_subtype
    : null
  facts.adjoining_owner_consent =
    values.adjoining_owner_consent === 'yes' ? true : values.adjoining_owner_consent === 'no' ? false : null
  facts.yards_without_openings = openings.stated ? [...openings.walls] : null
  return { facts, errors }
}
