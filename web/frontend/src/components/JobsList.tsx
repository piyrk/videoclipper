import { useCallback, useEffect, useRef, useState } from 'react'
import { createYouTubeJob, diagnostics, getStorageStatus, pruneStorage, type StorageStatus, type Diagnostic, apiUrl, deleteJob, pauseJob, resumeJob, rejectDeleteAllClips, getFeedbackSummary, getInsights, getReviewerReportCard, listClients, listJobs } from '../api'
import type { Client, FeedbackSummary, Insights, Job, JobStatus, ReviewerReportCard } from '../api'
import { ProgressBar, progressFraction } from './Progress'
import { celebrateJob } from './Celebration'

/** Series 4: the workspace chip shown on job rows/headers. */
export function ClientBadge({ job }: { job: Job }) {
  if (!job.client_name) return null
  return (
    <span className="pg-pill ok">
      {job.client_name}
    </span>
  )
}

/* Prototype status colours: queued muted, running sky, review amber,
   done emerald, needs-care rose (soft pill backgrounds). */
const STATUS_STYLES: Record<JobStatus, string> = {
  queued: 'bg-ink/5 text-ink-muted',
  running: 'bg-sky-100 text-sky-900',
  awaiting_selection: 'bg-amber-100 text-amber-900',
  done: 'bg-brand-100 text-brand-800',
  failed: 'bg-red-100 text-red-900',
}
const STATUS_LABELS: Record<JobStatus, string> = {
  queued: 'Queued',
  running: 'Running',
  awaiting_selection: 'Awaiting review',
  done: 'Done',
  failed: 'Needs care',
}

export function StatusBadge({ status, step }: { status: JobStatus; step?: string | null }) {
  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 font-mono text-xs font-medium ${STATUS_STYLES[status]}`}
    >
      {status === 'running' && <span className="status-dot" aria-hidden />}
      {STATUS_LABELS[status]}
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
    <span className="pg-pill violet">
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
  const [storage, setStorage] = useState<StorageStatus | null>(null)
  const [cleaning, setCleaning] = useState(false)
  async function refresh() {
    setError('')
    try {
      const [next, disk] = await Promise.all([diagnostics(), getStorageStatus()])
      setChecks(next)
      setStorage(disk)
    } catch (err) { setError(String(err)) }
  }
  async function cleanup() {
    if (!storage || cleaning || !window.confirm(`Permanently delete ${storage.eligible_files} unreferenced uploads older than ${storage.retention_days} days? Existing jobs and their sources are kept.`)) return
    setCleaning(true)
    try { await pruneStorage(); await refresh() }
    catch (err) { setError(String(err)) }
    finally { setCleaning(false) }
  }
  return <details className="rounded-[18px] border border-ink/10 bg-white p-4" onToggle={e => { if (e.currentTarget.open) void refresh() }}>
    <summary className="cursor-pointer font-semibold">System health</summary>
    <button type="button" className="btn-secondary my-3" onClick={refresh}>Check again</button>
    {error && <p role="alert">{error}</p>}
    {storage && <div className="mb-3 rounded-xl bg-paper p-3 text-sm">
      <strong>Storage cleanup</strong> · {storage.eligible_files} unreferenced uploads older than {storage.retention_days} days ({(storage.eligible_bytes / 2**30).toFixed(2)} GiB)
      <button type="button" className="btn-secondary ml-2" disabled={cleaning || storage.eligible_files === 0} onClick={() => void cleanup()}>{cleaning ? 'Cleaning…' : 'Clean up'}</button>
    </div>}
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
      <div className="card-head"><h2>Openings that travel</h2><span className="sub">avg views</span></div>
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
              ? `“${PATTERN_LABELS[insights.boost_pattern]}” qualify for the scoring bias — tick “Scoring boost” on a new job to apply it (never on by default).`
              : 'No pattern qualifies for the scoring bias yet (needs a bucket at 1.5× the overall average from at least 3 clips).'}
          </p>
        </>
      )}
      {reportCard && (
        <div className="mt-3 border-t border-ink/10 pt-3">
          <div className="card-head"><h2>Reviewer report card</h2><span className="sub">agent vs you</span></div>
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
  /** Merged Jobs & Review page: rail layout, selected highlight. */
  compact?: boolean
  selectedId?: string | null
  onJobs?: (jobs: Job[]) => void
}

export default function JobsList({ onOpen, compact = false, selectedId, onJobs }: Props) {
  const [jobs, setJobs] = useState<Job[]>([])
  const [error, setError] = useState<string | null>(null)
  // Series 4: filter by workspace — 'all', 'none' (personal), or a
  // client id.
  const [clients, setClients] = useState<Client[]>([])
  const [clientFilter, setClientFilter] = useState('all')
  const [query, setQuery] = useState('')
  const [status, setStatus] = useState('all')
  const [loading, setLoading] = useState(true)
  const [retryingId, setRetryingId] = useState<string | null>(null)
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
      onJobs?.(data)
      setError(null)
    } catch (err) {
      if (current === requestId.current) setError(err instanceof Error ? err.message : 'Could not reach the backend')
    } finally {
      if (current === requestId.current) setLoading(false)
    }
  }, [onOpen, onJobs])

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

  /* Retry = a fresh job from the same source + options (the backend
     has no retry endpoint). YouTube only — an uploaded file is gone
     from the browser, so those honestly need a re-upload. */
  async function retry(job: Job) {
    if (job.source_type !== 'youtube' || retryingId) return
    setRetryingId(job.id)
    setError(null)
    try {
      const fresh = await createYouTubeJob(job.source, job.options, job.client_id)
      onOpen(fresh)
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Retry failed')
      setRetryingId(null)
    }
  }

  async function remove(job: Job) {
    if (!window.confirm('Delete this job and its rendered clips? Published posts are not removed from social platforms.')) return
    const deleteSource = job.source_type === 'upload' &&
      window.confirm('Also delete the stored original upload to free disk space? Cancel keeps the original upload.')
    try {
      await deleteJob(job.id, deleteSource)
      await refresh()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Delete failed')
    }
  }

  const [pauseBusyId, setPauseBusyId] = useState<string | null>(null)
  async function togglePause(job: Job) {
    if (pauseBusyId) return
    setPauseBusyId(job.id)
    setError(null)
    try {
      await (job.pause_requested ? resumeJob(job.id) : pauseJob(job.id))
      await refresh()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Pause/resume failed')
    } finally {
      setPauseBusyId(null)
    }
  }

  /* One click: reject + delete ALL clips of this job (Piyush,
     2026-12-21). Destructive, so confirm with count + job name;
     published clips are kept by the backend and reported back. */
  const [purgingId, setPurgingId] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  async function rejectDeleteAll(job: Job) {
    const name = job.source_title || job.source
    const published = job.clips.filter(
      (c) =>
        c.publish.youtube.status === 'published' ||
        c.publish.instagram.status === 'published',
    ).length
    const ok = window.confirm(
      `Reject and delete all ${job.clips.length} clip(s) from "${name}"?\n\n` +
        'The clip files will be removed. This cannot be undone.' +
        (published
          ? `\n\n${published} published clip(s) will be KEPT so their publish history stays.`
          : ''),
    )
    if (!ok) return
    setPurgingId(job.id)
    setError(null)
    setNotice(null)
    try {
      const r = await rejectDeleteAllClips(job.id)
      const kept = r.skipped_published + r.skipped_publishing
      setNotice(
        `Deleted ${r.deleted} clip(s) from "${name}".` +
          (kept ? ` Kept ${kept} published/publishing clip(s).` : ''),
      )
      await refresh()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Reject & delete failed')
    } finally {
      setPurgingId(null)
    }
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
    <section>
      {/* Prototype head: title left, search right, chips below.
          Compact (330px rail): stack title above a full-width search —
          side-by-side squeezed the title to one word per line. */}
      <div className={`workspace-head flex flex-wrap gap-5 ${compact ? 'flex-col items-stretch gap-4' : 'items-end'}`}>
        <div className="min-w-0 flex-1">
          <p className="pg-kicker">{compact ? 'Jobs & Review' : 'Every source, one queue'}</p>
          <h1 className={`pg-title ${compact ? 'pg-title-compact' : ''}`}>{compact ? 'Pick a job, review its clips.' : 'Jobs that keep the factory fed.'}</h1>
          {!compact && (
            <p className="pg-lede">
              One GPU worker, honest progress, and every job one click from
              review. Growth loves a full queue.
            </p>
          )}
        </div>
        {jobs.length > 0 && (
          <div className={`flex min-w-0 items-center gap-3 ${compact ? 'w-full' : ''}`}>
            <input type="search" className={`field min-w-0 max-w-full ${compact ? "flex-1" : "w-72"}`} aria-label="Search jobs" placeholder="Search title or channel…" value={query} onChange={event => setQuery(event.target.value)} />
            <span role="status" className="num shrink-0 whitespace-nowrap text-sm text-ink-muted">{visibleJobs.length} of {jobs.length}</span>
          </div>
        )}
      </div>
      {jobs.length > 0 && (
        <p className="flex flex-wrap gap-2" aria-label="Totals">
          <span className="pg-pill">
            Jobs <span className="num font-semibold" style={{ color: 'var(--em)' }}>{jobs.length}</span>
          </span>
          <span className="pg-pill">
            Clips made <span className="num font-semibold" style={{ color: 'var(--em)' }}>{totalClips}</span>
          </span>
          <span className="pg-pill">
            Published <span className="num font-semibold" style={{ color: 'var(--em)' }}>{totalPublished}</span>
          </span>
        </p>
      )}

      {error && (
        <p role="alert" className="mt-4 rounded-lg bg-red-50 px-4 py-3 text-red-800">
          Backend unreachable — is it running on port 8000? ({error})
        </p>
      )}

      {notice && (
        <p role="status" className="mt-4 rounded-lg bg-emerald-50 px-4 py-3 text-emerald-900">
          {notice}
        </p>
      )}

      {jobs.length > 0 && (
        <div className="mt-4 flex flex-wrap items-center gap-2" role="group" aria-label="Filter jobs">
          {([
            ['all', 'All'],
            ['awaiting_selection', 'Awaiting review'],
            ['running', 'Running'],
            ['queued', 'Queued'],
            ['done', 'Done'],
            ['failed', 'Needs care'],
          ] as const).map(([value, label]) => (
            <button
              key={value}
              type="button"
              aria-pressed={status === value}
              className={`pg-chip${status === value ? ' active' : ''}`}
              onClick={() => setStatus(value)}
            >
              {label}
            </button>
          ))}
          {clients.length > 0 && (
            <label className="ml-auto flex items-center gap-2 text-sm">
              Client
              <select
                id="client_filter"
                className="field w-auto py-1.5"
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
            </label>
          )}
        </div>
      )}
      {loading ? <p role="status" className="mt-6">Loading jobs…</p> : error && !jobs.length ? null : jobs.length === 0 ? (
        <div className="empty-state mt-6">
          No jobs yet. Start one from the “New Job” button — it joins the
          queue behind the current GPU job.
        </div>
      ) : visibleJobs.length === 0 ? (
        <div className="empty-state mt-6">
          No jobs match — clear the search and the queue is right there.{' '}
          <button className="font-semibold text-brand-800 underline" onClick={() => { setQuery(''); setStatus('all'); setClientFilter('all') }}>Clear filters</button>
        </div>
      ) : (
        <ul className={`mt-6 grid gap-4 ${compact ? "" : "md:grid-cols-2 xl:grid-cols-3"}`}>
          {visibleJobs.map((job) => {
            const pct = Math.round(progressFraction(job) * 100)
            return (
            <li key={job.id} aria-current={selectedId === job.id ? "true" : undefined} className={`card card-hover group flex flex-col gap-3 p-4 ${selectedId === job.id ? "ring-2 ring-emerald-400" : ""}`}>
              {job.thumbnail_url ? (
                <span className="relative block w-full shrink-0 overflow-hidden rounded-[10px] ring-1 ring-ink/10">
                  <img
                    src={job.thumbnail_url}
                    alt=""
                    loading="lazy"
                    className="aspect-video w-full object-cover transition-transform duration-200 ease-out group-hover:scale-[1.03]"
                  />
                  <span className="media-scrim pointer-events-none absolute inset-x-0 bottom-0 flex items-end px-2.5 pb-1.5 pt-8">
                    <span className="num text-[11px] font-medium text-white/95">
                      {job.clips.length} clip{job.clips.length === 1 ? '' : 's'}
                      {job.source_duration ? ` · ${Math.floor(job.source_duration / 60)}:${String(Math.floor(job.source_duration % 60)).padStart(2, '0')}` : ''}
                    </span>
                  </span>
                </span>
              ) : (
                <span className="flex aspect-video w-full shrink-0 items-center justify-center rounded-[10px] bg-ink text-ink-faint ring-1 ring-ink/10">
                  <svg viewBox="0 0 24 24" className="h-6 w-6" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden>
                    <rect x="3" y="5" width="18" height="14" rx="2" />
                    <path d="M10 9.5v5l4.5-2.5z" fill="currentColor" stroke="none" />
                  </svg>
                </span>
              )}
              <div className="min-w-0 flex-1">
                <p className="line-clamp-2 text-[15px] font-semibold leading-snug" title={job.source_title ?? undefined}>
                  {job.source_title || (job.source_type === 'youtube' ? 'YouTube video' : job.source)}
                </p>
                <p className="mt-0.5 font-mono text-xs text-ink-muted">
                  {job.source_channel || job.source_type} · {new Date(job.created_at * 1000).toLocaleString()} ·{' '}
                  {job.clips.length} clip{job.clips.length === 1 ? '' : 's'}
                </p>
                <p className="mt-2 flex flex-wrap gap-1.5">
                  <OriginBadge job={job} />
                  <ClientBadge job={job} />
                  {job.clips.length > 0 && (
                    <span className="pg-pill">{job.clips.length} candidates</span>
                  )}
                  {job.clips.some((c) => c.approval?.status === 'approved') && (
                    <span className="pg-pill ok">
                      {job.clips.filter((c) => c.approval?.status === 'approved').length} approved
                    </span>
                  )}
                  <span className="pg-pill">
                    Whisper {job.options.model}
                    {job.options.language ? ` · ${job.options.language === 'hi' ? 'Hindi' : job.options.language === 'en' ? 'English' : job.options.language}` : ' · Auto'}
                  </span>
                </p>
                {(job.status === 'running' || job.status === 'queued') && (
                  <div className="mt-2.5 flex items-center gap-2.5">
                    <ProgressBar job={job} className="flex-1" />
                    <span className="num text-xs font-semibold" aria-label={`Progress ${pct} percent`}>
                      {job.status === 'queued' ? 'queued' : `${pct}%`}
                    </span>
                  </div>
                )}
                {job.status === 'failed' && job.error && (
                  <p className="mt-1 line-clamp-2 text-sm text-red-800">{job.error}</p>
                )}
                {job.status === 'failed' && job.source_type === 'upload' && (
                  <p className="mt-1 text-xs text-ink-muted">
                    Uploaded source — retry needs the file again via New Job.
                  </p>
                )}
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <StatusBadge status={job.status} step={job.step} />
                {job.paused ? (
                  <span className="pg-pill">Paused</span>
                ) : job.pause_requested ? (
                  <span className="pg-pill">Pausing after this stage…</span>
                ) : null}
                <span className="flex-1" />
                {(job.status === 'queued' || job.status === 'running') && (
                  <button
                    type="button"
                    className="btn-secondary"
                    disabled={pauseBusyId === job.id}
                    title={job.pause_requested
                      ? 'Resume this job'
                      : 'Pause: the current stage finishes, then the job holds with the GPU free'}
                    onClick={() => void togglePause(job)}
                  >
                    {pauseBusyId === job.id ? '…' : job.pause_requested ? 'Resume' : 'Pause'}
                  </button>
                )}
                {job.status === 'failed' && job.source_type === 'youtube' && (
                  <button
                    type="button"
                    className="btn-primary"
                    disabled={retryingId === job.id}
                    title="Start a fresh job from the same source and options"
                    onClick={() => void retry(job)}
                  >
                    {retryingId === job.id ? 'Retrying…' : 'Retry'}
                  </button>
                )}
                <button
                  type="button"
                  className={job.status === 'awaiting_selection' ? 'btn-primary' : 'btn-secondary'}
                  onClick={() => onOpen(job)}
                >
                  {selectedId === job.id ? 'In studio' : job.status === 'awaiting_selection' ? 'Review clips' : compact ? 'Open in studio' : 'Details'}
                </button>
                {job.clips.length > 0 && (
                  <button
                    type="button"
                    className="btn-secondary hover:border-red-300 hover:text-red-700"
                    disabled={purgingId === job.id}
                    title="Reject and delete every clip from this video (published clips are kept)"
                    onClick={() => void rejectDeleteAll(job)}
                  >
                    {purgingId === job.id ? 'Deleting…' : 'Reject & delete all clips'}
                  </button>
                )}
                <button
                  type="button"
                  className="btn-secondary hover:border-red-300 hover:text-red-700"
                  onClick={() => void remove(job)}
                >
                  Delete
                </button>
              </div>
              <ClipPreviewStrip job={job} onOpen={onOpen} />
            </li>
            )
          })}
        </ul>
      )}

      {!compact && (
        <div className="mt-8 space-y-4">
          <HealthPanel />
          <InsightsCard />
        </div>
      )}
    </section>
  )
}
