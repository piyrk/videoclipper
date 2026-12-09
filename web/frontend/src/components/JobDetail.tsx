import { useCallback, useEffect, useState } from 'react'
import { clipFileUrl, getJob } from '../api'
import type { Job } from '../api'
import { StatusBadge } from './JobsList'

interface Props {
  jobId: string
  onBack: () => void
}

export default function JobDetail({ jobId, onBack }: Props) {
  const [job, setJob] = useState<Job | null>(null)
  const [error, setError] = useState<string | null>(null)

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

  const active = job?.status === 'running' || job?.status === 'queued'
  useEffect(() => {
    if (!active) return
    const t = setInterval(() => void refresh(), 3000)
    return () => clearInterval(t)
  }, [active, refresh])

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

          {job.status === 'failed' && job.error && (
            <p role="alert" className="mt-4 rounded-lg bg-red-50 px-4 py-3 text-red-800">
              This job failed. {job.error}
            </p>
          )}
          {active && (
            <p className="mt-4 text-ink-muted" role="status">
              The pipeline is working — this page refreshes automatically every few seconds.
            </p>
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
                  <a className="btn-primary mt-3 w-full" href={clipFileUrl(job.id, clip.clip_id)} download={clip.filename}>
                    Download clip
                  </a>
                </div>
              </article>
            ))}
          </div>
        </>
      )}
    </section>
  )
}
