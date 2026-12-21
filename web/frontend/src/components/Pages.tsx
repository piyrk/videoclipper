import { useCallback, useEffect, useState } from 'react'
import {
  apiUrl,
  diagnostics,
  getFeedbackSummary,
  getInsights,
  getReviewerReportCard,
  listJobs,
} from '../api'
import type {
  Clip,
  Diagnostic,
  FeedbackSummary,
  Insights,
  Job,
  ReviewerReportCard,
} from '../api'
import { Reveal } from './Dashboard'

function PageHead({
  eyebrow,
  title,
  children,
}: {
  eyebrow: string
  title: string
  children: string
}) {
  return (
    <div className="workspace-head">
      <p className="eyebrow">{eyebrow}</p>
      <h1 className="mt-2 text-4xl font-extrabold">{title}</h1>
      <p className="mt-2 max-w-2xl text-ink-muted">{children}</p>
    </div>
  )
}

/* ── Insights ─────────────────────────────────────────────────────── */

export function InsightsPage() {
  const [insights, setInsights] = useState<Insights | null>(null)
  const [feedback, setFeedback] = useState<FeedbackSummary | null>(null)
  const [report, setReport] = useState<ReviewerReportCard | null>(null)
  const [loaded, setLoaded] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    let live = true
    Promise.allSettled([getInsights(), getFeedbackSummary(), getReviewerReportCard()]).then(
      ([i, f, r]) => {
        if (!live) return
        if (i.status === 'fulfilled') setInsights(i.value)
        if (f.status === 'fulfilled') setFeedback(f.value)
        if (r.status === 'fulfilled') setReport(r.value)
        if (i.status === 'rejected' && f.status === 'rejected' && r.status === 'rejected') {
          setError('Insights endpoints did not answer — is the backend running?')
        }
        setLoaded(true)
      },
    )
    return () => {
      live = false
    }
  }, [])

  const buckets = insights
    ? Object.entries(insights.buckets).sort((a, b) => b[1].avg_views - a[1].avg_views)
    : []
  const bucketMax = Math.max(1, ...buckets.map(([, b]) => b.avg_views))

  return (
    <section className="mx-auto max-w-5xl">
      <PageHead eyebrow="Performance loop" title="Insights">
        What your published clips actually did — views by opening pattern,
        the feedback dataset your decisions are building, and how often the
        reviewer agent agrees with you. Real numbers only.
      </PageHead>

      {error && (
        <p role="alert" className="mt-5 rounded-xl bg-red-50 px-4 py-3 text-red-800">
          {error}
        </p>
      )}
      {!loaded && !error && (
        <div className="mt-6" role="status" aria-label="Loading insights">
          <div className="skeleton h-40 w-full" />
          <p className="sr-only">Loading…</p>
        </div>
      )}

      {loaded && (
        <>
          <Reveal className="mt-6">
            <div className="card p-5 sm:p-6">
              <h2 className="text-xl font-bold">Views by opening pattern</h2>
              {insights && insights.total_clips_with_stats > 0 && buckets.length > 0 ? (
                <>
                  <p className="num mt-1 text-sm text-ink-muted">
                    {insights.total_clips_with_stats} published clip
                    {insights.total_clips_with_stats === 1 ? '' : 's'} with stats ·
                    overall average {Math.round(insights.overall_avg_views).toLocaleString()} views
                    {insights.best_bucket ? ` · strongest: ${insights.best_bucket}` : ''}
                  </p>
                  <ul className="mt-5 space-y-4">
                    {buckets.map(([name, b]) => (
                      <li key={name}>
                        <div className="flex flex-wrap items-baseline gap-x-3">
                          <span className="font-medium capitalize">{name}</span>
                          <span className="num text-sm text-ink-muted">
                            {b.clips} clip{b.clips === 1 ? '' : 's'} · avg{' '}
                            {Math.round(b.avg_views).toLocaleString()} views · total{' '}
                            {b.total_views.toLocaleString()}
                          </span>
                          {insights.best_bucket === name && (
                            <span className="score-pill score-mid">best</span>
                          )}
                        </div>
                        <div className="mt-1.5 h-2.5 overflow-hidden rounded-full bg-ink/10">
                          <div
                            className="h-full rounded-full transition-[width] duration-500 ease-out"
                            style={{
                              width: `${Math.max(3, (b.avg_views / bucketMax) * 100)}%`,
                              background: 'linear-gradient(90deg,#14d98c,#2fe39c)',
                            }}
                          />
                        </div>
                      </li>
                    ))}
                  </ul>
                  <p className="mt-4 text-sm text-ink-muted">
                    {insights.boost_qualified && insights.boost_pattern
                      ? `“${insights.boost_pattern}” openings clear the bar (≥1.5× average, ≥3 clips) — the opt-in scoring boost on New Job can use this. It stays off unless you tick it.`
                      : 'No opening pattern qualifies for the opt-in scoring boost yet (needs ≥1.5× the overall average across ≥3 clips).'}
                  </p>
                </>
              ) : (
                <p className="mt-2 text-sm leading-relaxed text-ink-muted">
                  No published-clip stats yet. Publish a clip, then refresh
                  stats from its job page — view averages by opening pattern
                  will appear here.
                </p>
              )}
            </div>
          </Reveal>

          <div className="mt-4 grid gap-4 md:grid-cols-2">
            <Reveal>
              <div className="card h-full p-5 sm:p-6">
                <h2 className="text-xl font-bold">Feedback dataset</h2>
                {feedback ? (
                  <>
                    <p className="stat-num mt-4 text-4xl">
                      {feedback.total_rows.toLocaleString()}
                    </p>
                    <p className="mt-1 text-sm text-ink-muted">
                      labelled rows from your review decisions, auto outcomes,
                      publishes and performance
                    </p>
                    <ul className="num mt-4 space-y-1.5 text-sm">
                      <li>
                        Review decisions: {feedback.review_decisions.selected} selected ·{' '}
                        {feedback.review_decisions.rejected} rejected
                      </li>
                      <li>Clips with performance labels: {feedback.labelled_clips}</li>
                      {Object.entries(feedback.by_type).map(([type, n]) => (
                        <li key={type} className="text-ink-muted">
                          {type.replace(/_/g, ' ')}: {n}
                        </li>
                      ))}
                    </ul>
                  </>
                ) : (
                  <p className="mt-2 text-sm text-ink-muted">
                    Feedback summary unavailable right now.
                  </p>
                )}
              </div>
            </Reveal>

            <Reveal delayMs={80}>
              <div className="card h-full p-5 sm:p-6">
                <h2 className="text-xl font-bold">Reviewer report card</h2>
                {report ? (
                  report.total > 0 ? (
                    <>
                      <p className="stat-num mt-4 text-4xl">
                        {report.agreement_rate != null
                          ? `${Math.round(report.agreement_rate * 100)}%`
                          : '—'}
                      </p>
                      <p className="mt-1 text-sm text-ink-muted">
                        agent–human agreement
                        {report.agreement_rate == null
                          ? ' (no decided agent call has met your selection yet)'
                          : ` across ${report.decided} decided call${report.decided === 1 ? '' : 's'}`}
                      </p>
                      <ul className="num mt-4 space-y-1.5 text-sm">
                        <li>
                          Approve calls: {report.approve_agreed}/{report.approve_total} agreed
                        </li>
                        <li>
                          Reject calls: {report.reject_agreed}/{report.reject_total} agreed
                        </li>
                        <li>Flagged “needs your eye”: {report.needs_your_eye_total}</li>
                        <li className="text-ink-muted">Total verdicts: {report.total}</li>
                      </ul>
                    </>
                  ) : (
                    <p className="mt-2 text-sm leading-relaxed text-ink-muted">
                      No reviewer verdicts yet. Run a review-mode job with the
                      reviewer agent on and its agreement with your picks will
                      be tracked here. The agent only assists — it never
                      renders or publishes by itself.
                    </p>
                  )
                ) : (
                  <p className="mt-2 text-sm text-ink-muted">
                    Report card unavailable right now.
                  </p>
                )}
              </div>
            </Reveal>
          </div>
        </>
      )}
    </section>
  )
}

/* ── Publish Queue ────────────────────────────────────────────────── */

interface QueueRow {
  job: Job
  clip: Clip
  kind: 'pending' | 'approved'
}

export function PublishQueuePage({ onOpenJob }: { onOpenJob: (job: Job) => void }) {
  const [jobs, setJobs] = useState<Job[] | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    let live = true
    listJobs()
      .then((js) => live && setJobs(js))
      .catch((e) => live && setError(e instanceof Error ? e.message : String(e)))
    return () => {
      live = false
    }
  }, [])

  const rows: QueueRow[] = []
  let rejected = 0
  for (const job of jobs ?? []) {
    for (const clip of job.clips) {
      const approval = clip.approval?.status ?? 'pending'
      const publishedAnywhere =
        clip.publish.youtube.status === 'published' ||
        clip.publish.instagram.status === 'published'
      if (approval === 'pending') rows.push({ job, clip, kind: 'pending' })
      else if (approval === 'approved' && !publishedAnywhere)
        rows.push({ job, clip, kind: 'approved' })
      else if (approval === 'rejected') rejected += 1
    }
  }
  const pending = rows.filter((r) => r.kind === 'pending')
  const approved = rows.filter((r) => r.kind === 'approved')

  function renderRows(list: QueueRow[], emptyText: string) {
    if (list.length === 0) return <div className="empty-state mt-3">{emptyText}</div>
    return (
      <ul className="mt-3 space-y-2.5">
        {list.map(({ job, clip, kind }) => (
          <li key={`${job.id}-${clip.clip_id}`}>
            <button
              type="button"
              onClick={() => onOpenJob(job)}
              className="card card-hover flex w-full items-center gap-4 p-3.5 text-left"
            >
              {clip.thumbnail_url ? (
                <img
                  src={apiUrl(clip.thumbnail_url)}
                  alt=""
                  loading="lazy"
                  className="aspect-[9/16] w-12 shrink-0 rounded-lg object-cover"
                />
              ) : (
                <span
                  className="stage flex aspect-[9/16] w-12 shrink-0 items-center justify-center rounded-lg"
                  aria-hidden
                >
                  <svg viewBox="0 0 24 24" className="ml-0.5 h-4 w-4" fill="#2fe39c">
                    <path d="M8 5.5v13l11-6.5z" />
                  </svg>
                </span>
              )}
              <span className="min-w-0 flex-1">
                <span className="block truncate font-medium">{clip.title}</span>
                <span className="num mt-0.5 block truncate text-xs text-ink-muted">
                  {job.source_title || job.source} · {clip.duration.toFixed(0)}s · score{' '}
                  {Math.round(clip.score * 100)}
                </span>
                <span className="mt-1.5 flex flex-wrap gap-1.5">
                  <span
                    className={
                      kind === 'approved'
                        ? 'rounded-full bg-brand-100 px-2 py-0.5 font-mono text-[11px] font-semibold text-brand-800'
                        : 'rounded-full bg-amber-100 px-2 py-0.5 font-mono text-[11px] font-semibold text-amber-900'
                    }
                  >
                    {kind === 'approved' ? 'Approved · not published' : 'Awaiting your approval'}
                  </span>
                  <span className="rounded-full bg-ink/5 px-2 py-0.5 font-mono text-[11px] text-ink-muted">
                    YouTube: {clip.publish.youtube.status.replace(/_/g, ' ')}
                  </span>
                  <span className="rounded-full bg-ink/5 px-2 py-0.5 font-mono text-[11px] text-ink-muted">
                    Instagram: {clip.publish.instagram.status.replace(/_/g, ' ')}
                  </span>
                </span>
              </span>
              <span className="shrink-0 font-mono text-xs text-ink-muted">Open job →</span>
            </button>
          </li>
        ))}
      </ul>
    )
  }

  return (
    <section className="mx-auto max-w-4xl">
      <PageHead eyebrow="Your gate" title="Publish Queue">
        Every clip waiting on you, in one place. This queue never publishes
        anything — approval and publishing happen inside the job, clip by
        clip, exactly as the backend enforces.
      </PageHead>

      {error && (
        <p role="alert" className="mt-5 rounded-xl bg-red-50 px-4 py-3 text-red-800">
          Could not load the queue ({error}). Is the backend running?
        </p>
      )}
      {jobs === null && !error && (
        <div className="mt-6" role="status" aria-label="Loading publish queue">
          <div className="skeleton h-32 w-full" />
          <p className="sr-only">Loading…</p>
        </div>
      )}

      {jobs !== null && (
        <>
          <Reveal className="mt-7">
            <h2 className="text-xl font-bold">
              Awaiting your approval{' '}
              <span className="num text-base text-ink-muted">({pending.length})</span>
            </h2>
            {renderRows(
              pending,
              'Nothing awaiting approval. New clips will wait here until you decide.',
            )}
          </Reveal>
          <Reveal className="mt-8">
            <h2 className="text-xl font-bold">
              Approved, not yet published{' '}
              <span className="num text-base text-ink-muted">({approved.length})</span>
            </h2>
            {renderRows(
              approved,
              'No approved clips waiting to go out. Approve a clip in its job and it lands here.',
            )}
          </Reveal>
          {rejected > 0 && (
            <p className="num mt-6 text-sm text-ink-muted">
              {rejected} rejected clip{rejected === 1 ? '' : 's'} not shown — they stay
              in their jobs and can never publish unless you reset the decision there.
            </p>
          )}
        </>
      )}
    </section>
  )
}

/* ── Settings ─────────────────────────────────────────────────────── */

export function SettingsPage({
  dark,
  onToggleDark,
}: {
  dark: boolean
  onToggleDark: () => void
}) {
  const [checks, setChecks] = useState<Diagnostic[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const refresh = useCallback(async () => {
    setBusy(true)
    setError(null)
    try {
      setChecks(await diagnostics())
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }, [])

  useEffect(() => {
    void refresh()
  }, [refresh])

  const defaults: { label: string; value: string; note: string }[] = [
    {
      label: 'Whisper model',
      value: 'medium',
      note: 'Default for new jobs; changeable per job on the New Job form. Sized for a 4 GB GPU.',
    },
    {
      label: 'GPU workers',
      value: '1',
      note: 'One GPU-heavy job runs at a time; the rest queue. Protects VRAM and keeps renders stable.',
    },
    {
      label: 'Human approval',
      value: 'required',
      note: 'Every clip needs your explicit approval before publishing — enforced by the backend, not just this UI.',
    },
    {
      label: 'Automation',
      value: 'opt-in only',
      note: 'Monitors flag new videos by default; auto-clipping, scoring boost and the reviewer agent’s auto mode only run if you deliberately switch them on.',
    },
  ]

  return (
    <section className="mx-auto max-w-4xl">
      <PageHead eyebrow="Factory settings" title="Settings">
        The honest state of the machine: theme, live diagnostics from the
        backend, and the defaults every job runs with. Read-only where the
        backend owns the value — no fake toggles.
      </PageHead>

      <Reveal className="mt-6">
        <div className="card flex flex-wrap items-center gap-4 p-5 sm:p-6">
          <div className="min-w-0 flex-1">
            <h2 className="text-xl font-bold">Theme</h2>
            <p className="mt-1 text-sm text-ink-muted">
              Black is the factory default. Light stays one tap away, and your
              choice is remembered on this device. The header toggle does the
              same thing.
            </p>
          </div>
          <button
            type="button"
            className="btn-secondary"
            aria-pressed={dark}
            onClick={onToggleDark}
          >
            {dark ? 'Switch to light' : 'Switch to black'}
          </button>
        </div>
      </Reveal>

      <Reveal className="mt-4">
        <div className="card p-5 sm:p-6">
          <div className="flex flex-wrap items-center gap-3">
            <h2 className="flex-1 text-xl font-bold">Diagnostics</h2>
            <button
              type="button"
              className="btn-secondary"
              disabled={busy}
              onClick={() => void refresh()}
            >
              {busy ? 'Checking…' : 'Check again'}
            </button>
          </div>
          {error && (
            <p role="alert" className="mt-3 rounded-xl bg-red-50 px-4 py-3 text-red-800">
              Diagnostics did not answer ({error}). Is the backend running?
            </p>
          )}
          {checks === null && !error && (
            <div className="skeleton mt-4 h-24 w-full" role="status" aria-label="Loading diagnostics" />
          )}
          {checks !== null && checks.length === 0 && (
            <p className="mt-3 text-sm text-ink-muted">
              The backend reported no diagnostics.
            </p>
          )}
          {checks !== null && checks.length > 0 && (
            <ul className="mt-4 grid gap-3 sm:grid-cols-2">
              {checks.map((c) => (
                <li key={c.name} className="rounded-xl bg-paper p-4 text-sm">
                  <p className="flex items-center gap-2 font-semibold">
                    <span
                      className={`status-dot ${c.ready ? 'text-[#14d98c]' : 'text-[#f2c14e]'}`}
                      aria-hidden
                    />
                    {c.name}
                    <span className="num ml-auto text-xs font-normal text-ink-muted">
                      {c.ready ? 'ready' : 'needs attention'}
                    </span>
                  </p>
                  <p className="mt-1.5 leading-relaxed text-ink-muted">
                    {c.detail}
                    {c.vram_gb != null ? ` · ${c.vram_gb} GB VRAM` : ''}
                  </p>
                  {!c.ready && c.fix && (
                    <p className="mt-2 break-words rounded-lg bg-amber-50 px-2.5 py-1.5 text-xs leading-snug text-amber-800">
                      <span className="font-semibold">Fix:</span> {c.fix}
                    </p>
                  )}
                </li>
              ))}
            </ul>
          )}
        </div>
      </Reveal>

      <Reveal className="mt-4">
        <div className="card p-5 sm:p-6">
          <h2 className="text-xl font-bold">Factory defaults</h2>
          <p className="mt-1 text-sm text-ink-muted">
            Set in the backend and per-job options — shown here so the rules
            are never a surprise.
          </p>
          <dl className="mt-4 divide-y divide-ink/10">
            {defaults.map((d) => (
              <div key={d.label} className="flex flex-wrap gap-x-4 gap-y-1 py-3.5">
                <dt className="w-40 shrink-0 font-medium">{d.label}</dt>
                <dd className="num shrink-0 font-semibold text-brand-700">{d.value}</dd>
                <dd className="min-w-0 flex-1 text-sm leading-relaxed text-ink-muted">
                  {d.note}
                </dd>
              </div>
            ))}
          </dl>
        </div>
      </Reveal>
    </section>
  )
}
