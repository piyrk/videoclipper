import { useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import {
  createUploadJob,
  createYouTubeJob,
  diagnostics,
  getInsights,
  listClients,
  parseYouTubeId,
} from '../api'
import type { Client, Insights, Job } from '../api'

const PATTERN_LABELS: Record<string, string> = {
  question: 'question',
  number: 'number-led',
  statement: 'statement',
}

interface Props {
  onCreated: (job: Job) => void
}

/* Device-saved factory defaults (Settings page writes these keys;
   prototype defaults Hindi / 10 clips / medium when unset). Opt-in
   features are deliberately NOT defaultable — they always start off. */
function savedDefault(key: string): string | null {
  try { return localStorage.getItem(key) } catch { return null }
}

export default function NewJob({ onCreated }: Props) {
  const [mode, setMode] = useState<'youtube' | 'upload'>('youtube')
  const [url, setUrl] = useState('')
  const [file, setFile] = useState<File | null>(null)
  const [numClips, setNumClips] = useState(() => {
    const n = Number(savedDefault('clipper-default-clips'))
    return Number.isFinite(n) && n >= 1 && n <= 25 ? n : 10
  })
  const [model, setModel] = useState(() => savedDefault('clipper-default-model') || 'medium')
  const [language, setLanguage] = useState(() => savedDefault('clipper-default-language') ?? 'hi')
  const [captionTemplate, setCaptionTemplate] = useState('classic')
  const [brandColor, setBrandColor] = useState('#ffff00')
  // Series 4: optional client (workspace). Picking one applies its
  // default caption look — but only until the user changes the look
  // by hand; a manual choice is never overridden by the selector.
  const [clients, setClients] = useState<Client[]>([])
  const [clientId, setClientId] = useState('')
  const lookTouched = useRef(false)
  // Series 3 insight bias: an explicit opt-in, NEVER preselected.
  const [useInsights, setUseInsights] = useState(false)
  // Series 5: what kind of moment to rank for, and whether the job
  // pauses after scoring for a human pick (review, preselected) or
  // renders the top clips end-to-end (auto).
  const [focus, setFocus] = useState<'mixed' | 'comedy' | 'educational'>('mixed')
  const [selectionMode, setSelectionMode] = useState<'review' | 'auto'>('review')
  // Series 7 reviewer agent: Assist is the default; Auto is a
  // deliberate opt-in (still pauses for your Render click — the
  // agent never renders or publishes by itself); Off disables it.
  const [reviewAgent, setReviewAgent] = useState<'assist' | 'auto' | 'off'>('assist')
  // Series 8 interactive clips: explicit opt-ins, NEVER preselected.
  const [punchIn, setPunchIn] = useState(false)
  const [captionEmphasis, setCaptionEmphasis] = useState(false)
  const [captionEmoji, setCaptionEmoji] = useState(false)
  // Series 8 Steps 2+3: same explicit opt-in rule, never preselected.
  const [sfx, setSfx] = useState(false)
  const [hookOverlay, setHookOverlay] = useState(false)
  const [progressBar, setProgressBar] = useState(false)
  const [ctaCard, setCtaCard] = useState(false)
  const [ctaText, setCtaText] = useState('Follow for more')
  const [thumbnailStyle, setThumbnailStyle] = useState<'classic' | 'bold'>('classic')
  // Series 8 Step 5: b-roll overlays + split-screen layout, opt-in.
  const [broll, setBroll] = useState(false)
  const [layout, setLayout] = useState<'standard' | 'face' | 'full' | 'split'>('standard')
  const [insights, setInsights] = useState<Insights | null>(null)
  // VRAM guard: detected GPU memory (GB) from backend diagnostics, null
  // when unknown. Used ONLY to warn — the model choice is never changed
  // automatically and submission is never blocked.
  const [vramGb, setVramGb] = useState<number | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    getInsights()
      .then(setInsights)
      .catch(() => setInsights(null))
    listClients()
      .then(setClients)
      .catch(() => setClients([]))
    diagnostics()
      .then((checks) => {
        const gpu = checks.find((c) => c.name === 'GPU / CUDA')
        setVramGb(gpu?.vram_gb ?? null)
      })
      .catch(() => setVramGb(null))
  }, [])
  const boostPattern = insights?.boost_pattern ?? null

  function pickClient(id: string) {
    setClientId(id)
    const client = clients.find((c) => c.id === id)
    if (client && !lookTouched.current) {
      setCaptionTemplate(client.default_caption_template)
      setBrandColor(client.default_brand_color ?? '#ffff00')
    }
  }

  async function submit(e: FormEvent) {
    e.preventDefault()
    if (!canSubmit) return
    setError(null)
    setBusy(true)
    try {
      const options = {
        num_clips: numClips,
        language: language || null,
        model,
        caption_template: captionTemplate,
        brand_color: brandColor || null,
        use_insights: useInsights && boostPattern !== null,
        focus,
        selection_mode: selectionMode,
        review_agent: reviewAgent,
        punch_in: punchIn,
        caption_emphasis: captionEmphasis,
        caption_emoji: captionEmphasis && captionEmoji,
        sfx,
        hook_overlay: hookOverlay,
        progress_bar: progressBar,
        cta_card: ctaCard,
        cta_text: ctaText.trim() || 'Follow for more',
        thumbnail_style: thumbnailStyle,
        broll,
        layout,
      }
      const job =
        mode === 'youtube'
          ? await createYouTubeJob(url.trim(), options, clientId || null)
          : await createUploadJob(file as File, {
              ...options,
              client_id: clientId || null,
            })
      onCreated(job)
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not create the job')
    } finally {
      setBusy(false)
    }
  }

  const fileError = !file ? null : file.size === 0 ? 'This file is empty. Choose another video.'
    : file.size > 8 * 1024 ** 3 ? 'Choose a video up to 8 GiB.' : null
  const canSubmit = !busy && (mode === 'youtube' ? url.trim().length > 0 : !!file && !fileError)
  const previewId = mode === 'youtube' ? parseYouTubeId(url.trim()) : null

  return (
    <section className="mx-auto grid max-w-5xl items-start gap-5 lg:grid-cols-[minmax(0,1fr)_19rem] lg:gap-8">
      <div className="card min-w-0 overflow-hidden p-5 sm:p-7">
      <p className="pg-kicker">Every source, one queue</p>
      <h1 className="pg-title">New clipping job</h1>
      <p className="pg-lede">
        Paste a podcast or interview link. It joins the queue behind the
        current GPU job — nothing publishes without your approval.
      </p>

      <div className="mt-7 grid grid-cols-2 gap-1 rounded-full border border-ink/10 bg-[var(--panel2)] p-1" role="group" aria-label="Video source">
        <button
          type="button"
          disabled={busy}
          aria-pressed={mode === 'youtube'}
          className="source-option"
          onClick={() => { setMode('youtube'); setError(null) }}
        >
          YouTube URL
        </button>
        <button
          type="button"
          disabled={busy}
          aria-pressed={mode === 'upload'}
          className="source-option"
          onClick={() => { setMode('upload'); setError(null) }}
        >
          Upload a file
        </button>
      </div>

      <form onSubmit={submit} className="mt-6 space-y-5">
        <fieldset disabled={busy} className="min-w-0 space-y-5">
          <div hidden={mode !== 'youtube'}>
            <label htmlFor="url" className="mb-2 block text-sm font-semibold">
              YouTube URL
            </label>
            <input
              id="url"
              type="url"
              autoComplete="url"
              disabled={mode !== 'youtube'}
              required
              placeholder="https://youtube.com/watch?v=…"
              className="field"
              value={url}
              onChange={(e) => { setUrl(e.target.value); setError(null) }}
            />
          </div>
          <div hidden={mode !== 'upload'}>
            <label htmlFor="file" className="mb-2 block text-sm font-semibold">
              Video file
            </label>
            <input
              id="file"
              type="file"
              accept="video/*"
              disabled={mode !== 'upload'}
              aria-describedby="file-info"
              required
              className="field cursor-pointer border-dashed bg-brand-50 py-5 file:mr-3 file:rounded-lg file:border-0 file:bg-brand-800 file:px-3 file:py-2 file:text-white"
              onChange={(e) => { setFile(e.target.files?.[0] ?? null); setError(null) }}
            />
            <p id="file-info" role="status" aria-live="polite" className={fileError ? 'mt-2 text-sm font-medium text-red-950' : 'mt-2 text-sm text-ink-muted'}>
              {fileError || (file ? (file.size / 1024 ** 2).toFixed(1) + ' MiB selected' : 'Maximum file size 8 GiB')}
            </p>
          </div>

        <div className="grid gap-5 sm:grid-cols-2">
          <div>
            <label htmlFor="num_clips" className="mb-1.5 block font-medium">
              Candidates to find
            </label>
            <input
              id="num_clips"
              type="number"
              min={1}
              max={25}
              className="field"
              value={numClips}
              onChange={(e) => setNumClips(Number(e.target.value))}
            />
          </div>
          <div>
            <label htmlFor="language" className="mb-1.5 block font-medium">
              Language
            </label>
            <select
              id="language"
              className="field"
              value={language}
              onChange={(e) => setLanguage(e.target.value)}
            >
              <option value="hi">Hindi</option>
              <option value="en">English</option>
              <option value="">Auto-detect</option>
            </select>
          </div>
        </div>

        <label className="block font-medium">Whisper model
          <select className="field mt-1.5" value={model} onChange={e => setModel(e.target.value)}>
            {['tiny','base','small','medium','large-v3'].map(size => <option key={size} value={size}>{size}</option>)}
          </select>
          <span className="text-sm text-ink-muted">
            <b>medium</b> is the sweet spot for 4GB VRAM. <b>small</b> is
            the fallback; large-v3 is never the default here. GPU-only
            when a GPU is available — never a silent CPU fallback.
          </span>
          {model === 'large-v3' && vramGb != null && vramGb <= 4.5 && (
            <span role="alert" className="mt-2 block rounded-lg border border-amber-300 bg-amber-50 px-3 py-2 text-sm font-medium text-amber-900">
              Warning: large-v3 needs more than {vramGb.toFixed(1)} GB VRAM. On this GPU it
              spills to shared memory and transcription can take hours. Use medium — same
              quality here, far faster. You can still start; your model choice will not be
              changed for you.
            </span>
          )}
          {model === 'medium' && vramGb != null && vramGb <= 4.5 && (
            <span role="alert" className="mt-2 block rounded-lg border border-amber-300 bg-amber-50 px-3 py-2 text-sm font-medium text-amber-900">
              Note: medium is close to this GPU's {vramGb.toFixed(1)} GB VRAM limit. It should
              fit, but close other GPU-heavy apps first — if it spills to shared memory,
              transcription slows down a lot. Small is the safe, fast option.
            </span>
          )}
          {model === 'large-v3' && vramGb == null && (
            <span role="alert" className="mt-2 block rounded-lg border border-amber-300 bg-amber-50 px-3 py-2 text-sm font-medium text-amber-900">
              Note: GPU VRAM could not be detected. large-v3 needs more than 4 GB VRAM — on a
              4 GB GPU it spills to shared memory and transcription can take hours. Medium is
              the safe choice there.
            </span>
          )}
        </label>

        {clients.length > 0 && (
          <div>
            <label htmlFor="client_id" className="mb-1.5 block font-medium">
              Client (optional)
            </label>
            <select
              id="client_id"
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
              Choosing a client applies their default caption style and
              brand colour — unless you change them yourself below.
            </p>
          </div>
        )}

        <div className="grid gap-5 sm:grid-cols-2">
          <div>
            <label htmlFor="caption_template" className="mb-1.5 block font-medium">
              Caption style
            </label>
            <select
              id="caption_template"
              className="field"
              value={captionTemplate}
              onChange={(e) => {
                lookTouched.current = true
                setCaptionTemplate(e.target.value)
              }}
            >
              <option value="classic">Classic — the original look</option>
              <option value="bold">Bold — bigger, boxed, uppercase</option>
              <option value="minimal">Minimal — small and low</option>
            </select>
          </div>
          <div>
            <label htmlFor="brand_color" className="mb-1.5 block font-medium">
              Brand colour
            </label>
            <div className="flex items-center gap-3">
              <input
                id="brand_color"
                type="color"
                className="field h-11 w-16 shrink-0 cursor-pointer p-1"
                value={brandColor}
                onChange={(e) => {
                  lookTouched.current = true
                  setBrandColor(e.target.value)
                }}
              />
              <p className="text-sm text-ink-muted">
                Highlights the energy words in every caption.
              </p>
            </div>
          </div>
        </div>

        <div className="surface-tint">
          <div className="grid gap-4 sm:grid-cols-2">
          <div>
            <label htmlFor="focus" className="mb-1.5 block font-medium">
              Focus
            </label>
            <select
              id="focus"
              className="field"
              value={focus}
              onChange={(e) => setFocus(e.target.value as typeof focus)}
            >
              <option value="mixed">Mixed — best moments of any kind</option>
              <option value="comedy">Comedy — rank funny moments first</option>
              <option value="educational">Educational — rank teaching moments first</option>
            </select>
            <p className="mt-1.5 text-sm text-ink-muted">
              Each candidate is scene-tagged (comedy, insightful, …) and
              re-ranked toward the kind you pick.
            </p>
          </div>
          <div>
            <label htmlFor="selection_mode" className="mb-1.5 block font-medium">
              Selection
            </label>
            <select
              id="selection_mode"
              className="field"
              value={selectionMode}
              onChange={(e) => setSelectionMode(e.target.value as typeof selectionMode)}
            >
              <option value="review">Review — I pick which clips get made</option>
              <option value="auto">Auto — render the top clips directly</option>
            </select>
            <p className="mt-1.5 text-sm text-ink-muted">
              {selectionMode === 'review'
                ? 'The job pauses after scoring with extra candidates — you approve the ones worth rendering.'
                : 'No pause: the top clips are rendered end-to-end, as before.'}
            </p>
          </div>
        </div>

        <div>
          <label htmlFor="review_agent" className="mb-1.5 block font-medium">
            Reviewer agent
          </label>
          <select
            id="review_agent"
            className="field"
            value={reviewAgent}
            disabled={selectionMode !== 'review'}
            onChange={(e) => setReviewAgent(e.target.value as typeof reviewAgent)}
          >
            <option value="assist">Assist — agent verdicts, I confirm (default)</option>
            <option value="auto">Auto — agent picks pre-selected, I still click Render</option>
            <option value="off">Off — no agent, I pick everything</option>
          </select>
          <p className="mt-1.5 text-sm text-ink-muted">
            {selectionMode !== 'review'
              ? 'Only applies in Review selection mode.'
              : reviewAgent === 'assist'
                ? 'Each candidate gets an approve/reject verdict with confidence and a reason. Sure picks come pre-ticked; unsure ones are flagged for your eye. Needs GEMINI_API_KEY on the backend — without it, review works exactly as before.'
                : reviewAgent === 'auto'
                  ? 'The agent’s high-confidence picks come pre-selected when the job pauses. Nothing renders until you click Render, and publishing always stays your click.'
                  : 'No agent call. Candidates are ranked by score, tags and signals only.'}
          </p>
        </div>

        <div>
          <label htmlFor="use_insights" className="flex cursor-pointer items-start gap-2.5">
            <input
              id="use_insights"
              type="checkbox"
              className="mt-0.5 h-4 w-4 shrink-0 accent-[#0bb673]"
              checked={useInsights}
              disabled={boostPattern === null}
              onChange={(e) => setUseInsights(e.target.checked)}
            />
            <span>
              <span className="font-medium">
                Scoring boost<span className="opt-tag">Opt-in</span>
              </span>
              <span className="mt-0.5 block text-sm font-normal text-ink-muted">
                {boostPattern
                  ? `Extra weight on hook strength when ranking candidates — your published clips show ${PATTERN_LABELS[boostPattern]} openings earning the most views (max +25%). Off keeps the balanced score; off unless you tick it.`
                  : 'Extra weight on hook strength when ranking candidates. Not available yet — publish some clips and refresh their stats first, so there is real performance data to learn from.'}
              </span>
            </span>
          </label>
        </div>
        </div>

        <details className="group rounded-[18px] border border-ink/15 bg-paper p-4 sm:p-5">
          <summary className="cursor-pointer rounded-lg py-1 font-semibold text-brand-800 focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-brand-700">Interactive clips, effects, thumbnails and layout <span className="opt-tag">Opt-in</span></summary>
          <p className="mt-1 text-sm text-ink-muted">
            Add polls, tap-to-reveal and quiz overlays to rendered Shorts,
            plus styling that makes clips feel alive. Off renders clean
            captions only — all off unless you tick them.
          </p>
          <div className="mt-3 space-y-3">
            <label htmlFor="punch_in" className="flex cursor-pointer items-start gap-2.5">
              <input
                id="punch_in"
                type="checkbox"
                className="mt-0.5 h-4 w-4 shrink-0 accent-[#0bb673]"
                checked={punchIn}
                onChange={(e) => setPunchIn(e.target.checked)}
              />
              <span>
                <span className="font-medium">Punch-in zooms</span>
                <span className="mt-0.5 block text-sm font-normal text-ink-muted">
                  The frame eases in and out on sentence starts and pauses,
                  anchored on the speaker's face.
                </span>
              </span>
            </label>
            <label htmlFor="caption_emphasis" className="flex cursor-pointer items-start gap-2.5">
              <input
                id="caption_emphasis"
                type="checkbox"
                className="mt-0.5 h-4 w-4 shrink-0 accent-[#0bb673]"
                checked={captionEmphasis}
                onChange={(e) => {
                  setCaptionEmphasis(e.target.checked)
                  if (!e.target.checked) setCaptionEmoji(false)
                }}
              />
              <span>
                <span className="font-medium">Keyword emphasis</span>
                <span className="mt-0.5 block text-sm font-normal text-ink-muted">
                  The strongest word in each caption — a number, a power
                  word — pops in your brand colour.
                </span>
              </span>
            </label>
            <label
              htmlFor="caption_emoji"
              className={`flex items-start gap-2.5 ${captionEmphasis ? 'cursor-pointer' : 'cursor-not-allowed opacity-50'}`}
            >
              <input
                id="caption_emoji"
                type="checkbox"
                className="mt-0.5 h-4 w-4 shrink-0 accent-[#0bb673]"
                checked={captionEmphasis && captionEmoji}
                disabled={!captionEmphasis}
                onChange={(e) => setCaptionEmoji(e.target.checked)}
              />
              <span>
                <span className="font-medium">Emoji accents</span>
                <span className="mt-0.5 block text-sm font-normal text-ink-muted">
                  Adds a small emoji after words like money, fire or idea.
                  Needs keyword emphasis on.
                </span>
              </span>
            </label>
            <label htmlFor="sfx" className="flex cursor-pointer items-start gap-2.5">
              <input
                id="sfx"
                type="checkbox"
                className="mt-0.5 h-4 w-4 shrink-0 accent-[#0bb673]"
                checked={sfx}
                onChange={(e) => setSfx(e.target.checked)}
              />
              <span>
                <span className="font-medium">Sound effects</span>
                <span className="mt-0.5 block text-sm font-normal text-ink-muted">
                  A soft riser at the hook, whooshes on zooms, pops on
                  keywords — quiet, under the speech.
                </span>
              </span>
            </label>
            <label htmlFor="hook_overlay" className="flex cursor-pointer items-start gap-2.5">
              <input
                id="hook_overlay"
                type="checkbox"
                className="mt-0.5 h-4 w-4 shrink-0 accent-[#0bb673]"
                checked={hookOverlay}
                onChange={(e) => setHookOverlay(e.target.checked)}
              />
              <span>
                <span className="font-medium">Hook overlay</span>
                <span className="mt-0.5 block text-sm font-normal text-ink-muted">
                  The clip's hook title as a pill near the top for the
                  first couple of seconds.
                </span>
              </span>
            </label>
            <label htmlFor="progress_bar" className="flex cursor-pointer items-start gap-2.5">
              <input
                id="progress_bar"
                type="checkbox"
                className="mt-0.5 h-4 w-4 shrink-0 accent-[#0bb673]"
                checked={progressBar}
                onChange={(e) => setProgressBar(e.target.checked)}
              />
              <span>
                <span className="font-medium">Progress bar</span>
                <span className="mt-0.5 block text-sm font-normal text-ink-muted">
                  A thin bar along the top edge that fills as the clip
                  plays, in your brand colour.
                </span>
              </span>
            </label>
            <label htmlFor="cta_card" className="flex cursor-pointer items-start gap-2.5">
              <input
                id="cta_card"
                type="checkbox"
                className="mt-0.5 h-4 w-4 shrink-0 accent-[#0bb673]"
                checked={ctaCard}
                onChange={(e) => setCtaCard(e.target.checked)}
              />
              <span>
                <span className="font-medium">CTA card</span>
                <span className="mt-0.5 block text-sm font-normal text-ink-muted">
                  A call-to-action pill above the captions at the end
                  of the clip.
                </span>
              </span>
            </label>
            {ctaCard && (
              <div className="pl-6">
                <label htmlFor="cta_text" className="text-sm font-medium">
                  CTA text
                </label>
                <input
                  id="cta_text"
                  type="text"
                  maxLength={40}
                  value={ctaText}
                  onChange={(e) => setCtaText(e.target.value)}
                  placeholder="Follow for more"
                  className="field mt-1 w-full"
                />
              </div>
            )}
            <div>
              <label htmlFor="thumbnail_style" className="text-sm font-medium">
                Thumbnail style
              </label>
              <select
                id="thumbnail_style"
                value={thumbnailStyle}
                onChange={(e) =>
                  setThumbnailStyle(e.target.value as 'classic' | 'bold')
                }
                className="field mt-1 w-full"
              >
                <option value="classic">Classic — frame + title</option>
                <option value="bold">
                  Bold — face-forward, big hook text, brand frame
                </option>
              </select>
              <span className="mt-0.5 block text-sm font-normal text-ink-muted">
                Bold picks the strongest face frame and puts a short,
                huge hook on a brand-colour pill.
              </span>
            </div>
            <label htmlFor="broll" className="flex cursor-pointer items-start gap-2.5">
              <input
                id="broll"
                type="checkbox"
                className="mt-0.5 h-4 w-4 shrink-0 accent-[#0bb673]"
                checked={broll}
                onChange={(e) => setBroll(e.target.checked)}
              />
              <span>
                <span className="font-medium">B-roll overlays</span>
                <span className="mt-0.5 block text-sm font-normal text-ink-muted">
                  Stock footage pops in when a visual word is spoken —
                  money, city, gym, code… Easiest: drop mp4s into
                  web/backend/data/broll_local/&lt;concept&gt;/ (no key
                  needed). Or set a free PIXABAY_API_KEY /
                  COVERR_API_KEY (or PEXELS_API_KEY) on the backend.
                </span>
              </span>
            </label>
            <div>
              <label htmlFor="layout" className="text-sm font-medium">
                Layout
              </label>
              <select
                id="layout"
                value={layout}
                onChange={(e) =>
                  setLayout(e.target.value as 'standard' | 'face' | 'full' | 'split')
                }
                className="field mt-1 w-full"
              >
                <option value="standard">Auto</option>
                <option value="face">Face</option>
                <option value="full">Full-frame (slides)</option>
                <option value="split">
                  Split-screen — speaker top, b-roll bottom
                </option>
              </select>
              <span className="mt-0.5 block text-sm font-normal text-ink-muted">
                Split puts the speaker in the top half and looping
                b-roll (or a blurred backdrop) below, captions on the
                seam.
              </span>
            </div>
          </div>
        </details>
        </fieldset>
        {previewId && (
          <figure className="stage overflow-hidden p-2.5">
            <img
              src={`https://i.ytimg.com/vi/${previewId}/hqdefault.jpg`}
              alt="Thumbnail of the video that will be clipped"
              className="aspect-video w-full rounded-xl object-cover"
              loading="lazy"
            />
            <figcaption className="px-1.5 pb-1 pt-2.5 font-mono text-xs text-white/70">
              This video will be clipped into Shorts.
            </figcaption>
          </figure>
        )}

        <div className="sticky bottom-2 z-10 -mx-1 mt-6 rounded-[18px] border border-ink/10 bg-[var(--panel2)] p-2.5 shadow-[var(--shadow)] backdrop-blur-md sm:bottom-4 sm:mx-0 sm:p-3">
        {error && (
          <p role="alert" className="mb-2 rounded-lg border border-red-300 bg-red-50 px-4 py-3 text-sm font-medium text-red-950">
            {error}
          </p>
        )}

        <button type="submit" className="btn-primary w-full sm:w-auto sm:min-w-64" disabled={!canSubmit} aria-describedby={fileError && mode === 'upload' ? 'file-info' : undefined}>
          {busy ? (mode === 'upload' ? 'Uploading video…' : 'Starting…') : 'Add to queue'}
        </button>
        </div>
      </form>
      </div>
      <aside aria-label="How clipping works" className="card order-first p-5 lg:sticky lg:top-24 lg:order-none">
        <div className="card-head"><h2>Job Queue</h2><span className="sub">one GPU worker</span></div>
        <p className="mt-2 text-sm leading-relaxed text-ink-muted">
          <b className="text-ink">One GPU worker</b> by design — Whisper{' '}
          <b className="text-ink">medium</b> on the RTX 3050, never
          silently falling back to CPU.
        </p>
        <p className="pg-kicker mt-5">Three simple steps</p>
        <ol className="mt-4 space-y-4 text-sm">
          <li className="flex gap-3"><span aria-hidden className="num flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-[var(--em-soft)] font-semibold" style={{ color: 'var(--em)' }}>1</span><span><strong className="text-ink">Choose a source</strong><span className="mt-0.5 block text-ink-muted">Paste a YouTube link or select a video file.</span></span></li>
          <li className="flex gap-3"><span aria-hidden className="num flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-[var(--em-soft)] font-semibold" style={{ color: 'var(--em)' }}>2</span><span><strong className="text-ink">Find the highlights</strong><span className="mt-0.5 block text-ink-muted">Review clips or choose automatic selection.</span></span></li>
          <li className="flex gap-3"><span aria-hidden className="num flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-[var(--em-soft)] font-semibold" style={{ color: 'var(--em)' }}>3</span><span><strong className="text-ink">Create and share</strong><span className="mt-0.5 block text-ink-muted">Get vertical videos with captions, ready to publish.</span></span></li>
        </ol>
        <p className="safe-note mt-5 text-xs leading-5">
          <b>Your approval is the gate.</b> Pending and rejected clips
          cannot publish, and the reviewer only recommends.
        </p>
      </aside>
    </section>
  )
}
