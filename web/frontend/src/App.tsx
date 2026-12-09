import { useCallback, useEffect, useState } from 'react'
import NewJob from './components/NewJob'
import JobsList from './components/JobsList'
import JobDetail from './components/JobDetail'
import Monitors from './components/Monitors'
import Clients from './components/Clients'
import Login from './components/Login'
import { fetchMe, logout, setUnauthorizedHandler } from './api'
import type { AuthState, Job } from './api'

type View =
  | { name: 'new' }
  | { name: 'jobs' }
  | { name: 'job'; id: string }
  | { name: 'monitors' }
  | { name: 'clients' }

export default function App() {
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
      <header className="border-b border-ink/10 bg-paper">
        <div className="mx-auto flex max-w-6xl flex-wrap items-center gap-3 px-4 py-4 sm:px-6">
          <p className="text-xl font-bold tracking-tight">
            Universal <span className="text-brand-700">Clipper</span>
          </p>
          {!gated && (
            <nav className="ml-auto flex gap-2" aria-label="Main">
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

      <main className="px-4 py-8 sm:px-6">
        {auth === null ? (
          <p className="mt-6 text-center text-ink-muted">Loading…</p>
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

      <footer className="border-t border-ink/10 py-6 text-center font-mono text-xs text-ink-muted">
        Universal Clipper — long videos in, vertical Shorts out.
      </footer>
    </div>
  )
}
