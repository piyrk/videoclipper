import { useCallback, useEffect, useState } from 'react'
import { deleteJob, listJobs } from '../api'
import type { Job, JobStatus } from '../api'
import { ProgressBar } from './Progress'

const STATUS_STYLES: Record<JobStatus, string> = {
  queued: 'bg-amber-100 text-amber-900',
  running: 'bg-sky-100 text-sky-900',
  done: 'bg-brand-100 text-brand-800',
  failed: 'bg-red-100 text-red-900',
}

export function StatusBadge({ status, step }: { status: JobStatus; step?: string | null }) {
  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 font-mono text-xs font-medium ${STATUS_STYLES[status]}`}
    >
      {status === 'running' && (
        <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-current" aria-hidden />
      )}
      {status}
      {status === 'running' && step ? ` · ${step}` : ''}
    </span>
  )
}

interface Props {
  onOpen: (job: Job) => void
}

export default function JobsList({ onOpen }: Props) {
  const [jobs, setJobs] = useState<Job[]>([])
  const [error, setError] = useState<string | null>(null)

  const refresh = useCallback(async () => {
    try {
      setJobs(await listJobs())
      setError(null)
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not reach the backend')
    }
  }, [])

  useEffect(() => {
    void refresh()
    const t = setInterval(() => void refresh(), 5000)
    return () => clearInterval(t)
  }, [refresh])

  // Poll faster while anything is active.
  const anyActive = jobs.some((j) => j.status === 'running' || j.status === 'queued')
  useEffect(() => {
    if (!anyActive) return
    const t = setInterval(() => void refresh(), 3000)
    return () => clearInterval(t)
  }, [anyActive, refresh])

  async function remove(id: string) {
    await deleteJob(id)
    await refresh()
  }

  return (
    <section className="mx-auto max-w-4xl">
      <p className="eyebrow">Jobs</p>
      <h1 className="mt-2 text-3xl font-semibold tracking-tight">Your clipping jobs</h1>

      {error && (
        <p role="alert" className="mt-4 rounded-lg bg-red-50 px-4 py-3 text-red-800">
          Backend unreachable — is it running on port 8000? ({error})
        </p>
      )}

      {jobs.length === 0 && !error ? (
        <div className="card mt-6 p-8 text-center text-ink-muted">
          No jobs yet. Start one from the “New Job” tab.
        </div>
      ) : (
        <ul className="mt-6 space-y-3">
          {jobs.map((job) => (
            <li key={job.id} className="card flex flex-wrap items-center gap-3 p-4">
              {job.thumbnail_url ? (
                <img
                  src={job.thumbnail_url}
                  alt=""
                  loading="lazy"
                  className="aspect-video w-24 shrink-0 rounded-md object-cover"
                />
              ) : (
                <span className="flex aspect-video w-24 shrink-0 items-center justify-center rounded-md bg-ink/5 text-ink-faint">
                  <svg viewBox="0 0 24 24" className="h-6 w-6" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden>
                    <rect x="3" y="5" width="18" height="14" rx="2" />
                    <path d="M10 9.5v5l4.5-2.5z" fill="currentColor" stroke="none" />
                  </svg>
                </span>
              )}
              <div className="min-w-0 flex-1">
                <p className="truncate font-medium" title={job.source}>
                  {job.source}
                </p>
                <p className="mt-0.5 font-mono text-xs text-ink-muted">
                  {job.source_type} · {new Date(job.created_at * 1000).toLocaleString()} ·{' '}
                  {job.clips.length} clip{job.clips.length === 1 ? '' : 's'}
                </p>
                {(job.status === 'running' || job.status === 'queued') && (
                  <ProgressBar job={job} className="mt-2 max-w-xs" />
                )}
                {job.status === 'failed' && job.error && (
                  <p className="mt-1 line-clamp-2 text-sm text-red-800">{job.error}</p>
                )}
              </div>
              <StatusBadge status={job.status} step={job.step} />
              <button type="button" className="btn-secondary" onClick={() => onOpen(job)}>
                Open
              </button>
              <button
                type="button"
                className="btn-secondary hover:border-red-300 hover:text-red-700"
                onClick={() => void remove(job.id)}
              >
                Delete
              </button>
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}
