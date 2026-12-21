import { useCallback, useEffect, useState } from 'react'
import type { ReactNode } from 'react'
import NewJob from './components/NewJob'
import JobsList from './components/JobsList'
import JobDetail from './components/JobDetail'
import Monitors from './components/Monitors'
import Clients from './components/Clients'
import Dashboard from './components/Dashboard'
import { InsightsPage, PublishQueuePage, SettingsPage } from './components/Pages'
import Login from './components/Login'
import { CelebrationToasts } from './components/Celebration'
import { diagnostics, fetchMe, listJobs, logout, setUnauthorizedHandler } from './api'
import type { AuthState, Job } from './api'

type View =
  | { name: 'review' }
  | { name: 'dashboard' }
  | { name: 'new' }
  | { name: 'jobs' }
  | { name: 'job'; id: string }
  | { name: 'monitors' }
  | { name: 'insights' }
  | { name: 'clients' }
  | { name: 'publish' }
  | { name: 'live' }
  | { name: 'settings' }

/* Prototype tab order/labels. Review Studio is the per-job studio
   (JobDetail); with no job open it lands on the Job Queue to pick a
   source. New Job is the top-right button, as in the prototype. */
const NAV: { name: View['name']; label: string; icon: ReactNode }[] = [
  {
    name: 'review',
    label: 'Review Studio',
    icon: (
      <>
        <rect x="7" y="2.5" width="10" height="19" rx="2.5" />
        <path d="m10.5 9 4 3-4 3z" fill="currentColor" stroke="none" />
      </>
    ),
  },
  {
    name: 'dashboard',
    label: 'Factory',
    icon: (
      <>
        <path d="M3 21V10l6 4v-4l6 4V6h6v15z" />
        <path d="M3 21h18" />
      </>
    ),
  },
  {
    name: 'jobs',
    label: 'Jobs',
    icon: (
      <>
        <rect x="3" y="4" width="18" height="16" rx="2.5" />
        <path d="M3 9h18M8 4v5" />
      </>
    ),
  },
  {
    name: 'monitors',
    label: 'Monitors',
    icon: (
      <>
        <path d="M4 11a8 8 0 0 1 16 0M6.5 14.5a5 5 0 0 1 11 0" />
        <circle cx="12" cy="18" r="1.6" fill="currentColor" stroke="none" />
      </>
    ),
  },
  {
    name: 'insights',
    label: 'Insights',
    icon: <path d="M4 20V11M10 20V5M16 20v-7M21 20H3" />,
  },
  {
    name: 'clients',
    label: 'Clients',
    icon: (
      <>
        <circle cx="9" cy="8" r="3.2" />
        <path d="M3.5 20c.6-3.2 2.8-5 5.5-5s4.9 1.8 5.5 5M16 5.4a3.2 3.2 0 0 1 0 5.9M17.8 15.3c1.6.7 2.7 2.3 3 4.7" />
      </>
    ),
  },
  {
    name: 'publish',
    label: 'Publish Queue',
    icon: (
      <>
        <path d="M12 16V4m0 0 4 4m-4-4L8 8" />
        <path d="M4 16v3a1.5 1.5 0 0 0 1.5 1.5h13A1.5 1.5 0 0 0 20 19v-3" />
      </>
    ),
  },
  {
    name: 'live',
    label: 'Live Mode',
    icon: (
      <>
        <circle cx="12" cy="12" r="2.4" fill="currentColor" stroke="none" />
        <path d="M7.5 7.5a6.4 6.4 0 0 0 0 9M16.5 7.5a6.4 6.4 0 0 1 0 9M5 5a10 10 0 0 0 0 14M19 5a10 10 0 0 1 0 14" />
      </>
    ),
  },
  {
    name: 'settings',
    label: 'Settings',
    icon: (
      <>
        <circle cx="12" cy="12" r="3.2" />
        <path d="M12 2.8v3M12 18.2v3M2.8 12h3M18.2 12h3M5.5 5.5l2.1 2.1M16.4 16.4l2.1 2.1M18.5 5.5l-2.1 2.1M7.6 16.4l-2.1 2.1" />
      </>
    ),
  },
]

export default function App() {
  const [dark, setDark] = useState(() => {
    try { return localStorage.getItem('clipper-theme') !== 'light' } catch { return true }
  })
  useEffect(() => {
    document.documentElement.classList.toggle('dark', dark)
    try { localStorage.setItem('clipper-theme', dark ? 'dark' : 'light') } catch { /* session only */ }
  }, [dark])
  const [view, setView] = useState<View>({ name: 'dashboard' })
  // Prototype topbar pills, real numbers: approved-today vs the 10/day
  // target, and the one GPU worker's queue. Soft-fails to hidden.
  const [topbar, setTopbar] = useState<{
    approvedToday: number
    queued: number
    running: number
    gpuName: string | null
    vramGb: number | null
    vramUsedGb: number | null
    workers: string | null
  } | null>(null)
  useEffect(() => {
    let live = true
    async function load() {
      try {
        const [jobs, checks] = await Promise.allSettled([listJobs(), diagnostics()])
        if (!live || jobs.status !== 'fulfilled') return
        const startOfDay = new Date()
        startOfDay.setHours(0, 0, 0, 0)
        const approvedToday = jobs.value.reduce(
          (n, j) =>
            n +
            j.clips.filter(
              (c) =>
                c.approval?.status === 'approved' &&
                c.approval.decided_at != null &&
                c.approval.decided_at * 1000 >= startOfDay.getTime(),
            ).length,
          0,
        )
        const gpuCheck =
          checks.status === 'fulfilled'
            ? (checks.value.find((c) => c.name === 'GPU / CUDA') ??
              checks.value.find((c) => c.vram_gb != null))
            : undefined
        const detail = gpuCheck?.detail ?? ''
        const usedMatch = detail.match(/\(([\d.]+) GB used\)/)
        const workersMatch = detail.match(/workers (\d+\/\d+)/)
        setTopbar({
          approvedToday,
          queued: jobs.value.filter((j) => j.status === 'queued').length,
          running: jobs.value.filter((j) => j.status === 'running').length,
          gpuName: detail.match(/RTX\s*\d{3,4}(?:\s*Ti)?/i)?.[0] ?? null,
          vramGb: gpuCheck?.vram_gb ?? null,
          vramUsedGb: usedMatch ? Number(usedMatch[1]) : null,
          workers: workersMatch ? workersMatch[1] : null,
        })
      } catch {
        /* topbar pills are decoration over real data — hide on failure */
      }
    }
    void load()
    const timer = setInterval(() => void load(), 15000)
    return () => {
      live = false
      clearInterval(timer)
    }
  }, [view.name])
  // Series 4 optional admin gate. `auth` stays null until /api/auth/me
  // answers; the login screen is shown ONLY when the backend reports
  // auth_required=true (CLIPPER_ADMIN_PASSWORD set) and no valid
  // session. With no password configured this state is
  // {auth_required: false, authenticated: true} and the app renders
  // exactly as it always has — no login, no prompt, no setup step.
  const [auth, setAuth] = useState<AuthState | null>(null)

  const refreshAuth = useCallback(async () => {
    try {
      setAuth(await fetchMe())
    } catch {
      // Backend unreachable: don't lock the user behind a login screen
      // that could never succeed — the views show their own
      // "backend unreachable" errors.
      setAuth({ auth_required: false, authenticated: true })
    }
  }, [])

  useEffect(() => {
    void refreshAuth()
    setUnauthorizedHandler(() =>
      setAuth({ auth_required: true, authenticated: false }),
    )
    return () => setUnauthorizedHandler(null)
  }, [refreshAuth])

  function openJob(job: Job) {
    setView({ name: 'job', id: job.id })
  }

  async function doLogout() {
    try {
      await logout()
    } catch {
      /* the session is gone either way from the UI's perspective */
    }
    setAuth({ auth_required: true, authenticated: false })
  }

  const gated = auth !== null && auth.auth_required && !auth.authenticated

  return (
    <div className="min-h-screen">
      <header className="topbar">
        <div className="mx-auto flex max-w-[1560px] flex-wrap items-center gap-x-[18px] gap-y-2.5 px-5 py-2.5">
          <div className="flex min-w-0 items-center gap-3">
            <span className="brand-mark" aria-hidden>
              <svg
                viewBox="0 0 24 24"
                className="h-[22px] w-[22px]"
                fill="none"
                stroke="currentColor"
                strokeWidth="2.2"
                strokeLinecap="round"
                strokeLinejoin="round"
              >
                <circle cx="6" cy="6" r="3" />
                <circle cx="6" cy="18" r="3" />
                <path d="M8.1 7.9 20 19M8.1 16.1 20 5" />
              </svg>
            </span>
            <h1 className="brand-name">
              Universal Clipper
              <small className="brand-sub">PERSONAL SHORTS FACTORY</small>
            </h1>
          </div>
          {!gated && (
            <nav className="proto-tabs" role="tablist" aria-label="Views">
              {NAV.map((item) => {
                const active =
                  view.name === item.name ||
                  (item.name === 'review' && view.name === 'job')
                return (
                  <button
                    key={item.name}
                    type="button"
                    role="tab"
                    aria-selected={active}
                    aria-current={active ? 'page' : undefined}
                    className={`proto-tab${active ? ' active' : ''}`}
                    onClick={() => setView({ name: item.name } as View)}
                  >
                    <svg
                      viewBox="0 0 24 24"
                      fill="none"
                      stroke="currentColor"
                      strokeWidth="2"
                      strokeLinecap="round"
                      strokeLinejoin="round"
                      aria-hidden
                    >
                      {item.icon}
                    </svg>
                    {item.label}
                  </button>
                )
              })}
            </nav>
          )}
          <div className="ml-auto flex flex-wrap items-center gap-3">
            {!gated && topbar && (
              <>
                <div className="top-pill" title="Approved today against the daily target">
                  <svg className="h-9 w-9 flex-none -rotate-90" viewBox="0 0 40 40" aria-hidden>
                    <circle cx="20" cy="20" r="16" fill="none" strokeWidth="4" style={{ stroke: 'var(--line2)' }} />
                    <circle
                      cx="20" cy="20" r="16" fill="none" strokeWidth="4" strokeLinecap="round"
                      strokeDasharray={2 * Math.PI * 16}
                      strokeDashoffset={2 * Math.PI * 16 * (1 - Math.min(1, topbar.approvedToday / 10))}
                      style={{ stroke: 'var(--em)', transition: 'stroke-dashoffset .8s cubic-bezier(.22,1,.36,1)' }}
                    />
                  </svg>
                  <div>
                    <b>{topbar.approvedToday}/10 approved</b>
                    <span>today&rsquo;s target</span>
                  </div>
                </div>
                <div className="top-pill gpu-pill" title="GPU status">
                  <span className="gpu-dot" aria-hidden />
                  <div>
                    <b>{topbar.gpuName ?? '1 GPU worker'}</b>
                    <span className="num">
                      {topbar.workers
                        ? `workers ${topbar.workers} · queued ${topbar.queued}`
                        : `running ${topbar.running} · queued ${topbar.queued}`}
                    </span>
                  </div>
                  {topbar.vramGb != null && (
                    <div className="vram">
                      <div className="vram-bar" aria-hidden>
                        <i
                          style={{
                            width:
                              topbar.vramUsedGb != null
                                ? `${Math.min(100, (topbar.vramUsedGb / topbar.vramGb) * 100)}%`
                                : '0%',
                          }}
                        />
                      </div>
                      <small>
                        {topbar.vramUsedGb != null
                          ? `${topbar.vramUsedGb.toFixed(1)} / ${topbar.vramGb.toFixed(1)} GB VRAM`
                          : `${topbar.vramGb.toFixed(1)} GB VRAM`}
                      </small>
                    </div>
                  )}
                </div>
              </>
            )}
            <button
              type="button"
              aria-pressed={dark}
              aria-label={dark ? 'Switch to light theme' : 'Switch to dark theme'}
              title={dark ? 'Light mode' : 'Black mode'}
              className="icon-btn"
              onClick={() => setDark(!dark)}
            >
              {dark ? (
                <svg viewBox="0 0 24 24" className="h-[18px] w-[18px]" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden>
                  <circle cx="12" cy="12" r="4" />
                  <path d="M12 2v2m0 16v2M4.9 4.9l1.4 1.4m11.4 11.4 1.4 1.4M2 12h2m16 0h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4" />
                </svg>
              ) : (
                <svg viewBox="0 0 24 24" className="h-[18px] w-[18px]" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden>
                  <path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z" />
                </svg>
              )}
            </button>
            {!gated && (
              <button
                type="button"
                className={`btn-new${view.name === 'new' ? ' active' : ''}`}
                onClick={() => setView({ name: 'new' })}
              >
                <svg viewBox="0 0 24 24" className="h-4 w-4" fill="none" stroke="currentColor" strokeWidth="2.6" strokeLinecap="round" aria-hidden>
                  <path d="M12 5v14M5 12h14" />
                </svg>
                New Job
              </button>
            )}
            {!gated && auth?.auth_required && auth.authenticated && (
              <button type="button" className="btn-secondary" onClick={() => void doLogout()}>
                Log out
              </button>
            )}
          </div>
        </div>
      </header>

      <main id="main-content" tabIndex={-1} className="mx-auto max-w-[1560px] scroll-mt-24 px-5 py-5 focus:outline-none">
        {auth === null ? (
          <div className="mx-auto max-w-2xl" role="status" aria-label="Loading">
            <div className="skeleton h-8 w-48" />
            <div className="skeleton mt-4 h-40 w-full" />
            <p className="sr-only">Loading…</p>
          </div>
        ) : gated ? (
          <Login onLoggedIn={setAuth} />
        ) : (
          <>
            {view.name === 'dashboard' && (
              <Dashboard
                onNewJob={() => setView({ name: 'new' })}
                onOpenJob={openJob}
                onOpenReview={() => setView({ name: 'review' })}
              />
            )}
            {view.name === 'new' && <NewJob onCreated={openJob} />}
            {(view.name === 'jobs' || view.name === 'review') && <JobsList onOpen={openJob} />}
            {view.name === 'job' && (
              <JobDetail jobId={view.id} onBack={() => setView({ name: 'jobs' })} onOpenJob={openJob} />
            )}
            {view.name === 'monitors' && <Monitors onOpen={openJob} />}
            {view.name === 'insights' && <InsightsPage />}
            {view.name === 'clients' && <Clients />}
            {view.name === 'publish' && <PublishQueuePage onOpenJob={openJob} />}
            {view.name === 'live' && <Monitors onOpen={openJob} focusLive />}
            {view.name === 'settings' && (
              <SettingsPage dark={dark} onToggleDark={() => setDark(!dark)} />
            )}
          </>
        )}
      </main>

      <footer className="mx-auto flex max-w-[1560px] flex-wrap items-center gap-3.5 px-5 pb-[34px] pt-1.5 text-xs" style={{ color: 'var(--faint)' }}>
        <span>
          <b style={{ color: 'var(--muted)' }}>Universal Clipper</b> · Personal Shorts Factory
        </span>
        <span className="num">9:16 · 1080×1920 · 30 FPS · H.264</span>
        <span className="num ml-auto">your approval is the gate</span>
      </footer>

      {/* Job-complete toasts + confetti (extras pack). Views that poll
          job statuses fire celebrateJob() on active→done/failed
          transitions; this host only renders what they send. */}
      <CelebrationToasts />
    </div>
  )
}
