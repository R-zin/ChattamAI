import React, { useEffect, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { Header } from '../components/AppShell.jsx'
import { AppFooter } from '../components/Shared.jsx'
import Icon from '../components/Icon.jsx'
import Pill from '../components/Pill.jsx'
import { toast } from '../components/Toast.jsx'
import { Button, Card, CardHeader, CardTitle, EmptyState, Modal, SkeletonTable } from '../components/ui/index.js'
import { SelectField, inputClass } from '../components/application/common.jsx'
import { JURISDICTIONS, OCCUPANCIES } from '../planFacts.js'
import { stageLabel } from '../applicationStages.js'
import {
  APPLICATIONS_PAGE,
  advanceApplication,
  createApplication,
  engineStatusMeta,
  fetchApplications,
  formatTime,
} from '../data.js'

function NewApplication({ isOpen, onClose }) {
  const navigate = useNavigate()
  const [title, setTitle] = useState('')
  const [jurisdiction, setJurisdiction] = useState('')
  const [occupancy, setOccupancy] = useState('')
  const [saving, setSaving] = useState(false)

  const submit = async (e) => {
    e.preventDefault()
    if (!title.trim() || saving) return
    setSaving(true)
    const facts = {}
    if (jurisdiction) facts.jurisdiction = jurisdiction
    if (occupancy) facts.occupancy = occupancy
    let created
    try {
      created = await createApplication({ title: title.trim(), facts })
    } catch (err) {
      toast(`Could not create the application: ${err.message}`, 'danger')
      setSaving(false)
      return
    }
    if (jurisdiction && occupancy) {
      // The first stage only asks for these two. If the move fails, the
      // application simply opens at that stage.
      await advanceApplication(created.application_id).catch((err) => toast(err.message, 'danger'))
    }
    navigate(`/applications/${created.application_id}`)
  }

  return (
    <Modal
      isOpen={isOpen}
      onClose={onClose}
      title="NEW APPLICATION"
      subtitle="One application per building plan"
      footer={
        <>
          <Button variant="outline" size="sm" onClick={onClose}>
            CANCEL
          </Button>
          <Button type="submit" form="new-application" size="sm" loading={saving} disabled={!title.trim()}>
            CREATE
          </Button>
        </>
      }
    >
      <form id="new-application" onSubmit={submit} className="space-y-4">
        <div className="space-y-1">
          <label htmlFor="new-title" className="text-[10px] uppercase text-ink-2 font-semibold">
            Name
          </label>
          <input
            id="new-title"
            value={title}
            maxLength={200}
            required
            onChange={(e) => setTitle(e.target.value)}
            className={inputClass}
          />
        </div>
        <SelectField
          id="new-jurisdiction"
          label="Local body"
          value={jurisdiction}
          onChange={setJurisdiction}
          options={JURISDICTIONS}
          blank="Decide later"
        />
        <SelectField
          id="new-occupancy"
          label="Occupancy group"
          value={occupancy}
          onChange={setOccupancy}
          options={OCCUPANCIES}
          blank="Decide later"
        />
      </form>
    </Modal>
  )
}

// On a phone the stage moves under the name, so the result stays on screen.
const COLUMNS = [
  ['Application', ''],
  ['Stage', 'hidden md:table-cell'],
  ['Last scrutiny', ''],
  ['Open queries', 'hidden md:table-cell'],
  ['Updated', 'hidden md:table-cell'],
]

export default function Applications() {
  const [list, setList] = useState(null) // null = loading
  const [error, setError] = useState(null)
  const [more, setMore] = useState(false)
  const [loadingMore, setLoadingMore] = useState(false)
  const [creating, setCreating] = useState(false)
  const [attempt, setAttempt] = useState(0)

  useEffect(() => {
    let active = true
    setList(null)
    setError(null)
    fetchApplications()
      .then((rows) => {
        if (!active) return
        setList(rows)
        setMore(rows.length === APPLICATIONS_PAGE)
      })
      .catch((err) => active && setError(err.message))
    return () => {
      active = false
    }
  }, [attempt])

  const loadMore = async () => {
    setLoadingMore(true)
    try {
      const rows = await fetchApplications(list.length)
      setList((l) => [...l, ...rows])
      setMore(rows.length === APPLICATIONS_PAGE)
    } catch (err) {
      toast(`Could not load more: ${err.message}`, 'danger')
    } finally {
      setLoadingMore(false)
    }
  }

  return (
    <>
      <Header
        eyebrow="KERALA BUILDING RULES 2019"
        title="Applications"
        subtitle="Take a building plan from drawing to a package you can file with the local body."
        action={
          <Button icon="plus" onClick={() => setCreating(true)}>
            NEW APPLICATION
          </Button>
        }
      />
      <div className="p-6 md:p-8 space-y-6 bg-bg">
        <Card>
          <CardHeader>
            <CardTitle>
              <Icon name="folder" />
              <span>Your applications</span>
            </CardTitle>
          </CardHeader>
          {error ? (
            <EmptyState
              icon="alert-triangle"
              eyebrow="COULD NOT LOAD"
              title="Applications could not be loaded"
              description={error}
              actionLabel="TRY AGAIN"
              onAction={() => setAttempt((n) => n + 1)}
            />
          ) : list === null ? (
            <SkeletonTable rows={4} cols={5} />
          ) : list.length === 0 ? (
            <EmptyState
              icon="folder"
              eyebrow="NOTHING HERE YET"
              title="No applications"
              description="Create one for each building plan. You add the drawing, review the facts it states, and run the rule checks."
              actionLabel="NEW APPLICATION"
              actionIcon="plus"
              onAction={() => setCreating(true)}
            />
          ) : (
            <div className="overflow-x-auto" tabIndex={0} role="region" aria-label="Applications table">
              <table className="w-full text-left border-collapse">
                <thead>
                  <tr className="border-b border-line bg-inset">
                    {COLUMNS.map(([h, show]) => (
                      <th
                        key={h}
                        scope="col"
                        className={`px-4 py-3 text-[10px] text-ink-3 uppercase tracking-wider font-semibold ${show}`}
                      >
                        {h}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody className="divide-y divide-line">
                  {list.map((a) => {
                    const meta = engineStatusMeta(a.latest_status)
                    return (
                      <tr key={a.application_id} className="hover:bg-surface-2 transition-colors">
                        <td className="px-4 py-3.5">
                          <Link
                            to={`/applications/${a.application_id}`}
                            className="text-sm font-semibold text-ink hover:underline"
                          >
                            {a.title}
                          </Link>
                          <div className="text-[10px] text-ink-3">
                            #{a.application_id}
                            <span className="md:hidden"> · {stageLabel(a.stage)}</span>
                          </div>
                        </td>
                        <td className="px-4 py-3.5 text-xs text-ink hidden md:table-cell">
                          {stageLabel(a.stage)}
                          <div className="text-[10px] text-ink-3">
                            Stage {a.stages.indexOf(a.stage) + 1} of {a.stages.length}
                          </div>
                        </td>
                        <td className="px-4 py-3.5 text-xs text-ink-2">
                          {meta ? <Pill kind={meta.pill}>{meta.label}</Pill> : 'Not run yet'}
                          {a.scrutiny_stale && <div className="text-[10px] text-warn">Facts changed since</div>}
                        </td>
                        <td className="px-4 py-3.5 text-xs text-ink tabular-nums hidden md:table-cell">{a.open_queries}</td>
                        <td className="px-4 py-3.5 text-xs text-ink-2 whitespace-nowrap hidden md:table-cell">
                          {formatTime(a.updated_at)}
                        </td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
          )}
          {more && !error && (
            <div className="p-4 border-t border-line">
              <Button variant="outline" size="sm" loading={loadingMore} onClick={loadMore}>
                LOAD MORE
              </Button>
            </div>
          )}
        </Card>

        <section aria-labelledby="other-tools" className="border-t-2 border-ink pt-4">
          <h2 id="other-tools" className="text-base font-bold text-ink">
            Without an application
          </h2>
          <ul className="mt-2 divide-y divide-line text-sm">
            <li className="py-3">
              <Link to="/new-check" className="font-semibold text-accent hover:underline">
                Quick check of a description or image
              </Link>
              <p className="text-xs text-ink-2 mt-0.5">
                Searches the rulebook and reviews pasted text, a PDF or a plan image. Saved as a report only.
              </p>
            </li>
            <li className="py-3">
              <Link to="/reports" className="font-semibold text-accent hover:underline">
                Report archive
              </Link>
              <p className="text-xs text-ink-2 mt-0.5">Every saved check, including each scrutiny run.</p>
            </li>
          </ul>
        </section>
      </div>
      <AppFooter />
      <NewApplication isOpen={creating} onClose={() => setCreating(false)} />
    </>
  )
}
