import { useCallback, useEffect, useState } from 'react'
import type { ReactNode } from 'react'
import {
  apiUrl,
  diagnostics,
  fetchMe,
  getFeedbackSummary,
  getInsights,
  getReviewerReportCard,
  listJobs,
  publishClip,
} from '../api'
import type {
  Clip,
  Diagnostic,
  FeedbackSummary,
  Insights,
  Job,
  PublishPlatform,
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
      <p className="pg-kicker">{eyebrow}</p>
      <h1 className="pg-title">{title}</h1>
      <p className="pg-lede">{children}</p>
    </div>
  )
}

/** Prototype count-up, real value only. Respects reduced motion. */
function CountUp({ value, suffix = '' }: { value: number; suffix?: string }) {
  const [shown, setShown] = useState(0)
  useEffect(() => {
    if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
      setShown(value)
      return
    }
    let raf = 0
    const start = performance.now()
    const tick = (t: number) => {
      const k = Math.min(1, (t - start) / 1100)
      setShown(Math.round(value * (1 - Math.pow(1 - k, 3))))
      if (k < 1) raf = requestAnimationFrame(tick)
    }
    raf = requestAnimationFrame(tick)
    return () => cancelAnimationFrame(raf)
  }, [value])
  return (
    <>
      {formatCount(shown)}
      {suffix}
    </>
  )
}

function formatCount(n: number): string {
  if (Math.abs(n) >= 100000) return `${(n / 1000).toFixed(0)}k`
  if (Math.abs(n) >= 10000) return `${(n / 1000).toFixed(1)}k`
  return n.toLocaleString()
}

function Bar({ pct, tone = 'em' }: { pct: number; tone?: 'em' | 'amber' | 'rose' | 'sky' }) {
  const bg =
    tone === 'amber'
      ? 'linear-gradient(90deg,#d97706,#f5b84c)'
      : tone === 'rose'
        ? 'linear-gradient(90deg,#e11d48,#fb7185)'
        : tone === 'sky'
          ? 'linear-gradient(90deg,#0284c7,#5ec8f2)'
          : 'linear-gradient(90deg,#0bb673,#3df0ab)'
  return (
    <div className="h-2 overflow-hidden rounded-full bg-ink/10">
      <div
        className="h-full rounded-full transition-[width] duration-700 ease-out"
        style={{ width: `${Math.max(0, Math.min(100, pct))}%`, background: bg }}
      />
    </div>
  )
}

/* ── Insights ─────────────────────────────────────────────────────── */

export function InsightsPage() {
  const [insights, setInsights] = useState<Insights | null>(null)
  const [feedback, setFeedback] = useState<FeedbackSummary | null>(null)
  const [report, setReport] = useState<ReviewerReportCard | null>(null)
  const [jobs, setJobs] = useState<Job[]>([])
  const [loaded, setLoaded] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    let live = true
    Promise.allSettled([getInsights(), getFeedbackSummary(), getReviewerReportCard(), listJobs()]).then(
      ([i, f, r, j]) => {
        if (!live) return
        if (i.status === 'fulfilled') setInsights(i.value)
        if (f.status === 'fulfilled') setFeedback(f.value)
        if (r.status === 'fulfilled') setReport(r.value)
        if (j.status === 'fulfilled') setJobs(j.value)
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

  // Real totals from published clips' stored stats (no invented deltas).
  let totalViews = 0
  let totalLikes = 0
  let likesKnown = 0
  let publishedCount = 0
  const weekViews = new Array<number>(8).fill(0)
  const now = Date.now()
  for (const job of jobs) {
    for (const clip of job.clips) {
      const publishedAts = Object.values(clip.publish)
        .filter((st) => st.status === 'published' && st.published_at != null)
        .map((st) => st.published_at as number)
      if (publishedAts.length > 0) publishedCount += 1
      if (clip.stats) {
        totalViews += clip.stats.views
        if (clip.stats.likes != null) {
          totalLikes += clip.stats.likes
          likesKnown += 1
        }
        if (publishedAts.length > 0) {
          const weeksAgo = Math.floor((now - Math.min(...publishedAts) * 1000) / (7 * 24 * 3600 * 1000))
          if (weeksAgo >= 0 && weeksAgo < 8) weekViews[7 - weeksAgo] += clip.stats.views
        }
      }
    }
  }
  const weekMax = Math.max(1, ...weekViews)
  const chartPoints = weekViews
    .map((v, i) => `${10 + i * (540 / 7)},${170 - (v / weekMax) * 140}`)
    .join(' L')

  return (
    <section>
      <PageHead eyebrow="Proof your taste is working" title="Momentum, measured.">
        What viewers loved, which openings travel, and how often the
        reviewer agrees with you.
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
          <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
            <div className="card p-5">
              <p className="stat-num text-4xl"><CountUp value={totalViews} /></p>
              <p className="mt-1 text-sm text-ink-muted">Views · published clips</p>
              <p className="num mt-1 text-xs text-ink-faint">
                {insights?.total_clips_with_stats ?? 0} clips with stats
              </p>
            </div>
            <div className="card p-5">
              <p className="stat-num text-4xl"><CountUp value={totalLikes} /></p>
              <p className="mt-1 text-sm text-ink-muted">Likes on published Shorts</p>
              <p className="num mt-1 text-xs text-ink-faint">
                {likesKnown} clip{likesKnown === 1 ? '' : 's'} with like counts
              </p>
            </div>
            <div className="card p-5">
              <p className="stat-num text-4xl"><CountUp value={publishedCount} /></p>
              <p className="mt-1 text-sm text-ink-muted">Shorts published</p>
              <p className="mt-1 text-xs text-ink-faint">0 without approval — always</p>
            </div>
            <div className="card p-5">
              <p className="stat-num text-4xl">
                {report?.agreement_rate != null ? (
                  <CountUp value={Math.round(report.agreement_rate * 100)} suffix="%" />
                ) : (
                  '—'
                )}
              </p>
              <p className="mt-1 text-sm text-ink-muted">Reviewer agrees with you</p>
              <p className="num mt-1 text-xs text-ink-faint">
                {report ? `${report.decided} decided calls` : 'no verdicts yet'}
              </p>
            </div>
          </div>

          <div className="mt-4 grid items-start gap-4 xl:grid-cols-[minmax(0,1fr)_400px]">
            <Reveal>
              <div className="card p-5 sm:p-6">
                <div className="card-head">
                  <h2>Views by week</h2>
                  <span className="sub">last 8 weeks</span>
                </div>
                {weekViews.some((v) => v > 0) ? (
                  <>
                    <svg
                      viewBox="0 0 560 200"
                      className="mt-3 w-full"
                      role="img"
                      aria-label={`Views of clips published each of the last 8 weeks: ${weekViews.join(', ')}`}
                    >
                      <defs>
                        <linearGradient id="pgFill" x1="0" y1="0" x2="0" y2="1">
                          <stop offset="0" stopColor="#12d98c" stopOpacity=".35" />
                          <stop offset="1" stopColor="#12d98c" stopOpacity="0" />
                        </linearGradient>
                      </defs>
                      <path d={`M${chartPoints} L550 190 L10 190 Z`} fill="url(#pgFill)" />
                      <path
                        d={`M${chartPoints}`}
                        fill="none"
                        stroke="#12d98c"
                        strokeWidth="3"
                        strokeLinecap="round"
                        strokeLinejoin="round"
                      />
                      <circle cx="550" cy={170 - (weekViews[7] / weekMax) * 140} r="5" fill="#f5b84c" />
                    </svg>
                    <div className="num flex justify-between text-[11px] text-ink-muted">
                      {weekViews.map((v, i) => (
                        <span key={i} title={`${v.toLocaleString()} views`}>
                          {i === 7 ? 'now' : `W${i + 1}`}
                        </span>
                      ))}
                    </div>
                    <p className="mt-2 text-xs text-ink-muted">
                      Current view totals of clips published in each week —
                      the backend stores no daily view history, so this is
                      grouped by publish date, not invented.
                    </p>
                  </>
                ) : (
                  <p className="mt-2 text-sm leading-relaxed text-ink-muted">
                    No published-clip views in the last 8 weeks yet. Publish
                    a clip and refresh its stats — the weekly chart grows
                    from real publish dates.
                  </p>
                )}

                <div className="card-head mt-7">
                  <h2>Openings that travel</h2>
                  <span className="sub">avg views</span>
                </div>
                {insights && insights.total_clips_with_stats > 0 && buckets.length > 0 ? (
                  <>
                    <ul className="mt-4 space-y-4">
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
                          <div className="mt-1.5">
                            <Bar pct={(b.avg_views / bucketMax) * 100} />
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
                    stats from its job page — which openings travel will
                    appear here.
                  </p>
                )}
              </div>
            </Reveal>

            <div className="space-y-4">
              <Reveal delayMs={60}>
                <div className="card p-5 sm:p-6">
                  <div className="card-head">
                    <h2>Reviewer report card</h2>
                    <span className="sub">agent vs you</span>
                  </div>
                  {report && report.total > 0 ? (
                    <div className="mt-4 space-y-4">
                      {[
                        {
                          label: 'Approve calls agreed',
                          agreed: report.approve_agreed,
                          total: report.approve_total,
                          tone: 'em' as const,
                        },
                        {
                          label: 'Reject calls agreed',
                          agreed: report.reject_agreed,
                          total: report.reject_total,
                          tone: 'rose' as const,
                        },
                        {
                          label: 'Overall agreement',
                          agreed: report.agreed,
                          total: report.decided,
                          tone: 'sky' as const,
                        },
                      ].map((row) => (
                        <div key={row.label}>
                          <div className="flex items-baseline justify-between gap-2 text-sm">
                            <span className="font-medium">{row.label}</span>
                            <span className="num text-ink-muted">
                              {row.total > 0
                                ? `${row.agreed}/${row.total} · ${Math.round((row.agreed / row.total) * 100)}%`
                                : 'no calls yet'}
                            </span>
                          </div>
                          <div className="mt-1.5">
                            <Bar pct={row.total > 0 ? (row.agreed / row.total) * 100 : 0} tone={row.tone} />
                          </div>
                        </div>
                      ))}
                      <p className="num text-xs text-ink-muted">
                        Flagged “needs your eye”: {report.needs_your_eye_total} · total
                        verdicts {report.total}
                      </p>
                    </div>
                  ) : (
                    <p className="mt-2 text-sm leading-relaxed text-ink-muted">
                      No reviewer verdicts yet. Run a review-mode job with the
                      reviewer agent on and its agreement with your picks will
                      be tracked here.
                    </p>
                  )}
                  <p className="mt-3 text-sm text-ink-muted">
                    The reviewer recommends in assist mode — it can never
                    approve or publish. Your calls teach it taste.
                  </p>
                </div>
              </Reveal>

              <Reveal delayMs={120}>
                <div className="card p-5 sm:p-6">
                  <div className="card-head">
                    <h2>Taste learning</h2>
                    <span className="sub">
                      {feedback ? `${feedback.labelled_clips} labelled clips` : 'labelled clips'}
                    </span>
                  </div>
                  {feedback ? (
                    <>
                      <p className="stat-num mt-4 text-4xl">
                        <CountUp value={feedback.total_rows} />
                      </p>
                      <p className="mt-1 text-sm text-ink-muted">
                        labelled rows from your review decisions, auto outcomes,
                        publishes and performance
                      </p>
                      <div className="mt-4 space-y-3">
                        {Object.entries(feedback.by_type).map(([type, n]) => (
                          <div key={type}>
                            <div className="flex items-baseline justify-between gap-2 text-sm">
                              <span className="capitalize">{type.replace(/_/g, ' ')}</span>
                              <span className="num text-ink-muted">{n}</span>
                            </div>
                            <div className="mt-1">
                              <Bar pct={feedback.total_rows > 0 ? (n / feedback.total_rows) * 100 : 0} tone="amber" />
                            </div>
                          </div>
                        ))}
                      </div>
                      <p className="num mt-3 text-xs text-ink-muted">
                        Review decisions: {feedback.review_decisions.selected} selected ·{' '}
                        {feedback.review_decisions.rejected} rejected
                      </p>
                    </>
                  ) : (
                    <p className="mt-2 text-sm text-ink-muted">
                      Feedback summary unavailable right now.
                    </p>
                  )}
                </div>
              </Reveal>
            </div>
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

const PLATFORMS: { key: PublishPlatform; label: string }[] = [
  { key: 'youtube', label: 'YouTube Shorts' },
  { key: 'instagram', label: 'Instagram Reels' },
]

export function PublishQueuePage({ onOpenJob }: { onOpenJob: (job: Job) => void }) {
  const [jobs, setJobs] = useState<Job[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [publishingKey, setPublishingKey] = useState<string | null>(null)
  const [publishedSearch, setPublishedSearch] = useState('')
  const [publishedPlatform, setPublishedPlatform] = useState<'all' | PublishPlatform>('all')

  const refresh = useCallback(async () => {
    try {
      setJobs(await listJobs())
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    }
  }, [])

  useEffect(() => {
    void refresh()
    const t = setInterval(() => void refresh(), 8000)
    return () => clearInterval(t)
  }, [refresh])

  async function publishNow(job: Job, clip: Clip, platform: PublishPlatform) {
    // Backend enforces approval too (403 for pending/rejected) — this
    // button only ever renders enabled for approved clips.
    const key = `${job.id}:${clip.clip_id}:${platform}`
    setPublishingKey(key)
    setError(null)
    try {
      const updated = await publishClip(job.id, clip.clip_id, platform, clip.publish[platform])
      setJobs((prev) => (prev ? prev.map((j) => (j.id === updated.id ? updated : j)) : prev))
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Publish request failed')
    } finally {
      setPublishingKey(null)
    }
  }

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
      else if (approval === 'approved' && publishedAnywhere) {
        // Published on one platform, still publishable on the other.
        const otherOpen = PLATFORMS.some(
          ({ key }) => clip.publish[key].status !== 'published',
        )
        if (otherOpen) rows.push({ job, clip, kind: 'approved' })
      } else if (approval === 'rejected') rejected += 1
    }
  }
  // Approved first (ready to go), then pending (locked).
  rows.sort((a, b) => (a.kind === b.kind ? 0 : a.kind === 'approved' ? -1 : 1))
  const pending = rows.filter((r) => r.kind === 'pending')
  const approved = rows.filter((r) => r.kind === 'approved')

  const history: {
    job: Job
    clip: Clip
    platform: PublishPlatform
    at: number
    url: string | null
  }[] = []
  for (const job of jobs ?? []) {
    for (const clip of job.clips) {
      for (const { key: platform } of PLATFORMS) {
        const st = clip.publish[platform]
        if (st.status === 'published' && st.published_at != null) {
          history.push({ job, clip, platform, at: st.published_at, url: st.url })
        }
      }
    }
  }
  history.sort((a, b) => b.at - a.at)

  // Published details: every published clip × platform, newest first,
  // searchable by title/source and filterable by platform.
  const publishedQuery = publishedSearch.trim().toLowerCase()
  const publishedRows = history.filter(
    (h) =>
      (publishedPlatform === 'all' || h.platform === publishedPlatform) &&
      (publishedQuery === '' ||
        h.clip.title.toLowerCase().includes(publishedQuery) ||
        (h.job.source_title || h.job.source).toLowerCase().includes(publishedQuery) ||
        (h.job.source_channel || '').toLowerCase().includes(publishedQuery)),
  )
  const platformLabel = (p: PublishPlatform) =>
    PLATFORMS.find(({ key }) => key === p)?.label ?? p

  // This week (Mon–Sun) from real publish timestamps.
  const monday = new Date()
  monday.setHours(0, 0, 0, 0)
  monday.setDate(monday.getDate() - ((monday.getDay() + 6) % 7))
  const weekDays = Array.from({ length: 7 }, (_, i) => {
    const day = new Date(monday)
    day.setDate(monday.getDate() + i)
    const next = new Date(day)
    next.setDate(day.getDate() + 1)
    const count = history.filter(
      (h) => h.at * 1000 >= day.getTime() && h.at * 1000 < next.getTime(),
    ).length
    return {
      label: ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'][i],
      date: day.getDate(),
      count,
      today: day.toDateString() === new Date().toDateString(),
    }
  })
  const publishedThisWeek = weekDays.reduce((n, d) => n + d.count, 0)

  return (
    <section>
      <PageHead eyebrow="Approved, scheduled, safe" title="Your yes, on schedule.">
        Only approved clips enter this queue. Pending stays locked,
        duplicates are blocked, and every upload keeps its history.
      </PageHead>

      {error && (
        <p role="alert" className="mt-5 rounded-xl bg-red-50 px-4 py-3 text-red-800">
          {error}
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
        <div className="grid items-start gap-5 xl:grid-cols-[minmax(0,1fr)_400px]">
          <Reveal>
            <div className="card p-5 sm:p-6">
              <div className="card-head">
                <h2>Publishing queue</h2>
                <span className="sub">{approved.length} ready · {pending.length} locked</span>
              </div>
              {rows.length === 0 ? (
                <div className="empty-state mt-4">
                  Nothing in the queue. Approve a clip in its job and it
                  lands here, ready to publish.
                </div>
              ) : (
                <ul className="mt-4 space-y-2.5">
                  {rows.map(({ job, clip, kind }) => (
                    <li
                      key={`${job.id}-${clip.clip_id}`}
                      className="flex flex-wrap items-center gap-4 rounded-[14px] border border-ink/10 bg-[var(--panel2)] p-3.5"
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
                          <svg viewBox="0 0 24 24" className="ml-0.5 h-4 w-4" fill="#3df0ab">
                            <path d="M8 5.5v13l11-6.5z" />
                          </svg>
                        </span>
                      )}
                      <span className="min-w-0 flex-1">
                        <button
                          type="button"
                          onClick={() => onOpenJob(job)}
                          className="block max-w-full truncate text-left font-medium hover:underline"
                          title="Open job"
                        >
                          {clip.title}
                        </button>
                        <span className="num mt-0.5 block truncate text-xs text-ink-muted">
                          {job.source_title || job.source} · {clip.duration.toFixed(0)}s · score{' '}
                          {Math.round(clip.score * 100)}
                        </span>
                        <span className="mt-1.5 flex flex-wrap gap-1.5">
                          <span className={`pg-pill ${kind === 'approved' ? 'ok' : 'warn'}`}>
                            {kind === 'approved' ? 'Approved' : 'Awaiting your approval'}
                          </span>
                          {PLATFORMS.map(({ key, label }) => (
                            <span key={key} className="pg-pill">
                              {label}: {clip.publish[key].status.replace(/_/g, ' ')}
                            </span>
                          ))}
                        </span>
                      </span>
                      <span className="flex shrink-0 flex-col gap-2">
                        {kind === 'pending' ? (
                          <button
                            type="button"
                            disabled
                            title="Approve this clip first — publishing needs your explicit approval"
                            className="btn-secondary cursor-not-allowed opacity-50"
                          >
                            Locked
                          </button>
                        ) : (
                          PLATFORMS.map(({ key, label }) => {
                            const st = clip.publish[key]
                            if (st.status === 'published') {
                              return st.url ? (
                                <a
                                  key={key}
                                  href={st.url}
                                  target="_blank"
                                  rel="noreferrer"
                                  className="btn-secondary"
                                >
                                  {label} · Published ↗
                                </a>
                              ) : (
                                <span key={key} className="pg-pill ok">{label} · Published</span>
                              )
                            }
                            const busy =
                              st.status === 'publishing' ||
                              publishingKey === `${job.id}:${clip.clip_id}:${key}`
                            return (
                              <button
                                key={key}
                                type="button"
                                className="btn-primary"
                                disabled={busy}
                                onClick={() => void publishNow(job, clip, key)}
                              >
                                {busy
                                  ? 'Publishing…'
                                  : st.status === 'failed'
                                    ? (st.retry_confirmation_required ? `Verify ${label} upload` : `Retry ${label}`)
                                    : `Publish now · ${label}`}
                              </button>
                            )
                          })
                        )}
                      </span>
                    </li>
                  ))}
                </ul>
              )}
              <p className="safe-note mt-4">
                <b>Duplicate guard on.</b> The same clip can never upload
                twice to the same platform. Pending clips stay locked —
                the backend blocks publishing them, not just this screen.
              </p>
              {rejected > 0 && (
                <p className="num mt-3 text-sm text-ink-muted">
                  {rejected} rejected clip{rejected === 1 ? '' : 's'} not shown — they stay
                  in their jobs and can never publish unless you reset the decision there.
                </p>
              )}
            </div>
          </Reveal>

          <div className="space-y-4">
            <Reveal delayMs={60}>
              <div className="card p-5 sm:p-6">
                <div className="card-head">
                  <h2>This week</h2>
                  <span className="sub">{publishedThisWeek} published</span>
                </div>
                <div className="mt-4 grid grid-cols-7 gap-1.5" aria-label="Published per day this week">
                  {weekDays.map((d) => (
                    <div
                      key={d.label}
                      className="rounded-[11px] border p-2 text-center"
                      style={
                        d.today
                          ? { borderColor: 'var(--em-line)', background: 'var(--em-soft)' }
                          : { borderColor: 'var(--line)', background: 'var(--panel2)' }
                      }
                      title={`${d.count} published`}
                    >
                      <p className="text-[11px] font-semibold text-ink-muted">
                        {d.label}
                        {d.today ? ' · today' : ''}
                      </p>
                      <p className="num text-lg font-bold">{d.count}</p>
                      <p className="num text-[10px] text-ink-faint">{d.date}</p>
                    </div>
                  ))}
                </div>
                <p className="num mt-3 text-sm text-ink-muted">
                  {approved.length} approved &amp; ready · {pending.length} awaiting
                  your call. Counts are real publish timestamps — no
                  schedule is invented.
                </p>
              </div>
            </Reveal>

            <Reveal delayMs={120}>
              <div className="card p-5 sm:p-6">
                <div className="card-head">
                  <h2>Upload history</h2>
                  <span className="sub">recent</span>
                </div>
                {history.length === 0 ? (
                  <p className="mt-3 text-sm text-ink-muted">
                    Nothing uploaded yet. Published clips keep their history
                    here.
                  </p>
                ) : (
                  <ul className="mt-3 space-y-2">
                    {history.slice(0, 8).map(({ job, clip, platform, at }) => (
                      <li key={`${job.id}-${clip.clip_id}-${platform}`}>
                        <button
                          type="button"
                          onClick={() => onOpenJob(job)}
                          className="flex w-full items-center gap-3 rounded-[13px] px-2 py-1.5 text-left transition hover:bg-[var(--panel3)]"
                        >
                          <span className="min-w-0 flex-1 truncate text-sm font-medium">
                            {clip.title}
                          </span>
                          <span className="pg-pill ok capitalize">{platform}</span>
                          <span className="num text-xs text-ink-muted">
                            {new Date(at * 1000).toLocaleDateString()}
                          </span>
                        </button>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            </Reveal>
          </div>
        </div>

        <Reveal delayMs={80}>
          <div className="card mt-5 p-5 sm:p-6">
            <div className="card-head">
              <h2>Published details</h2>
              <span className="sub">
                {history.length} published ·{' '}
                {history.filter((h) => h.platform === 'youtube').length} YouTube ·{' '}
                {history.filter((h) => h.platform === 'instagram').length} Instagram
              </span>
            </div>
            <div className="mt-4 flex flex-wrap items-center gap-2">
              <input
                type="search"
                value={publishedSearch}
                onChange={(e) => setPublishedSearch(e.target.value)}
                placeholder="Search published title, source or channel…"
                aria-label="Search published clips"
                className="min-w-0 flex-1 rounded-xl border border-ink/10 bg-[var(--panel2)] px-3.5 py-2.5 text-sm outline-none focus:border-[var(--em-line)]"
              />
              {(
                [
                  ['all', 'All platforms'],
                  ['youtube', 'YouTube Shorts'],
                  ['instagram', 'Instagram Reels'],
                ] as const
              ).map(([key, label]) => (
                <button
                  key={key}
                  type="button"
                  onClick={() => setPublishedPlatform(key)}
                  aria-pressed={publishedPlatform === key}
                  className={publishedPlatform === key ? 'btn-primary' : 'btn-secondary'}
                >
                  {label}
                </button>
              ))}
            </div>
            {history.length === 0 ? (
              <div className="empty-state mt-4">
                Nothing published yet. Approve a clip, publish it from the
                queue above, and its platform, date, link and stats will
                be listed here.
              </div>
            ) : publishedRows.length === 0 ? (
              <div className="empty-state mt-4">
                No published clip matches this search/filter.
              </div>
            ) : (
              <ul className="mt-4 space-y-2.5">
                {publishedRows.map(({ job, clip, platform, at, url }) => (
                  <li
                    key={`pub-${job.id}-${clip.clip_id}-${platform}`}
                    className="flex flex-wrap items-center gap-4 rounded-[14px] border border-ink/10 bg-[var(--panel2)] p-3.5"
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
                        <svg viewBox="0 0 24 24" className="ml-0.5 h-4 w-4" fill="#3df0ab">
                          <path d="M8 5.5v13l11-6.5z" />
                        </svg>
                      </span>
                    )}
                    <span className="min-w-0 flex-1">
                      <button
                        type="button"
                        onClick={() => onOpenJob(job)}
                        className="block max-w-full truncate text-left font-medium hover:underline"
                        title="Open job"
                      >
                        {clip.title}
                      </button>
                      <span className="num mt-0.5 block truncate text-xs text-ink-muted">
                        {job.source_title || job.source}
                        {job.source_channel ? ` · ${job.source_channel}` : ''} ·{' '}
                        {clip.duration.toFixed(0)}s · score {Math.round(clip.score * 100)}
                      </span>
                      <span className="mt-1.5 flex flex-wrap gap-1.5">
                        <span className="pg-pill ok">{platformLabel(platform)}</span>
                        <span className="pg-pill">
                          {new Date(at * 1000).toLocaleString(undefined, {
                            day: 'numeric',
                            month: 'short',
                            year: 'numeric',
                            hour: 'numeric',
                            minute: '2-digit',
                          })}
                        </span>
                        {platform === 'youtube' && clip.stats ? (
                          <span className="pg-pill">
                            {formatCount(clip.stats.views)} views
                            {clip.stats.likes != null
                              ? ` · ${formatCount(clip.stats.likes)} likes`
                              : ''}
                            {clip.stats.comments != null
                              ? ` · ${formatCount(clip.stats.comments)} comments`
                              : ''}
                          </span>
                        ) : (
                          <span className="pg-pill">
                            {platform === 'youtube'
                              ? 'Stats not refreshed yet'
                              : 'Stats not stored for Instagram'}
                          </span>
                        )}
                      </span>
                    </span>
                    {url ? (
                      <a
                        href={url}
                        target="_blank"
                        rel="noreferrer"
                        className="btn-secondary shrink-0"
                      >
                        Open {platform === 'youtube' ? 'Short' : 'Reel'} ↗
                      </a>
                    ) : (
                      <span className="pg-pill shrink-0">No link stored</span>
                    )}
                  </li>
                ))}
              </ul>
            )}
            <p className="num mt-3 text-sm text-ink-muted">
              Views/likes/comments are the stored YouTube stats from the
              last refresh in the job — not live numbers.
            </p>
          </div>
        </Reveal>
        </>
      )}
    </section>
  )
}

/* ── Settings ─────────────────────────────────────────────────────── */

/* Device-saved defaults: NewJob/Monitors read these keys on mount.
   Opt-in features (scoring boost, interactive, face crop) are never
   defaultable — they start off on every job, per the standing rule. */
function saved(key: string): string | null {
  try { return localStorage.getItem(key) } catch { return null }
}
function save(key: string, value: string) {
  try { localStorage.setItem(key, value) } catch { /* session only */ }
}

function Switch({
  on,
  disabled,
  label,
  onToggle,
}: {
  on: boolean
  disabled?: boolean
  label: string
  onToggle?: () => void
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={on}
      aria-label={label}
      disabled={disabled}
      onClick={onToggle}
      className="relative h-7 w-12 shrink-0 rounded-full transition disabled:cursor-not-allowed disabled:opacity-40"
      style={{ background: on ? 'var(--em)' : 'var(--line2)' }}
    >
      <span
        className="absolute top-0.5 h-6 w-6 rounded-full bg-white shadow transition-all"
        style={{ left: on ? '22px' : '2px' }}
        aria-hidden
      />
    </button>
  )
}

function SetRow({
  title,
  tag,
  note,
  children,
}: {
  title: string
  tag?: string
  note: string
  children?: ReactNode
}) {
  return (
    <div className="flex flex-wrap items-center gap-4 py-3.5">
      <div className="min-w-0 flex-1">
        <h3 className="font-medium">
          {title}
          {tag && <span className="opt-tag">{tag}</span>}
        </h3>
        <p className="mt-0.5 text-sm leading-relaxed text-ink-muted">{note}</p>
      </div>
      {children}
    </div>
  )
}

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
  const [authRequired, setAuthRequired] = useState<boolean | null>(null)
  const [monitorMode, setMonitorMode] = useState<'notify' | 'auto'>(
    () => (saved('clipper-default-monitor-mode') === 'auto' ? 'auto' : 'notify'),
  )
  const [clipsDefault, setClipsDefault] = useState(() => {
    const n = Number(saved('clipper-default-clips'))
    return Number.isFinite(n) && n >= 1 && n <= 25 ? n : 10
  })
  const [modelDefault, setModelDefault] = useState(
    () => saved('clipper-default-model') || 'medium',
  )
  const [languageDefault, setLanguageDefault] = useState(
    () => saved('clipper-default-language') ?? 'hi',
  )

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
    fetchMe()
      .then((a) => setAuthRequired(a.auth_required))
      .catch(() => setAuthRequired(null))
  }, [refresh])

  const keyChecks = (checks ?? []).filter((c) =>
    ['Gemini', 'Coverr', 'Pexels', 'Pixabay'].includes(c.name),
  )

  return (
    <section>
      <PageHead eyebrow="Safe defaults" title="Factory settings">
        Automation stays behind your switch. Controls here are real:
        theme applies instantly, and factory defaults are saved on this
        device and pre-fill New Job / Add monitor. Opt-ins always start
        off — they are never preselected.
      </PageHead>

      <div className="grid items-start gap-5 xl:grid-cols-2">
        <Reveal>
          <div className="card p-5 sm:p-6">
            <div className="card-head">
              <h2>Automation — opt-in only</h2>
              <span className="sub">safe defaults</span>
            </div>
            <div className="mt-2 divide-y divide-ink/10">
              <SetRow
                title="Channel monitor default"
                note="Pre-fills the Add monitor form on this device. Notify just tells you — a job starts only when you click “Clip this”. Existing monitors keep their own mode."
              >
                <div
                  className="flex rounded-full border border-ink/15 bg-[var(--panel2)] p-1"
                  role="group"
                  aria-label="Default monitor mode"
                >
                  {(['notify', 'auto'] as const).map((m) => (
                    <button
                      key={m}
                      type="button"
                      aria-pressed={monitorMode === m}
                      className="rounded-full px-3.5 py-1.5 text-[13px] font-semibold capitalize transition"
                      style={
                        monitorMode === m
                          ? { background: 'var(--ink)', color: 'var(--bg)' }
                          : { color: 'var(--muted)' }
                      }
                      onClick={() => {
                        setMonitorMode(m)
                        save('clipper-default-monitor-mode', m)
                      }}
                    >
                      {m}
                    </button>
                  ))}
                </div>
              </SetRow>
              <SetRow
                title="Scoring boost"
                tag="Opt-in"
                note="Extra weight on hook strength when ranking candidates. Ticked per job on New Job, never preselected — so there is deliberately no default switch here."
              >
                <span className="pg-pill">off by default</span>
              </SetRow>
              <SetRow
                title="Interactive clips"
                tag="Opt-in"
                note="Polls, tap-to-reveal and quiz overlays. Chosen per job on New Job, always starting off."
              >
                <span className="pg-pill">off by default</span>
              </SetRow>
              <SetRow
                title="Face-aware crop"
                tag="Opt-in"
                note="Track the speaker’s face while reframing 16:9 → 9:16. Chosen per job (layout), never a silent default."
              >
                <span className="pg-pill">off by default</span>
              </SetRow>
              <SetRow
                title="Auto-publish"
                note="Permanently off. Every clip needs your explicit approval — enforced by the backend, not just this screen."
              >
                <Switch on={false} disabled label="Auto-publish is permanently off" />
              </SetRow>
              <SetRow
                title="Theme"
                note="Black is the factory default. Your choice is remembered on this device; the header toggle does the same thing."
              >
                <Switch
                  on={dark}
                  label={dark ? 'Black theme on — switch to light' : 'Light theme on — switch to black'}
                  onToggle={onToggleDark}
                />
              </SetRow>
            </div>
            <p className="safe-note mt-2">
              <b>Your approval is the gate.</b> Pending and rejected clips
              return a hard block at publish time, and trimming an approved
              clip sends it back to pending.
            </p>
          </div>
        </Reveal>

        <Reveal delayMs={60}>
          <div className="card p-5 sm:p-6">
            <div className="card-head">
              <h2>Factory settings</h2>
              <span className="sub">RTX 3050 profile</span>
            </div>
            <div className="mt-2 divide-y divide-ink/10">
              <SetRow
                title="Clips per job"
                note="Candidates a new job looks for. Saved on this device and pre-filled on New Job (default 10)."
              >
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    className="btn-secondary px-3"
                    aria-label="Fewer clips per job"
                    onClick={() => {
                      const n = Math.max(1, clipsDefault - 1)
                      setClipsDefault(n)
                      save('clipper-default-clips', String(n))
                    }}
                  >
                    −
                  </button>
                  <b className="num w-16 text-center">{clipsDefault}/job</b>
                  <button
                    type="button"
                    className="btn-secondary px-3"
                    aria-label="More clips per job"
                    onClick={() => {
                      const n = Math.min(25, clipsDefault + 1)
                      setClipsDefault(n)
                      save('clipper-default-clips', String(n))
                    }}
                  >
                    +
                  </button>
                </div>
              </SetRow>
              <SetRow
                title="Whisper model"
                note="medium is the sweet spot for 4GB VRAM. small is the fallback; large-v3 is never the default here. Pre-fills New Job."
              >
                <select
                  className="field w-auto"
                  aria-label="Default Whisper model"
                  value={modelDefault}
                  onChange={(e) => {
                    setModelDefault(e.target.value)
                    save('clipper-default-model', e.target.value)
                  }}
                >
                  {['tiny', 'base', 'small', 'medium'].map((m) => (
                    <option key={m} value={m}>{m}</option>
                  ))}
                </select>
              </SetRow>
              <SetRow
                title="Caption language"
                note="Hindi podcasts caption far better with the language pinned than on Auto. Pre-fills New Job."
              >
                <select
                  className="field w-auto"
                  aria-label="Default caption language"
                  value={languageDefault}
                  onChange={(e) => {
                    setLanguageDefault(e.target.value)
                    save('clipper-default-language', e.target.value)
                  }}
                >
                  <option value="hi">Hindi</option>
                  <option value="en">English</option>
                  <option value="">Auto-detect</option>
                </select>
              </SetRow>
              <SetRow
                title="GPU workers"
                note="One heavy job at a time keeps the 4GB card stable. Locked by the backend profile."
              >
                <select className="field w-auto" aria-label="GPU workers" disabled title="Locked to 1 on RTX 3050 4GB" value="1">
                  <option value="1">1 worker</option>
                </select>
              </SetRow>
              <SetRow
                title="API keys"
                note="Stored only in your local clipper-keys.bat — never shown here, never in the repo. Presence below is from backend diagnostics."
              >
                <span className="flex flex-wrap gap-1.5">
                  {keyChecks.length === 0 ? (
                    <span className="pg-pill">local only</span>
                  ) : (
                    keyChecks.map((c) => (
                      <span key={c.name} className={`pg-pill ${c.ready ? 'ok' : 'warn'}`}>
                        {c.name} · {c.ready ? 'set' : 'not set'}
                      </span>
                    ))
                  )}
                </span>
              </SetRow>
              <SetRow
                title="Admin login"
                tag="Optional"
                note="Off by default — local flow unchanged. It turns on only via CLIPPER_ADMIN_PASSWORD on the backend, never from this screen."
              >
                <span className={`pg-pill ${authRequired ? 'warn' : 'ok'}`}>
                  {authRequired == null ? 'unknown' : authRequired ? 'on (backend)' : 'off'}
                </span>
              </SetRow>
            </div>
          </div>
        </Reveal>
      </div>

      <Reveal className="mt-5">
        <div className="card p-5 sm:p-6">
          <div className="flex flex-wrap items-center gap-3">
            <h2 className="flex-1 text-[15.5px] font-bold">Diagnostics</h2>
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
            <ul className="mt-4 grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
              {checks.map((c) => (
                <li key={c.name} className="rounded-xl bg-paper p-4 text-sm">
                  <p className="flex items-center gap-2 font-semibold">
                    <span
                      className={`status-dot ${c.ready ? 'text-[#12d98c]' : 'text-[#f5b84c]'}`}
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
    </section>
  )
}
