import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import React from 'react'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import VisualWorkbench from '../pages/VisualWorkbench.jsx'
import Reports from '../pages/Reports.jsx'
import Dashboard from '../pages/Dashboard.jsx'
import Results from '../pages/Results.jsx'
import Login from '../pages/Login.jsx'

// Pages talk to the real data layer; only the network is stubbed. Each test
// registers backend responses by path.
const ok = (body, status = 200) =>
  Promise.resolve({ ok: status < 400, status, json: () => Promise.resolve(body) })

let routes
beforeEach(() => {
  routes = {}
  vi.stubGlobal(
    'fetch',
    vi.fn((url) => {
      const path = String(url).split('?')[0]
      return path in routes ? ok(...[].concat(routes[path])) : ok({ detail: 'Not Found' }, 404)
    })
  )
  sessionStorage.clear()
})
afterEach(() => {
  vi.unstubAllGlobals()
})

const at = (path, element, pattern = path) =>
  render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path={pattern} element={element} />
      </Routes>
    </MemoryRouter>
  )

const REPORTS = [
  { report_id: 12, status: 'fail', violations: [{ severity: 'high' }], plan_text: 'Two storey house in Kochi', source: 'text', created_at: '2026-11-10T08:00:00' },
  { report_id: 11, status: 'pass', violations: [], plan_text: 'Single storey shed', source: 'upload', created_at: '2026-11-09T08:00:00' },
]

const RESULT = {
  report_id: 12,
  summary: 'Front setback is below the minimum.',
  extracted_facts: ['front setback: 1m', 'floors: 2'],
  violations: [
    {
      rule_reference: 'Rule 23(4)',
      severity: 'high',
      description: 'Front setback 1m is below the required 3m.',
      plan_value: '1 m',
      required_value: '3 m',
    },
  ],
  retrieved_rules: [{ source: 'kbr-2019.pdf', rule_id: '23(4)', excerpt: 'Front yard shall be 3 metres.', score: 0.82 }],
}

describe('Login', () => {
  it('renders the sign-in form with no demo affordances', async () => {
    routes['/auth/config'] = { registration_open: true, google_enabled: true }
    at('/login', <Login />)
    expect(screen.getByRole('button', { name: /sign in with password/i })).toBeInTheDocument()
    expect(screen.getByPlaceholderText('you@example.com')).toBeInTheDocument()
    expect(await screen.findByRole('button', { name: /sign in with google/i })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /demo credentials/i })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /guest/i })).not.toBeInTheDocument()
  })

  it('hides Google sign-in when the backend has it disabled', async () => {
    routes['/auth/config'] = { registration_open: true, google_enabled: false }
    at('/login', <Login />)
    await waitFor(() =>
      expect(screen.queryByRole('button', { name: /sign in with google/i })).not.toBeInTheDocument()
    )
  })
})

describe('VisualWorkbench', () => {
  it('renders the drop zone and an empty state without sample data', () => {
    at('/workbench', <VisualWorkbench />)
    expect(screen.getByText('PDF Visual Workbench')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /upload architectural drawing pdf/i })).toBeInTheDocument()
    expect(screen.getByText(/awaiting architectural blueprint/i)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /sample/i })).not.toBeInTheDocument()
  })

  it('shows the engine checks, including ones that need more information', async () => {
    routes['/api/v2/check/pdf'] = {
      status: 'incomplete',
      is_compliant: false,
      verdict: 'Incomplete: more information needed',
      executive_summary: 'No issues found in the checks that could be run, but 1 check needs more information.',
      plan_facts: {
        jurisdiction: 'panchayat',
        occupancy: 'A1',
        panchayat_category: null,
        plot_area_sqm: 250,
        built_up_area_sqm: 180,
        total_floor_area_sqm: null,
        ground_coverage_sqm: 100,
        building_height_m: 8,
        number_of_floors: 2,
        dwelling_units: null,
        front_setback_m: 3.2,
        rear_setback_m: 1.6,
        side_setback_1_m: 1.1,
        side_setback_2_m: 1.0,
      },
      evaluation: {
        status: 'incomplete',
        is_compliant: false,
        rules_version: 'KPBR 2019 as amended to 2025-10-29',
        coverage_percent: 40,
        max_coverage_percent: null,
        fsi_actual: 0.72,
        fsi_basis: 'built_up_area',
        violations: [],
        missing_facts: ['dwelling_units'],
        not_checked: ['Access width (Rule 28, Tables 7-8A)'],
        checks: [
          {
            id: 'coverage',
            parameter: 'Ground Coverage',
            status: 'pass',
            actual_value: 40,
            required_value: null,
            comparison: 'max',
            unit: '%',
            rule_reference: 'KPBR 2019 r.27(2), Table 6 (G.O.(P) No.54/2025/LSGD p.43-44)',
            detail: 'Category I panchayat: the limit is 65 %; Category II panchayat: the limit is 60 %.',
          },
          {
            id: 'parking',
            parameter: 'Car Parking Slots',
            status: 'needs_input',
            actual_value: 0,
            required_value: null,
            comparison: 'min',
            unit: 'slots',
            rule_reference: 'KPBR 2019 r.29(2), Table 9',
            detail: 'Table 9 sets parking only for apartments; give the number of dwelling units.',
          },
        ],
      },
      violations: [],
      remediations: [],
    }
    const { container } = at('/workbench', <VisualWorkbench />)
    const input = screen.getByTestId('workbench-file')
    fireEvent.change(input, {
      target: { files: [new File(['%PDF-1.4'], 'house.pdf', { type: 'application/pdf' })] },
    })
    fireEvent.click(screen.getByRole('button', { name: /check plan/i }))

    expect(await screen.findByText('INCOMPLETE: MORE INFORMATION NEEDED')).toBeInTheDocument()
    expect(screen.getByText('NEEDS INPUT')).toBeInTheDocument()
    expect(screen.getByText(/give the number of dwelling units/i)).toBeInTheDocument()
    expect(screen.getByText(/Category II panchayat: the limit is 60 %/)).toBeInTheDocument()
    expect(screen.getAllByText('Not stated').length).toBeGreaterThanOrEqual(2)
    expect(screen.getByText(/Access width/)).toBeInTheDocument()
    // No limit that the backend did not send, and no official-looking branding.
    expect(screen.queryByText(/Max: 65/)).not.toBeInTheDocument()
    expect(container.textContent).not.toMatch(/2\.75|COMPLIANT|K-Smart LSGD|Official LSGD/)
  })
})

describe('VisualWorkbench facts review', () => {
  const upload = () => {
    fireEvent.change(screen.getByTestId('workbench-file'), {
      target: { files: [new File(['%PDF-1.4'], 'house.pdf', { type: 'application/pdf' })] },
    })
    fireEvent.click(screen.getByRole('button', { name: /check plan/i }))
  }

  it('asks for facts the drawing does not state and re-checks with them', async () => {
    routes['/api/v2/check/pdf'] = [
      {
        detail: {
          message: 'The drawing does not state: occupancy. Enter these facts and check again.',
          missing_facts: ['occupancy'],
          extracted: { jurisdiction: 'panchayat', plot_area_sqm: 250, built_up_area_sqm: 180 },
          fact_sources: {
            jurisdiction: 'title block',
            plot_area_sqm: 'area statement',
            built_up_area_sqm: 'area statement',
          },
        },
      },
      422,
    ]
    routes['/api/v2/check/facts'] = {
      status: 'incomplete',
      is_compliant: false,
      verdict: 'Incomplete: more information needed',
      executive_summary: 'Checks need more information.',
      plan_facts: { jurisdiction: 'panchayat', occupancy: 'A1', plot_area_sqm: 250, built_up_area_sqm: 180 },
      fact_sources: { occupancy: 'entered', plot_area_sqm: 'area statement' },
      evaluation: { status: 'incomplete', checks: [], violations: [], missing_facts: ['front_setback_m'] },
      violations: [],
      remediations: [],
    }
    at('/workbench', <VisualWorkbench />)
    upload()

    expect(await screen.findByRole('form', { name: /review plan facts/i })).toBeInTheDocument()
    expect(screen.getByText(/does not state: occupancy/i)).toBeInTheDocument()
    expect(screen.getByLabelText(/plot area/i)).toHaveValue('250')
    // Nothing the drawing did not state is pre-filled.
    expect(screen.getByLabelText(/building height/i)).toHaveValue('')
    expect(screen.getAllByText('REQUIRED').length).toBe(1)

    fireEvent.change(screen.getByLabelText(/occupancy group/i), { target: { value: 'A1' } })
    fireEvent.click(screen.getByRole('button', { name: /check with these facts/i }))

    expect(await screen.findByText('INCOMPLETE: MORE INFORMATION NEEDED')).toBeInTheDocument()
    const call = fetch.mock.calls.find(([url]) => String(url).endsWith('/api/v2/check/facts'))
    const sent = JSON.parse(call[1].body)
    expect(sent.facts.occupancy).toBe('A1')
    expect(sent.facts.building_height_m).toBeNull()
    expect(sent.facts.yards_without_openings).toBeNull()
    expect(sent.fact_sources).toEqual({
      jurisdiction: 'title block',
      occupancy: 'entered',
      plot_area_sqm: 'area statement',
      built_up_area_sqm: 'area statement',
    })
    expect(sent.document_name).toBe('house.pdf')
    expect(screen.getByText(/· entered/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /enter missing facts/i })).toBeInTheDocument()
  })

  it('keeps the form open and says what is wrong with an entry', async () => {
    at('/workbench', <VisualWorkbench />)
    fireEvent.click(screen.getByRole('button', { name: /enter facts by hand/i }))
    fireEvent.change(screen.getByLabelText(/number of floors/i), { target: { value: '1.5' } })
    fireEvent.click(screen.getByRole('button', { name: /check with these facts/i }))
    expect(await screen.findByText('Enter a whole number')).toBeInTheDocument()
    expect(screen.getAllByText('Required').length).toBe(4)
    expect(fetch.mock.calls.some(([url]) => String(url).includes('/check/facts'))).toBe(false)
  })
})

describe('Reports', () => {
  it('lists persisted reports from the API, linked to their results', async () => {
    routes['/api/reports'] = [REPORTS]
    at('/reports', <Reports />)
    const link = await screen.findByRole('link', { name: /two storey house/i })
    expect(link).toHaveAttribute('href', '/results/12')
    expect(screen.getByText('2 REPORTS')).toBeInTheDocument()
  })

  it('labels incomplete and insufficient reports instead of passing them', async () => {
    routes['/api/reports'] = [
      [
        { report_id: 14, status: 'incomplete', violations: [], plan_text: 'Reviewed facts: villa.pdf' },
        { report_id: 13, status: 'insufficient', violations: [], plan_text: 'Empty index check' },
      ],
    ]
    const { container } = at('/reports', <Reports />)
    expect(await screen.findAllByText('NEEDS INPUT')).not.toHaveLength(0)
    expect(screen.getAllByText('INSUFFICIENT EVIDENCE')).not.toHaveLength(0)
    expect(container.textContent).not.toMatch(/NO ISSUES FOUND|COMPLIANT/)
  })

  it('shows the empty archive when there are no reports', async () => {
    routes['/api/reports'] = [[]]
    at('/reports', <Reports />)
    expect(await screen.findByText(/no historical reports/i)).toBeInTheDocument()
  })
})

describe('Dashboard', () => {
  it('computes metrics from real reports and health', async () => {
    routes['/api/reports'] = [REPORTS]
    routes['/api/health'] = { status: 'ok', index_size: 1234 }
    at('/', <Dashboard />)
    expect(await screen.findByText('50.0%')).toBeInTheDocument()
    expect(screen.getByText('1,234')).toBeInTheDocument()
    // Rendered twice (phone list + wide table); every copy links to the real report.
    const links = screen.getAllByRole('link', { name: /view assessment for two storey house/i })
    expect(links.length).toBeGreaterThan(0)
    for (const link of links) expect(link).toHaveAttribute('href', '/results/12')
  })

  it('shows an empty state when there are no assessments', async () => {
    routes['/api/reports'] = [[]]
    routes['/api/health'] = { status: 'ok', index_size: 0 }
    at('/', <Dashboard />)
    expect(await screen.findByText(/no recent plan checks/i)).toBeInTheDocument()
  })
})

describe('Results', () => {
  it('renders the result of the check that was just run', () => {
    sessionStorage.setItem('chattam.result', JSON.stringify(RESULT))
    at('/results', <Results />)
    expect(screen.getByText('Front setback is below the minimum.')).toBeInTheDocument()
    expect(screen.getByText('Rule 23(4)')).toBeInTheDocument()
    expect(screen.getByText('front setback')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /export audit pdf/i })).toBeInTheDocument()
  })

  it('loads a persisted report by id', async () => {
    routes['/api/reports/12'] = RESULT
    at('/results/12', <Results />, '/results/:id')
    expect(await screen.findByText('Assessment #12')).toBeInTheDocument()
    expect(screen.getByText('Front setback 1m is below the required 3m.')).toBeInTheDocument()
  })

  it('opens the clause drawer for a cited rule', async () => {
    sessionStorage.setItem('chattam.result', JSON.stringify(RESULT))
    at('/results', <Results />)
    fireEvent.click(screen.getByRole('button', { name: /inspect clause/i }))
    expect(await screen.findByRole('dialog', { name: /kbr clause evidence/i })).toBeInTheDocument()
  })

  it('shows an empty state instead of placeholder results when nothing was run', () => {
    at('/results', <Results />)
    expect(screen.getByText(/no assessment to show/i)).toBeInTheDocument()
    expect(screen.queryByText(/kakkanad/i)).not.toBeInTheDocument()
  })

  it('reports a failure to load a persisted report', async () => {
    at('/results/99', <Results />, '/results/:id')
    expect(await screen.findByText(/could not load report/i)).toBeInTheDocument()
  })
})
