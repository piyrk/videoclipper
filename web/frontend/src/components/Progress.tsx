import type { Job } from '../api'

export function formatElapsed(totalSeconds: number): string {
  const s = Math.max(0, Math.floor(totalSeconds))
  const mm = String(Math.floor(s / 60)).padStart(2, '0')
  const ss = String(s % 60).padStart(2, '0')
  return `${mm}:${ss}`
}

/** Fraction 0..1 of the step sequence the job has moved through.
 * When the backend reports a real in-step % (step_progress — Transcribing
 * and Rendering only), the bar advances smoothly through the current step
 * by that amount; otherwise it sits at the step's midpoint, as before. */
export function progressFraction(
  job: Pick<Job, 'status' | 'step_index' | 'steps' | 'step_progress'>,
): number {
  const n = job.steps.length || 1
  if (job.status === 'done') return 1
  if (job.step_index < 0) return 0
  if (job.status === 'running') {
    const within = job.step_progress != null ? job.step_progress / 100 : 0.5
    return Math.min(1, (job.step_index + within) / n)
  }
  return Math.min(1, job.step_index / n)
}

export function ProgressBar({ job, className = '' }: { job: Job; className?: string }) {
  return (
    <div
      className={`h-2.5 overflow-hidden rounded-full bg-ink/10 shadow-[inset_0_1px_2px_rgba(28,42,33,0.12)] ${className}`}
      role="progressbar"
      aria-valuemin={0}
      aria-valuemax={job.steps.length}
      aria-valuenow={Math.max(0, job.step_index)}
      aria-label="Pipeline progress"
    >
      <div
        className="relative h-full overflow-hidden rounded-full bg-[linear-gradient(90deg,#059669,#10b981)] transition-[width] duration-700 ease-out"
        style={{ width: `${progressFraction(job) * 100}%` }}
      >
        {job.status === 'running' && (
          <span
            className="absolute inset-y-0 w-2/5 animate-bar-sheen bg-[linear-gradient(90deg,transparent,rgba(255,255,255,0.45),transparent)]"
            aria-hidden
          />
        )}
      </div>
    </div>
  )
}

function CheckIcon() {
  return (
    <svg viewBox="0 0 12 12" className="h-3 w-3" fill="none" aria-hidden>
      <path d="M2 6.5 4.8 9 10 3.5" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  )
}

/** Horizontal stepper over the canonical pipeline steps. */
export function Stepper({ job }: { job: Job }) {
  return (
    <ol className="flex items-start" aria-label="Pipeline steps">
      {job.steps.map((label, i) => {
        const done = job.status === 'done' || i < job.step_index
        const current = job.status === 'running' && i === job.step_index
        const failedHere = job.status === 'failed' && i === job.step_index
        return (
          <li key={label} className={`flex items-start ${i < job.steps.length - 1 ? 'flex-1' : ''}`}>
            <div className="flex flex-col items-center gap-1.5">
              <span
                className={`flex h-8 w-8 items-center justify-center rounded-full border-2 font-mono text-xs font-medium transition-[background-color,border-color,color,box-shadow] duration-200 ${
                  done
                    ? 'border-brand-700 bg-brand-700 text-white shadow-[0_4px_10px_-4px_rgba(4,120,87,0.6)]'
                    : current
                      ? 'animate-step-ping border-brand-700 bg-brand-50 text-brand-800'
                      : failedHere
                        ? 'border-red-500 bg-red-50 text-red-700'
                        : 'border-ink/15 bg-white text-ink-faint'
                }`}
              >
                {done ? (
                  <CheckIcon />
                ) : current ? (
                  <span className="h-2 w-2 animate-pulse rounded-full bg-brand-700" aria-hidden />
                ) : failedHere ? (
                  '!'
                ) : (
                  i + 1
                )}
              </span>
              <span
                className={`whitespace-nowrap text-[11px] font-medium sm:text-xs ${
                  done || current ? 'text-ink' : failedHere ? 'text-red-700' : 'text-ink-faint'
                }`}
              >
                {label}
              </span>
            </div>
            {i < job.steps.length - 1 && (
              <span
                className={`mx-2 mt-4 h-0.5 flex-1 rounded ${i < job.step_index || job.status === 'done' ? 'bg-[linear-gradient(90deg,#047857,#10b981)]' : 'bg-ink/10'}`}
                aria-hidden
              />
            )}
          </li>
        )
      })}
    </ol>
  )
}
