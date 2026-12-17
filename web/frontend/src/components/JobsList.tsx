import { useCallback, useEffect, useRef, useState } from 'react'
import { diagnostics, type Diagnostic, apiUrl, deleteJob, getFeedbackSummary, getInsights, getReviewerReportCard, listClients, listJobs } from '../api'
import type { Client, FeedbackSummary, Insights, Job, JobStatus, ReviewerReportCard } from '../api'
import { ProgressBar } from './Progress'
import { celebrateJob } from './Celebration'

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
      {status === 'running' && <span className="status-dot" aria-hidden />}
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

/** Colour half of JobDetail's score pill (same thresholds: emerald ≥70,
 * amber ≥45, neutral below). The strip's pills are too small for the
 * full .score-pill padding, so only the colour classes are reused. */
function scoreColourClass(score100: number): string {
  if (score100 >= 70) return 'score-high'
  if (score100 >= 45) return 'score-mid'
  return 'score-low'
}

/** Jobs-page polish: a filmstrip of the job's clip posters under the
 * row's main line. Purely presentational — it renders only when clips
 * carry thumbnail URLs (otherwise the row looks exactly as before) and
 * delegates clicks to the row's existing onOpen. */
function ClipPreviewStrip({ job, onOpen }: { job: Job; onOpen: (job: Job) => void }) {
  const thumbnailed = job.clips.filter((c) => c.thumbnail_url)
  if (thumbnailed.length === 0) return null
  const shown = thumbnailed.slice(0, 6)
  const extra = thumbnailed.length - shown.length
  return (
    <div className="flex w-full flex-wrap items-center gap-2 border-t border-ink/5 pt-3">
      {shown.map((clip) => (
        <button
          key={clip.clip_id}
          type="button"
          onClick={() => onOpen(job)}
          title={clip.title}
          aria-label={`Open job to view clip: ${clip.title}`}
          className="relative block aspect-[9/16] h-16 shrink-0 overflow-hidden rounded-lg shadow-[0_4px_10px_-6px_rgba(28,42,33,0.4)] ring-1 ring-ink/10 transition-[transform,box-shadow] duration-200 ease-out hover:-translate-y-0.5 hover:scale-[1.04] hover:shadow-lift focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
        >
          <img
            src={apiUrl(clip.thumbnail_url as string)}
            alt=""
            loading="lazy"
            className="h-full w-full object-cover"
          />
          {clip.score > 0 && (
            <span
              className={`absolute bottom-1 right-1 inline-flex items-center rounded-full px-1.5 py-px font-mono text-[10px] font-semibold shadow-sm ${scoreColourClass(clip.score * 100)}`}
            >
              {Math.round(clip.score * 100)}
            </span>
          )}
        </button>
      ))}
      {extra > 0 && (
        <span className="inline-flex h-16 items-center rounded-lg bg-brand-50 px-2.5 font-mono text-xs font-medium text-brand-800 ring-1 ring-ink/10">
          +{extra}
        </span>
      )}
    </div>
  )
}

const PATTERN_LABELS: Record<string, string> = {
  question: 'Question openings',
  number: 'Number openings',
  statement: 'Statement openings',
}

/** Series 3 performance loop: published-clip views bucketed by opening
 * pattern, with sample sizes — the data behind the opt-in scoring bias. */
function HealthPanel() {
  const [checks, setChecks] = useState<Diagnostic[]>([])
  const [error, setError] = useState('')
  async function refresh() {
    setError('')
    try { setChecks(await diagnostics()) } catch (err) { setError(String(err)) }
  }
  return <details className="rounded-2xl border border-ink/10 bg-white p-4" onToggle={e => { if (e.currentTarget.open) void refresh() }}>
    <summary className="cursor-pointer font-semibold">System health</summary>
    <button type="button" className="btn-secondary my-3" onClick={refresh}>Check again</button>
    {error && <p role="alert">{error}</p>}
    <ul className="grid gap-3 sm:grid-cols-2">{checks.map(c => <li key={c.name} className="rounded-xl bg-paper p-3 text-sm">
      <strong>{c.name}</strong> · {c.detail}
      {!c.ready && <p className="mt-1 break-words text-amber-900">{c.fix}</p>}
    </li>)}</ul>
  </details>
}

function InsightsCard() {
  const [insights, setInsights] = useState<Insights | null>(null)
  // Series 6: feedback-dataset size, shown as one line in this card.
  const [feedbackSummary, setFeedbackSummary] = useState<FeedbackSummary | null>(null)
  // Series 7: reviewer-agent report card (agent vs human agreement).
  const [reportCard, setReportCard] = useState<ReviewerReportCard | null>(null)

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
      getFeedbackSummary()
        .then((d) => {
          if (live) setFeedbackSummary(d)
        })
        .catch(() => {
          /* the training-data line is best-effort too */
        })
      getReviewerReportCard()
        .then((d) => {
          if (live) setReportCard(d)
        })
        .catch(() => {
          /* the report card is best-effort too */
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

  const labelledExamples = feedbackSummary
    ? (feedbackSummary.by_type.review_decision ?? 0) +
      (feedbackSummary.by_type.auto_outcome ?? 0)
    : 0

  return (
    <div className="card surface-tint mt-6 p-5">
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
      {reportCard && (
        <div className="mt-3 border-t border-ink/10 pt-3">
          <p className="eyebrow">Reviewer agent report card</p>
          {reportCard.agreement_rate === null ? (
            <p className="mt-1.5 text-sm text-ink-muted">
              No agent-vs-you decisions yet. Run a Review job with the reviewer
              agent on (Assist is the default) and make your picks — this card
              then shows how often the agent agreed with you. The agent only
              recommends; it never renders or publishes by itself.
            </p>
          ) : (
            <p className="mt-1.5 text-sm text-ink-muted">
              Agent agreed with you on{' '}
              <span className="font-semibold text-ink">
                {Math.round(reportCard.agreement_rate * 100)}%
              </span>{' '}
              of decided calls ({reportCard.agreed}/{reportCard.decided} —{' '}
              {reportCard.approve_agreed}/{reportCard.approve_total} approves kept,{' '}
              {reportCard.reject_agreed}/{reportCard.reject_total} rejects left
              unpicked
              {reportCard.needs_your_eye_total > 0 &&
                `, ${reportCard.needs_your_eye_total} flagged needs-your-eye`}).
            </p>
          )}
        </div>
      )}
      {feedbackSummary && (
        <p className="mt-3 border-t border-ink/10 pt-3 font-mono text-xs text-ink-muted">
          Training data: {labelledExamples} labelled example
          {labelledExamples === 1 ? '' : 's'}
          {feedbackSummary.labelled_clips > 0 &&
            ` · ${feedbackSummary.labelled_clips} clip${feedbackSummary.labelled_clips === 1 ? '' : 's'} with outcomes`}
        </p>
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
  const [query, setQuery] = useState('')
  const [status, setStatus] = useState('all')
  const [loading, setLoading] = useState(true)
  const requestId = useRef(0)

  // Extras pack: remember the last-seen status per job so a poll that
  // observes an active → done/failed crossing can fire the celebration
  // toast (celebrateJob itself guarantees once-per-job-per-session).
  // The first load only seeds the map — nothing celebrates on arrival.
  const prevStatusById = useRef(new Map<string, JobStatus>())

  const refresh = useCallback(async () => {
    const current = ++requestId.current
    try {
      const data = await listJobs()
      if (current !== requestId.current) return
      for (const job of data) {
        const prev = prevStatusById.current.get(job.id)
        prevStatusById.current.set(job.id, job.status)
        if (
          (prev === 'running' || prev === 'queued') &&
          (job.status === 'done' || job.status === 'failed')
        ) {
          celebrateJob(job, job.status, () => onOpen(job))
        }
      }
      setJobs(data)
      setError(null)
    } catch (err) {
      if (current === requestId.current) setError(err instanceof Error ? err.message : 'Could not reach the backend')
    } finally {
      if (current === requestId.current) setLoading(false)
    }
  }, [onOpen])

  useEffect(() => {
    listClients()
      .then(setClients)
      .catch(() => setClients([]))
  }, [])

  const search = query.trim().toLowerCase()
  const visibleJobs = jobs.filter((job) => {
    if (status !== 'all' && job.status !== status) return false
    if (search && ![job.source_title, job.source_channel, job.source, job.id, job.client_name, ...job.clips.map(clip => clip.title)]
      .some(value => value?.toLowerCase().includes(search))) return false
    if (clientFilter === 'all') return true
    if (clientFilter === 'none') return !job.client_id
    return job.client_id === clientFilter
  })

  const anyActive = jobs.some((j) => j.status === 'running' || j.status === 'queued')
  useEffect(() => {
    let stopped = false
    let timer: number | undefined
    async function poll() {
      if (!document.hidden) await refresh()
      if (!stopped) timer = window.setTimeout(poll, anyActive ? 3000 : 5000)
    }
    void poll()
    return () => {
      stopped = true
      requestId.current++
      window.clearTimeout(timer)
    }
  }, [anyActive, refresh])

  async function remove(id: string) {
    await deleteJob(id)
    await refresh()
  }

  // Header stats — derived only from the jobs this component already
  // fetched; no extra requests.
  const totalClips = jobs.reduce((n, j) => n + j.clips.length, 0)
  const totalPublished = jobs.reduce(
    (n, j) =>
      n +
      j.clips.filter(
        (c) =>
          c.publish.youtube.status === 'published' ||
          c.publish.instagram.status === 'published',
      ).length,
    0,
  )

  return (
    <section className="mx-auto max-w-4xl">
      <p className="eyebrow">Jobs</p>
      <h1 className="mt-2 text-4xl font-bold tracking-tight">Your clipping jobs</h1>
      {jobs.length > 0 && (
        <p className="mt-4 flex flex-wrap gap-2" aria-label="Totals">
          <span className="inline-flex items-center gap-2 rounded-full border border-ink/10 bg-white px-3.5 py-1.5 text-sm shadow-card">
            Jobs <span className="num font-semibold text-brand-800">{jobs.length}</span>
          </span>
          <span className="inline-flex items-center gap-2 rounded-full border border-ink/10 bg-white px-3.5 py-1.5 text-sm shadow-card">
            Clips made <span className="num font-semibold text-brand-800">{totalClips}</span>
          </span>
          <span className="inline-flex items-center gap-2 rounded-full border border-ink/10 bg-white px-3.5 py-1.5 text-sm shadow-card">
            Published <span className="num font-semibold text-brand-800">{totalPublished}</span>
          </span>
        </p>
      )}

      {error && (
        <p role="alert" className="mt-4 rounded-lg bg-red-50 px-4 py-3 text-red-800">
          Backend unreachable — is it running on port 8000? ({error})
        </p>
      )}

      <HealthPanel />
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

      {jobs.length > 0 && (
        <div className="mt-5 grid items-center gap-3 sm:grid-cols-[1fr_12rem_auto]">
          <input type="search" className="field" aria-label="Search jobs" placeholder="Search videos, clips or clients" value={query} onChange={event => setQuery(event.target.value)} />
          <select className="field" aria-label="Job status" value={status} onChange={event => setStatus(event.target.value)}>
            <option value="all">All statuses</option>
            <option value="awaiting_selection">Needs review</option>
            <option value="running">Running</option>
            <option value="queued">Queued</option>
            <option value="done">Completed</option>
            <option value="failed">Failed</option>
          </select>
          <span role="status" className="num text-sm text-ink-muted">{visibleJobs.length} of {jobs.length}</span>
        </div>
      )}
      {loading ? <p role="status" className="mt-6">Loading jobs…</p> : error && !jobs.length ? null : jobs.length === 0 ? (
        <div className="empty-state mt-6">
          No jobs yet. Start one from the “New Job” tab.
        </div>
      ) : visibleJobs.length === 0 ? (
        <div className="empty-state mt-6">
          No matching jobs.{' '}
          <button className="font-semibold text-brand-800 underline" onClick={() => { setQuery(''); setStatus('all'); setClientFilter('all') }}>Clear filters</button>
        </div>
      ) : (
        <ul className="mt-6 space-y-3">
          {visibleJobs.map((job) => (
            <li key={job.id} className="card card-hover group flex flex-wrap items-center gap-3 p-4">
              {job.thumbnail_url ? (
                <span className="relative block w-full shrink-0 overflow-hidden rounded-xl shadow-[0_6px_16px_-8px_rgba(28,42,33,0.45)] ring-1 ring-ink/10 sm:w-48">
                  <img
                    src={job.thumbnail_url}
                    alt=""
                    loading="lazy"
                    className="aspect-video w-full object-cover transition-transform duration-200 ease-out group-hover:scale-[1.03]"
                  />
                  <span className="media-scrim pointer-events-none absolute inset-x-0 bottom-0 flex items-end px-2.5 pb-1.5 pt-8">
                    <span className="num text-[11px] font-medium text-white/95">
                      {job.clips.length} clip{job.clips.length === 1 ? '' : 's'}
                    </span>
                  </span>
                </span>
              ) : (
                <span className="flex aspect-video w-full shrink-0 items-center justify-center rounded-xl bg-ink text-ink-faint ring-1 ring-ink/10 sm:w-48">
                  <svg viewBox="0 0 24 24" className="h-6 w-6" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden>
                    <rect x="3" y="5" width="18" height="14" rx="2" />
                    <path d="M10 9.5v5l4.5-2.5z" fill="currentColor" stroke="none" />
                  </svg>
                </span>
              )}
              <div className="min-w-0 flex-1">
                <p className="truncate font-medium" title={job.source_title ?? undefined}>
                  {job.source_title || (job.source_type === 'youtube' ? 'YouTube video' : job.source)}
                </p>
                <p className="mt-0.5 font-mono text-xs text-ink-muted">
                  {job.source_channel || job.source_type} · {job.source_duration ? Math.floor(job.source_duration / 60) + ':' + String(Math.floor(job.source_duration % 60)).padStart(2, '0') + ' · ' : ''}{new Date(job.created_at * 1000).toLocaleString()} ·{' '}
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
              <ClipPreviewStrip job={job} onOpen={onOpen} />
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}
