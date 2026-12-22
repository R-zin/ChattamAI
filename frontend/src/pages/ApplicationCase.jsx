import React, { useCallback, useEffect, useState } from 'react'
import { useParams } from 'react-router-dom'
import { Header } from '../components/AppShell.jsx'
import { AppFooter } from '../components/Shared.jsx'
import Pill from '../components/Pill.jsx'
import { toast } from '../components/Toast.jsx'
import { Button, Card, CardContent, EmptyState } from '../components/ui/index.js'
import Stepper from '../components/application/Stepper.jsx'
import Timeline from '../components/application/Timeline.jsx'
import { DocumentsPanel, FactsPanel, StartPanel } from '../components/application/IntakePanels.jsx'
import { QueriesPanel, ScrutinyPanel, StaleNotice } from '../components/application/ScrutinyPanels.jsx'
import { FeePanel, InspectionPanel, ReadyPanel } from '../components/application/SubmissionPanels.jsx'
import { STAGES, stageLabel } from '../applicationStages.js'
import {
  advanceApplication,
  answerApplicationQuery,
  confirmChecklistItem,
  downloadApplicationPackage,
  engineStatusMeta,
  exportFactsReportV2,
  fetchApplication,
  formatTime,
  returnToStage,
  saveApplicationFacts,
  scrutiniseApplication,
  uploadApplicationDocument,
} from '../data.js'

function Summary({ app }) {
  const meta = engineStatusMeta(app.latest_status)
  const rows = [
    ['Last scrutiny', meta ? <Pill kind={meta.pill}>{meta.label}</Pill> : 'Not run yet'],
    ['Scrutiny runs', app.scrutiny_runs],
    ['Open queries', app.open_queries],
    ['Updated', formatTime(app.updated_at)],
  ]
  return (
    <Card>
      <CardContent>
        <dl className="space-y-2 text-xs">
          {rows.map(([k, v]) => (
            <div key={k} className="flex items-center justify-between gap-3">
              <dt className="text-ink-2">{k}</dt>
              <dd className="font-semibold text-ink text-right">{v}</dd>
            </div>
          ))}
        </dl>
      </CardContent>
    </Card>
  )
}

export default function ApplicationCase() {
  const { id } = useParams()
  const [app, setApp] = useState(null)
  const [error, setError] = useState(null)
  const [viewing, setViewing] = useState(null)
  const [busy, setBusy] = useState(null) // the action in progress, or null

  const load = useCallback(() => {
    let active = true
    setApp(null)
    setError(null)
    setBusy(null)
    fetchApplication(id)
      .then((data) => {
        if (!active) return
        setApp(data)
        setViewing(data.stage)
      })
      .catch((err) => active && setError(err))
    return () => {
      active = false
    }
  }, [id])
  useEffect(() => load(), [load])

  // Run an action; the backend's answer replaces the application on screen. The
  // view follows the application when it moves to another stage.
  const run = async (key, action, done) => {
    setBusy(key)
    try {
      const updated = await action()
      if (updated) {
        setApp(updated)
        if (updated.stage !== app.stage) setViewing(updated.stage)
      }
      if (done) toast(done, 'ok')
    } catch (err) {
      toast(err.message, 'danger')
    } finally {
      setBusy(null)
    }
  }

  if (error) {
    return (
      <>
        <Header eyebrow="APPLICATION" title="Application" backLink="/applications" />
        <div className="p-6 md:p-8">
          <EmptyState
            icon="alert-triangle"
            eyebrow={error.status === 404 ? 'NOT FOUND' : 'COULD NOT LOAD'}
            title={error.status === 404 ? 'No such application' : 'The application could not be loaded'}
            description={error.message}
            actionLabel={error.status === 404 ? undefined : 'TRY AGAIN'}
            onAction={load}
          />
        </div>
        <AppFooter />
      </>
    )
  }
  if (!app) {
    return (
      <>
        <Header eyebrow="APPLICATION" title="Application" backLink="/applications" />
        <p className="p-6 md:p-8 text-sm text-ink-2" role="status">
          Loading application…
        </p>
      </>
    )
  }

  const aid = app.application_id
  const isCurrent = viewing === app.stage
  const advance = (options) => run('advance', () => advanceApplication(aid, options))
  const scrutinise = () => run('scrutinise', () => scrutiniseApplication(aid), 'Scrutiny finished.')
  const saveFacts = (facts, thenAdvance) =>
    run(
      'facts',
      async () => {
        const saved = await saveApplicationFacts(aid, facts)
        if (!thenAdvance) return saved
        // The facts are saved even if the move is refused.
        setApp(saved)
        return advanceApplication(aid)
      },
      'Facts saved.'
    )
  const editFacts = () => setViewing('facts_review')
  const shared = { app, isCurrent, busy, onAdvance: advance, onEditFacts: editFacts }

  const panels = {
    start: () => <StartPanel {...shared} onSaveFacts={saveFacts} />,
    documents: () => (
      <DocumentsPanel
        {...shared}
        onUpload={(kind, file) =>
          run(kind, () => uploadApplicationDocument(aid, kind, file), `Added ${file.name}.`)
        }
      />
    ),
    facts_review: () => <FactsPanel {...shared} onSaveFacts={saveFacts} />,
    scrutiny: () => <ScrutinyPanel {...shared} onScrutinise={scrutinise} />,
    queries: () => (
      <QueriesPanel
        {...shared}
        onScrutinise={scrutinise}
        onSeeChecks={() => setViewing('scrutiny')}
        onAnswer={(queryId, answer) =>
          run(`answer-${queryId}`, () => answerApplicationQuery(aid, queryId, answer), 'Answer saved.')
        }
      />
    ),
    fee_estimate: () => <FeePanel {...shared} />,
    inspection_readiness: () => (
      <InspectionPanel
        {...shared}
        onConfirm={(item, confirmed) => run(`confirm-${item}`, () => confirmChecklistItem(aid, item, confirmed))}
      />
    ),
    ready_to_submit: () => (
      <ReadyPanel
        {...shared}
        onDownloadPackage={() => run('package', () => downloadApplicationPackage(aid), 'Package downloaded.')}
        onDownloadPdf={() =>
          run(
            'pdf',
            () => exportFactsReportV2({ facts: app.facts, factSources: app.fact_sources, documentName: app.title }),
            'Report downloaded.'
          )
        }
      />
    ),
  }

  return (
    <>
      <Header
        eyebrow={`APPLICATION #${aid}`}
        title={app.title}
        subtitle="A self-assessment before you apply. The local body decides on the permit."
        backLink="/applications"
      />
      <div className="p-6 md:p-8 space-y-6 bg-bg">
        <Stepper stages={app.stages} current={app.stage} viewing={viewing} onView={setViewing} />
        <div className="grid grid-cols-1 xl:grid-cols-12 gap-6">
          <section className="xl:col-span-8 min-w-0 space-y-6" aria-label={stageLabel(viewing)}>
            <div className="flex flex-wrap items-center justify-between gap-3">
              <h2 className="text-lg font-bold text-ink">{STAGES[viewing]?.title || stageLabel(viewing)}</h2>
              {!isCurrent && (
                <div className="flex flex-wrap gap-2">
                  <Button
                    variant="ghost"
                    size="sm"
                    disabled={Boolean(busy)}
                    onClick={() => run('back', () => returnToStage(aid, viewing))}
                  >
                    MOVE BACK TO THIS STAGE
                  </Button>
                  <Button variant="outline" size="sm" onClick={() => setViewing(app.stage)}>
                    GO TO {stageLabel(app.stage).toUpperCase()}
                  </Button>
                </div>
              )}
            </div>
            {app.scrutiny_stale && app.stages.indexOf(app.stage) > app.stages.indexOf('scrutiny') && (
              <StaleNotice busy={busy} onScrutinise={scrutinise} />
            )}
            {panels[viewing]?.()}
          </section>
          <aside className="xl:col-span-4 min-w-0 space-y-6" aria-label="Application record">
            <Summary app={app} />
            <Timeline events={app.events} />
          </aside>
        </div>
      </div>
      <AppFooter />
    </>
  )
}
