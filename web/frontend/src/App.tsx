import { useState } from 'react'
import NewJob from './components/NewJob'
import JobsList from './components/JobsList'
import JobDetail from './components/JobDetail'
import Monitors from './components/Monitors'
import type { Job } from './api'

type View =
  | { name: 'new' }
  | { name: 'jobs' }
  | { name: 'job'; id: string }
  | { name: 'monitors' }

export default function App() {
  const [view, setView] = useState<View>({ name: 'new' })

  function openJob(job: Job) {
    setView({ name: 'job', id: job.id })
  }

  return (
    <div className="min-h-screen">
      <header className="border-b border-ink/10 bg-paper">
        <div className="mx-auto flex max-w-6xl flex-wrap items-center gap-3 px-4 py-4 sm:px-6">
          <p className="text-xl font-bold tracking-tight">
            Universal <span className="text-brand-700">Clipper</span>
          </p>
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
          </nav>
        </div>
      </header>

      <main className="px-4 py-8 sm:px-6">
        {view.name === 'new' && <NewJob onCreated={openJob} />}
        {view.name === 'jobs' && <JobsList onOpen={openJob} />}
        {view.name === 'job' && (
          <JobDetail jobId={view.id} onBack={() => setView({ name: 'jobs' })} />
        )}
        {view.name === 'monitors' && <Monitors onOpen={openJob} />}
      </main>

      <footer className="border-t border-ink/10 py-6 text-center font-mono text-xs text-ink-muted">
        Universal Clipper — long videos in, vertical Shorts out.
      </footer>
    </div>
  )
}
