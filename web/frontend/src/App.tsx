import { useCallback, useEffect, useState } from 'react'
import NewJob from './components/NewJob'
import JobsList from './components/JobsList'
import JobDetail from './components/JobDetail'
import Monitors from './components/Monitors'
import Clients from './components/Clients'
import Login from './components/Login'
import { CelebrationToasts } from './components/Celebration'
import { fetchMe, logout, setUnauthorizedHandler } from './api'
import type { AuthState, Job } from './api'

type View =
  | { name: 'new' }
  | { name: 'jobs' }
  | { name: 'job'; id: string }
  | { name: 'monitors' }
  | { name: 'clients' }

export default function App() {
  const [dark, setDark] = useState(() => {
    try { return localStorage.getItem('clipper-theme') === 'dark' } catch { return false }
  })
  useEffect(() => {
    document.documentElement.classList.toggle('dark', dark)
    try { localStorage.setItem('clipper-theme', dark ? 'dark' : 'light') } catch { /* session only */ }
  }, [dark])
  const [view, setView] = useState<View>({ name: 'new' })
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
        <div className="mx-auto flex max-w-6xl flex-wrap items-center gap-3 px-4 py-3.5 sm:px-6">
          <p className="flex items-center gap-2.5 text-xl font-bold tracking-tight">
            <span
              className="flex h-9 w-9 items-center justify-center rounded-xl bg-[linear-gradient(135deg,#10b981_0%,#047857_60%,#065f46_100%)] shadow-glow"
              aria-hidden
            >
              <svg viewBox="0 0 24 24" className="ml-0.5 h-[18px] w-[18px]" fill="white">
                <path d="M8 5.5v13l11-6.5z" />
              </svg>
            </span>
            Universal <span className="-ml-1.5 bg-[linear-gradient(120deg,#059669,#047857)] bg-clip-text text-transparent">Clipper</span>
          </p>
          <button type="button" aria-pressed={dark} className="btn-secondary ml-auto px-3 text-sm" onClick={() => setDark(!dark)}>Dark mode</button>
          {!gated && (
            <nav className="ml-auto flex w-full flex-wrap gap-1.5 [&>button]:grow [&>button]:px-2 sm:w-auto sm:[&>button]:px-4" aria-label="Main">
              <button
                type="button"
                className={view.name === 'new' ? 'btn-primary' : 'btn-secondary'}
                onClick={() => setView({ name: 'new' })}
              >
                New Job
              </button>
              <button
                type="button"
                className={view.name === 'jobs' || view.name === 'job' ? 'btn-primary' : 'btn-secondary'}
                onClick={() => setView({ name: 'jobs' })}
              >
                Jobs
              </button>
              <button
                type="button"
                className={view.name === 'monitors' ? 'btn-primary' : 'btn-secondary'}
                onClick={() => setView({ name: 'monitors' })}
              >
                Monitors
              </button>
              <button
                type="button"
                className={view.name === 'clients' ? 'btn-primary' : 'btn-secondary'}
                onClick={() => setView({ name: 'clients' })}
              >
                Clients
              </button>
              {auth?.auth_required && auth.authenticated && (
                <button
                  type="button"
                  className="btn-secondary"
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
            {view.name === 'new' && <NewJob onCreated={openJob} />}
            {view.name === 'jobs' && <JobsList onOpen={openJob} />}
            {view.name === 'job' && (
              <JobDetail jobId={view.id} onBack={() => setView({ name: 'jobs' })} />
            )}
            {view.name === 'monitors' && <Monitors onOpen={openJob} />}
            {view.name === 'clients' && <Clients />}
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
