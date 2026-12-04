import React, { useState, useEffect, useCallback, useRef } from 'react'
import Pill from './Pill.jsx'
import Icon from './Icon.jsx'
import { toast } from './Toast.jsx'
import { fetchAmendments, fetchAmendmentStatus, checkAmendments, decideAmendment } from '../data.js'

const STATUS_META = {
  pending_review: { label: 'AWAITING REVIEW', pill: 'pill-warn' },
  approved: { label: 'INDEXED', pill: 'pill-ok' },
  already_present: { label: 'ALREADY IN CORPUS', pill: 'pill-info' },
  covered: { label: 'IN OTHER DOCUMENTS', pill: 'pill-info' },
  superseded: { label: 'SUPERSEDED', pill: 'pill-info' },
  rejected: { label: 'REJECTED', pill: 'pill-danger' },
}

const RULEBOOK = { kpbr: 'KPBR', kmbr: 'KMBR' }

// "kmbr,kpbr" when one file carries notifications for both rulebooks.
const rulebookLabel = (value) =>
  String(value || '').split(',').map((b) => RULEBOOK[b.trim()]).filter(Boolean).join(' + ') || '—'

/**
 * Official amendment sync: lists documents the backend found on LSGD sources and
 * lets an admin approve (index) or reject each one. Shows backend data only.
 * `canManage` false (a non-admin) hides the check and decision buttons; the
 * server enforces the same rule.
 */
export default function AmendmentsPanel({ onIndexed, canManage = true }) {
  const [rows, setRows] = useState(null)
  const [status, setStatus] = useState(null)
  const [error, setError] = useState(null)
  const [checking, setChecking] = useState(false)
  const [busyId, setBusyId] = useState(null)
  const active = useRef(true)

  const load = useCallback(async () => {
    try {
      const [list, st] = await Promise.all([fetchAmendments(), fetchAmendmentStatus()])
      if (!active.current) return
      setRows(Array.isArray(list) ? list : [])
      setStatus(st)
      setError(null)
    } catch (err) {
      if (active.current) setError(err.message)
    }
  }, [])

  useEffect(() => {
    active.current = true
    load()
    return () => { active.current = false }
  }, [load])

  const runCheck = async () => {
    setChecking(true)
    try {
      const out = await checkAmendments()
      const n = out?.new?.length || 0
      const failed = out?.errors?.length || 0
      toast(
        n ? `${n} new document${n > 1 ? 's' : ''} awaiting review.` : 'No new amendments found.',
        failed ? 'warn' : 'ok',
      )
      await load()
    } catch (err) {
      toast(`Amendment check failed: ${err.message}`, 'danger')
    } finally {
      setChecking(false)
    }
  }

  const decide = async (row, decision) => {
    setBusyId(row.id)
    try {
      await decideAmendment(row.id, decision)
      toast(decision === 'approve' ? `${row.filename} approved and indexed.` : `${row.filename} rejected.`, 'ok')
      await load()
      if (decision === 'approve' && onIndexed) onIndexed()
    } catch (err) {
      toast(`Could not ${decision} ${row.filename}: ${err.message}`, 'danger')
    } finally {
      setBusyId(null)
    }
  }

  const last = status?.last_check
  return (
    <div className="bg-surface border border-line overflow-hidden">
      <div className="px-5 py-3.5 border-b border-line bg-surface-2 flex flex-wrap items-center justify-between gap-3">
        <div>
          <h3 className="text-xs font-bold text-ink tracking-widest uppercase flex items-center gap-2 mono">
            <span className="w-1.5 h-1.5 bg-accent inline-block" aria-hidden="true" /> Official Amendments
          </h3>
          <p className="text-[10px] mono text-ink-3 mt-1">
            {status
              ? `Auto-check ${status.enabled && status.interval_hours > 0 ? `every ${status.interval_hours} h` : 'off'} · last check ${last?.at ? new Date(last.at).toLocaleString() : 'not yet run on this server'}${last?.ok === false ? ' · last check had errors' : ''}`
              : 'Checking sync status…'}
          </p>
        </div>
        {canManage ? (
        <button
          onClick={runCheck}
          disabled={checking}
          className="px-3 py-1.5 text-xs mono text-ink border border-line-strong hover:border-ink bg-inset flex items-center gap-1.5 cursor-pointer transition-colors disabled:opacity-50"
        >
          <Icon name="refresh-cw" /> {checking ? 'CHECKING…' : 'CHECK FOR AMENDMENTS'}
        </button>
        ) : (
          <span className="text-[11px] mono text-ink-3">Only administrators can check for or decide on amendments.</span>
        )}
      </div>
      {error ? (
        <div role="alert" className="px-5 py-4 text-xs mono text-danger">Could not load amendments: {error}</div>
      ) : rows === null ? (
        <div className="px-5 py-4 text-xs mono text-ink-3">Loading…</div>
      ) : rows.length === 0 ? (
        <div className="px-5 py-6 text-xs mono text-ink-3 text-center">
          No amendment documents found yet. Run a check to fetch from official LSGD sources.
        </div>
      ) : (
        <div className="overflow-x-auto" tabIndex={0} role="region" aria-label="Official amendment documents">
          <table className="w-full min-w-[760px] text-left border-collapse">
            <thead>
              <tr className="border-b border-line bg-inset">
                {['Document', 'Rulebook', 'Notification', 'Supersedes', 'Status', 'Action'].map((h) => (
                  <th key={h} scope="col" className="px-4 py-3 text-[10px] mono text-ink-3 uppercase tracking-wider font-semibold">{h}</th>
                ))}
              </tr>
            </thead>
            <tbody className="divide-y divide-line">
              {rows.map((r) => {
                const meta = STATUS_META[r.status] || { label: String(r.status).toUpperCase(), pill: 'pill-info' }
                return (
                  <tr key={r.id} className="hover:bg-surface-2 transition-colors align-top">
                    <td className="px-4 py-3.5 text-xs text-ink">
                      <div className="font-semibold">{r.title || r.filename}</div>
                      <a href={r.url} target="_blank" rel="noreferrer" className="text-[10px] mono text-ink-3 underline">{r.filename}</a>
                    </td>
                    <td className="px-4 py-3.5 text-xs mono text-ink-2">{rulebookLabel(r.rulebook)}</td>
                    <td className="px-4 py-3.5 text-xs mono text-ink-2">
                      {r.go_number ? `G.O. ${r.go_number}` : '—'}
                      {r.notification_date && <div className="text-[10px] text-ink-3">{r.notification_date}</div>}
                    </td>
                    <td className="px-4 py-3.5 text-[10px] mono text-ink-2">{r.supersedes?.length ? r.supersedes.join(', ') : '—'}</td>
                    <td className="px-4 py-3.5"><Pill kind={meta.pill}>{meta.label}</Pill></td>
                    <td className="px-4 py-3.5">
                      {r.status === 'pending_review' && canManage ? (
                        <>
                        <div className="flex gap-2">
                          <button
                            onClick={() => decide(r, 'approve')}
                            disabled={busyId === r.id}
                            className="px-2.5 py-1 text-[10px] mono text-on-accent bg-accent disabled:opacity-50 cursor-pointer"
                          >
                            {busyId === r.id ? 'WORKING…' : 'APPROVE & INDEX'}
                          </button>
                          <button
                            onClick={() => decide(r, 'reject')}
                            disabled={busyId === r.id}
                            className="px-2.5 py-1 text-[10px] mono text-ink border border-line-strong hover:border-ink disabled:opacity-50 cursor-pointer"
                          >
                            REJECT
                          </button>
                        </div>
                        {r.note && <p className="mt-2 max-w-xs text-[10px] mono text-warn">{r.note}</p>}
                        </>
                      ) : (
                        <span className="text-[10px] mono text-ink-3">{r.note || '—'}</span>
                      )}
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}
