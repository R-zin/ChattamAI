import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import React from 'react'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import AmendmentsPanel from '../components/AmendmentsPanel.jsx'

const res = (body, status = 200) =>
  Promise.resolve({ ok: status < 400, status, json: () => Promise.resolve(body) })

const PENDING = {
  id: 7,
  url: 'https://buildingpermit.lsgkerala.gov.in/Content/Rules/KBR2025.pdf',
  filename: 'KBR2025.pdf',
  rulebook: 'kmbr',
  title: 'Kerala Municipality Building (Amendment) Rules, 2025',
  go_number: '53/2025/LSGD',
  notification_date: '29th October, 2025',
  supersedes: ['16/2025/LSGD'],
  status: 'pending_review',
}
const STATUS = { enabled: true, interval_hours: 24, last_check: { at: null, ok: null } }

let calls
let state
beforeEach(() => {
  calls = []
  state = { list: [PENDING], status: STATUS }
  vi.stubGlobal(
    'fetch',
    vi.fn((url, opts = {}) => {
      const path = String(url).split('?')[0]
      calls.push(`${opts.method || 'GET'} ${path}`)
      if (path === '/api/amendments') return res(state.list, state.code || 200)
      if (path === '/api/amendments/status') return res(state.status)
      if (path === '/api/amendments/7/approve') {
        state.list = [{ ...PENDING, status: 'approved' }]
        return res(state.list[0])
      }
      return res({ detail: 'Not Found' }, 404)
    })
  )
  sessionStorage.clear()
})
afterEach(() => vi.unstubAllGlobals())

describe('AmendmentsPanel', () => {
  it('lists backend documents with notification details', async () => {
    render(<AmendmentsPanel />)
    expect(await screen.findByText(/Kerala Municipality Building \(Amendment\) Rules, 2025/)).toBeTruthy()
    expect(screen.getByText(/G\.O\. 53\/2025\/LSGD/)).toBeTruthy()
    expect(screen.getByText('AWAITING REVIEW')).toBeTruthy()
    expect(screen.getByText(/every 24 h/)).toBeTruthy()
  })

  it('approves a pending document and refreshes', async () => {
    const onIndexed = vi.fn()
    render(<AmendmentsPanel onIndexed={onIndexed} />)
    fireEvent.click(await screen.findByText('APPROVE & INDEX'))
    await waitFor(() => expect(screen.getByText('INDEXED')).toBeTruthy())
    expect(calls).toContain('POST /api/amendments/7/approve')
    expect(onIndexed).toHaveBeenCalled()
  })

  it('labels bundles, covered documents and notes for the reviewer', async () => {
    state.list = [
      {
        ...PENDING,
        id: 8,
        filename: '2019_kmbr.pdf',
        go_number: '57/2020/LSGD, 77/2019/LSGD',
        note: 'Also contains notifications already held: 77/2019/LSGD in gz20191108_24873.pdf (pending_review).',
      },
      { ...PENDING, id: 9, rulebook: 'kmbr,kpbr', status: 'covered', note: 'Every notification is already held.' },
    ]
    render(<AmendmentsPanel />)
    expect(await screen.findByText(/Also contains notifications already held/)).toBeTruthy()
    expect(screen.getByText('KMBR + KPBR')).toBeTruthy()
    expect(screen.getByText('IN OTHER DOCUMENTS')).toBeTruthy()
    expect(screen.getByText('Every notification is already held.')).toBeTruthy()
  })

  it('shows an empty state, not placeholder data', async () => {
    state.list = []
    render(<AmendmentsPanel />)
    expect(await screen.findByText(/No amendment documents found yet/)).toBeTruthy()
  })

  it('shows the backend error', async () => {
    state.code = 500
    render(<AmendmentsPanel />)
    expect(await screen.findByRole('alert')).toBeTruthy()
  })
})
