import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import React from 'react'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import Applications from '../pages/Applications.jsx'
import ApplicationCase from '../pages/ApplicationCase.jsx'
import { ToastHost } from '../components/Toast.jsx'
import { eventText } from '../components/application/Timeline.jsx'
// An unedited GET /api/v2/applications/{id} response: a house after two
// scrutiny runs, with one failed yard and four checks that need a fact.
import SAVED from './application.json'

const BASE = '/api/v2/applications'
const ID = SAVED.application_id
const PATH = `${BASE}/${ID}`
const app = (changes = {}) => ({ ...structuredClone(SAVED), ...changes })

// Backend stub: `METHOD path` -> body, [body, status] or a function of the sent body.
let routes
beforeEach(() => {
  routes = {}
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url, opts = {}) => {
      const key = `${opts.method || 'GET'} ${String(url).split('?')[0]}`
      const sent = typeof opts.body === 'string' ? JSON.parse(opts.body) : opts.body
      let answer = key in routes ? routes[key] : [{ detail: 'Not Found' }, 404]
      if (typeof answer === 'function') answer = answer(sent)
      const [body, status] = Array.isArray(answer) && typeof answer[1] === 'number' ? answer : [answer, 200]
      return { ok: status < 400, status, json: async () => body, blob: async () => new Blob(['{}']) }
    })
  )
})
afterEach(() => vi.unstubAllGlobals())

const calls = (method, path) =>
  fetch.mock.calls
    .filter(([url, opts]) => (opts?.method || 'GET') === method && String(url).split('?')[0] === path)
    .map(([, opts]) => (typeof opts?.body === 'string' ? JSON.parse(opts.body) : opts?.body))

const open = (path = `/applications/${ID}`) =>
  render(
    <MemoryRouter initialEntries={[path]}>
      <ToastHost />
      <Routes>
        <Route path="/applications" element={<Applications />} />
        <Route path="/applications/:id" element={<ApplicationCase />} />
      </Routes>
    </MemoryRouter>
  )
const openCase = async (changes) => {
  routes[`GET ${PATH}`] = app(changes)
  const view = open()
  await screen.findByRole('heading', { level: 1, name: SAVED.title })
  return view
}
const stage = (name) => within(screen.getByRole('navigation', { name: /application stages/i })).getByRole('button', { name })
const button = (name) => screen.getByRole('button', { name })

describe('Applications list', () => {
  it('lists applications with their stage and result', async () => {
    routes[`GET ${BASE}`] = () => [[app({ stage: 'fee_estimate' }), app({ application_id: 9, title: 'Shop', latest_status: null })], 200]
    open('/applications')
    const link = await screen.findByRole('link', { name: SAVED.title })
    expect(link).toHaveAttribute('href', `/applications/${ID}`)
    expect(screen.getAllByText(/Fee estimate/)).not.toHaveLength(0)
    expect(screen.getByText('Stage 6 of 8')).toBeInTheDocument()
    expect(screen.getByText('VIOLATION')).toBeInTheDocument()
    expect(screen.getByText('Not run yet')).toBeInTheDocument()
    // The checks that have no application stay reachable.
    expect(screen.getByRole('link', { name: /quick check/i })).toHaveAttribute('href', '/new-check')
    expect(screen.getByRole('link', { name: /report archive/i })).toHaveAttribute('href', '/reports')
  })

  it('shows an empty state, and an error with a retry', async () => {
    routes[`GET ${BASE}`] = () => [[], 200]
    const { unmount } = open('/applications')
    expect(await screen.findByText('No applications')).toBeInTheDocument()
    unmount()
    routes[`GET ${BASE}`] = [{ detail: 'database is down' }, 503]
    open('/applications')
    expect(await screen.findByText('database is down')).toBeInTheDocument()
    routes[`GET ${BASE}`] = () => [[], 200]
    fireEvent.click(button(/try again/i))
    expect(await screen.findByText('No applications')).toBeInTheDocument()
  })

  it('creates an application and opens it past the first stage', async () => {
    routes[`GET ${BASE}`] = () => [[], 200]
    routes[`POST ${BASE}`] = [app({ stage: 'start' }), 201]
    routes[`POST ${PATH}/advance`] = app({ stage: 'documents' })
    routes[`GET ${PATH}`] = app({ stage: 'documents', documents: [] })
    open('/applications')
    await screen.findByText('No applications')
    fireEvent.click(screen.getAllByRole('button', { name: /new application/i })[0])
    const dialog = screen.getByRole('dialog')
    fireEvent.change(within(dialog).getByLabelText('Name'), { target: { value: ' My house ' } })
    fireEvent.change(within(dialog).getByLabelText('Local body'), { target: { value: 'panchayat' } })
    fireEvent.change(within(dialog).getByLabelText('Occupancy group'), { target: { value: 'A1' } })
    fireEvent.submit(within(dialog).getByLabelText('Name').closest('form'))
    expect(await screen.findByRole('heading', { name: 'Plan drawing and documents' })).toBeInTheDocument()
    expect(calls('POST', BASE)).toEqual([
      { title: 'My house', facts: { jurisdiction: 'panchayat', occupancy: 'A1' } },
    ])
    expect(calls('POST', `${PATH}/advance`)).toHaveLength(1)
  })
})

describe('Application case', () => {
  it('shows every stage with a label, and only reached ones can be opened', async () => {
    await openCase()
    const steps = within(screen.getByRole('navigation', { name: /application stages/i })).getAllByRole('button')
    expect(steps).toHaveLength(8)
    expect(stage(/documents/i)).toHaveTextContent('DONE')
    expect(stage(/queries/i)).toHaveTextContent('CURRENT')
    expect(stage(/queries/i)).toHaveAttribute('aria-current', 'step')
    expect(stage(/fee estimate/i)).toHaveTextContent('TO DO')
    expect(stage(/fee estimate/i)).toBeDisabled()
  })

  it('says when an application does not exist', async () => {
    open('/applications/404')
    expect(await screen.findByText('No such application')).toBeInTheDocument()
  })

  it('never claims approval', async () => {
    const { container } = await openCase({ stage: 'ready_to_submit' })
    for (const name of [/fee estimate/i, /inspection/i, /scrutiny/i, /ready/i]) {
      fireEvent.click(stage(name))
      expect(container.textContent).not.toMatch(/approved|is compliant|certified by|government of kerala/i)
    }
  })

  it('reads a drawing, and reports values that contradict other facts', async () => {
    await openCase({ stage: 'documents', documents: [] })
    expect(button(/enter the facts by hand/i)).toBeInTheDocument()
    routes[`POST ${PATH}/documents`] = [
      app({
        stage: 'documents',
        documents: [
          {
            id: 1,
            kind: 'plan_drawing',
            filename: 'house.pdf',
            size_bytes: 2048,
            sha256: 'a'.repeat(64),
            extracted: {
              values: { plot_area_sqm: 400, total_floor_area_sqm: 500 },
              skipped: { total_floor_area_sqm: 'It is above the built-up area.' },
            },
            created_at: '2026-12-22T09:00:00',
          },
        ],
      }),
      201,
    ]
    const file = new File(['%PDF-1.4'], 'house.pdf', { type: 'application/pdf' })
    fireEvent.change(screen.getByTestId('plan-file'), { target: { files: [file] } })
    expect(await screen.findByText('house.pdf')).toBeInTheDocument()
    expect(screen.getByText(/was left out: it is above the built-up area/i)).toBeInTheDocument()
    expect(calls('POST', `${PATH}/documents`)[0].get('kind')).toBe('plan_drawing')
    routes[`POST ${PATH}/advance`] = app({ stage: 'facts_review' })
    fireEvent.click(button(/^continue$/i))
    expect(await screen.findByRole('form', { name: /review plan facts/i })).toBeInTheDocument()
    expect(calls('POST', `${PATH}/advance`)).toEqual([{}])
  })

  it('saves reviewed facts without filling in what is not stated', async () => {
    await openCase({ stage: 'facts_review' })
    expect(screen.getByLabelText(/building height/i)).toHaveValue('')
    fireEvent.change(screen.getByLabelText(/number of floors/i), { target: { value: '1.5' } })
    fireEvent.click(button(/save and continue/i))
    expect(await screen.findByText('Enter a whole number')).toBeInTheDocument()
    expect(calls('PATCH', `${PATH}/facts`)).toEqual([])

    fireEvent.change(screen.getByLabelText(/number of floors/i), { target: { value: '2' } })
    routes[`PATCH ${PATH}/facts`] = app({ stage: 'facts_review' })
    routes[`POST ${PATH}/advance`] = app({ stage: 'scrutiny', latest_result: null })
    fireEvent.click(button(/save and continue/i))
    expect(await screen.findByRole('button', { name: /run scrutiny/i })).toBeInTheDocument()
    const [sent] = calls('PATCH', `${PATH}/facts`)
    expect(sent.facts.number_of_floors).toBe(2)
    expect(sent.clear).toContain('building_height_m')
    expect(Object.values(sent.facts)).not.toContain(null)
  })

  it('shows why contradictory facts were refused and keeps the form', async () => {
    await openCase({ stage: 'facts_review' })
    routes[`PATCH ${PATH}/facts`] = [
      { detail: { message: 'The total floor area is above the built-up area.', conflicts: ['x'] } },
      422,
    ]
    fireEvent.change(screen.getByLabelText(/total floor area/i), { target: { value: '500' } })
    fireEvent.click(button(/save and continue/i))
    expect(await screen.findByText(/above the built-up area/i)).toBeInTheDocument()
    expect(screen.getByLabelText(/total floor area/i)).toHaveValue('500')
    expect(calls('POST', `${PATH}/advance`)).toEqual([])
  })
})

describe('Queries', () => {
  it('lists each query and answers one with the missing fact', async () => {
    await openCase()
    const list = screen.getByRole('list', { name: /open queries/i })
    expect(within(list).getAllByRole('heading')).toHaveLength(SAVED.queries.length)
    const q = SAVED.queries.find((x) => x.check_id === 'side_yard_2')
    const form = screen.getByRole('form', { name: `Answer: ${q.parameter}` })
    const save = within(form).getByRole('button', { name: /save answer/i })
    expect(save).toBeDisabled()
    const input = within(form).getByLabelText(/side 2 yard, narrowest/i)
    fireEvent.change(input, { target: { value: 'wide' } })
    fireEvent.click(save)
    expect(within(form).getByRole('alert')).toHaveTextContent('Enter a number')

    const queries = SAVED.queries.map((x) => (x.id === q.id ? { ...x, status: 'answered', response: 'Measured' } : x))
    routes[`POST ${PATH}/queries/${q.id}/answer`] = app({ queries, scrutiny_stale: true })
    fireEvent.change(input, { target: { value: '1.2' } })
    fireEvent.click(save)
    expect(await screen.findByText('Your answer: Measured')).toBeInTheDocument()
    expect(screen.getByText('ANSWERED: RE-CHECK')).toBeInTheDocument()
    expect(calls('POST', `${PATH}/queries/${q.id}/answer`)).toEqual([
      { response: 'Entered Side 2 yard, narrowest: 1.2 m', facts: { side_setback_2_m: 1.2 } },
    ])
    // The facts changed, so the page asks for a new run and offers no way on.
    expect(screen.getByText(/facts changed after the last scrutiny run/i)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /continue to fee estimate/i })).not.toBeInTheDocument()
  })

  it('a failed check asks for a changed plan, not for a missing fact', async () => {
    await openCase()
    const q = SAVED.queries.find((x) => x.kind === 'fail')
    const form = screen.getByRole('form', { name: `Answer: ${q.parameter}` })
    fireEvent.click(within(form).getByRole('button', { name: /change the facts/i }))
    expect(screen.getByRole('form', { name: /review plan facts/i })).toBeInTheDocument()
    expect(stage(/queries/i)).toHaveTextContent('CURRENT') // looking does not move the application
  })

  it('needs an acknowledgement to continue with open queries', async () => {
    await openCase()
    expect(button(/continue to fee estimate/i)).toBeDisabled()
    fireEvent.click(screen.getByRole('checkbox', { name: /continue with 5 open queries/i }))
    routes[`POST ${PATH}/advance`] = app({ stage: 'fee_estimate' })
    fireEvent.click(button(/continue to fee estimate/i))
    expect(await screen.findByRole('heading', { name: 'Estimate the fees' })).toBeInTheDocument()
    expect(calls('POST', `${PATH}/advance`)).toEqual([{ acknowledge_open_queries: true }])
  })

  it('shows what each run changed', async () => {
    const events = structuredClone(SAVED.events)
    const last = events.filter((e) => e.type === 'scrutiny_run').at(-1).detail
    Object.assign(last, { resolved: ['rear_yard'], opened: [], unchanged: ['front_yard', 'coverage'] })
    await openCase({ events })
    const runs = screen.getByRole('list', { name: /scrutiny runs/i })
    expect(within(runs).getByText('1 RESOLVED')).toBeInTheDocument()
    expect(within(runs).getByText('2 UNCHANGED')).toBeInTheDocument()
    expect(within(runs).getByText('5 NEW')).toBeInTheDocument() // the first run
    expect(within(runs).getByText(/side 1 yard, narrowest \(not stated → 1.5 m\)/i)).toBeInTheDocument()
  })
})

describe('Scrutiny results', () => {
  it('shows the engine checks and what is not checked', async () => {
    await openCase()
    fireEvent.click(stage(/scrutiny/i))
    expect(screen.getByText('Checks Run')).toBeInTheDocument()
    expect(screen.getAllByText('NEEDS INPUT')).toHaveLength(4)
    expect(screen.getByText('ISSUE')).toBeInTheDocument()
    expect(screen.getByText(SAVED.latest_result.evaluation.not_checked[0])).toBeInTheDocument()
    expect(screen.getByText('What-If Simulator')).toBeInTheDocument()
  })
})

describe('Fee estimate', () => {
  it('shows both cases when a fact that decides the exemption is not stated', async () => {
    await openCase({ stage: 'fee_estimate' })
    expect(screen.getByText('Rs 0 to Rs 2,525')).toBeInTheDocument()
    const table = screen.getByRole('region', { name: /fee cases/i })
    expect(within(table).getAllByRole('row')).toHaveLength(3)
    expect(screen.getByText(/panchayat category\. both cases are shown/i)).toBeInTheDocument()
    const sources = screen.getAllByRole('link', { name: /Schedule II \(G\.O\.\(P\) No\.54\/2025/ })
    expect(sources[0].getAttribute('href')).toMatch(/^https:\/\/lsgd\.kerala\.gov\.in\//)
  })
})

describe('Inspection readiness', () => {
  it('confirms documents and gates the last stage on them', async () => {
    await openCase({ stage: 'inspection_readiness' })
    expect(screen.getByText(/self-certified permit is possible if/i)).toBeInTheDocument()
    expect(button(/^continue$/i)).toBeDisabled()
    const submission = structuredClone(SAVED.submission)
    submission.documents.forEach((d) => (d.confirmed = true))
    submission.unconfirmed = 0
    routes[`PATCH ${PATH}/checklist`] = app({ stage: 'inspection_readiness', submission })
    fireEvent.click(screen.getByRole('checkbox', { name: /land tax receipt/i }))
    expect(await screen.findByText('ALL CONFIRMED')).toBeInTheDocument()
    expect(calls('PATCH', `${PATH}/checklist`)).toEqual([{ items: { land_tax: true } }])
    routes[`POST ${PATH}/advance`] = app({ stage: 'ready_to_submit', submission })
    fireEvent.click(button(/^continue$/i))
    expect(await screen.findByText('Take it to the local body')).toBeInTheDocument()
  })

  it('locks the checklist once the application is ready', async () => {
    await openCase({ stage: 'ready_to_submit' })
    fireEvent.click(stage(/inspection/i))
    expect(screen.getByRole('checkbox', { name: /land tax receipt/i })).toBeDisabled()
    routes[`POST ${PATH}/stage`] = app({ stage: 'inspection_readiness' })
    fireEvent.click(button(/move back to this stage/i))
    await waitFor(() => expect(screen.getByRole('checkbox', { name: /land tax receipt/i })).toBeEnabled())
    expect(calls('POST', `${PATH}/stage`)).toEqual([{ stage: 'inspection_readiness' }])
  })
})

describe('Ready to submit', () => {
  it('lists what is still open and downloads the package', async () => {
    await openCase({ stage: 'ready_to_submit' })
    expect(screen.getByText('5 open queries acknowledged')).toBeInTheDocument()
    expect(screen.getByText(/documents not confirmed/i)).toBeInTheDocument()
    expect(screen.getByText(/nothing has been sent to K-SMART/i)).toBeInTheDocument()
    routes[`GET ${PATH}/export`] = {}
    URL.createObjectURL = vi.fn(() => 'blob:x')
    URL.revokeObjectURL = vi.fn()
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    fireEvent.click(button(/download package/i))
    await waitFor(() => expect(click).toHaveBeenCalled())
    click.mockRestore()
  })
})

describe('eventText', () => {
  it('names every event the backend records', () => {
    for (const e of SAVED.events) expect(eventText(e)[0]).toBeTruthy()
    expect(eventText({ type: 'facts_read', detail: { facts: [], skipped: { plot_area_sqm: 'x' } } })[1]).toMatch(
      /No new facts\. Left out.*Plot area/
    )
    expect(eventText({ type: 'facts_read', detail: { facts: ['plot_area_sqm', 'source_pdf_page'] } })[1]).toBe('Plot area')
    expect(eventText({ type: 'something_new' })).toEqual(['something new', null])
  })
})
