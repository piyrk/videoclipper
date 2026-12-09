import { useCallback, useEffect, useRef, useState } from 'react'
import { clipFileUrl, getJob, publishClip } from '../api'
import type { Clip, Job, PublishPlatform } from '../api'
import { StatusBadge } from './JobsList'
import { ProgressBar, Stepper, formatElapsed } from './Progress'

const PUBLISH_PLATFORMS: { key: PublishPlatform; label: string }[] = [
  { key: 'youtube', label: 'YouTube' },
  { key: 'instagram', label: 'Instagram' },
]

/** One-click publish controls for a clip: one button per platform,
 * reflecting the live publish state the backend reports. */
function PublishControls({
  clip,
  pendingKey,
  onPublish,
}: {
  clip: Clip
  pendingKey: string | null
  onPublish: (clipId: string, platform: PublishPlatform) => void
}) {
  return (
    <div className="mt-3 border-t border-ink/10 pt-3">
      <div className="flex flex-wrap gap-2">
        {PUBLISH_PLATFORMS.map(({ key, label }) => {
          const st = clip.publish[key]
          if (st.status === 'published' && st.url) {
            return (
              <a
                key={key}
                href={st.url}
                target="_blank"
                rel="noreferrer"
                className="inline-flex min-h-[36px] items-center gap-1.5 rounded-lg bg-brand-700 px-3 text-xs font-medium text-white transition hover:bg-brand-800"
              >
                {label} · Published
                <span aria-hidden>↗</span>
              </a>
            )
          }
          const busy = st.status === 'publishing' || pendingKey === `${clip.clip_id}:${key}`
          return (
            <button
              key={key}
              type="button"
              disabled={busy}
              onClick={() => onPublish(clip.clip_id, key)}
              className="inline-flex min-h-[36px] items-center gap-1.5 rounded-lg border border-ink/15 bg-white px-3 text-xs font-medium text-ink transition hover:border-brand-700 hover:text-brand-700 disabled:cursor-not-allowed disabled:opacity-60"
            >
              {busy && (
                <span
                  className="h-3 w-3 animate-spin rounded-full border-2 border-brand-700 border-t-transparent"
                  aria-hidden
                />
              )}
              {busy
                ? `Publishing to ${label}…`
                : st.status === 'failed'
                  ? `Retry ${label}`
                  : `Publish: ${label}`}
            </button>
          )
        })}
      </div>
      {PUBLISH_PLATFORMS.map(({ key, label }) => {
        const st = clip.publish[key]
        if (st.status === 'not_configured') {
          return (
            <p
              key={key}
              className="mt-2 rounded-md bg-amber-50 px-2.5 py-1.5 text-[11px] leading-snug text-amber-800"
            >
              <span className="font-semibold">{label} setup needed:</span>{' '}
              {st.message ?? 'The uploader is not configured.'}
            </p>
          )
        }
        if (st.status === 'failed' && st.error) {
          return (
            <p
              key={key}
              className="mt-2 break-words rounded-md bg-red-50 px-2.5 py-1.5 text-[11px] leading-snug text-red-800"
            >
              <span className="font-semibold">{label} publish failed:</span> {st.error}
            </p>
          )
        }
        return null
      })}
    </div>
  )
}

interface Props {
  jobId: string
  onBack: () => void
}

/** Source card: embedded YouTube player (click-to-load over the thumbnail)
 * for YouTube jobs, a styled placeholder for uploads. */
function SourceCard({ job }: { job: Job }) {
  const [play, setPlay] = useState(false)

  if (job.source_type === 'youtube' && job.embed_url) {
    return (
      <div className="card mt-5 overflow-hidden">
        <div className="relative aspect-video w-full bg-ink">
          {play ? (
            <iframe
              className="absolute inset-0 h-full w-full"
              src={`${job.embed_url}?autoplay=1&rel=0`}
              title="Source video"
              allow="accelerometer; autoplay; encrypted-media; picture-in-picture"
              allowFullScreen
            />
          ) : (
            <button
              type="button"
              className="group absolute inset-0 h-full w-full"
              onClick={() => setPlay(true)}
              aria-label="Play the source video"
            >
              {job.thumbnail_url && (
                <img
                  src={job.thumbnail_url}
                  alt=""
                  className="absolute inset-0 h-full w-full object-cover"
                />
              )}
              <span className="absolute inset-0 flex items-center justify-center bg-ink/20 transition group-hover:bg-ink/30">
                <span className="flex h-16 w-16 items-center justify-center rounded-full bg-brand-700 text-white shadow-lg transition group-hover:scale-105">
                  <svg viewBox="0 0 24 24" className="ml-1 h-7 w-7" fill="currentColor" aria-hidden>
                    <path d="M8 5.5v13l11-6.5z" />
                  </svg>
                </span>
              </span>
            </button>
          )}
        </div>
        <p className="truncate px-4 py-3 font-mono text-xs text-ink-muted" title={job.source}>
          Source · {job.source}
        </p>
      </div>
    )
  }

  return (
    <div className="card mt-5 flex items-center gap-4 p-5">
      <span className="flex h-14 w-14 shrink-0 items-center justify-center rounded-lg bg-brand-50 text-brand-700">
        <svg viewBox="0 0 24 24" className="h-7 w-7" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden>
          <rect x="3" y="5" width="18" height="14" rx="2" />
          <path d="M10 9.5v5l4.5-2.5z" fill="currentColor" stroke="none" />
        </svg>
      </span>
      <div className="min-w-0">
        <p className="eyebrow">Uploaded file</p>
        <p className="mt-1 truncate font-medium" title={job.source}>
          {job.source}
        </p>
      </div>
    </div>
  )
}

export default function JobDetail({ jobId, onBack }: Props) {
  const [job, setJob] = useState<Job | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [publishPending, setPublishPending] = useState<string | null>(null)

  const refresh = useCallback(async () => {
    try {
      setJob(await getJob(jobId))
      setError(null)
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not load the job')
    }
  }, [jobId])

  useEffect(() => {
    void refresh()
  }, [refresh])

  const handlePublish = useCallback(
    async (clipId: string, platform: PublishPlatform) => {
      setPublishPending(`${clipId}:${platform}`)
      try {
        setJob(await publishClip(jobId, clipId, platform))
        setError(null)
      } catch (err) {
        setError(err instanceof Error ? err.message : 'Publish request failed')
      } finally {
        setPublishPending(null)
      }
    },
    [jobId],
  )

  const anyPublishing =
    job?.clips.some(
      (c) =>
        c.publish.youtube.status === 'publishing' ||
        c.publish.instagram.status === 'publishing',
    ) ?? false
  const active = job?.status === 'running' || job?.status === 'queued' || anyPublishing
  useEffect(() => {
    if (!active) return
    const t = setInterval(() => void refresh(), 3000)
    return () => clearInterval(t)
  }, [active, refresh])

  // Tick the elapsed clock every second while the job is active, anchored
  // to the server's elapsed_seconds at the last fetch.
  const anchor = useRef({ elapsed: 0, at: Date.now() })
  useEffect(() => {
    if (job) anchor.current = { elapsed: job.elapsed_seconds, at: Date.now() }
  }, [job])
  const [, setTick] = useState(0)
  useEffect(() => {
    if (!active) return
    const t = setInterval(() => setTick((n) => n + 1), 1000)
    return () => clearInterval(t)
  }, [active])
  const elapsedShown = job
    ? anchor.current.elapsed + (active ? (Date.now() - anchor.current.at) / 1000 : 0)
    : 0

  return (
    <section className="mx-auto max-w-6xl">
      <button type="button" className="btn-secondary" onClick={onBack}>
        ← All jobs
      </button>

      {error && (
        <p role="alert" className="mt-4 rounded-lg bg-red-50 px-4 py-3 text-red-800">
          {error}
        </p>
      )}
      {!job && !error && <p className="mt-6 text-ink-muted">Loading…</p>}

      {job && (
        <>
          <div className="mt-5 flex flex-wrap items-center gap-3">
            <h1 className="min-w-0 flex-1 truncate text-2xl font-semibold tracking-tight" title={job.source}>
              {job.source}
            </h1>
            <StatusBadge status={job.status} step={job.step} />
          </div>
          <p className="mt-1 font-mono text-xs text-ink-muted">
            {job.source_type} · requested {job.options.num_clips} clips ·{' '}
            {new Date(job.created_at * 1000).toLocaleString()}
          </p>

          <SourceCard job={job} />

          {(active || job.status === 'failed' || job.status === 'done') && (
            <div className="card mt-5 p-5">
              <div className="flex flex-wrap items-baseline justify-between gap-2">
                <p className="eyebrow">Progress</p>
                <p className="font-mono text-xs text-ink-muted" role="status">
                  {job.status === 'queued' && 'Queued — waiting for the pipeline to free up'}
                  {job.status === 'running' && (
                    <>
                      Now: <span className="text-ink">{job.step_label ?? job.step ?? 'Working'}</span>
                      {job.step_progress != null && (
                        <span className="text-ink"> · {Math.round(job.step_progress)}%</span>
                      )}
                      {' · '}elapsed {formatElapsed(elapsedShown)}
                    </>
                  )}
                  {job.status === 'done' && <>Finished in {formatElapsed(job.elapsed_seconds)}</>}
                  {job.status === 'failed' && <>Stopped after {formatElapsed(job.elapsed_seconds)}</>}
                </p>
              </div>
              <div className="mt-4">
                <Stepper job={job} />
              </div>
              <ProgressBar job={job} className="mt-4" />
            </div>
          )}

          {job.status === 'failed' && job.error && (
            <div role="alert" className="card mt-5 border-red-200 bg-red-50 p-5">
              <p className="font-medium text-red-900">This job failed</p>
              <p className="mt-1 break-words text-sm text-red-800">{job.error}</p>
            </div>
          )}

          {job.status === 'done' && job.clips.length === 0 && (
            <p className="mt-4 text-ink-muted">The pipeline finished but produced no clips.</p>
          )}

          <div className="mt-6 grid gap-5 sm:grid-cols-2 lg:grid-cols-3">
            {job.clips.map((clip) => (
              <article key={clip.clip_id} className="card overflow-hidden">
                <video
                  className="aspect-[9/16] w-full bg-ink object-cover"
                  src={clipFileUrl(job.id, clip.clip_id)}
                  controls
                  preload="metadata"
                />
                <div className="p-4">
                  <div className="flex items-start gap-2">
                    <h2 className="min-w-0 flex-1 font-medium leading-snug">{clip.title}</h2>
                    <span className="rounded-full bg-brand-100 px-2.5 py-1 font-mono text-xs font-medium text-brand-800">
                      {Math.round(clip.score * 100)}
                    </span>
                  </div>
                  <p className="mt-1 font-mono text-xs text-ink-muted">
                    {clip.duration.toFixed(0)}s
                    {clip.size_mb != null ? ` · ${clip.size_mb.toFixed(1)} MB` : ''}
                  </p>
                  {clip.tracking_mode && (
                    <p className="mt-2">
                      <span
                        className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 font-mono text-[11px] font-medium ${
                          clip.tracking_mode.includes('Face Tracked')
                            ? 'bg-brand-100 text-brand-800'
                            : 'bg-ink/5 text-ink-muted'
                        }`}
                        title={clip.tracking_mode}
                      >
                        <span
                          className={`h-1.5 w-1.5 rounded-full ${
                            clip.tracking_mode.includes('Face Tracked') ? 'bg-brand-700' : 'bg-ink-faint'
                          }`}
                          aria-hidden
                        />
                        {clip.tracking_mode.includes('Face Tracked')
                          ? 'Face tracked'
                          : clip.tracking_mode.includes('Blurred')
                            ? 'Blurred background'
                            : 'Previously rendered'}
                      </span>
                    </p>
                  )}
                  <a className="btn-primary mt-3 w-full" href={clipFileUrl(job.id, clip.clip_id)} download={clip.filename}>
                    Download clip
                  </a>
                  <PublishControls
                    clip={clip}
                    pendingKey={publishPending}
                    onPublish={(clipId, platform) => void handlePublish(clipId, platform)}
                  />
                </div>
              </article>
            ))}
          </div>
        </>
      )}
    </section>
  )
}
