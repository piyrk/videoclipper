import { useCallback, useEffect, useState } from 'react'
import NewJob from './components/NewJob'
import JobsList from './components/JobsList'
import JobDetail from './components/JobDetail'
import Monitors from './components/Monitors'
import Clients from './components/Clients'
import Dashboard from './components/Dashboard'
import { InsightsPage, PublishQueuePage, SettingsPage } from './components/Pages'
import Login from './components/Login'
import { CelebrationToasts } from './components/Celebration'
import { fetchMe, logout, setUnauthorizedHandler } from './api'
import type { AuthState, Job } from './api'

type View =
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

const NAV: { name: View['name']; label: string }[] = [
  { name: 'dashboard', label: 'Dashboard' },
  { name: 'new', label: 'New Job' },
  { name: 'jobs', label: 'Jobs' },
  { name: 'monitors', label: 'Monitors' },
  { name: 'insights', label: 'Insights' },
  { name: 'clients', label: 'Clients' },
  { name: 'publish', label: 'Publish Queue' },
  { name: 'live', label: 'Live Mode' },
  { name: 'settings', label: 'Settings' },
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
      <header className="sticky top-0 z-40 border-b border-ink/10 bg-paper/85 shadow-[0_1px_0_rgba(255,255,255,0.7)_inset,0_12px_32px_-24px_rgba(28,42,33,0.35)] backdrop-blur-md">
        <div className="mx-auto flex max-w-7xl flex-wrap items-center gap-3 px-4 py-3.5 sm:px-6">
          <p className="flex items-center gap-2.5 text-xl font-bold tracking-tight">
            <span
              className="flex h-9 w-9 items-center justify-center rounded-xl bg-[linear-gradient(135deg,#2fe39c_0%,#14d98c_60%,#0db877_100%)] shadow-glow"
              aria-hidden
            >
              <svg viewBox="0 0 24 24" className="ml-0.5 h-[18px] w-[18px]" fill="#052e1d">
                <path d="M8 5.5v13l11-6.5z" />
              </svg>
            </span>
            Universal <span className="-ml-1.5 bg-[linear-gradient(120deg,#14d98c,#0a7a52)] bg-clip-text text-transparent">Clipper</span>
          </p>
          <button type="button" aria-pressed={dark} className="btn-secondary ml-auto px-3 text-sm" onClick={() => setDark(!dark)}>{dark ? 'Light mode' : 'Black mode'}</button>
          {!gated && (
            <nav className="ml-auto flex w-full flex-wrap gap-1.5 [&>button]:grow [&>button]:px-2 sm:w-auto sm:[&>button]:px-3" aria-label="Main">
              {NAV.map((item) => {
                const active =
                  view.name === item.name ||
                  (item.name === 'jobs' && view.name === 'job')
                return (
                  <button
                    key={item.name}
                    type="button"
                    aria-current={active ? 'page' : undefined}
                    className={`${active ? 'btn-primary' : 'btn-secondary'} text-sm`}
                    onClick={() => setView({ name: item.name } as View)}
                  >
                    {item.label}
                  </button>
                )
              })}
              {auth?.auth_required && auth.authenticated && (
                <button
                  type="button"
                  className="btn-secondary text-sm"
                  onClick={() => void doLogout()}
                >
                  Log out
                </button>
              )}
            </nav>
          )}
        </div>
      </header>

      <main id="main-content" tabIndex={-1} className="scroll-mt-24 px-4 py-8 focus:outline-none sm:px-6 sm:py-10">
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
                onOpenPublish={() => setView({ name: 'publish' })}
              />
            )}
            {view.name === 'new' && <NewJob onCreated={openJob} />}
            {view.name === 'jobs' && <JobsList onOpen={openJob} />}
            {view.name === 'job' && (
              <JobDetail jobId={view.id} onBack={() => setView({ name: 'jobs' })} />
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

      <footer className="border-t border-ink/10 bg-white/40 py-6 text-center font-mono text-xs text-ink-muted">
        Universal Clipper — long videos in, vertical Shorts out.
      </footer>

      {/* Job-complete toasts + confetti (extras pack). Views that poll
          job statuses fire celebrateJob() on active→done/failed
          transitions; this host only renders what they send. */}
      <CelebrationToasts />
    </div>
  )
}
