import { useEffect, useState } from 'react'

/** Job-complete celebration (extras pack).
 *
 * A tiny pub/sub: any view that polls job statuses (JobsList,
 * JobDetail) calls `celebrateJob(...)` when it observes a job it was
 * watching cross from an active status into done/failed. The
 * `<CelebrationToasts />` host (mounted once in App) renders the toast
 * stack bottom-right and, for successes only, fires one light
 * hand-rolled canvas confetti burst.
 *
 * Guards: at most one celebration per job id per session (module-level
 * Set, shared across views); confetti is skipped entirely under
 * prefers-reduced-motion; failed jobs get a toast only, in the app's
 * existing error styling. No dependencies, no new API calls — the
 * toast reuses the job record the polling view already holds, and its
 * "View clips" button runs the call-site's own navigation callback. */

export interface CelebrationJobInfo {
  id: string
  source: string
  thumbnail_url: string | null
}

interface Toast {
  key: number
  job: CelebrationJobInfo
  status: 'done' | 'failed'
  onView: () => void
}

type Listener = (toast: Toast) => void

const listeners = new Set<Listener>()
const firedJobIds = new Set<string>()
let nextKey = 1

export function celebrateJob(
  job: CelebrationJobInfo,
  status: 'done' | 'failed',
  onView: () => void,
): void {
  if (firedJobIds.has(job.id)) return
  firedJobIds.add(job.id)
  const toast: Toast = { key: nextKey++, job, status, onView }
  listeners.forEach((fn) => fn(toast))
  if (status === 'done') confettiBurst()
}

/* ── Confetti: ~40 hand-rolled canvas pieces, emerald/paper/amber,
      under 1.5 s, then the canvas removes itself. ─────────────────── */

const CONFETTI_COLORS = ['#047857', '#10b981', '#059669', '#f59e0b', '#faf9f6', '#d1fae5']

function confettiBurst(): void {
  if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) return
  const canvas = document.createElement('canvas')
  canvas.style.cssText =
    'position:fixed;inset:0;width:100%;height:100%;pointer-events:none;z-index:80'
  canvas.width = window.innerWidth
  canvas.height = window.innerHeight
  document.body.appendChild(canvas)
  const g = canvas.getContext('2d')
  if (!g) {
    canvas.remove()
    return
  }
  const pieces = Array.from({ length: 42 }, () => ({
    x: canvas.width / 2 + (Math.random() - 0.5) * canvas.width * 0.35,
    y: canvas.height * 0.72 + (Math.random() - 0.5) * 24,
    vx: (Math.random() - 0.5) * 9,
    vy: -(6 + Math.random() * 7),
    w: 5 + Math.random() * 6,
    h: 3 + Math.random() * 5,
    rot: Math.random() * Math.PI,
    vr: (Math.random() - 0.5) * 0.3,
    color: CONFETTI_COLORS[Math.floor(Math.random() * CONFETTI_COLORS.length)],
  }))
  const started = performance.now()
  const DURATION = 1400
  function frame(now: number) {
    const t = now - started
    g!.clearRect(0, 0, canvas.width, canvas.height)
    const fade = t > DURATION - 350 ? Math.max(0, (DURATION - t) / 350) : 1
    for (const p of pieces) {
      p.x += p.vx
      p.y += p.vy
      p.vy += 0.28 // gravity
      p.vx *= 0.99 // drag
      p.rot += p.vr
      g!.save()
      g!.translate(p.x, p.y)
      g!.rotate(p.rot)
      g!.globalAlpha = fade
      g!.fillStyle = p.color
      g!.fillRect(-p.w / 2, -p.h / 2, p.w, p.h)
      g!.restore()
    }
    if (t < DURATION) requestAnimationFrame(frame)
    else canvas.remove()
  }
  requestAnimationFrame(frame)
}

/* ── Toast host ─────────────────────────────────────────────────────── */

const AUTO_DISMISS_MS = 6000

export function CelebrationToasts() {
  const [toasts, setToasts] = useState<Toast[]>([])

  useEffect(() => {
    const listener: Listener = (toast) => {
      setToasts((prev) => [...prev.slice(-2), toast])
      setTimeout(() => {
        setToasts((prev) => prev.filter((t) => t.key !== toast.key))
      }, AUTO_DISMISS_MS)
    }
    listeners.add(listener)
    return () => {
      listeners.delete(listener)
    }
  }, [])

  if (toasts.length === 0) return null

  return (
    <div className="pointer-events-none fixed bottom-4 right-4 z-[70] flex w-[min(92vw,360px)] flex-col gap-3">
      {toasts.map((toast) => (
        <div
          key={toast.key}
          role="status"
          className={`card pointer-events-auto flex animate-toast-in items-center gap-3 p-3 shadow-lift ${
            toast.status === 'failed' ? 'border-red-200 bg-red-50' : ''
          }`}
        >
          {toast.job.thumbnail_url ? (
            <img
              src={toast.job.thumbnail_url}
              alt=""
              className="aspect-video w-16 shrink-0 rounded-lg object-cover ring-1 ring-ink/10"
            />
          ) : (
            <span className="flex aspect-video w-16 shrink-0 items-center justify-center rounded-lg bg-ink text-ink-faint ring-1 ring-ink/10">
              <svg viewBox="0 0 24 24" className="h-5 w-5" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden>
                <rect x="3" y="5" width="18" height="14" rx="2" />
                <path d="M10 9.5v5l4.5-2.5z" fill="currentColor" stroke="none" />
              </svg>
            </span>
          )}
          <div className="min-w-0 flex-1">
            <p
              className={`truncate text-sm font-semibold ${toast.status === 'failed' ? 'text-red-900' : ''}`}
              title={toast.job.source}
            >
              {toast.status === 'done' ? 'Job finished' : 'Job failed'}
            </p>
            <p className="truncate text-xs text-ink-muted" title={toast.job.source}>
              {toast.job.source}
            </p>
            <button
              type="button"
              className="mt-1.5 text-xs font-semibold text-brand-700 underline-offset-2 hover:underline"
              onClick={() => {
                toast.onView()
                setToasts((prev) => prev.filter((t) => t.key !== toast.key))
              }}
            >
              View clips
            </button>
          </div>
          <button
            type="button"
            aria-label="Dismiss notification"
            className="flex h-9 w-9 shrink-0 items-center justify-center self-start rounded-lg text-ink-muted transition-colors duration-200 hover:bg-ink/5 hover:text-ink"
            onClick={() =>
              setToasts((prev) => prev.filter((t) => t.key !== toast.key))
            }
          >
            <svg viewBox="0 0 12 12" className="h-3.5 w-3.5" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden>
              <path d="M2 2l8 8M10 2l-8 8" strokeLinecap="round" />
            </svg>
          </button>
        </div>
      ))}
    </div>
  )
}
