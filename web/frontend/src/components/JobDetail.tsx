import { useCallback, useEffect, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { apiUrl, bulkSetClipApproval, clipFileUrl, deleteJob, generateText, getJob, listJobs, pauseJob, publishClip, refreshStats, resumeJob, selectCandidates, setClipApproval, trimClip, updateClipText } from '../api'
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
    <span className="mt-2.5 block max-w-sm space-y-[7px]">
      {axes.map(({ key, label, hint }) => {
        const value = rubric[key] as number
        return (
          <span key={key} className="grid grid-cols-[118px_1fr_30px] items-center gap-[11px] text-[12.5px]" title={hint}>
            <span className="font-semibold text-ink-muted">{label}</span>
            <span className="h-[7px] overflow-hidden rounded-full bg-ink/10">
              <span
                className="block h-full rounded-full transition-[width] duration-1000"
                style={{
                  width: `${Math.max(0, Math.min(100, value))}%`,
                  background:
                    value < 45
                      ? 'linear-gradient(90deg,#e11d48,#fb7185)'
                      : value < 70
                        ? 'linear-gradient(90deg,#d97706,#f5b84c)'
                        : 'linear-gradient(90deg,#0bb673,#3df0ab)',
                }}
              />
            </span>
            <span className="num text-right text-[12.5px]">{Math.round(value)}</span>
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
  { key: 'shareability', label: 'Shareability', hint: 'Likelihood viewers pass it on' },
]

function SubScoreBars({ item }: { item: WithP1 }) {
  const scores = item.sub_scores
  if (!scores) return null
  const axes = SUB_SCORE_AXES.filter((a) => scores[a.key] != null)
  if (axes.length === 0) return null
  const unitScale = axes.every((a) => (scores[a.key] as number) <= 1)
  return (
    <span className="mt-2.5 block max-w-sm space-y-[7px]" aria-label="Sub-scores">
      {axes.map(({ key, label, hint }) => {
        const raw = scores[key] as number
        const value = unitScale ? raw * 100 : raw
        return (
          <span key={key} className="grid grid-cols-[118px_1fr_30px] items-center gap-[11px] text-[12.5px]" title={hint}>
            <span className="font-semibold text-ink-muted">{label}</span>
            <span className="h-[7px] overflow-hidden rounded-full bg-ink/10">
              <span
                className="block h-full rounded-full transition-[width] duration-1000"
                style={{
                  width: `${Math.max(0, Math.min(100, value))}%`,
                  background:
                    value < 45
                      ? 'linear-gradient(90deg,#e11d48,#fb7185)'
                      : value < 70
                        ? 'linear-gradient(90deg,#d97706,#f5b84c)'
                        : 'linear-gradient(90deg,#0bb673,#3df0ab)',
                }}
              />
            </span>
            <span className="num text-right text-[12.5px]">{Math.round(value)}</span>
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
  { key: 'youtube', label: 'YouTube Shorts' },
  { key: 'instagram', label: 'Instagram Reels' },
]

/** One-click publish controls for a clip: one button per platform,
 * reflecting the live publish state the backend reports. */
function PublishControls({
  clip,
  pendingKey,
  onPublish,
  onApproval,
  onGoPublish,
}: {
  clip: Clip
  pendingKey: string | null
  onPublish: (clipId: string, platform: PublishPlatform) => void
  onApproval: (clipId: string, decision: ApprovalStatus) => void
  onGoPublish?: () => void
}) {
  const approval = clip.approval?.status ?? 'pending'
  const needsReapproval = approval === 'rejected' &&
    PUBLISH_PLATFORMS.some(({ key }) => clip.publish[key]?.retry_confirmation_required)
  return (
    <div className="mt-3 border-t border-ink/10 pt-3">
      {/* Factory P0: mandatory human approval. The backend enforces
          it too — these buttons are the human's decision, and publish
          stays disabled until the clip is approved. */}
      <div
        className={`state-banner ${
          approval === 'approved'
            ? 'sb-approved'
            : approval === 'rejected'
              ? 'sb-rejected'
              : 'sb-pending'
        }`}
        role="status"
      >
        <b>
          {approval === 'approved'
            ? 'Approved by you'
            : approval === 'rejected'
              ? 'Rejected by you'
              : 'Awaiting your approval'}
        </b>
        <span>
          {approval === 'approved'
            ? 'Backend state: approved · ready to publish'
            : approval === 'rejected'
              ? 'Backend state: rejected · cannot be published'
              : 'Backend state: pending · publishing is blocked'}
        </span>
      </div>
      {/* Decision made = decision buttons gone (Piyush, 2026-12-21):
          approved shows Approved + Publish Queue, rejected shows
          Rejected. Unresolved uploads block resetting to pending, so
          offer direct re-approval in that case. Pending keeps the
          Approve/Reject pair. */}
      {approval === 'pending' ? (
        <div className="mt-2.5 grid grid-cols-2 gap-2.5">
          <button
            type="button"
            onClick={() => onApproval(clip.clip_id, 'approved')}
            className="btn-primary min-h-[50px] text-[15px] font-extrabold"
          >
            Approve
          </button>
          <button
            type="button"
            onClick={() => onApproval(clip.clip_id, 'rejected')}
            className="inline-flex min-h-[50px] items-center justify-center rounded-[14px] border text-[15px] font-extrabold transition hover:-translate-y-0.5"
            style={{ borderColor: 'rgba(251,113,133,.45)', color: 'var(--rose)', background: 'transparent' }}
          >
            Reject
          </button>
        </div>
      ) : (
        <div className="mt-2.5">
          {approval === 'approved' && onGoPublish && (
            <button type="button" className="btn-primary w-full" onClick={onGoPublish}>
              Go to Publish Queue →
            </button>
          )}
          <button
            type="button"
            onClick={() => onApproval(clip.clip_id, needsReapproval ? 'approved' : 'pending')}
            className="mt-1.5 w-full text-center text-[12px] font-medium text-ink-faint underline-offset-2 transition hover:text-ink hover:underline"
          >
            {needsReapproval ? 'Re-approve to verify upload' : 'Undo — reset to pending'}
          </button>
        </div>
      )}
      {approval !== 'rejected' && (
        <>
      <h3 className="mt-4 text-xs font-bold uppercase tracking-[.08em] text-ink-faint">
        Publish
      </h3>
      <p
        className="mt-1.5 flex items-center gap-2 text-xs font-semibold"
        style={{ color: approval === 'approved' ? 'var(--em)' : 'var(--amber)' }}
      >
        {approval === 'approved'
          ? 'Unlocked — approved by you, ready when you are.'
          : 'Locked — approve this clip first. Publishing needs your explicit approval.'}
      </p>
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
                className="flex min-h-[46px] w-full items-center gap-2.5 rounded-[13px] border px-4 text-[13.5px] font-bold transition hover:-translate-y-px"
                style={{ borderColor: 'var(--em-line)', background: 'var(--em-soft)', color: 'var(--em)' }}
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
              className="flex min-h-[46px] w-full items-center gap-2.5 rounded-[13px] border border-ink/10 bg-[var(--panel2)] px-4 text-left text-[13.5px] font-bold text-ink transition enabled:hover:-translate-y-px enabled:hover:border-[var(--em-line)] disabled:cursor-not-allowed disabled:opacity-45"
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
                  : label}
              {!busy && blocked && (
                <span className="num ml-auto text-[11px] text-ink-faint">locked</span>
              )}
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
        </>
      )}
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
        <p className="pg-kicker !mb-0">Trim</p>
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
            Positive Δ moves the edge later, negative earlier. Only this
            clip is re-rendered. Trimming an approved clip resets it to{' '}
            <b>pending</b> — it must be approved again before publishing.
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
      <div className="card-head flex-wrap">
        <h2>Candidate clips</h2>
        <span className="sub">
          {candidates.length} found · ranked by score · focus: {job.options.focus}
        </span>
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
          <span className="font-semibold">AI Reviewer ({job.options.review_agent ?? 'assist'} mode):</span>{' '}
          {agentApproved.length} approved (pre-ticked), {agentUnsure.length} need your eye.
          The reviewer only recommends. It can never approve or publish —
          that decision is always yours. Nothing renders until you click
          Render selected.
        </p>
      )}
      {job.agent_status === 'not_configured' && (
        <p className="mt-3 rounded-md bg-amber-50 px-3 py-2 text-xs leading-snug text-amber-800">
          <span className="font-semibold">AI Reviewer unavailable:</span> no
          GEMINI_API_KEY is set on the backend, so there are no agent verdicts — pick as usual.
        </p>
      )}
      {job.agent_status === 'error' && (
        <p className="mt-3 rounded-md bg-amber-50 px-3 py-2 text-xs leading-snug text-amber-800">
          <span className="font-semibold">AI Reviewer failed:</span> no verdicts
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
                className={`flex cursor-pointer gap-3 rounded-[16px] border-[1.5px] p-4 transition-[border-color,background-color,box-shadow,transform] duration-300 ${
                  checked
                    ? 'border-[var(--em)] bg-[var(--panel2)] shadow-[0_0_0_1px_var(--em),0_16px_34px_rgba(18,217,140,.22)]'
                    : 'border-ink/10 bg-[var(--panel2)] hover:-translate-y-1 hover:border-ink/25 hover:shadow-[var(--shadow)]'
                }`}
              >
                <input
                  type="checkbox"
                  className="mt-1 h-4 w-4 shrink-0 accent-[#0bb673]"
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
      <div className="sticky bottom-4 mt-4 flex flex-wrap items-center gap-2 rounded-[18px] border border-ink/10 bg-[var(--panel2)] p-3 shadow-[var(--shadow)] backdrop-blur">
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

/** Review Studio (prototype single-clip 3-column layout, real data):
 * queue | phone stage + meta | AI reviewer, candidate strip below.
 * Karaoke/transcript come from the clip's stored text (AI title /
 * description); the backend stores no word timestamps, so word
 * timing is spread across playback and labelled as such. Download
 * is gated until approval, like publish (backend P0 gate). */

function fmtClockS(totalSeconds: number): string {
  const s = Math.max(0, Math.floor(totalSeconds))
  const mm = Math.floor(s / 60)
  const ss = String(s % 60).padStart(2, '0')
  return `${mm}:${ss}`
}

function StudioPlayer({ job, clip }: { job: Job; clip: Clip }) {
  const videoRef = useRef<HTMLVideoElement>(null)
  const [playing, setPlaying] = useState(false)
  const [time, setTime] = useState(0)
  const [duration, setDuration] = useState(clip.duration || 0)
  const [speed, setSpeed] = useState(1)

  const karaokeText = clip.ai_text.title || clip.title
  const words = karaokeText.split(/\s+/).filter(Boolean)
  const progress = duration > 0 ? Math.min(1, time / duration) : 0
  const nowWord = Math.min(words.length - 1, Math.floor(progress * words.length))

  function toggle() {
    const v = videoRef.current
    if (!v) return
    if (v.paused) void v.play().catch(() => {})
    else v.pause()
  }
  function seek(fraction: number) {
    const v = videoRef.current
    if (!v || duration <= 0) return
    v.currentTime = fraction * duration
    setTime(v.currentTime)
  }
  function cycleSpeed() {
    const next = speed === 1 ? 1.5 : speed === 1.5 ? 2 : speed === 2 ? 0.5 : 1
    setSpeed(next)
    if (videoRef.current) videoRef.current.playbackRate = next
  }

  return (
    <div className="flex flex-col items-center gap-3.5">
      <div
        className="relative w-[248px] max-w-full overflow-hidden bg-black text-white 2xl:w-[272px]"
        style={{
          aspectRatio: '9/16',
          borderRadius: 38,
          border: '1px solid rgba(255,255,255,.22)',
          boxShadow:
            '0 34px 70px rgba(0,0,0,.55), 0 0 0 9px #10161a, 0 0 0 10px rgba(255,255,255,.14), 0 0 90px rgba(18,217,140,.16)',
        }}
      >
        <video
          ref={videoRef}
          className="absolute inset-0 h-full w-full object-cover"
          src={clipFileUrl(job.id, clip.clip_id)}
          poster={clip.thumbnail_url ? apiUrl(clip.thumbnail_url) : undefined}
          preload="metadata"
          playsInline
          onPlay={() => setPlaying(true)}
          onPause={() => setPlaying(false)}
          onTimeUpdate={(e) => setTime(e.currentTarget.currentTime)}
          onLoadedMetadata={(e) => {
            if (e.currentTarget.duration > 0) setDuration(e.currentTarget.duration)
          }}
          onClick={toggle}
        />
        <div className="pointer-events-none absolute inset-x-0 top-0 z-10 flex items-start justify-between gap-2 bg-[linear-gradient(180deg,rgba(0,0,0,.42),transparent)] p-4">
          <span className="min-w-0 text-xs font-bold [text-shadow:0_2px_10px_rgba(0,0,0,.6)]">
            <span className="block truncate">{job.source_channel || job.source_title || 'Clip'}</span>
            <small className="block truncate font-medium opacity-80">{clip.title}</small>
          </span>
          <span className="num shrink-0 rounded-md border border-white/25 bg-black/50 px-1.5 py-0.5 text-[9.5px]">
            1080×1920 · 30fps
          </span>
        </div>
        {words.length > 0 && (
          <div className="pointer-events-none absolute inset-x-4 bottom-16 z-10 text-center" aria-hidden>
            <p className="text-[21px] font-extrabold leading-snug [text-shadow:0_3px_14px_rgba(0,0,0,.75)]">
              {words.map((w, i) => (
                <span
                  key={i}
                  className="inline-block rounded-md px-1 transition-all duration-150"
                  style={
                    playing && i === nowWord
                      ? { background: 'var(--em)', color: '#04150c', textShadow: 'none', transform: 'scale(1.07)' }
                      : playing && i < nowWord
                        ? { color: '#b9f4d8' }
                        : undefined
                  }
                >
                  {w}{' '}
                </span>
              ))}
            </p>
          </div>
        )}
        <div className="pointer-events-none absolute inset-x-0 bottom-0 z-10 bg-[linear-gradient(0deg,rgba(0,0,0,.55),transparent)] p-4 pt-8">
          {clip.ai_text.hashtags.length > 0 && (
            <p className="truncate text-[11px] opacity-85">
              {clip.ai_text.hashtags.map((t) => `#${t}`).join(' ')}
            </p>
          )}
        </div>
        <div
          className="absolute bottom-0 left-0 z-20 h-1"
          style={{ width: `${progress * 100}%`, background: 'var(--em)', boxShadow: '0 0 12px rgba(18,217,140,.8)' }}
          aria-hidden
        />
        {!playing && (
          <button
            type="button"
            aria-label="Play clip preview"
            onClick={toggle}
            className="absolute inset-0 z-30 grid place-items-center bg-[rgba(4,10,8,.28)] text-white"
          >
            <span className="grid h-[76px] w-[76px] place-items-center rounded-full border border-white/50 bg-[rgba(10,18,14,.72)] backdrop-blur-sm transition hover:scale-105">
              <svg viewBox="0 0 24 24" className="ml-1 h-7 w-7" fill="currentColor" aria-hidden>
                <path d="M7 4.5v15l13-7.5z" />
              </svg>
            </span>
          </button>
        )}
      </div>

      <div className="flex w-[248px] max-w-full items-center gap-3 2xl:w-[272px]">
        <button
          type="button"
          aria-label={playing ? 'Pause' : 'Play'}
          onClick={toggle}
          className="grid h-[46px] w-[46px] shrink-0 place-items-center rounded-full shadow-lg transition hover:scale-105"
          style={{ background: 'var(--ink)', color: 'var(--bg)' }}
        >
          {playing ? (
            <svg viewBox="0 0 24 24" className="h-[18px] w-[18px]" fill="currentColor" aria-hidden>
              <path d="M7 5h3.5v14H7zM13.5 5H17v14h-3.5z" />
            </svg>
          ) : (
            <svg viewBox="0 0 24 24" className="ml-0.5 h-[18px] w-[18px]" fill="currentColor" aria-hidden>
              <path d="M7 4.5v15l13-7.5z" />
            </svg>
          )}
        </button>
        <span className="num whitespace-nowrap text-[11.5px] text-ink-muted">
          <b className="text-ink">{fmtClockS(time)}</b> / {fmtClockS(duration)}
        </span>
        <input
          type="range"
          min={0}
          max={1000}
          value={Math.round(progress * 1000)}
          aria-label="Scrub clip preview"
          className="min-w-0 flex-1 accent-[#12d98c]"
          onChange={(e) => seek(Number(e.target.value) / 1000)}
        />
        <button
          type="button"
          title="Playback speed"
          onClick={cycleSpeed}
          className="num h-9 shrink-0 rounded-[9px] border border-ink/15 bg-[var(--panel2)] px-2.5 text-[11.5px] font-bold text-ink-muted transition hover:text-[var(--em)]"
        >
          {speed}×
        </button>
      </div>
    </div>
  )
}

function ReviewStudio({
  job,
  queue,
  index,
  onIndex,
  publishPending,
  textBusy,
  trimPending,
  onTheater,
  onSaveText,
  onPublish,
  onApproval,
  onApproveAll,
  onTrim,
  sourceCard,
  onOpenJob,
  onGoPublish,
  embedded = false,
}: {
  job: Job
  queue: Job[]
  index: number
  onIndex: (i: number) => void
  publishPending: string | null
  textBusy: boolean
  trimPending: string | null
  onTheater: (clipId: string) => void
  onSaveText: (clipId: string, text: { title: string; description: string; hashtags: string[] }) => void
  onPublish: (clipId: string, platform: PublishPlatform) => void
  onApproval: (clipId: string, decision: ApprovalStatus) => void
  onApproveAll: () => void
  onTrim: (clipId: string, startDelta: number, endDelta: number) => void
  sourceCard: ReactNode
  onOpenJob?: (job: Job) => void
  onGoPublish?: () => void
  embedded?: boolean
}) {
  const clip = job.clips[index]
  if (!clip) return null
  const approval = clip.approval?.status ?? 'pending'
  const score100 = Math.round(clip.score * 100)
  const pendingCount = job.clips.filter(
    (c) => (c.approval?.status ?? 'pending') === 'pending',
  ).length
  // Approved clips live on their own side (Piyush, 2026-12-21):
  // pending stays the primary review queue, approved gets a distinct
  // side panel with download + Publish Queue, rejected its own strip.
  const grouped = (status: ApprovalStatus) =>
    job.clips
      .map((c, i) => ({ c, i }))
      .filter(({ c }) => (c.approval?.status ?? 'pending') === status)
  const pendingClips = grouped('pending')
  const approvedClips = grouped('approved')
  const rejectedClips = grouped('rejected')
  const clipCard = ({ c, i }: { c: Clip; i: number }) => {
    const st = c.approval?.status ?? 'pending'
    const border =
      i === index
        ? 'var(--em)'
        : st === 'approved'
          ? 'var(--em-line)'
          : st === 'rejected'
            ? 'rgba(251,113,133,.5)'
            : 'rgba(245,184,76,.45)'
    return (
      <button
        key={c.clip_id}
        type="button"
        onClick={() => onIndex(i)}
        aria-current={i === index ? 'true' : undefined}
        aria-label={`Clip ${i + 1}: ${c.title} (${st})`}
        className="w-[132px] shrink-0 overflow-hidden rounded-[14px] border-2 text-left transition hover:-translate-y-0.5"
        style={{ borderColor: border, background: 'var(--panel2)' }}
      >
        {c.thumbnail_url ? (
          <img src={apiUrl(c.thumbnail_url)} alt="" loading="lazy" className="aspect-[9/16] w-full object-cover" />
        ) : (
          <span className="stage grid aspect-[9/16] w-full place-items-center" aria-hidden>
            <svg viewBox="0 0 24 24" className="h-6 w-6" fill="#3df0ab"><path d="M8 5.5v13l11-6.5z" /></svg>
          </span>
        )}
        <span className="block p-2">
          <span className="line-clamp-2 block text-[11.5px] font-semibold leading-snug">{c.title}</span>
          <span className="num mt-1 flex items-center justify-between text-[11px] text-ink-muted">
            <span className={scorePillClass(c.score * 100)}>{Math.round(c.score * 100)}</span>
            <span>{c.duration.toFixed(0)}s</span>
          </span>
        </span>
      </button>
    )
  }
  const verdict =
    score100 >= 80
      ? { label: 'Strong approve', cls: 'ok' }
      : score100 >= 60
        ? { label: 'Worth your eye', cls: 'warn' }
        : { label: 'Weak candidate', cls: 'bad' }
  const ringC = 2 * Math.PI * 45
  const transcriptLines = [
    clip.ai_text.title,
    ...(clip.ai_text.description ? clip.ai_text.description.split(/\n+/).filter(Boolean) : []),
  ].filter((x): x is string => Boolean(x))

  return (
    <div id="clips-grid">
      <div className={`grid items-start gap-[18px] ${embedded ? 'xl:grid-cols-[minmax(0,1fr)_320px] 2xl:grid-cols-[minmax(0,1fr)_340px]' : 'xl:grid-cols-[260px_minmax(0,1fr)_320px] 2xl:grid-cols-[292px_minmax(0,1fr)_340px]'}`}>
        {/* ── Left: job queue (hidden when embedded — the Jobs rail beside the studio already lists every job; showing both squeezed the page into 4 narrow columns) ── */}
        {!embedded && (<aside className="card p-4">
          <div className="card-head">
            <h2>Job Queue</h2>
            <span className="sub">{queue.length || 1} source{(queue.length || 1) === 1 ? '' : 's'}</span>
          </div>
          <ul className="mt-3 space-y-2">
            {(queue.length > 0 ? queue : [job]).slice(0, 8).map((q) => {
              const current = q.id === job.id
              return (
                <li
                  key={q.id}
                  onClick={() => { if (!current) onOpenJob?.(q) }}
                  className={`flex items-start gap-3 rounded-[14px] border p-2.5 ${!current && onOpenJob ? 'cursor-pointer' : ''}`}
                  style={
                    current
                      ? { background: 'var(--panel3)', borderColor: 'var(--em-line)' }
                      : { borderColor: 'transparent' }
                  }
                  aria-current={current ? 'true' : undefined}
                >
                  {q.thumbnail_url ? (
                    <img
                      src={q.thumbnail_url}
                      alt=""
                      loading="lazy"
                      className="h-[52px] w-[86px] shrink-0 rounded-[9px] object-cover"
                    />
                  ) : (
                    <span className="grid h-[52px] w-[86px] shrink-0 place-items-center rounded-[9px] bg-ink text-ink-faint" aria-hidden>
                      <svg viewBox="0 0 24 24" className="h-5 w-5" fill="currentColor">
                        <path d="M8 5.5v13l11-6.5z" />
                      </svg>
                    </span>
                  )}
                  <span className="min-w-0 flex-1">
                    <span className="line-clamp-2 text-[13px] font-semibold leading-snug">
                      {q.source_title || q.source}
                    </span>
                    <span className="mt-0.5 block text-[11px] text-ink-muted">
                      {q.source_channel || q.source_type}
                    </span>
                    <span className="mt-1.5 block">
                      <StatusBadge status={q.status} step={q.step} />
                    </span>
                  </span>
                </li>
              )
            })}
          </ul>
          <p className="mt-3 border-t border-dashed border-ink/10 pt-3 text-[11.5px] leading-relaxed text-ink-faint">
            <b className="text-ink-muted">One GPU worker</b> by design — Whisper{' '}
            <span className="num">{job.options.model}</span> on the RTX 3050,
            never silently falling back to CPU.
          </p>
          <div className="mt-3">{sourceCard}</div>
        </aside>)}

        {/* ── Centre: stage ── */}
        <section className="card overflow-hidden p-5">
          <div className="flex flex-wrap items-center gap-2.5">
            <span
              className="num rounded-full border px-2.5 py-1 text-[11px] font-semibold"
              style={{ color: 'var(--em)', background: 'var(--em-soft)', borderColor: 'var(--em-line)' }}
            >
              CLIP {String(index + 1).padStart(2, '0')} / {String(job.clips.length).padStart(2, '0')}
            </span>
            <span className="min-w-0 truncate text-[12.5px] text-ink-muted">
              from {job.source_title || job.source}
            </span>
            <span className="flex-1" />
            <button
              type="button"
              className="btn-secondary"
              disabled={index === 0}
              onClick={() => onIndex(index - 1)}
              aria-label="Previous clip"
            >
              ← Prev
            </button>
            <button
              type="button"
              className="btn-secondary"
              disabled={index >= job.clips.length - 1}
              onClick={() => onIndex(index + 1)}
              aria-label="Next clip"
            >
              Next →
            </button>
            <button type="button" className="btn-secondary" onClick={() => onTheater(clip.clip_id)}>
              Theater
            </button>
          </div>

          <div className="mt-5 flex flex-col gap-6 lg:flex-row">
            <StudioPlayer key={clip.clip_id} job={job} clip={clip} />

            <div className="min-w-0 flex-1">
              <h2 className="text-[25px] font-bold leading-tight tracking-tight">{clip.title}</h2>
              <p className="mt-2.5 flex flex-wrap gap-1.5">
                <span className={`pg-pill ${approval === 'approved' ? 'ok' : approval === 'rejected' ? 'bad' : 'warn'}`}>
                  {approval === 'approved' ? 'Approved' : approval === 'rejected' ? 'Rejected' : 'Pending'}
                </span>
                <span className="pg-pill num">{clip.duration.toFixed(0)}s</span>
                <span className="pg-pill num">score {score100}</span>
                {clip.size_mb != null && <span className="pg-pill num">{clip.size_mb.toFixed(1)} MB</span>}
                {clip.tracking_mode && <span className="pg-pill">{trackingLabel(clip.tracking_mode)}</span>}
                {clip.tags && <TagChip tags={clip.tags} />}
              </p>
              <InteractiveBadges options={job.options} />
              <Waveform src={clipFileUrl(job.id, clip.clip_id)} className="mt-3" />
              {clip.stats && (
                <p className="num mt-2 text-xs text-ink-muted">
                  {clip.stats.views.toLocaleString()} views
                  {clip.stats.likes != null ? ` · ${clip.stats.likes.toLocaleString()} likes` : ''}
                  {clip.stats.comments != null ? ` · ${clip.stats.comments.toLocaleString()} comments` : ''}
                </p>
              )}

              {clip.start != null && clip.end != null && (
                <>
                  <div className="mt-4 grid grid-cols-[minmax(0,1fr)_minmax(0,1fr)_auto] gap-2.5">
                    {(
                      [
                        { label: 'Start', value: clip.start, earlier: () => onTrim(clip.clip_id, -1, 0), later: () => onTrim(clip.clip_id, 1, 0) },
                        { label: 'End', value: clip.end, earlier: () => onTrim(clip.clip_id, 0, -1), later: () => onTrim(clip.clip_id, 0, 1) },
                      ] as const
                    ).map((bound) => (
                      <div key={bound.label} className="rounded-[14px] border border-ink/10 bg-[var(--panel2)] p-2.5">
                        <span className="block text-[10.5px] font-bold uppercase tracking-[.09em] text-ink-faint">
                          {bound.label}
                        </span>
                        <span className="mt-1 flex items-center gap-1.5">
                          <button
                            type="button"
                            className="btn-secondary px-2.5"
                            aria-label={`${bound.label} one second earlier (re-renders)`}
                            disabled={trimPending === clip.clip_id || clip.trim.status === 'rendering'}
                            onClick={bound.earlier}
                          >
                            −
                          </button>
                          <span className="num min-w-0 flex-1 text-center text-[15px] font-bold">
                            {fmtClockS(bound.value)}
                          </span>
                          <button
                            type="button"
                            className="btn-secondary px-2.5"
                            aria-label={`${bound.label} one second later (re-renders)`}
                            disabled={trimPending === clip.clip_id || clip.trim.status === 'rendering'}
                            onClick={bound.later}
                          >
                            +
                          </button>
                        </span>
                      </div>
                    ))}
                    <div
                      className="flex flex-col items-center justify-center rounded-[14px] border px-3.5 py-2.5 text-center"
                      style={{ background: 'var(--em-soft)', borderColor: 'var(--em-line)' }}
                    >
                      <span className="text-[10.5px] font-bold uppercase tracking-[.09em]" style={{ color: 'var(--em)' }}>
                        Duration
                      </span>
                      <b className="num text-[19px]" style={{ color: 'var(--em)' }}>
                        {clip.duration.toFixed(0)}s
                      </b>
                    </div>
                  </div>
                  <p className="mt-2 text-[11.5px] text-ink-faint">
                    Trimming an approved clip resets it to <b>pending</b> — it
                    must be approved again before publishing.
                  </p>
                </>
              )}

              <div className="mt-4 overflow-hidden rounded-[14px] border border-ink/10 bg-[var(--panel2)]">
                <div className="flex items-center gap-2 border-b border-ink/10 px-4 py-2.5 text-xs font-bold tracking-wide">
                  Transcript
                  <span className="ml-auto font-medium text-ink-faint">
                    {transcriptLines.length > 0
                      ? 'stored clip text · no word timestamps'
                      : 'no stored text yet'}
                  </span>
                </div>
                {transcriptLines.length > 0 ? (
                  <ul className="max-h-[220px] space-y-1 overflow-y-auto p-2">
                    {transcriptLines.map((line, i) => (
                      <li key={i} className="flex gap-3 rounded-[10px] px-2.5 py-2 text-sm leading-relaxed text-ink-muted">
                        <span className="num shrink-0 pt-0.5 text-[11px] text-ink-faint">
                          {i === 0 && clip.start != null ? fmtClockS(clip.start) : '·'}
                        </span>
                        <span>{line}</span>
                      </li>
                    ))}
                  </ul>
                ) : (
                  <p className="px-4 py-3 text-sm text-ink-muted">
                    No transcript text is stored for this clip yet — generate
                    titles &amp; descriptions above, or write the publish text
                    below. The phone karaoke uses the clip title meanwhile.
                  </p>
                )}
              </div>

              <KeyframeStrip
                item={clip as Clip & WithP1}
                fetchPath={`/api/jobs/${job.id}/clips/${clip.clip_id}/keyframes`}
              />
              <AiTextSection clip={clip} saving={textBusy} onSave={onSaveText} />
              <TrimControls clip={clip} pending={trimPending === clip.clip_id} onTrim={onTrim} />
              <a
                className="btn-secondary mt-3 w-full"
                href={apiUrl('/api/jobs/' + job.id + '/clips/' + clip.clip_id + '/render.log')}
                download="render.log"
              >
                Download render.log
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
            </div>
          </div>
        </section>

        {/* ── Right: AI reviewer ── */}
        <aside className="card p-5">
          <div className="card-head">
            <h2>AI Reviewer</h2>
            <span className="sub">assist mode</span>
          </div>
          <div className="mt-4 flex items-center gap-4">
            <div className="relative h-[104px] w-[104px] shrink-0">
              <svg viewBox="0 0 104 104" className="h-full w-full -rotate-90" aria-hidden>
                <circle cx="52" cy="52" r="45" fill="none" strokeWidth="9" style={{ stroke: 'var(--line2)' }} />
                <circle
                  cx="52"
                  cy="52"
                  r="45"
                  fill="none"
                  strokeWidth="9"
                  strokeLinecap="round"
                  strokeDasharray={ringC}
                  strokeDashoffset={ringC * (1 - Math.max(0, Math.min(100, score100)) / 100)}
                  style={{ stroke: 'var(--em)', transition: 'stroke-dashoffset .8s cubic-bezier(.22,1,.36,1)' }}
                />
              </svg>
              <div className="absolute inset-0 grid place-items-center text-center">
                <span>
                  <b className="stat-num block text-[30px] leading-none">{score100}</b>
                  <span className="num text-[11px] text-ink-muted">/ 100</span>
                </span>
              </div>
            </div>
            <div className="min-w-0">
              <span className={`pg-pill ${verdict.cls}`}>{verdict.label}</span>
              <p className="mt-2 text-sm leading-relaxed text-ink-muted">
                {clip.tags?.reason ||
                  'Composite hook score from the scorer. Sub-scores below explain the ranking — the decision stays yours.'}
              </p>
            </div>
          </div>

          <SubScoreBars item={clip as Clip & WithP1} />
          {clip.tags && <RubricBars tags={clip.tags} />}
          {!clip.sub_scores && !clip.tags?.rubric && (
            <p className="mt-3 text-xs text-ink-muted">
              No sub-scores stored for this clip (scored before P1).
            </p>
          )}
          <p className="mt-3 text-xs leading-relaxed text-ink-muted">
            The reviewer only recommends. It can never approve or publish —
            that decision is always yours.
          </p>

          <PublishControls
            clip={clip}
            pendingKey={publishPending}
            onPublish={onPublish}
            onApproval={onApproval}
            onGoPublish={onGoPublish}
          />

          {approval === 'approved' ? (
            <a className="btn-primary mt-3 w-full" href={clipFileUrl(job.id, clip.clip_id)} download={clip.filename}>
              Download MP4 · 1080×1920
            </a>
          ) : (
            <button
              type="button"
              disabled
              title="Approve this clip first — download unlocks with approval"
              className="btn-secondary mt-3 w-full cursor-not-allowed opacity-50"
            >
              Download MP4 · locked until approved
            </button>
          )}

          {pendingCount > 0 && (
            <button
              type="button"
              className="mt-3 inline-flex min-h-[44px] w-full items-center justify-center gap-2 rounded-[13px] border px-5 font-bold transition hover:-translate-y-px"
              style={{ borderColor: 'var(--em-line)', color: 'var(--em)', background: 'transparent' }}
              onClick={onApproveAll}
            >
              Approve all pending
              <span className="num rounded-full px-2 py-px text-[11px]" style={{ background: 'var(--em)', color: '#04150c' }}>
                {pendingCount}
              </span>
            </button>
          )}
          <p className="num mt-3 text-center text-[11px] text-ink-faint">
            {approval === 'pending' && (<><kbd>A</kbd> approve · <kbd>R</kbd> reject · </>)}<kbd>←</kbd>/<kbd>→</kbd> prev/next clip
          </p>
        </aside>
      </div>

      {/* ── Pending queue (primary) + Approved side + Rejected ── */}
      <div className="mt-5 grid items-start gap-5 xl:grid-cols-[minmax(0,1fr)_320px] 2xl:grid-cols-[minmax(0,1fr)_340px]">
        <div className="min-w-0 space-y-5">
          <section className="card p-5" aria-label="Pending review">
            <div className="flex flex-wrap items-center gap-3">
              <div className="card-head"><h2>Pending review</h2></div>
              <span className="num rounded-full px-2.5 py-1 text-[11px] font-bold" style={{ background: 'rgba(245,184,76,.18)', color: 'var(--amber)' }}>
                {pendingClips.length} awaiting your call
              </span>
              <span className="num ml-auto text-[11.5px] text-ink-muted">{job.clips.length} clips found · ranked by score</span>
            </div>
            {pendingClips.length > 0 ? (
              <div className="mt-4 flex gap-3 overflow-x-auto pb-2">{pendingClips.map(clipCard)}</div>
            ) : (
              <p className="mt-4 text-sm text-ink-muted">Nothing pending — every clip has your decision. Approved clips are on the side panel.</p>
            )}
          </section>

          {rejectedClips.length > 0 && (
            <section className="card p-5" aria-label="Rejected clips">
              <div className="flex flex-wrap items-center gap-3">
                <div className="card-head"><h2>Rejected</h2></div>
                <span className="num rounded-full px-2.5 py-1 text-[11px] font-bold" style={{ background: 'rgba(251,113,133,.15)', color: 'var(--rose)' }}>
                  {rejectedClips.length}
                </span>
                <span className="text-[11.5px] text-ink-muted">Click one to reopen it in the studio and change your mind.</span>
              </div>
              <div className="mt-4 flex gap-3 overflow-x-auto pb-2 opacity-80">{rejectedClips.map(clipCard)}</div>
            </section>
          )}
        </div>

        {/* Approved side — its own panel, apart from the review queue */}
        <aside
          className="card p-5 xl:sticky xl:top-24"
          aria-label="Approved clips"
          style={{ borderColor: 'var(--em-line)', background: 'linear-gradient(180deg, var(--em-soft), transparent 55%)' }}
        >
          <div className="flex flex-wrap items-center gap-3">
            <div className="card-head"><h2>Approved side</h2></div>
            <span className="num rounded-full px-2.5 py-1 text-[11px] font-bold" style={{ background: 'var(--em)', color: '#04150c' }}>
              {approvedClips.length} approved
            </span>
          </div>
          <p className="mt-2 text-[12px] leading-relaxed text-ink-muted">
            Your yes-list, kept apart from pending. Download here, or send
            them out from the Publish Queue — nothing publishes by itself.
          </p>
          {approvedClips.length > 0 ? (
            <ul className="mt-4 space-y-2.5">
              {approvedClips.map(({ c, i }) => (
                <li
                  key={c.clip_id}
                  className="flex items-center gap-3 rounded-[14px] border p-2.5"
                  style={{
                    borderColor: i === index ? 'var(--em)' : 'var(--em-line)',
                    background: 'var(--panel2)',
                  }}
                >
                  <button
                    type="button"
                    onClick={() => onIndex(i)}
                    aria-current={i === index ? 'true' : undefined}
                    aria-label={`Open approved clip ${i + 1}: ${c.title}`}
                    className="flex min-w-0 flex-1 items-center gap-3 text-left"
                  >
                    {c.thumbnail_url ? (
                      <img src={apiUrl(c.thumbnail_url)} alt="" loading="lazy" className="h-[64px] w-[36px] shrink-0 rounded-[8px] object-cover" />
                    ) : (
                      <span className="stage grid h-[64px] w-[36px] shrink-0 place-items-center rounded-[8px]" aria-hidden>
                        <svg viewBox="0 0 24 24" className="h-4 w-4" fill="#3df0ab"><path d="M8 5.5v13l11-6.5z" /></svg>
                      </span>
                    )}
                    <span className="min-w-0 flex-1">
                      <span className="line-clamp-2 block text-[12.5px] font-semibold leading-snug">{c.title}</span>
                      <span className="num mt-1 block text-[11px] text-ink-muted">
                        score {Math.round(c.score * 100)} · {c.duration.toFixed(0)}s
                      </span>
                    </span>
                  </button>
                  <a
                    className="btn-secondary shrink-0 px-3"
                    href={clipFileUrl(job.id, c.clip_id)}
                    download={c.filename}
                    aria-label={`Download approved clip: ${c.title}`}
                  >
                    Download
                  </a>
                </li>
              ))}
            </ul>
          ) : (
            <p className="mt-4 rounded-[14px] border border-dashed border-ink/15 px-4 py-5 text-center text-sm text-ink-muted">
              No approved clips yet — approve one in the studio and it
              lands here, on its own side.
            </p>
          )}
          {onGoPublish && (
            <button type="button" className="btn-primary mt-4 w-full" onClick={onGoPublish}>
              Go to Publish Queue →
            </button>
          )}
        </aside>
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
          {(clip.approval?.status ?? 'pending') === 'approved' ? (
            <a
              className="btn-primary mt-3 w-full"
              href={clipFileUrl(job.id, clip.clip_id)}
              download={clip.filename}
            >
              Download MP4 · 1080×1920
            </a>
          ) : (
            <button
              type="button"
              disabled
              title="Approve this clip first — download unlocks with approval"
              className="btn-secondary mt-3 w-full cursor-not-allowed opacity-50"
            >
              Download MP4 · locked until approved
            </button>
          )}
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

interface Props {
  jobId: string
  onBack: () => void
  onOpenJob?: (job: Job) => void
  /** Merged Jobs & Review page: no back button, studio sits beside rail. */
  embedded?: boolean
  onGoPublish?: () => void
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

export default function JobDetail({ jobId, onBack, onOpenJob, embedded = false, onGoPublish }: Props) {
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
  const [queue, setQueue] = useState<Job[]>([])
  const [clipIndex, setClipIndex] = useState(0)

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
    listJobs().then(setQueue).catch(() => setQueue([]))
  }, [refresh])

  const handlePublish = useCallback(
    async (clipId: string, platform: PublishPlatform) => {
      const previous = job?.clips.find(c => c.clip_id === clipId)?.publish[platform]
      setPublishPending(`${clipId}:${platform}`)
      try {
        setJob(await publishClip(jobId, clipId, platform, previous))
        setError(null)
      } catch (err) {
        setError(err instanceof Error ? err.message : 'Publish request failed')
      } finally {
        setPublishPending(null)
      }
    },
    [jobId, job],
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
    !job.paused && !job.pause_requested &&
    job.step_progress != null &&
    Date.now() - progressMark.current.since >= 10 * 60 * 1000
  const [pauseBusy, setPauseBusy] = useState(false)
  async function togglePause() {
    if (!job || pauseBusy) return
    setPauseBusy(true)
    try {
      const updated = job.pause_requested
        ? await resumeJob(job.id)
        : await pauseJob(job.id)
      setJob(updated)
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Pause/resume failed')
    } finally {
      setPauseBusy(false)
    }
  }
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
  const safeClipIndex = job
    ? Math.max(0, Math.min(clipIndex, job.clips.length - 1))
    : 0

  // Review Studio keys: A approve / R reject (same backend approval
  // call as the buttons), arrows move between clips. Never while
  // typing or with modifiers; theater overlay keeps its own Escape.
  useEffect(() => {
    if (!job || job.status !== 'done' || job.clips.length === 0 || theaterClipId) return
    function onKey(e: KeyboardEvent) {
      if (e.repeat || e.ctrlKey || e.metaKey || e.altKey) return
      if (
        e.target instanceof Element &&
        e.target.closest('input, textarea, select, [contenteditable]')
      ) {
        return
      }
      const clip = job?.clips[safeClipIndex]
      if (!clip) return
      const key = e.key.toLowerCase()
      const decided = (clip.approval?.status ?? 'pending') !== 'pending'
      if (key === 'a' && !decided) void handleApproval(clip.clip_id, 'approved')
      else if (key === 'r' && !decided) void handleApproval(clip.clip_id, 'rejected')
      else if (e.key === 'ArrowLeft') setClipIndex(Math.max(0, safeClipIndex - 1))
      else if (e.key === 'ArrowRight')
        setClipIndex(Math.min((job?.clips.length ?? 1) - 1, safeClipIndex + 1))
      else return
      e.preventDefault()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [job, safeClipIndex, theaterClipId, handleApproval])

  return (
    <section>
      {!embedded && (
        <button type="button" className="btn-secondary" onClick={onBack}>
          ← Job Queue
        </button>
      )}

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
          <div className={`workspace-head ${embedded ? "" : "mt-5"}`}>
            <p className="pg-kicker">Review Studio</p>
            <div className="flex flex-wrap items-center gap-3">
              <h1
                className="pg-title min-w-0 flex-1"
                title={job.source_title || job.source}
              >
                {job.source_title || job.source}
              </h1>
              <StatusBadge status={job.status} step={job.step} />
            </div>
            <p className="num mt-2 text-xs text-ink-muted">
              {job.source_channel ? `${job.source_channel} · ` : ''}
              {job.source_type} · requested {job.options.num_clips} clips ·{' '}
              {new Date(job.created_at * 1000).toLocaleString()}
            </p>
            {job.clips.length > 0 && (
              <p className="mt-3 flex flex-wrap items-center gap-x-4 gap-y-1 text-[11.5px] text-ink-muted">
                <span className="num font-semibold">
                  {job.clips.length} candidate clip{job.clips.length === 1 ? '' : 's'} · ranked by score
                </span>
                <span><i className="mr-1.5 inline-block h-[9px] w-[9px] rounded-[3px]" style={{ background: 'var(--em)' }} />Approved</span>
                <span><i className="mr-1.5 inline-block h-[9px] w-[9px] rounded-[3px]" style={{ background: 'var(--amber)' }} />Pending</span>
                <span><i className="mr-1.5 inline-block h-[9px] w-[9px] rounded-[3px]" style={{ background: 'var(--rose)' }} />Rejected</span>
              </p>
            )}
          </div>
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

          {!(job.status === 'done' && job.clips.length > 0) && (
            <SourceCard job={job} />
          )}

          {(active || job.status === 'failed' || job.status === 'done') && (
            <div className="card mt-5 p-5">
              <div className="flex flex-wrap items-baseline justify-between gap-2">
                <div className="card-head"><h2>Job Queue</h2><span className="sub">one GPU worker</span></div>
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
              {(job.status === 'queued' || job.status === 'running') && (
                <div className="mt-4 flex flex-wrap items-center gap-3">
                  <button
                    type="button"
                    className="btn-secondary"
                    disabled={pauseBusy}
                    onClick={() => void togglePause()}
                  >
                    {pauseBusy ? '…' : job.pause_requested ? 'Resume job' : 'Pause job'}
                  </button>
                  <p className="text-xs text-ink-muted">
                    {job.paused
                      ? 'Paused — GPU is free. Resume continues from the next stage.'
                      : job.pause_requested
                        ? 'Pausing — the current stage finishes first, then the job holds.'
                        : 'Pause holds the job between stages (download → transcribe → score → render).'}
                  </p>
                </div>
              )}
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

          {job.status === 'done' && job.clips.length > 0 && (
            <div className="mt-6">
              <ReviewStudio
                job={job}
                queue={queue}
                index={safeClipIndex}
                onIndex={setClipIndex}
                publishPending={publishPending}
                textBusy={textBusy}
                trimPending={trimPending}
                onTheater={setTheaterClipId}
                onSaveText={handleSaveText}
                onPublish={handlePublish}
                onApproval={handleApproval}
                onApproveAll={() => void handleApproveAll()}
                onTrim={handleTrim}
                sourceCard={<SourceCard job={job} />}
                onOpenJob={onOpenJob}
                onGoPublish={onGoPublish}
                embedded={embedded}
              />
            </div>
          )}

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
