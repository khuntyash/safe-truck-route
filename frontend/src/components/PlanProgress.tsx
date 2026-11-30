// The card shown while a plan is being made, in place of the route cards.
//
// It lists the three steps of a plan (see PlanStage in api.ts) with a check
// mark for the steps that are done, a spinner for the running one, and the
// seconds since the plan started. Only this small card re-renders every second.
import { useEffect, useState } from 'react'
import type { PlanStage } from '../api'

interface Step {
  stage: PlanStage
  label: string
}

const STEPS: Step[] = [
  { stage: 'routing', label: 'Finding truck routes' },
  { stage: 'browser_weather', label: 'Downloading the weather forecast' },
  { stage: 'scoring', label: 'Scoring weather risk and ranking routes' },
]

// After this long, a short note says why it can be slow.
const SLOW_NOTE_AFTER_S = 15

interface PlanProgressProps {
  stage: PlanStage
}

export default function PlanProgress({ stage }: PlanProgressProps) {
  const [seconds, setSeconds] = useState(0)

  // Count the seconds since this card appeared (one card per plan).
  useEffect(() => {
    const timer = window.setInterval(() => setSeconds((s) => s + 1), 1000)
    return () => window.clearInterval(timer)
  }, [])

  const current = STEPS.findIndex((step) => step.stage === stage)

  return (
    <section className="plan-progress" role="status" aria-live="polite" aria-label="Planning your trip">
      <div className="plan-progress__head">
        <h2>Planning your trip</h2>
        <span className="plan-progress__time">{seconds} s</span>
      </div>

      <ol className="plan-progress__steps">
        {STEPS.map((step, index) => {
          const state = index < current ? 'done' : index === current ? 'active' : 'waiting'
          return (
            <li key={step.stage} className={`plan-progress__step plan-progress__step--${state}`}>
              <span className="plan-progress__icon" aria-hidden="true">
                {state === 'done' && '✓'}
                {state === 'active' && <span className="str-spinner str-spinner--brand" />}
              </span>
              <span>{step.label}</span>
              <span className="visually-hidden">{state === 'done' ? ' (done)' : state === 'active' ? ' (running)' : ''}</span>
            </li>
          )
        })}
      </ol>

      <div className="plan-progress__bar" aria-hidden="true" />

      {seconds >= SLOW_NOTE_AFTER_S && (
        <p className="plan-progress__note">
          The first plan on the free server takes a little longer. The same trip again is much faster.
        </p>
      )}
    </section>
  )
}
