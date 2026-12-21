import { useEffect, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { diagnostics, getInsights, listJobs } from '../api'
import type { Diagnostic, Insights, Job } from '../api'
import { StatusBadge } from './JobsList'

/** Scroll-reveal wrapper: adds .in when the block enters the viewport.
 * Reduced-motion users get the content immediately (CSS handles it);
 * without IntersectionObserver the content is shown at once. */
export function Reveal({
  children,
  className = '',
  delayMs = 0,
}: {
  children: ReactNode
  className?: string
  delayMs?: number
}) {
  const ref = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const el = ref.current
    if (!el) return
    if (typeof IntersectionObserver === 'undefined') {
      el.classList.add('in')
      return
    }
    const io = new IntersectionObserver(
      (entries) => {
        for (const e of entries) {
          if (e.isIntersecting) {
            el.classList.add('in')
            io.disconnect()
          }
        }
      },
      { threshold: 0.12 },
    )
    io.observe(el)
    return () => io.disconnect()
  }, [])
  return (
    <div
      ref={ref}
      className={`reveal ${className}`}
      style={delayMs ? { transitionDelay: `${delayMs}ms` } : undefined}
    >
      {children}
    </div>
  )
}

const STEPS = [
  {
    title: 'Drop a long video',
    body: 'Paste a YouTube link or upload a file — a podcast, lecture, stream or talk. The factory takes it from there.',
  },
  {
    title: 'The factory finds the moments',
    body: 'Transcription, hook scoring and scene signals rank the strongest 20–60 second moments for you.',
  },
  {
    title: 'You approve every clip',
    body: 'Nothing publishes by itself. Review the candidates, approve the keepers — your click is the gate.',
  },
  {
    title: 'Shorts out, growth in',
    body: 'Vertical 9:16 clips with captions, titles and hashtags, ready for YouTube and Instagram.',
  },
]

interface Props {
  onNewJob: () => void
  onOpenJob: (job: Job) => void
  onOpenPublish: () => void
}

export default function Dashboard({ onNewJob, onOpenJob, onOpenPublish }: Props) {
  const [jobs, setJobs] = useState<Job[] | null>(null)
  const [gpu, setGpu] = useState<Diagnostic | null>(null)
  const [gpuChecked, setGpuChecked] = useState(false)
  const [insights, setInsights] = useState<Insights | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    let live = true
    listJobs()
      .then((js) => live && setJobs(js))
      .catch((e) => live && setError(e instanceof Error ? e.message : String(e)))
    diagnostics()
      .then((checks) => {
        if (!live) return
        setGpu(
          checks.find((c) => c.name === 'GPU / CUDA') ??
            checks.find((c) => /gpu|cuda/i.test(c.name)) ??
            null,
        )
        setGpuChecked(true)
      })
      .catch(() => live && setGpuChecked(true))
    getInsights()
      .then((d) => live && setInsights(d))
      .catch(() => live && setInsights(null))
    return () => {
      live = false
    }
  }, [])

  const counts = {
    queued: jobs?.filter((j) => j.status === 'queued').length ?? 0,
    running: jobs?.filter((j) => j.status === 'running').length ?? 0,
    awaiting: jobs?.filter((j) => j.status === 'awaiting_selection').length ?? 0,
    done: jobs?.filter((j) => j.status === 'done').length ?? 0,
    failed: jobs?.filter((j) => j.status === 'failed').length ?? 0,
  }
  const allClips = jobs?.flatMap((j) => j.clips) ?? []
  const approved = allClips.filter((c) => c.approval?.status === 'approved').length
  const pendingApproval = allClips.filter(
    (c) => (c.approval?.status ?? 'pending') === 'pending',
  ).length
  const published = allClips.filter(
    (c) =>
      c.publish.youtube.status === 'published' ||
      c.publish.instagram.status === 'published',
  ).length

  // Mon–Sun strip for the current week, from real job created_at values.
  const now = new Date()
  const monday = new Date(now)
  monday.setHours(0, 0, 0, 0)
  monday.setDate(now.getDate() - ((now.getDay() + 6) % 7))
  const week = Array.from({ length: 7 }, (_, i) => {
    const day = new Date(monday)
    day.setDate(monday.getDate() + i)
    const next = new Date(day)
    next.setDate(day.getDate() + 1)
    const n =
      jobs?.filter((j) => {
        const t = j.created_at * 1000
        return t >= day.getTime() && t < next.getTime()
      }).length ?? 0
    return {
      label: ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'][i],
      date: day.getDate(),
      jobs: n,
      today: day.toDateString() === now.toDateString(),
    }
  })
  const weekMax = Math.max(1, ...week.map((d) => d.jobs))
  const weekTotal = week.reduce((a, d) => a + d.jobs, 0)

  const stats: { label: string; value: number; hint: string }[] = [
    { label: 'Clips made', value: allClips.length, hint: 'across all jobs' },
    { label: 'Approved', value: approved, hint: 'cleared by you' },
    { label: 'Awaiting approval', value: pendingApproval, hint: 'your click is the gate' },
    { label: 'Published', value: published, hint: 'live on a platform' },
  ]

  return (
    <section className="mx-auto max-w-6xl">
      {/* ── Hero ─────────────────────────────────────────────────── */}
      <Reveal>
        <div className="hero-black px-6 py-10 sm:px-10 sm:py-14">
          <p className="eyebrow">Universal Clipper · Shorts factory</p>
          <h1 className="mt-3 max-w-2xl text-5xl font-extrabold leading-[1.02] sm:text-6xl">
            Growth, <span className="growth">every day.</span>
          </h1>
          <p className="mt-4 max-w-xl text-base leading-relaxed text-white/75 sm:text-lg">
            One long video in, a week of vertical Shorts out. The factory
            finds the moments, you approve the keepers, nothing publishes
            without your say-so.
          </p>
          <div className="mt-7 flex flex-wrap items-center gap-3">
            <button type="button" className="btn-primary px-7 text-base" onClick={onNewJob}>
              Start a new job
            </button>
            {pendingApproval > 0 && (
              <button
                type="button"
                className="btn-secondary"
                onClick={onOpenPublish}
              >
                Review {pendingApproval} awaiting approval
              </button>
            )}
          </div>
          <p className="num mt-7 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-white/60">
            <span
              className={`status-dot ${gpu?.ready ? 'text-[#2fe39c]' : 'text-[#f2c14e]'}`}
              aria-hidden
            />
            {gpu
              ? `GPU · ${gpu.detail}${gpu.vram_gb != null ? ` · ${gpu.vram_gb} GB VRAM` : ''}`
              : gpuChecked
                ? 'GPU status unavailable — diagnostics did not report a GPU.'
                : 'Checking the factory floor…'}
          </p>
        </div>
      </Reveal>

      {error && (
        <p role="alert" className="mt-5 rounded-xl bg-red-50 px-4 py-3 text-red-800">
          Could not load your jobs ({error}). Is the backend running? The
          numbers below stay empty until it answers — nothing here is made up.
        </p>
      )}

      {/* ── Factory status (real counts only) ────────────────────── */}
      <Reveal className="mt-8">
        <div className="flex flex-wrap items-baseline gap-x-4 gap-y-1">
          <h2 className="text-2xl font-bold">Factory floor</h2>
          <p className="num text-sm text-ink-muted">
            {jobs === null
              ? 'loading…'
              : `${counts.queued} queued · ${counts.running} running · ${counts.awaiting} awaiting your pick · ${counts.done} done · ${counts.failed} failed`}
          </p>
        </div>
        <div className="mt-4 grid grid-cols-2 gap-3 lg:grid-cols-4">
          {stats.map((s) => (
            <div key={s.label} className="card card-hover p-5">
              <p className="stat-num text-4xl">
                {jobs === null ? '–' : s.value.toLocaleString()}
              </p>
              <p className="mt-2 font-medium">{s.label}</p>
              <p className="text-sm text-ink-muted">{s.hint}</p>
            </div>
          ))}
        </div>
        {jobs !== null && jobs.length === 0 && (
          <div className="empty-state mt-4">
            <p className="font-medium text-ink">No jobs yet — the factory is quiet.</p>
            <p className="mt-1 text-sm">
              Your first job takes one link. Counts, clips and approvals will
              show up here as real work flows through.
            </p>
            <button type="button" className="btn-primary mt-4" onClick={onNewJob}>
              Create your first job
            </button>
          </div>
        )}
      </Reveal>

      {/* ── This week + insights ─────────────────────────────────── */}
      <div className="mt-8 grid gap-4 lg:grid-cols-5">
        <Reveal className="lg:col-span-3">
          <div className="card h-full p-5 sm:p-6">
            <div className="flex flex-wrap items-baseline gap-x-3">
              <h2 className="text-xl font-bold">This week</h2>
              <p className="num text-sm text-ink-muted">
                {jobs === null
                  ? 'loading…'
                  : weekTotal === 0
                    ? 'no jobs started Mon–Sun yet'
                    : `${weekTotal} job${weekTotal === 1 ? '' : 's'} started Mon–Sun`}
              </p>
            </div>
            <div className="mt-5 grid grid-cols-7 gap-2" role="list" aria-label="Jobs started each day this week">
              {week.map((d) => (
                <div key={d.label} role="listitem" className="text-center">
                  <div className="flex h-24 items-end justify-center">
                    <div
                      className="w-full max-w-[2.2rem] rounded-t-lg transition-[height] duration-500 ease-out"
                      style={{
                        height: `${Math.max(6, (d.jobs / weekMax) * 100)}%`,
                        background: d.today
                          ? 'linear-gradient(180deg,#f2c14e,#e0a92e)'
                          : d.jobs > 0
                            ? 'linear-gradient(180deg,#2fe39c,#14d98c)'
                            : 'rgba(132,150,139,0.25)',
                      }}
                      title={`${d.label} ${d.date}: ${d.jobs} job${d.jobs === 1 ? '' : 's'}`}
                    />
                  </div>
                  <p className={`num mt-2 text-sm font-semibold ${d.today ? 'gold' : ''}`}>
                    {d.jobs}
                  </p>
                  <p className="font-mono text-[11px] uppercase tracking-wide text-ink-muted">
                    {d.label} {d.date}
                  </p>
                </div>
              ))}
            </div>
          </div>
        </Reveal>

        <Reveal className="lg:col-span-2" delayMs={80}>
          <div className="card h-full p-5 sm:p-6">
            <h2 className="text-xl font-bold">What is working</h2>
            {insights && insights.total_clips_with_stats > 0 ? (
              <>
                <p className="stat-num mt-4 text-4xl">
                  {Math.round(insights.overall_avg_views).toLocaleString()}
                </p>
                <p className="mt-1 text-sm text-ink-muted">
                  average views across {insights.total_clips_with_stats} published
                  clip{insights.total_clips_with_stats === 1 ? '' : 's'} with stats
                </p>
                {insights.best_bucket && (
                  <p className="mt-3 text-sm">
                    Strongest opening pattern so far:{' '}
                    <span className="font-semibold">{insights.best_bucket}</span>
                    {insights.boost_qualified && insights.boost_pattern
                      ? ` — ${insights.boost_pattern} qualifies for the opt-in scoring boost.`
                      : '.'}
                  </p>
                )}
              </>
            ) : (
              <p className="mt-3 text-sm leading-relaxed text-ink-muted">
                No published-clip stats yet. Once clips are live and stats are
                refreshed from a job page, real view averages and your
                strongest opening pattern will land here.
              </p>
            )}
          </div>
        </Reveal>
      </div>

      {/* ── Recent jobs ──────────────────────────────────────────── */}
      {jobs !== null && jobs.length > 0 && (
        <Reveal className="mt-8">
          <h2 className="text-2xl font-bold">Recent jobs</h2>
          <ul className="mt-4 space-y-2.5">
            {jobs.slice(0, 5).map((job) => (
              <li key={job.id}>
                <button
                  type="button"
                  onClick={() => onOpenJob(job)}
                  className="card card-hover flex w-full flex-wrap items-center gap-x-3 gap-y-1 p-4 text-left"
                >
                  <span className="min-w-0 flex-1 truncate font-medium">
                    {job.source_title || job.source}
                  </span>
                  <span className="num text-xs text-ink-muted">
                    {job.clips.length} clip{job.clips.length === 1 ? '' : 's'} ·{' '}
                    {new Date(job.created_at * 1000).toLocaleDateString()}
                  </span>
                  <StatusBadge status={job.status} step={job.step} />
                </button>
              </li>
            ))}
          </ul>
        </Reveal>
      )}

      {/* ── How it works (scroll story) ──────────────────────────── */}
      <div className="mt-14">
        <Reveal>
          <p className="eyebrow">How it works</p>
          <h2 className="mt-2 text-3xl font-extrabold sm:text-4xl">
            Long video in. <span className="growth">Shorts out.</span>
          </h2>
        </Reveal>
        <ol className="mt-6 grid gap-4 sm:grid-cols-2">
          {STEPS.map((s, i) => (
            <Reveal key={s.title} delayMs={i * 70}>
              <li className="card card-hover h-full p-6">
                <p className="stat-num text-3xl text-[#14d98c]">
                  {String(i + 1).padStart(2, '0')}
                </p>
                <h3 className="mt-3 text-lg font-bold">{s.title}</h3>
                <p className="mt-1.5 text-sm leading-relaxed text-ink-muted">{s.body}</p>
              </li>
            </Reveal>
          ))}
        </ol>
        <Reveal className="mt-8">
          <div className="hero-black px-6 py-8 text-center sm:px-10">
            <h2 className="text-3xl font-extrabold">
              Your next Short is <span className="gold">already recorded.</span>
            </h2>
            <p className="mx-auto mt-2 max-w-md text-sm text-white/70">
              It is sitting inside a long video. Let the factory find it —
              you keep the final word on every clip.
            </p>
            <button type="button" className="btn-primary mt-5 px-7" onClick={onNewJob}>
              Start a new job
            </button>
          </div>
        </Reveal>
      </div>
    </section>
  )
}
