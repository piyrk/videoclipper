import { useCallback, useEffect, useState } from 'react'
import { deleteJob, getInsights, listClients, listJobs } from '../api'
import type { Client, Insights, Job, JobStatus } from '../api'
import { ProgressBar } from './Progress'

/** Series 4: the workspace chip shown on job rows/headers. */
export function ClientBadge({ job }: { job: Job }) {
  if (!job.client_name) return null
  return (
    <span className="inline-flex items-center gap-1.5 rounded-full bg-brand-100 px-2.5 py-1 font-mono text-[11px] font-medium text-brand-800">
      {job.client_name}
    </span>
  )
}

const STATUS_STYLES: Record<JobStatus, string> = {
  queued: 'bg-amber-100 text-amber-900',
  running: 'bg-sky-100 text-sky-900',
  awaiting_selection: 'bg-violet-100 text-violet-900',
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
      {status === 'awaiting_selection' ? 'awaiting selection' : status}
      {status === 'running' && step ? ` · ${step}` : ''}
    </span>
  )
}

/** Series 3 origin chip: monitor-created jobs read "Auto · <channel>",
 * live-session windows read "Live · window N". Hand-created jobs get
 * no chip (origin is null). */
export function OriginBadge({ job }: { job: Job }) {
  const origin = job.origin
  if (!origin) return null
  const label =
    origin.type === 'monitor'
      ? `Auto · ${origin.channel_name ?? 'channel'}`
      : `Live · window ${(origin.window_index ?? 0) + 1}`
  return (
    <span className="inline-flex items-center gap-1.5 rounded-full bg-violet-100 px-2.5 py-1 font-mono text-[11px] font-medium text-violet-900">
      {label}
    </span>
  )
}

const PATTERN_LABELS: Record<string, string> = {
  question: 'Question openings',
  number: 'Number openings',
  statement: 'Statement openings',
}

/** Series 3 performance loop: published-clip views bucketed by opening
 * pattern, with sample sizes — the data behind the opt-in scoring bias. */
function InsightsCard() {
  const [insights, setInsights] = useState<Insights | null>(null)

  useEffect(() => {
    let live = true
    const load = () => {
      getInsights()
        .then((d) => {
          if (live) setInsights(d)
        })
        .catch(() => {
          /* insights are best-effort UI; the jobs list matters more */
        })
    }
    load()
    const t = setInterval(load, 15000)
    return () => {
      live = false
      clearInterval(t)
    }
  }, [])

  if (!insights) return null

  return (
    <div className="card mt-6 p-5">
      <p className="eyebrow">Performance insights</p>
      {insights.total_clips_with_stats === 0 ? (
        <p className="mt-2 text-sm text-ink-muted">
          No published-clip stats yet. Publish a clip, then use “Refresh
          stats” on its job — once enough clips have numbers, this card
          shows which kind of opening earns the most views.
        </p>
      ) : (
        <>
          <div className="mt-3 space-y-1.5">
            {(['question', 'number', 'statement'] as const).map((pattern) => {
              const bucket = insights.buckets[pattern]
              if (!bucket) return null
              const isBest = insights.best_bucket === pattern
              return (
                <p key={pattern} className="flex flex-wrap items-baseline gap-x-3 text-sm">
                  <span className="font-medium">{PATTERN_LABELS[pattern]}</span>
                  <span className="font-mono text-xs text-ink-muted">
                    {bucket.clips} clip{bucket.clips === 1 ? '' : 's'} · avg{' '}
                    {Math.round(bucket.avg_views).toLocaleString()} views
                  </span>
                  {isBest && (
                    <span className="rounded-full bg-brand-100 px-2 py-0.5 font-mono text-[11px] font-medium text-brand-800">
                      best
                    </span>
                  )}
                </p>
              )
            })}
          </div>
          <p className="mt-3 text-sm text-ink-muted">
            {insights.boost_pattern
              ? `“${PATTERN_LABELS[insights.boost_pattern]}” qualify for the scoring bias — tick “Use performance insights” on a new job to apply it (never on by default).`
              : 'No pattern qualifies for the scoring bias yet (needs a bucket at 1.5× the overall average from at least 3 clips).'}
          </p>
        </>
      )}
    </div>
  )
}

interface Props {
  onOpen: (job: Job) => void
}

export default function JobsList({ onOpen }: Props) {
  const [jobs, setJobs] = useState<Job[]>([])
  const [error, setError] = useState<string | null>(null)
  // Series 4: filter by workspace — 'all', 'none' (personal), or a
  // client id.
  const [clients, setClients] = useState<Client[]>([])
  const [clientFilter, setClientFilter] = useState('all')

  const refresh = useCallback(async () => {
    try {
      setJobs(await listJobs())
      setError(null)
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not reach the backend')
    }
  }, [])

  useEffect(() => {
    listClients()
      .then(setClients)
      .catch(() => setClients([]))
  }, [])

  const visibleJobs = jobs.filter((job) => {
    if (clientFilter === 'all') return true
    if (clientFilter === 'none') return !job.client_id
    return job.client_id === clientFilter
  })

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

      <InsightsCard />

      {clients.length > 0 && jobs.length > 0 && (
        <div className="mt-6 flex items-center gap-3">
          <label htmlFor="client_filter" className="font-medium">
            Client
          </label>
          <select
            id="client_filter"
            className="field max-w-xs"
            value={clientFilter}
            onChange={(e) => setClientFilter(e.target.value)}
          >
            <option value="all">All clients</option>
            <option value="none">Personal (no client)</option>
            {clients.map((c) => (
              <option key={c.id} value={c.id}>
                {c.name}
              </option>
            ))}
          </select>
        </div>
      )}

      {jobs.length === 0 && !error ? (
        <div className="card mt-6 p-8 text-center text-ink-muted">
          No jobs yet. Start one from the “New Job” tab.
        </div>
      ) : visibleJobs.length === 0 ? (
        <div className="card mt-6 p-8 text-center text-ink-muted">
          No jobs for this client yet.
        </div>
      ) : (
        <ul className="mt-6 space-y-3">
          {visibleJobs.map((job) => (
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
                {(job.origin || job.client_name) && (
                  <p className="mt-1.5 flex flex-wrap gap-1.5">
                    <OriginBadge job={job} />
                    <ClientBadge job={job} />
                  </p>
                )}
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
