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

function fmtClock(totalSeconds: number): string {
  const s = Math.max(0, Math.floor(totalSeconds))
  const h = Math.floor(s / 3600)
  const mm = String(Math.floor((s % 3600) / 60)).padStart(2, '0')
  const ss = String(s % 60).padStart(2, '0')
  return h > 0 ? `${h}:${mm}:${ss}` : `${mm}:${ss}`
}

const DISMISSED_KEY = 'clipper-dismissed-uploads'

/** Series 3 automation hub: channel monitors + live sessions.
 *
 * The design rule for this whole view: automation never happens by
 * default. A monitor in "notify" mode (the preselected one) only flags
 * new videos as pending — a job exists only after "Clip this" is
 * clicked. "auto" must be chosen deliberately. Live sessions are
 * started by hand and stopped by hand. */
export default function Monitors({ onOpen, focusLive = false }: Props) {
  // Dismiss is device-local (no backend endpoint): hidden here,
  // still pending on the backend — the UI says so honestly.
  const [dismissed, setDismissed] = useState<Set<string>>(() => {
    try {
      const raw = JSON.parse(localStorage.getItem(DISMISSED_KEY) ?? '[]') as unknown
      return new Set(Array.isArray(raw) ? raw.filter((x): x is string => typeof x === 'string') : [])
    } catch {
      return new Set()
    }
  })
  function persistDismissed(next: Set<string>) {
    setDismissed(next)
    try { localStorage.setItem(DISMISSED_KEY, JSON.stringify([...next])) } catch { /* session only */ }
  }
  function dismiss(monitorId: string, videoId: string) {
    persistDismissed(new Set(dismissed).add(`${monitorId}:${videoId}`))
  }
  function undismissAll() {
    persistDismissed(new Set())
  }
  const [nowSec, setNowSec] = useState(() => Date.now() / 1000)
  useEffect(() => {
    if (!focusLive) return
    const t = setInterval(() => setNowSec(Date.now() / 1000), 1000)
    return () => clearInterval(t)
  }, [focusLive])
  const [monitors, setMonitors] = useState<Monitor[]>([])
  const [sessions, setSessions] = useState<LiveSession[]>([])
  const [error, setError] = useState<string | null>(null)
  const [busyKey, setBusyKey] = useState<string | null>(null)

  // Add-monitor form state. Mode starts on "notify" — always.
  const [channelInput, setChannelInput] = useState('')
  const [numClips, setNumClips] = useState(7)
  const [captionTemplate, setCaptionTemplate] = useState('classic')
  const [mode, setMode] = useState<MonitorMode>(() => {
    try {
      return localStorage.getItem('clipper-default-monitor-mode') === 'auto' ? 'auto' : 'notify'
    } catch {
      return 'notify'
    }
  })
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
  const freshUploads = monitors.flatMap((m) =>
    m.pending_videos
      .filter((v) => !dismissed.has(`${m.id}:${v.video_id}`))
      .map((v) => ({ monitor: m, video: v })),
  )
  const liveElapsed = activeSession?.started_at
    ? Math.max(0, nowSec - activeSession.started_at)
    : 0
  const chunkSec = (activeSession?.window_minutes ?? windowMinutes) * 60
  const chunkPct = activeSession
    ? Math.min(100, ((liveElapsed % chunkSec) / chunkSec) * 100)
    : 0

  const head = focusLive ? (
    <div className="workspace-head flex flex-wrap items-end gap-5">
      <div className="min-w-0 flex-1">
        <p className="pg-kicker">Clip the stream while it breathes</p>
        <h1 className="pg-title">Live moments, caught early.</h1>
        <p className="pg-lede">
          Chunks become child jobs as the stream rolls. You start it,
          you stop it — nothing runs behind your back.
        </p>
      </div>
      <span className={`pg-pill ${activeSession ? 'bad' : ''}`}>
        {activeSession ? 'Live session active' : 'Idle · ready when you are'}
      </span>
    </div>
  ) : (
    <div className="workspace-head">
      <p className="pg-kicker">Channels you love, watched gently</p>
      <h1 className="pg-title">New podcast? You hear first.</h1>
      <p className="pg-lede">
        <b>Notify is the default.</b> A job starts only when you
        click “Clip this” — Auto is your explicit choice, never a
        surprise.
      </p>
      <p className="num mt-4 text-sm font-semibold">
        {monitors.filter((m) => m.enabled).length} enabled monitors ·{' '}
        {freshUploads.length} fresh upload{freshUploads.length === 1 ? '' : 's'} waiting
      </p>
    </div>
  )

  if (focusLive) {
    return (
      <section>
        {head}
        {error && (
          <p role="alert" className="mt-4 rounded-lg bg-red-50 px-4 py-3 text-red-800">
            {error}
          </p>
        )}
        <div className="card mt-2 p-5">
          {activeSession ? (
            <div>
              <p className="flex flex-wrap items-center gap-2 font-medium">
                <span className="inline-flex items-center gap-1.5 rounded-full bg-red-500/90 px-2.5 py-1 font-mono text-xs font-medium text-white">
                  <span className="status-dot" aria-hidden />
                  {activeSession.status}
                </span>
                <span className="min-w-0 break-all">{activeSession.url}</span>
              </p>
              <div
                className="mt-4 h-2.5 overflow-hidden rounded-full bg-ink/10"
                role="progressbar"
                aria-valuemin={0}
                aria-valuemax={100}
                aria-valuenow={Math.round(chunkPct)}
                aria-label="Current chunk progress"
              >
                <div
                  className="h-full rounded-full transition-[width] duration-1000 ease-linear"
                  style={{ width: `${chunkPct}%`, background: 'linear-gradient(90deg,#0bb673,#3df0ab)' }}
                />
              </div>
              <div className="num mt-2 flex flex-wrap justify-between gap-2 text-xs text-ink-muted">
                <span>{fmtClock(liveElapsed)} elapsed</span>
                <span>
                  {activeSession.windows_done} chunk{activeSession.windows_done === 1 ? '' : 's'} clipped ·{' '}
                  {Math.round(activeSession.processed_until)}s processed · started {fmtTime(activeSession.started_at)}
                </span>
              </div>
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
                {busyKey === `stop:${activeSession.id}` ? 'Stopping…' : 'Stop live session'}
              </button>
              <p className="mt-2 text-sm text-ink-muted">
                Stopping processes one last window if at least 60s is unclipped.
              </p>
            </div>
          ) : (
            <form onSubmit={startLive} className="space-y-4">
              <div className="grid gap-3 lg:grid-cols-[minmax(0,1fr)_180px_160px_auto]">
                <input
                  id="live_url"
                  type="url"
                  required
                  aria-label="Livestream URL"
                  placeholder="Livestream URL"
                  className="field"
                  value={liveUrl}
                  onChange={(e) => setLiveUrl(e.target.value)}
                />
                <select
                  aria-label="Chunk length"
                  className="field"
                  value={windowMinutes}
                  onChange={(e) => setWindowMinutes(Number(e.target.value))}
                >
                  <option value={5}>5-min chunks</option>
                  <option value={10}>10-min chunks</option>
                  <option value={15}>15-min chunks</option>
                </select>
                <label className="flex items-center gap-2 text-sm">
                  Clips/chunk
                  <input
                    type="number"
                    min={1}
                    max={25}
                    aria-label="Clips per window"
                    className="field w-20"
                    value={clipsPerWindow}
                    onChange={(e) => setClipsPerWindow(Number(e.target.value))}
                  />
                </label>
                <button type="submit" className="btn-primary" disabled={startingLive || !liveUrl.trim()}>
                  {startingLive ? 'Starting…' : 'Start live session'}
                </button>
              </div>
              <div className="h-2.5 overflow-hidden rounded-full bg-ink/10" aria-hidden>
                <div className="h-full w-0" />
              </div>
              <div className="num flex justify-between text-xs text-ink-muted">
                <span>00:00 elapsed</span>
                <span>0 chunks clipped</span>
              </div>
            </form>
          )}
        </div>

        {activeSession && activeSession.child_job_ids.length > 0 && (
          <div className="mt-5 grid gap-4 md:grid-cols-2 xl:grid-cols-3">
            {activeSession.child_job_ids.map((id, i) => (
              <div key={id} className="card card-hover p-4">
                <p className="pg-kicker">Chunk {i + 1}</p>
                <p className="mt-1 font-semibold">Window {i + 1} job</p>
                <p className="num mt-0.5 text-xs text-ink-muted">
                  {activeSession.window_minutes}-min window · clips still wait for your approval
                </p>
                <button
                  type="button"
                  className="btn-secondary mt-3"
                  onClick={() => onOpen({ id } as Job)}
                >
                  Open chunk job
                </button>
              </div>
            ))}
          </div>
        )}
        <p className="mt-5 text-sm text-ink-muted">
          Chunked processing runs minutes behind live — honest timing,
          no fake “real-time” claims. Child jobs still wait for your
          approval. One session at a time.
        </p>
        {pastSessions.length > 0 && (
          <div className="card mt-5 p-5">
            <div className="card-head">
              <h2>Past sessions</h2>
              <span className="sub">{pastSessions.length} finished</span>
            </div>
            <ul className="mt-3 space-y-1.5">
              {pastSessions.map((s) => (
                <li key={s.id} className="flex flex-wrap items-baseline gap-x-3 text-sm">
                  <span className="font-mono text-xs uppercase text-ink-muted">{s.status}</span>
                  <span className="min-w-0 flex-1 truncate" title={s.url ?? ''}>
                    {s.url ?? 'live session'}
                  </span>
                  <span className="font-mono text-xs text-ink-muted">
                    {s.windows_done} window{s.windows_done === 1 ? '' : 's'} · {fmtTime(s.finished_at)}
                  </span>
                  {s.error && <span className="w-full text-xs text-red-800">{s.error}</span>}
                </li>
              ))}
            </ul>
          </div>
        )}
      </section>
    )
  }

  return (
    <section>
      {head}
      {error && (
        <p role="alert" className="mt-4 rounded-lg bg-red-50 px-4 py-3 text-red-800">
          {error}
        </p>
      )}

      <div className="grid items-start gap-5 xl:grid-cols-[minmax(0,1fr)_380px]">
        <div className="min-w-0 space-y-4">
          {monitors.length === 0 ? (
            <div className="empty-state">
              No monitors yet. Add a channel below — Notify is the default, so
              nothing clips until you click.
            </div>
          ) : (
            <ul className="space-y-3">
              {monitors.map((m) => (
                <li key={m.id} className="card card-hover p-4 sm:p-5">
                  <div className="flex flex-wrap items-center gap-3">
                    <span
                      aria-hidden
                      className="grid h-[46px] w-[46px] flex-none place-items-center rounded-full text-lg font-extrabold"
                      style={{
                        background:
                          m.mode === 'auto'
                            ? 'linear-gradient(140deg,#ffd98a,#f5b84c)'
                            : 'linear-gradient(140deg,#3df0ab,#0bb673)',
                        color: '#04150c',
                        fontFamily: 'var(--font-display)',
                      }}
                    >
                      {(m.channel_name || '?').trim().charAt(0).toUpperCase()}
                    </span>
                    <div className="min-w-0 flex-1">
                      <p className="truncate text-[15px] font-semibold" title={m.channel_input}>
                        {m.channel_name}
                      </p>
                      <p className="mt-0.5 font-mono text-xs text-ink-muted">
                        last checked {fmtTime(m.last_checked_at)} · {m.seen_video_ids.length} seen
                        {m.client_name ? ` · client: ${m.client_name}` : ''}
                      </p>
                    </div>
                    {/* Existing-monitor mode switch — API-backed
                        (PATCH /api/monitors/{id} {mode}). Auto is only
                        ever this explicit click. */}
                    <div
                      className="flex rounded-full border border-ink/15 bg-[var(--panel2)] p-1"
                      role="group"
                      aria-label={`Mode for ${m.channel_name}`}
                    >
                      {(['notify', 'auto'] as MonitorMode[]).map((modeOption) => (
                        <button
                          key={modeOption}
                          type="button"
                          aria-pressed={m.mode === modeOption}
                          disabled={busyKey === `mode:${m.id}`}
                          title={
                            modeOption === 'auto'
                              ? 'Jobs are created automatically for new videos'
                              : 'New videos are only flagged as pending'
                          }
                          className="rounded-full px-3.5 py-1.5 text-[13px] font-semibold capitalize transition disabled:opacity-50"
                          style={
                            m.mode === modeOption
                              ? { background: 'var(--ink)', color: 'var(--bg)' }
                              : { color: 'var(--muted)' }
                          }
                          onClick={() => {
                            if (m.mode !== modeOption) {
                              void act(`mode:${m.id}`, () =>
                                updateMonitor(m.id, { mode: modeOption }),
                              )
                            }
                          }}
                        >
                          {modeOption}
                        </button>
                      ))}
                    </div>
                    <label className="flex cursor-pointer items-center gap-2 text-sm">
                      <input
                        type="checkbox"
                        className="h-4 w-4 accent-[#0bb673]"
                        checked={m.enabled}
                        onChange={(e) =>
                          void act(`toggle:${m.id}`, () =>
                            updateMonitor(m.id, { enabled: e.target.checked }),
                          )
                        }
                      />
                      Enabled
                    </label>
                  </div>
                  <div className="mt-3 flex flex-wrap gap-2">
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
                </li>
              ))}
            </ul>
          )}

          <form onSubmit={addMonitor} className="card space-y-5 p-5">
            <div className="card-head">
              <h2>Add a monitor</h2>
              <span className="sub">notify by default</span>
            </div>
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
                Adding sets today’s latest video as the baseline — no surprise
                backlog jobs.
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
                    className="mt-0.5 h-4 w-4 shrink-0 accent-[#0bb673]"
                    checked={mode === 'notify'}
                    onChange={() => setMode('notify')}
                  />
                  <span>
                    <span className="font-medium">Notify</span>
                    <span className="mt-0.5 block text-sm font-normal text-ink-muted">
                      Just tells you — the video lands in Fresh uploads (and on
                      Telegram, if configured). A job starts only when you
                      click “Clip this”.
                    </span>
                  </span>
                </label>
                <label htmlFor="mode_auto" className="flex cursor-pointer items-start gap-2.5">
                  <input
                    id="mode_auto"
                    type="radio"
                    name="monitor_mode"
                    className="mt-0.5 h-4 w-4 shrink-0 accent-[#0bb673]"
                    checked={mode === 'auto'}
                    onChange={() => setMode('auto')}
                  />
                  <span>
                    <span className="font-medium">Auto</span>
                    <span className="mt-0.5 block text-sm font-normal text-ink-muted">
                      Starts jobs by itself for each new video. Your explicit
                      choice, never a surprise — publishing still needs your
                      approval.
                    </span>
                  </span>
                </label>
              </div>
            </fieldset>
            <button type="submit" className="btn-primary w-full" disabled={adding || !channelInput.trim()}>
              {adding ? 'Adding…' : 'Add monitor'}
            </button>
          </form>
        </div>

        <aside className="card p-5">
          <div className="card-head">
            <h2>Fresh uploads</h2>
            <span className="sub">your click starts it</span>
          </div>
          {freshUploads.length === 0 ? (
            <p className="mt-3 text-sm leading-relaxed text-ink-muted">
              Nothing waiting. When a Notify monitor spots a new upload it
              lands here — no job exists until you click “Clip this”.
            </p>
          ) : (
            <ul className="mt-3 space-y-2.5">
              {freshUploads.map(({ monitor: m, video: v }) => (
                <li
                  key={`${m.id}:${v.video_id}`}
                  className="rounded-[13px] border border-ink/10 bg-[var(--panel2)] p-3"
                >
                  <p className="line-clamp-2 text-sm font-medium" title={v.title ?? v.url}>
                    {v.title ?? v.url}
                  </p>
                  <p className="num mt-1 text-[11px] text-ink-muted">
                    {m.channel_name} · {fmtTime(v.detected_at)}
                  </p>
                  <div className="mt-2.5 flex gap-2">
                    <button
                      type="button"
                      className="btn-primary flex-1"
                      disabled={busyKey === `clip:${m.id}:${v.video_id}`}
                      onClick={() =>
                        void clipAndOpen(`clip:${m.id}:${v.video_id}`, () =>
                          clipPending(m.id, v.video_id),
                        )
                      }
                    >
                      {busyKey === `clip:${m.id}:${v.video_id}` ? 'Starting…' : 'Clip this'}
                    </button>
                    <button
                      type="button"
                      className="btn-secondary"
                      title="Hide on this device (the backend keeps it pending)"
                      onClick={() => dismiss(m.id, v.video_id)}
                    >
                      Dismiss
                    </button>
                  </div>
                </li>
              ))}
            </ul>
          )}
          {dismissed.size > 0 && (
            <p className="num mt-3 text-[11px] text-ink-muted">
              {dismissed.size} dismissed on this device — the backend has no
              dismiss yet, so they stay pending there.{' '}
              <button
                type="button"
                className="font-semibold underline"
                onClick={undismissAll}
              >
                Show again
              </button>
            </p>
          )}
          <p className="safe-note mt-4">
            <b>Automation behind your switch.</b> Notify tells you; Auto only
            if you deliberately choose it per channel. Publishing always needs
            your approval.
          </p>
        </aside>
      </div>
    </section>
  )
}

/** Named split views (prototype Monitors / Live Mode are separate
 * pages). App.tsx routes both tabs to the default export with the
 * focusLive prop, so no App change is needed. */
export function MonitorsPage({ onOpen }: { onOpen: (job: Job) => void }) {
  return <Monitors onOpen={onOpen} />
}

export function LiveModePage({ onOpen }: { onOpen: (job: Job) => void }) {
  return <Monitors onOpen={onOpen} focusLive />
}
