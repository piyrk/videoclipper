import { useCallback, useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import {
  clipLatest,
  clipPending,
  createMonitor,
  deleteMonitor,
  listClients,
  listLiveSessions,
  listMonitors,
  startLiveSession,
  stopLiveSession,
  updateMonitor,
} from '../api'
import type { Client, Job, LiveSession, Monitor, MonitorMode } from '../api'

interface Props {
  onOpen: (job: Job) => void
  /** Live Mode nav entry: same view, scrolled to the live section. */
  focusLive?: boolean
}

function fmtTime(ts: number | null): string {
  return ts ? new Date(ts * 1000).toLocaleString() : 'never'
}

/** Series 3 automation hub: channel monitors + live sessions.
 *
 * The design rule for this whole view: automation never happens by
 * default. A monitor in "notify" mode (the preselected one) only flags
 * new videos as pending — a job exists only after "Clip this" is
 * clicked. "auto" must be chosen deliberately. Live sessions are
 * started by hand and stopped by hand. */
export default function Monitors({ onOpen, focusLive = false }: Props) {
  const liveRef = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (focusLive) {
      liveRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' })
    }
  }, [focusLive])
  const [monitors, setMonitors] = useState<Monitor[]>([])
  const [sessions, setSessions] = useState<LiveSession[]>([])
  const [error, setError] = useState<string | null>(null)
  const [busyKey, setBusyKey] = useState<string | null>(null)

  // Add-monitor form state. Mode starts on "notify" — always.
  const [channelInput, setChannelInput] = useState('')
  const [numClips, setNumClips] = useState(7)
  const [captionTemplate, setCaptionTemplate] = useState('classic')
  const [mode, setMode] = useState<MonitorMode>('notify')
  const [adding, setAdding] = useState(false)
  // Series 4: optional client (workspace) for the monitor and its jobs.
  // Picking one applies its default caption style (until the user
  // changes it by hand) and its brand colour.
  const [clients, setClients] = useState<Client[]>([])
  const [clientId, setClientId] = useState('')
  const templateTouched = useRef(false)

  // Live form state.
  const [liveUrl, setLiveUrl] = useState('')
  const [windowMinutes, setWindowMinutes] = useState(10)
  const [clipsPerWindow, setClipsPerWindow] = useState(3)
  const [startingLive, setStartingLive] = useState(false)

  const refresh = useCallback(async () => {
    try {
      const [ms, ls] = await Promise.all([listMonitors(), listLiveSessions()])
      setMonitors(ms)
      setSessions(ls)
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

  function pickClient(id: string) {
    setClientId(id)
    const client = clients.find((c) => c.id === id)
    if (client && !templateTouched.current) {
      setCaptionTemplate(client.default_caption_template)
    }
  }

  useEffect(() => {
    void refresh()
    const t = setInterval(() => void refresh(), 5000)
    return () => clearInterval(t)
  }, [refresh])

  async function addMonitor(e: FormEvent) {
    e.preventDefault()
    setAdding(true)
    setError(null)
    try {
      const client = clients.find((c) => c.id === clientId)
      await createMonitor({
        channel_input: channelInput.trim(),
        mode,
        options: {
          num_clips: numClips,
          caption_template: captionTemplate,
          brand_color: client?.default_brand_color ?? null,
        },
        client_id: clientId || null,
      })
      setChannelInput('')
      setMode('notify')
      await refresh()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not add the monitor')
    } finally {
      setAdding(false)
    }
  }

  async function act(key: string, fn: () => Promise<unknown>) {
    setBusyKey(key)
    setError(null)
    try {
      await fn()
      await refresh()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Action failed')
    } finally {
      setBusyKey(null)
    }
  }

  async function clipAndOpen(key: string, fn: () => Promise<Job>) {
    setBusyKey(key)
    setError(null)
    try {
      const job = await fn()
      onOpen(job)
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not create the job')
      setBusyKey(null)
    }
  }

  async function startLive(e: FormEvent) {
    e.preventDefault()
    setStartingLive(true)
    setError(null)
    try {
      await startLiveSession({
        url: liveUrl.trim(),
        window_minutes: windowMinutes,
        num_clips_per_window: clipsPerWindow,
      })
      setLiveUrl('')
      await refresh()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not start the live session')
    } finally {
      setStartingLive(false)
    }
  }

  const activeSession = sessions.find(
    (s) => s.status === 'recording' || s.status === 'processing',
  )
  const pastSessions = sessions.filter((s) => s !== activeSession)

  return (
    <section className="mx-auto max-w-4xl">
      <div className="workspace-head">
      <p className="eyebrow">Automation</p>
      <h1 className="mt-2 text-4xl font-bold tracking-tight">Monitors &amp; live</h1>
      <p className="mt-2 text-ink-muted">
        Watch channels for new uploads and clip livestreams as they air.
        Nothing here runs on its own by default: monitors only flag new
        videos until you say otherwise.
      </p>

      <p className="mt-4 font-mono text-sm font-semibold">{monitors.filter(m => m.enabled).length} enabled monitors · {activeSession ? 'Live session active' : 'No active stream'}</p>
      </div>
      {error && (
        <p role="alert" className="mt-4 rounded-lg bg-red-50 px-4 py-3 text-red-800">
          {error}
        </p>
      )}

      {/* ── Live ─────────────────────────────────────────────────────── */}
      <div ref={liveRef} id="live-mode" className="card mt-6 scroll-mt-28 p-5">
        <p className="eyebrow">Live mode</p>
        {activeSession ? (
          <div className="stage mt-3 p-4 text-white sm:p-5">
            <p className="font-medium">
              <span className="mr-2 inline-flex items-center gap-1.5 rounded-full bg-red-500/90 px-2.5 py-1 font-mono text-xs font-medium text-white shadow-[0_0_0_1px_rgba(255,255,255,0.15),0_6px_16px_-6px_rgba(220,38,38,0.8)]">
                <span className="status-dot" aria-hidden />
                {activeSession.status}
              </span>
              <span className="break-all">{activeSession.url}</span>
            </p>
            <p className="num mt-2 text-xs text-white/65">
              {activeSession.windows_done} window
              {activeSession.windows_done === 1 ? '' : 's'} clipped ·{' '}
              {Math.round(activeSession.processed_until)}s processed · started{' '}
              {fmtTime(activeSession.started_at)}
            </p>
            {activeSession.child_job_ids.length > 0 && (
              <p className="mt-3 flex flex-wrap gap-2">
                {activeSession.child_job_ids.map((id, i) => (
                  <button
                    key={id}
                    type="button"
                    className="btn-secondary"
                    onClick={() => onOpen({ id } as Job)}
                  >
                    Window {i + 1} job
                  </button>
                ))}
              </p>
            )}
            <button
              type="button"
              className="btn-primary mt-4"
              disabled={busyKey === `stop:${activeSession.id}`}
              onClick={() =>
                void act(`stop:${activeSession.id}`, () =>
                  stopLiveSession(activeSession.id),
                )
              }
            >
              {busyKey === `stop:${activeSession.id}` ? 'Stopping…' : 'Stop session'}
            </button>
            <p className="mt-2 text-sm text-white/60">
              Stopping processes one last window if at least 60s is unclipped.
            </p>
          </div>
        ) : (
          <form onSubmit={startLive} className="mt-3 space-y-4">
            <div>
              <label htmlFor="live_url" className="mb-1.5 block font-medium">
                Livestream URL
              </label>
              <input
                id="live_url"
                type="url"
                required
                placeholder="https://www.youtube.com/watch?v=…"
                className="field"
                value={liveUrl}
                onChange={(e) => setLiveUrl(e.target.value)}
              />
            </div>
            <div className="grid gap-4 sm:grid-cols-2">
              <div>
                <label htmlFor="window_minutes" className="mb-1.5 block font-medium">
                  Window (minutes)
                </label>
                <input
                  id="window_minutes"
                  type="number"
                  min={1}
                  max={120}
                  className="field"
                  value={windowMinutes}
                  onChange={(e) => setWindowMinutes(Number(e.target.value))}
                />
              </div>
              <div>
                <label htmlFor="clips_per_window" className="mb-1.5 block font-medium">
                  Clips per window
                </label>
                <input
                  id="clips_per_window"
                  type="number"
                  min={1}
                  max={25}
                  className="field"
                  value={clipsPerWindow}
                  onChange={(e) => setClipsPerWindow(Number(e.target.value))}
                />
              </div>
            </div>
            <button type="submit" className="btn-primary w-full" disabled={startingLive || !liveUrl.trim()}>
              {startingLive ? 'Starting…' : 'Start live session'}
            </button>
            <p className="text-sm text-ink-muted">
              The stream is recorded and cut into windows; each window becomes
              a normal clipping job. One session at a time.
            </p>
          </form>
        )}
        {pastSessions.length > 0 && (
          <ul className="mt-4 space-y-1.5 border-t border-ink/10 pt-3">
            {pastSessions.map((s) => (
              <li key={s.id} className="flex flex-wrap items-baseline gap-x-3 text-sm">
                <span className="font-mono text-xs uppercase text-ink-muted">{s.status}</span>
                <span className="min-w-0 flex-1 truncate" title={s.url ?? ''}>
                  {s.url ?? 'live session'}
                </span>
                <span className="font-mono text-xs text-ink-muted">
                  {s.windows_done} window{s.windows_done === 1 ? '' : 's'} ·{' '}
                  {fmtTime(s.finished_at)}
                </span>
                {s.error && <span className="w-full text-xs text-red-800">{s.error}</span>}
              </li>
            ))}
          </ul>
        )}
      </div>

      {/* ── Add monitor ──────────────────────────────────────────────── */}
      <form onSubmit={addMonitor} className="card mt-6 space-y-5 p-5">
        <p className="eyebrow">Add a channel monitor</p>
        <div>
          <label htmlFor="channel_input" className="mb-1.5 block font-medium">
            Channel URL or @handle
          </label>
          <input
            id="channel_input"
            type="text"
            required
            placeholder="https://www.youtube.com/@SomeChannel"
            className="field"
            value={channelInput}
            onChange={(e) => setChannelInput(e.target.value)}
          />
          <p className="mt-1.5 text-sm text-ink-muted">
            The channel’s current latest video becomes the baseline — adding a
            monitor never creates a job by itself.
          </p>
        </div>
        {clients.length > 0 && (
          <div>
            <label htmlFor="mon_client" className="mb-1.5 block font-medium">
              Client (optional)
            </label>
            <select
              id="mon_client"
              className="field"
              value={clientId}
              onChange={(e) => pickClient(e.target.value)}
            >
              <option value="">Personal — no client</option>
              {clients.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.name}
                </option>
              ))}
            </select>
            <p className="mt-1.5 text-sm text-ink-muted">
              The monitor and every job it creates belong to this client,
              with their default caption style and brand colour.
            </p>
          </div>
        )}
        <div className="grid gap-4 sm:grid-cols-2">
          <div>
            <label htmlFor="mon_num_clips" className="mb-1.5 block font-medium">
              Clips per video
            </label>
            <input
              id="mon_num_clips"
              type="number"
              min={1}
              max={25}
              className="field"
              value={numClips}
              onChange={(e) => setNumClips(Number(e.target.value))}
            />
          </div>
          <div>
            <label htmlFor="mon_template" className="mb-1.5 block font-medium">
              Caption style
            </label>
            <select
              id="mon_template"
              className="field"
              value={captionTemplate}
              onChange={(e) => {
                templateTouched.current = true
                setCaptionTemplate(e.target.value)
              }}
            >
              <option value="classic">Classic</option>
              <option value="bold">Bold</option>
              <option value="minimal">Minimal</option>
            </select>
          </div>
        </div>
        <fieldset>
          <legend className="font-medium">When a new video appears</legend>
          <div className="mt-2 space-y-2">
            <label htmlFor="mode_notify" className="flex cursor-pointer items-start gap-2.5">
              <input
                id="mode_notify"
                type="radio"
                name="monitor_mode"
                className="mt-0.5 h-4 w-4 shrink-0 accent-brand-700"
                checked={mode === 'notify'}
                onChange={() => setMode('notify')}
              />
              <span>
                <span className="font-medium">Notify me only (recommended)</span>
                <span className="mt-0.5 block text-sm font-normal text-ink-muted">
                  The video is flagged as pending here (and on Telegram, if
                  configured). No job is created until you click “Clip this”.
                </span>
              </span>
            </label>
            <label htmlFor="mode_auto" className="flex cursor-pointer items-start gap-2.5">
              <input
                id="mode_auto"
                type="radio"
                name="monitor_mode"
                className="mt-0.5 h-4 w-4 shrink-0 accent-brand-700"
                checked={mode === 'auto'}
                onChange={() => setMode('auto')}
              />
              <span>
                <span className="font-medium">Clip automatically</span>
                <span className="mt-0.5 block text-sm font-normal text-ink-muted">
                  A clipping job is created for each new video without asking.
                  Choose this only if you really want hands-free automation.
                </span>
              </span>
            </label>
          </div>
        </fieldset>
        <button type="submit" className="btn-primary w-full" disabled={adding || !channelInput.trim()}>
          {adding ? 'Adding…' : 'Add monitor'}
        </button>
      </form>

      {/* ── Monitor list ─────────────────────────────────────────────── */}
      {monitors.length === 0 ? (
        <div className="empty-state mt-6">
          No monitors yet. Add a channel above to get started.
        </div>
      ) : (
        <ul className="mt-6 space-y-3">
          {monitors.map((m) => (
            <li key={m.id} className="card card-hover p-4 sm:p-5">
              <div className="flex flex-wrap items-center gap-3">
                <div className="min-w-0 flex-1">
                  <p className="truncate font-medium" title={m.channel_input}>
                    {m.channel_name}
                  </p>
                  <p className="mt-0.5 font-mono text-xs text-ink-muted">
                    last checked {fmtTime(m.last_checked_at)} · {m.seen_video_ids.length}{' '}
                    seen
                    {m.client_name ? ` · client: ${m.client_name}` : ''}
                  </p>
                </div>
                <span
                  className={`inline-flex items-center rounded-full px-2.5 py-1 font-mono text-[11px] font-medium ${
                    m.mode === 'auto'
                      ? 'bg-violet-100 text-violet-900'
                      : 'bg-ink/5 text-ink-muted'
                  }`}
                  title={
                    m.mode === 'auto'
                      ? 'Jobs are created automatically for new videos'
                      : 'New videos are only flagged as pending'
                  }
                >
                  {m.mode === 'auto' ? 'auto-clip' : 'notify only'}
                </span>
                <label className="flex cursor-pointer items-center gap-2 text-sm">
                  <input
                    type="checkbox"
                    className="h-4 w-4 accent-brand-700"
                    checked={m.enabled}
                    onChange={(e) =>
                      void act(`toggle:${m.id}`, () =>
                        updateMonitor(m.id, { enabled: e.target.checked }),
                      )
                    }
                  />
                  Enabled
                </label>
                <button
                  type="button"
                  className="btn-secondary"
                  disabled={busyKey === `latest:${m.id}`}
                  onClick={() =>
                    void clipAndOpen(`latest:${m.id}`, () => clipLatest(m.id))
                  }
                >
                  Clip latest now
                </button>
                {m.last_job_id && (
                  <button
                    type="button"
                    className="btn-secondary"
                    onClick={() => onOpen({ id: m.last_job_id } as Job)}
                  >
                    Last job
                  </button>
                )}
                <button
                  type="button"
                  className="btn-secondary hover:border-red-300 hover:text-red-700"
                  disabled={busyKey === `del:${m.id}`}
                  onClick={() => void act(`del:${m.id}`, () => deleteMonitor(m.id))}
                >
                  Delete
                </button>
              </div>

              {m.pending_videos.length > 0 && (
                <div className="mt-3 border-t border-ink/10 pt-3">
                  <p className="eyebrow">
                    Pending — waiting for your click ({m.pending_videos.length})
                  </p>
                  <ul className="mt-2 space-y-2">
                    {m.pending_videos.map((v) => (
                      <li key={v.video_id} className="flex flex-wrap items-center gap-3 rounded-xl bg-brand-50/60 px-3 py-2 ring-1 ring-brand-700/10 transition-[background-color] duration-200 hover:bg-brand-50">
                        <span className="min-w-0 flex-1 truncate text-sm" title={v.title ?? v.url}>
                          {v.title ?? v.url}
                        </span>
                        <span className="font-mono text-[11px] text-ink-faint">
                          {fmtTime(v.detected_at)}
                        </span>
                        <button
                          type="button"
                          className="btn-primary"
                          disabled={busyKey === `clip:${m.id}:${v.video_id}`}
                          onClick={() =>
                            void clipAndOpen(`clip:${m.id}:${v.video_id}`, () =>
                              clipPending(m.id, v.video_id),
                            )
                          }
                        >
                          {busyKey === `clip:${m.id}:${v.video_id}`
                            ? 'Starting…'
                            : 'Clip this'}
                        </button>
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}
