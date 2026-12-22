import React from 'react'
import { STAGE_STATE, stageLabel, stageState } from '../../applicationStages.js'

// The stages in order. A stage that was reached can be opened to look at or
// correct it; opening one does not move the application.
export default function Stepper({ stages, current, viewing, onView }) {
  return (
    <nav aria-label="Application stages">
      <ol className="grid grid-cols-2 sm:grid-cols-4 xl:grid-cols-8 border-t border-l border-line">
        {stages.map((stage, i) => {
          const state = stageState(stages, current, stage)
          const meta = STAGE_STATE[state]
          const open = viewing === stage
          return (
            <li key={stage} className="border-r border-b border-line">
              <button
                type="button"
                disabled={state === 'upcoming'}
                aria-current={state === 'current' ? 'step' : undefined}
                aria-pressed={open}
                onClick={() => onView(stage)}
                className={`w-full h-full text-left px-3 py-3 border-t-[3px] transition-colors disabled:cursor-not-allowed ${
                  open ? 'border-accent bg-surface-2' : 'border-transparent enabled:hover:bg-surface-2'
                }`}
              >
                <span className={`flex items-center gap-1.5 text-[10px] font-bold tracking-wider ${meta.text}`}>
                  <span aria-hidden="true">{meta.glyph}</span>
                  <span>{meta.label}</span>
                </span>
                <span
                  className={`block text-xs mt-1 ${
                    state === 'upcoming' ? 'text-ink-3' : 'text-ink font-semibold'
                  }`}
                >
                  {i + 1}. {stageLabel(stage)}
                </span>
              </button>
            </li>
          )
        })}
      </ol>
    </nav>
  )
}
