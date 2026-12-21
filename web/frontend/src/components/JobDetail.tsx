import { memo, useCallback, useEffect, useRef, useState } from 'react'
import { apiUrl, bulkSetClipApproval, clipFileUrl, deleteJob, generateText, getJob, publishClip, refreshStats, selectCandidates, setClipApproval, trimClip, updateClipText } from '../api'
import type { AgentVerdict, ApprovalStatus, Candidate, CandidateTags, Clip, Job, JobOptions, PublishPlatform } from '../api'
import { ClientBadge, OriginBadge, StatusBadge } from './JobsList'
import { ProgressBar, Stepper, formatElapsed } from './Progress'
import Waveform from './Waveform'
import { celebrateJob } from './Celebration'

const CATEGORY_LABELS: Record<string, string> = {
  comedy: 'Comedy',
  emotional: 'Emotional',
  shocking: 'Shocking',
  insightful: 'Insightful',
  general: 'General',
}

/** Restyle: colour-coded score pill classes (presentation only — the
 * score value itself is untouched). Works on the 0..100 scale. */
function scorePillClass(score100: number): string {
  if (score100 >= 70) return 'score-pill score-high'
  if (score100 >= 45) return 'score-pill score-mid'
  return 'score-pill score-low'
}

/** Series 5: the scene-tag chip (category + fit score) shown on
 * candidate cards and on finished clips. */
function TagChip({ tags }: { tags: CandidateTags }) {
  return (
    <span className="rounded-full bg-amber-100 px-2 py-0.5 font-mono text-[11px] font-medium text-amber-900">
      {CATEGORY_LABELS[tags.category] ?? tags.category} · {tags.score}
    </span>
  )
}

/** Series 7: reviewer-agent verdict badge. Confidence is approval
 * confidence; the gate decides pre-tick / flag / reject. */
function AgentBadge({ agent }: { agent: AgentVerdict }) {
  const pct = Math.round(agent.confidence * 100)
  if (agent.gate === 'approve') {
    return (
      <span className="rounded-full bg-emerald-100 px-2 py-0.5 font-mono text-[11px] font-semibold text-emerald-900"
        title="Reviewer agent is confident this is worth rendering — pre-ticked, untick if you disagree">
        Agent approve · {pct}%
      </span>
    )
  }
  if (agent.gate === 'reject') {
    return (
      <span className="rounded-full bg-red-100 px-2 py-0.5 font-mono text-[11px] font-semibold text-red-900"
        title="Reviewer agent is confident this is not worth rendering — tick it anyway if you disagree">
        Agent reject · {pct}%
      </span>
    )
  }
  return (
    <span className="rounded-full bg-amber-100 px-2 py-0.5 font-mono text-[11px] font-semibold text-amber-900"
      title="The agent is unsure about this one — it needs your eye">
      Needs your eye · {pct}%
    </span>
  )
}

/** Framing badge label from the renderer's tracking_mode string. */
function trackingLabel(mode: string): string {
  if (mode.includes('Split Screen')) return 'Split-screen'
  if (mode.includes('Face Tracked')) return 'Face tracked'
  if (mode.includes('Blurred')) return 'Blurred background'
  return 'Previously rendered'
}

/** Series 8: small badges for the interactive options a job was
 * created with (punch-in zooms / keyword emphasis / emoji accents).
 * Renders nothing when the job used none — including pre-Series-8
 * jobs whose stored options lack the keys. */
function InteractiveBadges({ options }: { options: JobOptions }) {
  const badges: string[] = []
  if (options.punch_in) badges.push('Punch-in zooms')
  if (options.caption_emphasis) badges.push('Keyword emphasis')
  if (options.caption_emphasis && options.caption_emoji) badges.push('Emoji accents')
  if (options.sfx) badges.push('Sound effects')
  if (options.hook_overlay) badges.push('Hook overlay')
  if (options.progress_bar) badges.push('Progress bar')
  if (options.cta_card) badges.push('CTA card')
  if (options.thumbnail_style === 'bold') badges.push('Bold thumbnail')
  if (options.broll) badges.push('B-roll overlays')
  if (options.layout === 'split') badges.push('Split-screen')
  if (badges.length === 0) return null
  return (
    <p className="mt-2 flex flex-wrap items-center gap-1.5">
      {badges.map((label) => (
        <span
          key={label}
          className="inline-flex items-center gap-1.5 rounded-full bg-brand-100 px-2.5 py-1 font-mono text-[11px] font-medium text-brand-800"
        >
          <span className="h-1.5 w-1.5 rounded-full bg-brand-700" aria-hidden />
          {label}
        </span>
      ))}
    </p>
  )
}

const RUBRIC_AXES: { key: 'hook' | 'standalone' | 'payoff' | 'replay'; label: string; hint: string }[] = [
  { key: 'hook', label: 'Hook', hint: 'Pull of the first 3 seconds' },
  { key: 'standalone', label: 'Standalone', hint: 'Makes sense without the full video' },
  { key: 'payoff', label: 'Payoff', hint: 'Satisfying peak or ending inside the clip' },
  { key: 'replay', label: 'Replay', hint: 'Would rewatch or share' },
]

/** Series 6: the LLM rubric as four mini labelled bars (candidates
 * only — finished clips keep just their category tag). Axes the model
 * didn't grade are skipped; no rubric at all renders nothing. */
function RubricBars({ tags }: { tags: CandidateTags }) {
  const rubric = tags.rubric
  if (!rubric) return null
  const axes = RUBRIC_AXES.filter((a) => rubric[a.key] != null)
  if (axes.length === 0) return null
  return (
    <span className="mt-2.5 block max-w-sm space-y-1">
      {axes.map(({ key, label, hint }) => {
        const value = rubric[key] as number
        return (
          <span key={key} className="flex items-center gap-2" title={hint}>
            <span className="w-[4.7rem] shrink-0 font-mono text-[10px] uppercase tracking-wide text-ink-muted">
              {label}
            </span>
            <span className="h-1.5 flex-1 overflow-hidden rounded-full bg-ink/10">
              <span
                className="block h-full rounded-full bg-[linear-gradient(90deg,#34d399,#047857)]"
                style={{ width: `${Math.max(0, Math.min(100, value))}%` }}
              />
            </span>
            <span className="w-6 shrink-0 text-right font-mono text-[11px] text-ink-muted">
              {Math.round(value)}
            </span>
          </span>
        )
      })}
    </span>
  )
}

/** P1 (backend in flight): candidates/clips may gain sub_scores and
 * keyframe thumbnail URLs. Typed locally as an intersection so the UI
 * builds and renders with or without them — api.ts is untouched.
 * Values may arrive 0-1 or 0-100; normalise for display. */
export interface SubScores {
  hook?: number | null
  emotion?: number | null
  clarity?: number | null
  shareability?: number | null
}
type WithP1 = { sub_scores?: SubScores | null; keyframes?: string[] | null }

const SUB_SCORE_AXES: { key: keyof SubScores; label: string; hint: string }[] = [
  { key: 'hook', label: 'Hook', hint: 'Pull of the opening seconds' },
  { key: 'emotion', label: 'Emotion', hint: 'Emotional charge of the moment' },
  { key: 'clarity', label: 'Clarity', hint: 'How cleanly it lands standalone' },
  { key: 'shareability', label: 'Share', hint: 'Likelihood viewers pass it on' },
]

function SubScoreBars({ item }: { item: WithP1 }) {
  const scores = item.sub_scores
  if (!scores) return null
  const axes = SUB_SCORE_AXES.filter((a) => scores[a.key] != null)
  if (axes.length === 0) return null
  const unitScale = axes.every((a) => (scores[a.key] as number) <= 1)
  return (
    <span className="mt-2.5 block max-w-sm space-y-1" aria-label="Sub-scores">
      {axes.map(({ key, label, hint }) => {
        const raw = scores[key] as number
        const value = unitScale ? raw * 100 : raw
        return (
          <span key={key} className="flex items-center gap-2" title={hint}>
            <span className="w-[4.7rem] shrink-0 font-mono text-[10px] uppercase tracking-wide text-ink-muted">
              {label}
            </span>
            <span className="h-1.5 flex-1 overflow-hidden rounded-full bg-ink/10">
              <span
                className="block h-full rounded-full bg-[linear-gradient(90deg,#14d98c,#2fe39c)]"
                style={{ width: `${Math.max(0, Math.min(100, value))}%` }}
              />
            </span>
            <span className="w-6 shrink-0 text-right font-mono text-[11px] text-ink-muted">
              {Math.round(value)}
            </span>
          </span>
        )
      })}
    </span>
  )
}

/** P1 keyframe thumbnails (lazy): a small filmstrip so the moment can
 * be judged without loading the video. Frames already on the record
 * render at once; otherwise they are fetched once, only when the
 * strip nears the viewport, from the P1 keyframes endpoint (soft-fail
 * to nothing on older backends). Path-only URLs go through apiUrl(). */
const keyframeCache = new Map<string, Promise<string[]>>()

function fetchKeyframes(path: string): Promise<string[]> {
  let cached = keyframeCache.get(path)
  if (!cached) {
    cached = fetch(apiUrl(path), { credentials: 'include' })
      .then((r) => (r.ok ? r.json() : null))
      .then((d) =>
        Array.isArray(d?.keyframes) ? (d.keyframes as string[]).filter(Boolean) : [],
      )
      .catch(() => [])
    keyframeCache.set(path, cached)
  }
  return cached
}

function KeyframeStrip({ item, fetchPath }: { item: WithP1; fetchPath?: string }) {
  const [fetched, setFetched] = useState<string[]>([])
  const frames = item.keyframes?.filter(Boolean).length
    ? (item.keyframes.filter(Boolean) as string[])
    : fetched
  const ref = useRef<HTMLSpanElement>(null)
  const wanted = frames.length === 0 && !!fetchPath

  useEffect(() => {
    if (!wanted || !fetchPath) return
    const el = ref.current
    if (!el || typeof IntersectionObserver === 'undefined') return
    let live = true
    const io = new IntersectionObserver(
      (entries) => {
        if (entries.some((e) => e.isIntersecting)) {
          io.disconnect()
          void fetchKeyframes(fetchPath).then((f) => {
            if (live && f.length > 0) setFetched(f)
          })
        }
      },
      { rootMargin: '240px' },
    )
    io.observe(el)
    return () => {
      live = false
      io.disconnect()
    }
  }, [wanted, fetchPath])

  if (frames.length === 0) {
    // Placeholder anchor so the lazy fetch can trigger; invisible.
    return wanted ? <span ref={ref} className="block h-px" aria-hidden /> : null
  }
  return (
    <span className="mt-2.5 flex gap-1.5 overflow-x-auto pb-1" aria-label="Keyframes">
      {frames.slice(0, 6).map((src, i) => (
        <img
          key={`${src}-${i}`}
          src={src.startsWith('http') ? src : apiUrl(src)}
          alt=""
          loading="lazy"
          decoding="async"
          className="aspect-[9/16] w-12 shrink-0 rounded-md object-cover ring-1 ring-ink/10"
        />
      ))}
    </span>
  )
}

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
  onApproval,
}: {
  clip: Clip
  pendingKey: string | null
  onPublish: (clipId: string, platform: PublishPlatform) => void
  onApproval: (clipId: string, decision: ApprovalStatus) => void
}) {
  const approval = clip.approval?.status ?? 'pending'
  return (
    <div className="mt-3 border-t border-ink/10 pt-3">
      {/* Factory P0: mandatory human approval. The backend enforces
          it too — these buttons are the human's decision, and publish
          stays disabled until the clip is approved. */}
      <div className="mb-2 flex flex-wrap items-center gap-2">
        <span
          className={
            approval === 'approved'
              ? 'rounded-full bg-brand-700 px-2.5 py-1 text-[11px] font-semibold text-white'
              : approval === 'rejected'
                ? 'rounded-full bg-red-700 px-2.5 py-1 text-[11px] font-semibold text-white'
                : 'rounded-full bg-amber-100 px-2.5 py-1 text-[11px] font-semibold text-amber-800'
          }
        >
          {approval === 'approved'
            ? 'Approved ✓'
            : approval === 'rejected'
              ? 'Rejected'
              : 'Awaiting your approval'}
        </span>
        {approval !== 'approved' && (
          <button
            type="button"
            onClick={() => onApproval(clip.clip_id, 'approved')}
            className="inline-flex min-h-[36px] items-center rounded-lg bg-brand-700 px-3 text-xs font-medium text-white transition hover:bg-brand-800"
          >
            Approve
          </button>
        )}
        {approval !== 'rejected' && (
          <button
            type="button"
            onClick={() => onApproval(clip.clip_id, 'rejected')}
            className="inline-flex min-h-[36px] items-center rounded-lg border border-red-300 bg-white px-3 text-xs font-medium text-red-700 transition hover:bg-red-50"
          >
            Reject
          </button>
        )}
        {approval !== 'pending' && (
          <button
            type="button"
            onClick={() => onApproval(clip.clip_id, 'pending')}
            className="inline-flex min-h-[36px] items-center rounded-lg border border-ink/15 bg-white px-3 text-xs font-medium text-ink transition hover:border-brand-700 hover:text-brand-700"
          >
            Reset
          </button>
        )}
      </div>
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
          const blocked = approval !== 'approved'
          return (
            <button
              key={key}
              type="button"
              disabled={busy || blocked}
              title={blocked ? 'Approve this clip first — publishing needs your explicit approval' : undefined}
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

/** AI publish text for a clip: generated title/description/hashtags with
 * an inline editor. The publish flow prefers this text when present. */
function AiTextSection({
  clip,
  saving,
  onSave,
}: {
  clip: Clip
  saving: boolean
  onSave: (
    clipId: string,
    text: { title: string; description: string; hashtags: string[] },
  ) => void
}) {
  const ai = clip.ai_text
  const [editing, setEditing] = useState(false)
  const [title, setTitle] = useState('')
  const [description, setDescription] = useState('')
  const [tags, setTags] = useState('')

  function startEdit() {
    setTitle(ai.title ?? clip.title)
    setDescription(ai.description ?? '')
    setTags((ai.hashtags ?? []).join(' '))
    setEditing(true)
  }

  function save() {
    onSave(clip.clip_id, {
      title: title.trim(),
      description: description.trim(),
      hashtags: tags.split(/[\s,]+/).map((t) => t.replace(/^#/, '')).filter(Boolean),
    })
    setEditing(false)
  }

  if (editing) {
    return (
      <div className="mt-3 border-t border-ink/10 pt-3">
        <p className="eyebrow">Publish text</p>
        <label className="mt-2 block text-xs font-medium text-ink-muted" htmlFor={`ai-title-${clip.clip_id}`}>
          Title
        </label>
        <input
          id={`ai-title-${clip.clip_id}`}
          className="field mt-1"
          value={title}
          maxLength={200}
          onChange={(e) => setTitle(e.target.value)}
        />
        <label className="mt-2 block text-xs font-medium text-ink-muted" htmlFor={`ai-desc-${clip.clip_id}`}>
          Description
        </label>
        <textarea
          id={`ai-desc-${clip.clip_id}`}
          className="field mt-1"
          rows={3}
          value={description}
          onChange={(e) => setDescription(e.target.value)}
        />
        <label className="mt-2 block text-xs font-medium text-ink-muted" htmlFor={`ai-tags-${clip.clip_id}`}>
          Hashtags (space separated)
        </label>
        <input
          id={`ai-tags-${clip.clip_id}`}
          className="field mt-1"
          value={tags}
          onChange={(e) => setTags(e.target.value)}
        />
        <div className="mt-3 flex gap-2">
          <button type="button" className="btn-primary flex-1" disabled={saving || !title.trim()} onClick={save}>
            {saving ? 'Saving…' : 'Save text'}
          </button>
          <button type="button" className="btn-secondary" onClick={() => setEditing(false)}>
            Cancel
          </button>
        </div>
      </div>
    )
  }

  return (
    <div className="mt-3 border-t border-ink/10 pt-3">
      <div className="flex items-center justify-between gap-2">
        <p className="eyebrow">Publish text</p>
        <button
          type="button"
          className="text-xs font-medium text-brand-700 hover:underline"
          onClick={startEdit}
        >
          {ai.status === 'ready' || ai.status === 'edited' ? 'Edit' : 'Write manually'}
        </button>
      </div>
      {ai.status === 'generating' && (
        <p className="mt-2 flex items-center gap-2 text-sm text-ink-muted">
          <span className="h-3 w-3 animate-spin rounded-full border-2 border-brand-700 border-t-transparent" aria-hidden />
          Generating…
        </p>
      )}
      {ai.status === 'not_configured' && (
        <p className="mt-2 rounded-md bg-amber-50 px-2.5 py-1.5 text-[11px] leading-snug text-amber-800">
          <span className="font-semibold">AI setup needed:</span>{' '}
          {ai.message ?? 'The language model is not configured.'}
        </p>
      )}
      {ai.status === 'failed' && (
        <p className="mt-2 break-words rounded-md bg-red-50 px-2.5 py-1.5 text-[11px] leading-snug text-red-800">
          <span className="font-semibold">Generation failed:</span> {ai.error}
        </p>
      )}
      {(ai.status === 'ready' || ai.status === 'edited') && ai.title && (
        <div className="mt-2">
          <p className="font-medium leading-snug">{ai.title}</p>
          {ai.description && (
            <p className="mt-1 whitespace-pre-line text-sm text-ink-muted">{ai.description}</p>
          )}
          {ai.hashtags.length > 0 && (
            <p className="mt-2 flex flex-wrap gap-1.5">
              {ai.hashtags.map((t) => (
                <span key={t} className="rounded-full bg-ink/5 px-2 py-0.5 font-mono text-[11px] text-ink-muted">
                  #{t}
                </span>
              ))}
            </p>
          )}
          {ai.status === 'edited' && (
            <p className="mt-1.5 font-mono text-[11px] text-ink-faint">Edited by you</p>
          )}
        </div>
      )}
      {ai.status === 'not_generated' && (
        <p className="mt-2 text-sm text-ink-muted">
          Not generated yet — use the button above the clips, or write it manually.
        </p>
      )}
    </div>
  )
}

/** Trim editor-lite: shift the clip's start/end by ± seconds and
 * re-render only this clip (background; the card polls for the result). */
function TrimControls({
  clip,
  pending,
  onTrim,
}: {
  clip: Clip
  pending: boolean
  onTrim: (clipId: string, startDelta: number, endDelta: number) => void
}) {
  const [open, setOpen] = useState(false)
  const [startDelta, setStartDelta] = useState(0)
  const [endDelta, setEndDelta] = useState(0)
  if (clip.start == null || clip.end == null) return null
  const rendering = clip.trim.status === 'rendering' || pending

  return (
    <div className="mt-3 border-t border-ink/10 pt-3">
      <div className="flex items-center justify-between gap-2">
        <p className="eyebrow">Trim</p>
        <button
          type="button"
          className="text-xs font-medium text-brand-700 hover:underline"
          onClick={() => setOpen((v) => !v)}
        >
          {open ? 'Close' : 'Adjust'}
        </button>
      </div>
      <p className="mt-1.5 font-mono text-[11px] text-ink-muted">
        Source range: {clip.start.toFixed(1)}s – {clip.end.toFixed(1)}s
      </p>
      {clip.trim.status === 'failed' && clip.trim.error && (
        <p className="mt-2 break-words rounded-md bg-red-50 px-2.5 py-1.5 text-[11px] leading-snug text-red-800">
          <span className="font-semibold">Re-render failed:</span> {clip.trim.error}
        </p>
      )}
      {open && (
        <div className="mt-2">
          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="block text-xs font-medium text-ink-muted" htmlFor={`trim-start-${clip.clip_id}`}>
                Start Δ (s)
              </label>
              <input
                id={`trim-start-${clip.clip_id}`}
                type="number"
                step={0.5}
                className="field mt-1"
                value={startDelta}
                onChange={(e) => setStartDelta(Number(e.target.value))}
              />
            </div>
            <div>
              <label className="block text-xs font-medium text-ink-muted" htmlFor={`trim-end-${clip.clip_id}`}>
                End Δ (s)
              </label>
              <input
                id={`trim-end-${clip.clip_id}`}
                type="number"
                step={0.5}
                className="field mt-1"
                value={endDelta}
                onChange={(e) => setEndDelta(Number(e.target.value))}
              />
            </div>
          </div>
          <button
            type="button"
            className="btn-secondary mt-3 w-full"
            disabled={rendering || (startDelta === 0 && endDelta === 0)}
            onClick={() => onTrim(clip.clip_id, startDelta, endDelta)}
          >
            {rendering ? 'Re-rendering…' : 'Re-render clip'}
          </button>
          <p className="mt-1.5 text-[11px] leading-snug text-ink-muted">
            Positive Δ moves the edge later, negative earlier. Only this clip is re-rendered.
          </p>
        </div>
      )}
      {!open && rendering && (
        <p className="mt-2 flex items-center gap-2 text-sm text-ink-muted">
          <span className="h-3 w-3 animate-spin rounded-full border-2 border-brand-700 border-t-transparent" aria-hidden />
          Re-rendering…
        </p>
      )}
    </div>
  )
}

/** Series 5 review panel: the job paused after scoring. One card per
 * candidate — excerpt, range, scores, scene tag, signal badges — with a
 * checkbox. Nothing renders until "Render selected" is clicked; the
 * human is the judge, not the labour. */
function CandidatesPanel({
  job,
  busy,
  onSelect,
}: {
  job: Job
  busy: boolean
  onSelect: (ids: string[]) => void
}) {
  const candidates = job.candidates
  const wanted = job.options.num_clips
  // Series 7: high-confidence agent approves come pre-ticked (Assist
  // and Auto alike). Nothing renders until Render is clicked.
  const [picked, setPicked] = useState<Set<string>>(
    () => new Set(candidates.filter((c) => c.agent?.pre_selected).map((c) => c.candidate_id)),
  )
  const [sortMode, setSortMode] = useState<'score' | 'agent'>('score')
  const [agentFilter, setAgentFilter] = useState<'all' | 'approve' | 'needs_your_eye' | 'reject'>('all')
  const agentApproved = candidates.filter((c) => c.agent?.gate === 'approve')
  const agentUnsure = candidates.filter((c) => c.agent?.needs_your_eye)
  const hasVerdicts = candidates.some((c) => c.agent)
  const gateOrder = (c: Candidate) =>
    c.agent?.gate === 'approve' ? 0 : c.agent?.gate === 'needs_your_eye' ? 1 : c.agent?.gate === 'reject' ? 2 : 3
  const visible = candidates
    .filter((c) => agentFilter === 'all' || c.agent?.gate === agentFilter)
    .slice()
    .sort((a, b) => sortMode === 'agent'
      ? gateOrder(a) - gateOrder(b)
        || (a.agent?.suggested_rank ?? 999) - (b.agent?.suggested_rank ?? 999)
        || (b.agent?.confidence ?? 0) - (a.agent?.confidence ?? 0)
      : b.final_score - a.final_score)

  function toggle(id: string) {
    setPicked((prev) => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }

  useEffect(() => {
    function shortcut(event: KeyboardEvent) {
      if (busy || event.repeat || event.ctrlKey || event.metaKey || event.altKey ||
          (event.target instanceof Element && event.target.closest('input, textarea, select, button, [contenteditable], video'))) return
      const index = Number(event.key) - 1
      if (visible[index]) toggle(visible[index].candidate_id)
      else if (event.key.toLowerCase() === 't') setPicked(new Set(candidates.slice(0, wanted).map(c => c.candidate_id)))
      else if (event.key === 'Escape') setPicked(new Set())
      else return
      event.preventDefault()
    }
    window.addEventListener('keydown', shortcut)
    return () => window.removeEventListener('keydown', shortcut)
  }, [busy, candidates, visible, wanted])

  function selectTopN() {
    // Candidates arrive sorted by final score, best first.
    setPicked(new Set(candidates.slice(0, wanted).map((c) => c.candidate_id)))
  }

  function selectAgentApproved() {
    setPicked(new Set(agentApproved.map((c) => c.candidate_id)))
  }

  return (
    <div className="card mt-6 p-5">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <p className="eyebrow">Pick your clips</p>
        <p className="font-mono text-xs text-ink-muted">
          {candidates.length} candidates · focus: {job.options.focus}
        </p>
      </div>
      <p className="mt-2 text-sm text-ink-muted">
        Scoring is done. These are the strongest moments found, ranked for
        your focus — tick the ones worth rendering ({wanted} requested).
        Use 1–9 to toggle picks, T for top picks, or Escape to clear. Rendering requires confirmation.
      </p>
      {job.ai_status === 'not_configured' && (
        <p className="mt-3 rounded-md bg-amber-50 px-3 py-2 text-xs leading-snug text-amber-800">
          <span className="font-semibold">Scene tags unavailable:</span> no
          GEMINI_API_KEY is set on the backend, so candidates are ranked by
          hook score and signals only.
        </p>
      )}
      {job.ai_status === 'failed' && (
        <p className="mt-3 rounded-md bg-amber-50 px-3 py-2 text-xs leading-snug text-amber-800">
          <span className="font-semibold">Scene tagging failed:</span>{' '}
          candidates are ranked by hook score and signals only.
        </p>
      )}
      {job.agent_status === 'ok' && hasVerdicts && (
        <p className="mt-3 rounded-md bg-emerald-50 px-3 py-2 text-xs leading-snug text-emerald-900">
          <span className="font-semibold">Reviewer agent ({job.options.review_agent ?? 'assist'}):</span>{' '}
          {agentApproved.length} approved (pre-ticked), {agentUnsure.length} need your eye.
          Change anything — nothing renders until you click Render selected, and publishing always stays your click.
        </p>
      )}
      {job.agent_status === 'not_configured' && (
        <p className="mt-3 rounded-md bg-amber-50 px-3 py-2 text-xs leading-snug text-amber-800">
          <span className="font-semibold">Reviewer agent unavailable:</span> no
          GEMINI_API_KEY is set on the backend, so there are no agent verdicts — pick as usual.
        </p>
      )}
      {job.agent_status === 'error' && (
        <p className="mt-3 rounded-md bg-amber-50 px-3 py-2 text-xs leading-snug text-amber-800">
          <span className="font-semibold">Reviewer agent failed:</span> no verdicts
          this time — pick as usual, the job is unaffected.
        </p>
      )}
      {hasVerdicts && (
        <div className="mt-3 flex flex-wrap items-center gap-2 text-sm">
          <label className="flex items-center gap-1.5">
            Sort
            <select className="field w-auto py-1" value={sortMode}
              onChange={(e) => setSortMode(e.target.value as typeof sortMode)}>
              <option value="score">Final score</option>
              <option value="agent">Agent recommendation</option>
            </select>
          </label>
          <label className="flex items-center gap-1.5">
            Show
            <select className="field w-auto py-1" value={agentFilter}
              onChange={(e) => setAgentFilter(e.target.value as typeof agentFilter)}>
              <option value="all">All candidates</option>
              <option value="approve">Agent approved</option>
              <option value="needs_your_eye">Needs your eye</option>
              <option value="reject">Agent rejected</option>
            </select>
          </label>
          <span className="font-mono text-xs text-ink-muted">{visible.length} shown</span>
        </div>
      )}
      <ul className="mt-4 space-y-3">
        {visible.map((cand) => {
          const checked = picked.has(cand.candidate_id)
          return (
            <li key={cand.candidate_id}>
              <label
                className={`flex cursor-pointer gap-3 rounded-xl border p-4 shadow-[0_1px_2px_rgba(28,42,33,0.04)] transition-[border-color,background-color,box-shadow,transform] duration-200 ease-out ${
                  checked
                    ? 'border-brand-700 bg-[linear-gradient(160deg,#ecfdf5,#ffffff)] shadow-lift'
                    : 'border-ink/10 bg-white hover:-translate-y-px hover:border-ink/25 hover:shadow-lift'
                }`}
              >
                <input
                  type="checkbox"
                  className="mt-1 h-4 w-4 shrink-0 accent-brand-700"
                  checked={checked}
                  onChange={() => toggle(cand.candidate_id)}
                />
                <span className="min-w-0 flex-1">
                  <span className="flex flex-wrap items-start gap-2">
                    <span className="min-w-0 flex-1 font-medium leading-snug">
                      {cand.hook_title}
                    </span>
                    <span
                      className={scorePillClass(cand.final_score)}
                      title="Final score — the hook score re-weighted for your focus, tags and signals"
                    >
                      {cand.final_score.toFixed(0)}
                    </span>
                  </span>
                  <span className="mt-0.5 block font-mono text-xs text-ink-muted">
                    {cand.start.toFixed(1)}s – {cand.end.toFixed(1)}s ·{' '}
                    {cand.duration.toFixed(0)}s · hook score{' '}
                    {cand.base_score.toFixed(0)}
                  </span>
                  {cand.excerpt && (
                    <span className="mt-1.5 line-clamp-3 block text-sm leading-snug text-ink-muted">
                      “{cand.excerpt}”
                    </span>
                  )}
                  {(cand.agent ||
                    cand.tags ||
                    cand.signals.reaction ||
                    cand.signals.replay_heat != null ||
                    (cand.signals.expression != null &&
                      cand.signals.expression >= 60)) && (
                    <span className="mt-2 flex flex-wrap items-center gap-1.5">
                      {cand.agent && <AgentBadge agent={cand.agent} />}
                      {cand.tags && <TagChip tags={cand.tags} />}
                      {cand.signals.reaction && (
                        <span
                          className="rounded-full bg-violet-100 px-2 py-0.5 font-mono text-[11px] font-medium text-violet-900"
                          title="A loudness spike after a brief pause, late in the clip — a heuristic signal, not laughter detection"
                        >
                          Reaction spike
                        </span>
                      )}
                      {cand.signals.replay_heat != null && (
                        <span
                          className="rounded-full bg-sky-100 px-2 py-0.5 font-mono text-[11px] font-medium text-sky-900"
                          title="How strongly viewers replayed this part (YouTube most-replayed data)"
                        >
                          Replay heat {Math.round(cand.signals.replay_heat * 100)}%
                        </span>
                      )}
                      {cand.signals.expression != null &&
                        cand.signals.expression >= 60 && (
                          <span
                            className="rounded-full bg-rose-100 px-2 py-0.5 font-mono text-[11px] font-medium text-rose-900"
                            title="Face-expression energy from landmark geometry (mouth/brow movement) — a heuristic signal, not emotion recognition"
                          >
                            Expressive · {Math.round(cand.signals.expression)}
                          </span>
                        )}
                    </span>
                  )}
                  {cand.agent?.reason && (
                    <span className="mt-1 block text-xs text-ink-muted">
                      <span className="font-semibold">Agent:</span> {cand.agent.reason}
                      {cand.agent.suggested_rank != null && (
                        <span className="font-mono"> · suggested #{cand.agent.suggested_rank}</span>
                      )}
                    </span>
                  )}
                  {cand.tags?.reason && (
                    <span className="mt-1 block text-xs italic text-ink-muted">
                      {cand.tags.reason}
                    </span>
                  )}
                  {cand.tags && <RubricBars tags={cand.tags} />}
                  <SubScoreBars item={cand as Candidate & WithP1} />
                  <KeyframeStrip
                    item={cand as Candidate & WithP1}
                    fetchPath={`/api/jobs/${job.id}/candidates/${cand.candidate_id}/keyframes`}
                  />
                </span>
              </label>
            </li>
          )
        })}
      </ul>
      <div className="sticky bottom-4 mt-4 flex flex-wrap items-center gap-2 rounded-xl border border-ink/10 bg-white/95 p-3 shadow-lift backdrop-blur">
        <button type="button" className="btn-secondary" onClick={selectTopN}>
          Select top {Math.min(wanted, candidates.length)}
        </button>
        {hasVerdicts && (
          <button type="button" className="btn-secondary" disabled={agentApproved.length === 0}
            onClick={selectAgentApproved}>
            Select agent-approved ({agentApproved.length})
          </button>
        )}
        <button
          type="button"
          className="btn-secondary"
          disabled={picked.size === 0}
          onClick={() => setPicked(new Set())}
        >
          Clear
        </button>
        <span className="flex-1" />
        <button
          type="button"
          className="btn-primary"
          disabled={picked.size === 0 || busy}
          onClick={() =>
            onSelect(
              candidates
                .filter((c) => picked.has(c.candidate_id))
                .map((c) => c.candidate_id),
            )
          }
        >
          {busy ? 'Starting…' : `Render selected (${picked.size})`}
        </button>
      </div>
    </div>
  )
}

/** Extras pack — THEATER MODE. A full-screen lightbox over the clip
 * grid: the 9:16 player large on a blurred dark backdrop, and a side
 * panel that reuses the card's OWN sections (AiTextSection,
 * PublishControls, TrimControls) with the card's OWN handlers and
 * pending state — no business logic is duplicated; the clip object is
 * the same polled record the card renders. Closes on backdrop click,
 * the ✕ button, or Escape; focus lands on ✕ on open and returns to
 * the invoking element on close. */
function TheaterOverlay({
  job,
  clip,
  publishPending,
  textBusy,
  trimPending,
  onPublish,
  onApproval,
  onSaveText,
  onTrim,
  onClose,
}: {
  job: Job
  clip: Clip
  publishPending: string | null
  textBusy: boolean
  trimPending: string | null
  onPublish: (clipId: string, platform: PublishPlatform) => void
  onApproval: (clipId: string, decision: ApprovalStatus) => void
  onSaveText: (
    clipId: string,
    text: { title: string; description: string; hashtags: string[] },
  ) => void
  onTrim: (clipId: string, startDelta: number, endDelta: number) => void
  onClose: () => void
}) {
  const closeRef = useRef<HTMLButtonElement>(null)

  useEffect(() => {
    const previouslyFocused = document.activeElement as HTMLElement | null
    closeRef.current?.focus()
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose()
    }
    document.addEventListener('keydown', onKey)
    const prevOverflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    return () => {
      document.removeEventListener('keydown', onKey)
      document.body.style.overflow = prevOverflow
      previouslyFocused?.focus?.()
    }
  }, [onClose])

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-ink/85 p-3 backdrop-blur-md sm:p-6"
      role="dialog"
      aria-modal="true"
      aria-label={`Theater mode: ${clip.title}`}
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose()
      }}
    >
      <div className="flex max-h-full w-full max-w-5xl flex-col gap-4 overflow-y-auto lg:flex-row lg:overflow-visible">
        {/* Player stage */}
        <div className="stage relative mx-auto flex w-full max-w-[440px] shrink-0 items-center overflow-hidden lg:mx-0">
          <video
            className="aspect-[9/16] max-h-[86vh] w-full object-cover"
            src={clipFileUrl(job.id, clip.clip_id)}
            poster={clip.thumbnail_url ? apiUrl(clip.thumbnail_url) : undefined}
            controls
            autoPlay
            playsInline
          />
          <span className={`${scorePillClass(clip.score * 100)} absolute right-3 top-3 z-10`}>
            {Math.round(clip.score * 100)}
          </span>
        </div>

        {/* Action panel — same sections, same handlers as the card */}
        <div className="card max-h-[86vh] w-full overflow-y-auto p-5 lg:w-[380px] lg:shrink-0">
          <div className="flex items-start gap-2">
            <h2 className="min-w-0 flex-1 text-lg font-semibold leading-snug">{clip.title}</h2>
            <button
              ref={closeRef}
              type="button"
              aria-label="Close theater mode"
              className="flex h-11 w-11 shrink-0 items-center justify-center rounded-xl border border-ink/15 bg-white text-ink transition-[border-color,color,box-shadow,transform] duration-200 hover:-translate-y-px hover:border-brand-700 hover:text-brand-700 hover:shadow-lift active:translate-y-px"
              onClick={onClose}
            >
              <svg viewBox="0 0 12 12" className="h-4 w-4" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden>
                <path d="M2 2l8 8M10 2l-8 8" strokeLinecap="round" />
              </svg>
            </button>
          </div>
          <p className="num mt-1 text-xs text-ink-muted">
            {clip.duration.toFixed(0)}s
            {clip.size_mb != null ? ` · ${clip.size_mb.toFixed(1)} MB` : ''}
          </p>
          {clip.stats && (
            <p className="num mt-1 text-xs text-ink-muted">
              {clip.stats.views.toLocaleString()} views
              {clip.stats.likes != null ? ` · ${clip.stats.likes.toLocaleString()} likes` : ''}
              {clip.stats.comments != null
                ? ` · ${clip.stats.comments.toLocaleString()} comments`
                : ''}
            </p>
          )}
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
                {trackingLabel(clip.tracking_mode)}
              </span>
            </p>
          )}
          <InteractiveBadges options={job.options} />
          {clip.tags && (
            <p className="mt-2 flex flex-wrap items-center gap-1.5">
              <TagChip tags={clip.tags} />
              {clip.tags.reason && (
                <span className="text-xs italic text-ink-muted">{clip.tags.reason}</span>
              )}
            </p>
          )}
          <Waveform src={clipFileUrl(job.id, clip.clip_id)} className="mt-3" />
          <a
            className="btn-primary mt-3 w-full"
            href={clipFileUrl(job.id, clip.clip_id)}
            download={clip.filename}
          >
            Download clip
          </a>
          {clip.thumbnail_url && (
            <a
              className="mt-2 block text-center text-xs font-medium text-brand-700 hover:underline"
              href={apiUrl(clip.thumbnail_url)}
              download
            >
              Download thumbnail
            </a>
          )}
          <AiTextSection clip={clip} saving={textBusy} onSave={onSaveText} />
          <PublishControls clip={clip} pendingKey={publishPending} onPublish={onPublish} onApproval={onApproval} />
          <TrimControls clip={clip} pending={trimPending === clip.clip_id} onTrim={onTrim} />
        </div>
      </div>
    </div>
  )
}

/** One finished-clip card in the Review Studio grid. Memoised so
 * polling/local state changes elsewhere don't re-render every card;
 * the video itself loads nothing until play/hover (preload="none",
 * poster carries the preview). */
const ClipCard = memo(function ClipCard({
  jobId,
  options,
  clip,
  textBusy,
  publishPending,
  trimPending,
  onTheater,
  onSaveText,
  onPublish,
  onApproval,
  onTrim,
}: {
  jobId: string
  options: JobOptions
  clip: Clip
  textBusy: boolean
  publishPending: string | null
  trimPending: string | null
  onTheater: (clipId: string) => void
  onSaveText: (
    clipId: string,
    text: { title: string; description: string; hashtags: string[] },
  ) => void
  onPublish: (clipId: string, platform: PublishPlatform) => void
  onApproval: (clipId: string, decision: ApprovalStatus) => void
  onTrim: (clipId: string, startDelta: number, endDelta: number) => void
}) {
  return (
    <article className="card card-hover group overflow-hidden">
                    {/* Video-first media hero: the 9:16 preview IS the card.
                        Score pill sits on the media; a gradient scrim at the
                        bottom carries the hook title + duration (kept clear
                        of the native control bar). Hovering starts a muted
                        preview; leaving pauses only a hover-started preview,
                        never a playback the user started themselves. */}
                    <div className="stage relative overflow-hidden rounded-none shadow-none">
                      <video
                        className="aspect-[9/16] w-full object-cover transition-transform duration-300 ease-out group-hover:scale-[1.02]"
                        src={clipFileUrl(jobId, clip.clip_id)}
                        poster={clip.thumbnail_url ? apiUrl(clip.thumbnail_url) : undefined}
                        controls
                        preload="none"
                        playsInline
                        onMouseEnter={(e) => {
                          const v = e.currentTarget
                          if (v.paused) {
                            v.dataset.hoverPlay = '1'
                            v.muted = true
                            void v.play().catch(() => {})
                          }
                        }}
                        onMouseLeave={(e) => {
                          const v = e.currentTarget
                          if (v.dataset.hoverPlay) {
                            delete v.dataset.hoverPlay
                            v.pause()
                          }
                        }}
                      />
                      <button
                        type="button"
                        aria-label="Open in theater mode"
                        title="Theater mode"
                        className="absolute left-3 top-3 z-20 inline-flex min-h-[40px] items-center gap-1.5 rounded-full bg-black/55 px-3 font-mono text-[11px] font-medium text-white shadow-sm backdrop-blur-sm transition-[background-color,transform] duration-200 hover:scale-[1.04] hover:bg-black/70"
                        onClick={() => onTheater(clip.clip_id)}
                      >
                        <svg viewBox="0 0 24 24" className="h-3.5 w-3.5" fill="none" stroke="currentColor" strokeWidth="2.2" aria-hidden>
                          <path d="M9 4H4v5M15 4h5v5M9 20H4v-5M15 20h5v-5" strokeLinecap="round" strokeLinejoin="round" />
                        </svg>
                        Theater
                      </button>
                      <span className={`${scorePillClass(clip.score * 100)} absolute right-3 top-3 z-10`}>
                        {Math.round(clip.score * 100)}
                      </span>
                      <div className="media-scrim pointer-events-none absolute inset-x-0 bottom-0 z-10 p-4 pb-12">
                        <h2 className="line-clamp-2 font-semibold leading-snug text-white [text-shadow:0_1px_8px_rgba(0,0,0,0.45)]">
                          {clip.title}
                        </h2>
                        <p className="num mt-1 text-xs text-white/75">
                          {clip.duration.toFixed(0)}s
                          {clip.size_mb != null ? ` · ${clip.size_mb.toFixed(1)} MB` : ''}
                        </p>
                      </div>
                    </div>
                    <div className="p-4">
                      <Waveform src={clipFileUrl(jobId, clip.clip_id)} className="mb-2" />
                      {clip.stats && (
                        <p className="mt-1 font-mono text-xs text-ink-muted">
                          {clip.stats.views.toLocaleString()} views
                          {clip.stats.likes != null
                            ? ` · ${clip.stats.likes.toLocaleString()} likes`
                            : ''}
                          {clip.stats.comments != null
                            ? ` · ${clip.stats.comments.toLocaleString()} comments`
                            : ''}
                        </p>
                      )}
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
                            {trackingLabel(clip.tracking_mode)}
                          </span>
                        </p>
                      )}
                      <InteractiveBadges options={options} />
                      {clip.tags && (
                        <p className="mt-2 flex flex-wrap items-center gap-1.5">
                          <TagChip tags={clip.tags} />
                          {clip.tags.reason && (
                            <span className="text-xs italic text-ink-muted">
                              {clip.tags.reason}
                            </span>
                          )}
                        </p>
                      )}
                      <SubScoreBars item={clip as Clip & WithP1} />
                      <KeyframeStrip
                    item={clip as Clip & WithP1}
                    fetchPath={`/api/jobs/${jobId}/clips/${clip.clip_id}/keyframes`}
                  />
                      <a className="btn-secondary mt-3 w-full" href={apiUrl('/api/jobs/' + jobId + '/clips/' + clip.clip_id + '/render.log')} download="render.log">Download render.log</a>
                      <a className="btn-primary mt-3 w-full" href={clipFileUrl(jobId, clip.clip_id)} download={clip.filename}>
                        Download clip
                      </a>
                      {clip.thumbnail_url && (
                        <a
                          className="mt-2 block text-center text-xs font-medium text-brand-700 hover:underline"
                          href={apiUrl(clip.thumbnail_url)}
                          download
                        >
                          Download thumbnail
                        </a>
                      )}
                      <AiTextSection
                        clip={clip}
                        saving={textBusy}
                        onSave={onSaveText}
                      />
                      <PublishControls
                        clip={clip}
                        pendingKey={publishPending}
                        onPublish={onPublish}
                        onApproval={onApproval}
                      />
                      <TrimControls
                        clip={clip}
                        pending={trimPending === clip.clip_id}
                        onTrim={onTrim}
                      />
                    </div>
                  </article>
  )
})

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
      <div className="stage mt-5 overflow-hidden p-2.5 pb-0">
        <div className="relative aspect-video w-full overflow-hidden rounded-xl bg-black">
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
                  loading="lazy"
                  decoding="async"
                  className="absolute inset-0 h-full w-full object-cover"
                />
              )}
              <span className="absolute inset-0 flex items-center justify-center bg-ink/20 transition-[background-color] duration-200 group-hover:bg-ink/30">
                <span className="flex h-16 w-16 items-center justify-center rounded-full bg-[linear-gradient(135deg,#10b981,#047857)] text-white shadow-glow transition-transform duration-200 ease-out group-hover:scale-110">
                  <svg viewBox="0 0 24 24" className="ml-1 h-7 w-7" fill="currentColor" aria-hidden>
                    <path d="M8 5.5v13l11-6.5z" />
                  </svg>
                </span>
              </span>
            </button>
          )}
        </div>
        <p className="truncate px-2 py-3 font-mono text-xs text-white/60" title={job.source}>
          Source · {job.source}
        </p>
      </div>
    )
  }

  return (
    <div className="card mt-5 flex items-center gap-4 p-5">
      <span className="flex h-14 w-14 shrink-0 items-center justify-center rounded-xl bg-[linear-gradient(135deg,#ecfdf5,#d1fae5)] text-brand-700 shadow-[inset_0_0_0_1px_rgba(4,120,87,0.15)]">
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
  const [textBusy, setTextBusy] = useState(false)
  const [trimPending, setTrimPending] = useState<string | null>(null)
  const [statsBusy, setStatsBusy] = useState(false)
  const [selectBusy, setSelectBusy] = useState(false)
  // Extras pack: theater mode shows one clip full-screen. Only the id
  // is stored — the clip object is re-derived from the polled job on
  // every render, so publish/AI/trim state stays live inside the
  // lightbox exactly as on the card.
  const [theaterClipId, setTheaterClipId] = useState<string | null>(null)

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

  const handleApproval = useCallback(
    async (clipId: string, decision: ApprovalStatus) => {
      try {
        setJob(await setClipApproval(jobId, clipId, decision))
        setError(null)
      } catch (err) {
        setError(err instanceof Error ? err.message : 'Approval request failed')
      }
    },
    [jobId],
  )

  const handleApproveAll = useCallback(async () => {
    if (!job) return
    const pending = job.clips
      .filter((c) => (c.approval?.status ?? 'pending') === 'pending')
      .map((c) => c.clip_id)
    if (pending.length === 0) return
    try {
      setJob(await bulkSetClipApproval(jobId, pending, 'approved'))
      setError(null)
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Bulk approval failed')
    }
  }, [job, jobId])

  const handleGenerateText = useCallback(async () => {
    setTextBusy(true)
    try {
      setJob(await generateText(jobId))
      setError(null)
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not start text generation')
    } finally {
      setTextBusy(false)
    }
  }, [jobId])

  const handleSaveText = useCallback(
    async (
      clipId: string,
      text: { title: string; description: string; hashtags: string[] },
    ) => {
      setTextBusy(true)
      try {
        setJob(await updateClipText(jobId, clipId, text))
        setError(null)
      } catch (err) {
        setError(err instanceof Error ? err.message : 'Could not save the text')
      } finally {
        setTextBusy(false)
      }
    },
    [jobId],
  )

  const handleRefreshStats = useCallback(async () => {
    setStatsBusy(true)
    try {
      setJob(await refreshStats(jobId))
      setError(null)
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not refresh stats')
    } finally {
      setStatsBusy(false)
    }
  }, [jobId])

  const handleSelect = useCallback(
    async (candidateIds: string[]) => {
      setSelectBusy(true)
      try {
        setJob(await selectCandidates(jobId, candidateIds))
        setError(null)
      } catch (err) {
        setError(err instanceof Error ? err.message : 'Could not start the renders')
      } finally {
        setSelectBusy(false)
      }
    },
    [jobId],
  )

  const handleTrim = useCallback(
    async (clipId: string, startDelta: number, endDelta: number) => {
      setTrimPending(clipId)
      try {
        setJob(
          await trimClip(jobId, clipId, {
            start_delta: startDelta,
            end_delta: endDelta,
          }),
        )
        setError(null)
      } catch (err) {
        setError(err instanceof Error ? err.message : 'Could not start the re-render')
      } finally {
        setTrimPending(null)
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
  const anyGenerating =
    job?.clips.some((c) => c.ai_text.status === 'generating') ?? false
  const anyTrimming =
    job?.clips.some((c) => c.trim.status === 'rendering') ?? false
  const active =
    job?.status === 'running' ||
    job?.status === 'queued' ||
    anyPublishing ||
    anyGenerating ||
    anyTrimming
  useEffect(() => {
    if (!active) return
    const t = setInterval(() => void refresh(), 3000)
    return () => clearInterval(t)
  }, [active, refresh])

  // Extras pack: celebrate the active → done/failed crossing of the
  // job being watched (toast; confetti only on done — celebrateJob
  // handles both, and fires at most once per job per session).
  const prevStatus = useRef<Job['status'] | null>(null)
  useEffect(() => {
    if (!job) return
    const prev = prevStatus.current
    prevStatus.current = job.status
    if (
      (prev === 'running' || prev === 'queued') &&
      (job.status === 'done' || job.status === 'failed')
    ) {
      celebrateJob(job, job.status, () => {
        document
          .getElementById('clips-grid')
          ?.scrollIntoView({ behavior: 'smooth', block: 'start' })
      })
    }
  }, [job])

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

  // VRAM-guard stuck hint: if the in-step progress % has not moved for
  // 10 minutes while running, say so and offer cancel. Frontend-side
  // tracking only — nothing is cancelled automatically.
  const progressMark = useRef<{ sig: string; since: number }>({ sig: '', since: Date.now() })
  const [cancelBusy, setCancelBusy] = useState(false)
  useEffect(() => {
    if (!job || job.status !== 'running' || job.step_progress == null) {
      progressMark.current = { sig: '', since: Date.now() }
      return
    }
    const sig = `${job.step_index}:${Math.round(job.step_progress)}`
    if (sig !== progressMark.current.sig) {
      progressMark.current = { sig, since: Date.now() }
    }
  }, [job])
  const looksStuck =
    job?.status === 'running' &&
    job.step_progress != null &&
    Date.now() - progressMark.current.since >= 10 * 60 * 1000
  async function cancelStuckJob() {
    if (!job || cancelBusy) return
    if (!window.confirm('Cancel this job? It will be deleted. Retry with a smaller Whisper model (medium or small).')) return
    setCancelBusy(true)
    try {
      await deleteJob(job.id)
      onBack()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not cancel the job')
      setCancelBusy(false)
    }
  }

  // The theater clip is looked up fresh from the polled job each render
  // (null once the job/clip disappears), never a stale copy.
  const theaterClip =
    job && theaterClipId
      ? (job.clips.find((c) => c.clip_id === theaterClipId) ?? null)
      : null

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
      {!job && !error && (
        <div className="mt-6" role="status" aria-label="Loading job">
          <div className="skeleton h-8 w-2/3" />
          <div className="skeleton mt-4 aspect-video w-full" />
          <div className="mt-5 grid gap-5 sm:grid-cols-2 lg:grid-cols-3">
            <div className="skeleton aspect-[9/16]" />
            <div className="skeleton aspect-[9/16]" />
            <div className="skeleton hidden aspect-[9/16] lg:block" />
          </div>
          <p className="sr-only">Loading…</p>
        </div>
      )}

      {job && (
        <>
          <div className="mt-5 flex flex-wrap items-center gap-3">
            <h1 className="min-w-0 flex-1 truncate text-3xl font-bold tracking-tight" title={job.source}>
              {job.source}
            </h1>
            <StatusBadge status={job.status} step={job.step} />
          </div>
          <p className="mt-1 font-mono text-xs text-ink-muted">
            {job.source_type} · requested {job.options.num_clips} clips ·{' '}
            {new Date(job.created_at * 1000).toLocaleString()}
          </p>
          {job.origin && (
            <p className="mt-2">
              <OriginBadge job={job} />
              <span className="ml-2 text-xs text-ink-muted">
                {job.origin.type === 'monitor'
                  ? 'Created by a channel monitor'
                  : 'Created from a live session window'}
              </span>
            </p>
          )}
          {job.client_name && (
            <p className="mt-2 flex items-center gap-2">
              <ClientBadge job={job} />
              <span className="text-xs text-ink-muted">
                This job belongs to this client’s workspace
              </span>
            </p>
          )}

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
              {looksStuck && (
                <div role="alert" className="mt-4 rounded-lg border border-amber-300 bg-amber-50 px-4 py-3 text-sm text-amber-900">
                  <p className="font-medium">Looks stuck — progress has not moved for 10 minutes.</p>
                  <p className="mt-1">
                    A Whisper model too big for the GPU's VRAM spills to shared memory and crawls
                    like this. Cancel and retry with a smaller model (medium or small). Nothing
                    is cancelled automatically — this is your call.
                  </p>
                  <button
                    type="button"
                    className="btn-secondary mt-3"
                    onClick={() => void cancelStuckJob()}
                    disabled={cancelBusy}
                  >
                    {cancelBusy ? 'Cancelling…' : 'Cancel job'}
                  </button>
                </div>
              )}
            </div>
          )}

          {(job.status === 'failed' || job.error) && (
            <div role="alert" className="card mt-5 border-red-200 bg-red-50 p-5">
              <p className="font-medium text-red-900">{job.status === 'failed' ? 'This job failed' : 'Some clips failed'}</p>
              <p className="mt-1 break-words text-sm text-red-800">{job.error || 'No error was recorded. Check the backend console.'}</p>
            </div>
          )}

          {job.broll_status === 'not_configured' && (
            <p className="mt-4 rounded-md bg-amber-50 px-3 py-2 text-xs leading-snug text-amber-800">
              <span className="font-semibold">B-roll setup needed:</span>{' '}
              {job.broll_message ??
                'No b-roll route is configured, so some clips rendered without stock footage. Drop mp4s into web/backend/data/broll_local/<concept>/ (no key needed), or set a free PIXABAY_API_KEY / COVERR_API_KEY (or PEXELS_API_KEY) on the backend.'}
            </p>
          )}
          {job.broll_status === 'failed' && (
            <p className="mt-4 rounded-md bg-amber-50 px-3 py-2 text-xs leading-snug text-amber-800">
              <span className="font-semibold">B-roll unavailable:</span>{' '}
              {job.broll_message ??
                'Stock footage could not be fetched; clips rendered without it.'}
            </p>
          )}

          {job.selection_mode_effective === 'auto (two-pass)' && (
            <p className="mt-4 text-sm text-ink-muted">
              Review was requested, but this run took the two-pass path,
              which can’t pause after scoring — it rendered automatically.
            </p>
          )}

          {job.status === 'awaiting_selection' && (
            <CandidatesPanel
              job={job}
              busy={selectBusy}
              onSelect={(ids) => void handleSelect(ids)}
            />
          )}

          {job.status === 'done' && job.clips.length === 0 && (
            <p className="mt-4 text-ink-muted">The pipeline finished but produced no clips.</p>
          )}

          {job.status === 'done' && job.clips.length > 0 && (
            <div className="card surface-tint mt-6 flex flex-wrap items-center gap-3 p-4">
              <div className="min-w-0 flex-1">
                <p className="font-medium">AI titles &amp; descriptions</p>
                <p className="text-sm text-ink-muted">
                  Generate a publish-ready title, description and hashtags for
                  every clip. Publishing uses this text automatically.
                </p>
              </div>
              <button
                type="button"
                className="btn-primary"
                disabled={anyGenerating || textBusy}
                onClick={() => void handleGenerateText()}
              >
                {anyGenerating || textBusy
                  ? 'Generating…'
                  : job.clips.some(
                        (c) => c.ai_text.status === 'ready' || c.ai_text.status === 'edited',
                      )
                    ? 'Regenerate'
                    : 'Generate titles & descriptions'}
              </button>
            </div>
          )}

          {job.status === 'done' &&
            job.clips.some((c) => (c.approval?.status ?? 'pending') === 'pending') && (
              <div className="card surface-tint mt-4 flex flex-wrap items-center gap-3 p-4">
                <div className="min-w-0 flex-1">
                  <p className="font-medium">Review &amp; approve</p>
                  <p className="text-sm text-ink-muted">
                    Publishing needs your explicit approval for every clip.
                    Approve clips one by one on their cards, or approve all
                    pending clips here.
                  </p>
                </div>
                <button
                  type="button"
                  className="btn-primary"
                  onClick={() => void handleApproveAll()}
                >
                  Approve all pending (
                  {job.clips.filter((c) => (c.approval?.status ?? 'pending') === 'pending').length})
                </button>
              </div>
            )}

          {job.status === 'done' &&
            job.clips.some((c) => c.publish.youtube.status === 'published') && (
              <div className="card mt-4 p-4">
                <div className="flex flex-wrap items-center gap-3">
                  <div className="min-w-0 flex-1">
                    <p className="font-medium">YouTube performance</p>
                    <p className="text-sm text-ink-muted">
                      Pull views, likes and comments for this job’s published
                      clips. They feed the performance insights on the Jobs page.
                    </p>
                  </div>
                  <button
                    type="button"
                    className="btn-secondary"
                    disabled={statsBusy}
                    onClick={() => void handleRefreshStats()}
                  >
                    {statsBusy ? 'Refreshing…' : 'Refresh stats'}
                  </button>
                </div>
                {job.stats_status === 'not_configured' && job.stats_message && (
                  <p className="mt-3 rounded-md bg-amber-50 px-2.5 py-1.5 text-[11px] leading-snug text-amber-800">
                    <span className="font-semibold">Stats setup needed:</span>{' '}
                    {job.stats_message}
                  </p>
                )}
                {job.stats_status === 'failed' && job.stats_message && (
                  <p className="mt-3 break-words rounded-md bg-red-50 px-2.5 py-1.5 text-[11px] leading-snug text-red-800">
                    <span className="font-semibold">Stats refresh failed:</span>{' '}
                    {job.stats_message}
                  </p>
                )}
                {job.stats_status === 'done' && (
                  <p className="mt-3 font-mono text-[11px] text-ink-muted">
                    Stats up to date — see each clip below.
                  </p>
                )}
              </div>
            )}

          <div id="clips-grid" className="mt-6 grid gap-5 sm:grid-cols-2 lg:grid-cols-3">
            {job.clips.map((clip) => (
              <ClipCard
                key={clip.clip_id}
                jobId={job.id}
                options={job.options}
                clip={clip}
                textBusy={textBusy}
                publishPending={publishPending}
                trimPending={trimPending}
                onTheater={setTheaterClipId}
                onSaveText={handleSaveText}
                onPublish={handlePublish}
                onApproval={handleApproval}
                onTrim={handleTrim}
              />
            ))}
          </div>

          {theaterClip && (
            <TheaterOverlay
              job={job}
              clip={theaterClip}
              publishPending={publishPending}
              textBusy={textBusy}
              trimPending={trimPending}
              onPublish={(clipId, platform) => void handlePublish(clipId, platform)}
              onApproval={(clipId, decision) => void handleApproval(clipId, decision)}
              onSaveText={(clipId, text) => void handleSaveText(clipId, text)}
              onTrim={(clipId, sd, ed) => void handleTrim(clipId, sd, ed)}
              onClose={() => setTheaterClipId(null)}
            />
          )}
        </>
      )}
    </section>
  )
}
