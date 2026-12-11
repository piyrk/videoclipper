import { useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import {
  createUploadJob,
  createYouTubeJob,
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

export default function NewJob({ onCreated }: Props) {
  const [mode, setMode] = useState<'youtube' | 'upload'>('youtube')
  const [url, setUrl] = useState('')
  const [file, setFile] = useState<File | null>(null)
  const [numClips, setNumClips] = useState(7)
  const [language, setLanguage] = useState('')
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
  // Series 8 interactive clips: explicit opt-ins, NEVER preselected.
  const [punchIn, setPunchIn] = useState(false)
  const [captionEmphasis, setCaptionEmphasis] = useState(false)
  const [captionEmoji, setCaptionEmoji] = useState(false)
  const [insights, setInsights] = useState<Insights | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    getInsights()
      .then(setInsights)
      .catch(() => setInsights(null))
    listClients()
      .then(setClients)
      .catch(() => setClients([]))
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
    setError(null)
    setBusy(true)
    try {
      const options = {
        num_clips: numClips,
        language: language || null,
        caption_template: captionTemplate,
        brand_color: brandColor || null,
        use_insights: useInsights && boostPattern !== null,
        focus,
        selection_mode: selectionMode,
        punch_in: punchIn,
        caption_emphasis: captionEmphasis,
        caption_emoji: captionEmphasis && captionEmoji,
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

  const canSubmit = !busy && (mode === 'youtube' ? url.trim().length > 0 : file !== null)
  const previewId = mode === 'youtube' ? parseYouTubeId(url.trim()) : null

  return (
    <section className="card mx-auto max-w-2xl overflow-hidden p-6 sm:p-8">
      <p className="eyebrow">New job</p>
      <h1 className="mt-2 text-4xl font-bold tracking-tight">
        Turn a long video into Shorts
      </h1>
      <p className="mt-2 text-ink-muted">
        Paste a YouTube link or upload a video. The pipeline downloads it,
        transcribes it, scores the strongest hooks and renders vertical
        9:16 clips with captions.
      </p>

      <div className="mt-6 flex gap-2" role="tablist" aria-label="Source type">
        <button
          type="button"
          role="tab"
          aria-selected={mode === 'youtube'}
          className={mode === 'youtube' ? 'btn-primary' : 'btn-secondary'}
          onClick={() => setMode('youtube')}
        >
          YouTube URL
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={mode === 'upload'}
          className={mode === 'upload' ? 'btn-primary' : 'btn-secondary'}
          onClick={() => setMode('upload')}
        >
          Upload a file
        </button>
      </div>

      <form onSubmit={submit} className="mt-6 space-y-5">
        {mode === 'youtube' ? (
          <div>
            <label htmlFor="url" className="mb-1.5 block font-medium">
              YouTube URL
            </label>
            <input
              id="url"
              type="url"
              required
              placeholder="https://www.youtube.com/watch?v=…"
              className="field"
              value={url}
              onChange={(e) => setUrl(e.target.value)}
            />
          </div>
        ) : (
          <div>
            <label htmlFor="file" className="mb-1.5 block font-medium">
              Video file
            </label>
            <input
              id="file"
              type="file"
              accept="video/*"
              required
              className="field"
              onChange={(e) => setFile(e.target.files?.[0] ?? null)}
            />
          </div>
        )}

        <div className="grid gap-5 sm:grid-cols-2">
          <div>
            <label htmlFor="num_clips" className="mb-1.5 block font-medium">
              Number of clips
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
              <option value="">Auto-detect</option>
              <option value="en">English</option>
              <option value="hi">Hindi</option>
            </select>
          </div>
        </div>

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
          <div className="grid gap-5 sm:grid-cols-2">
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
          <label htmlFor="use_insights" className="flex cursor-pointer items-start gap-2.5">
            <input
              id="use_insights"
              type="checkbox"
              className="mt-0.5 h-4 w-4 shrink-0 accent-brand-700"
              checked={useInsights}
              disabled={boostPattern === null}
              onChange={(e) => setUseInsights(e.target.checked)}
            />
            <span>
              <span className="font-medium">Use performance insights</span>
              <span className="mt-0.5 block text-sm font-normal text-ink-muted">
                {boostPattern
                  ? `Your published clips show ${PATTERN_LABELS[boostPattern]} openings earning the most views. Ticking this biases this job's scoring toward them (max +25%). Off unless you tick it.`
                  : 'Not available yet — publish some clips and refresh their stats first, so there is real performance data to learn from.'}
              </span>
            </span>
          </label>
        </div>
        </div>

        <div className="surface-tint">
          <p className="eyebrow">Interactive</p>
          <p className="mt-1 text-sm text-ink-muted">
            Optional styling that makes clips feel alive. All off unless
            you tick them.
          </p>
          <div className="mt-3 space-y-3">
            <label htmlFor="punch_in" className="flex cursor-pointer items-start gap-2.5">
              <input
                id="punch_in"
                type="checkbox"
                className="mt-0.5 h-4 w-4 shrink-0 accent-brand-700"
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
                className="mt-0.5 h-4 w-4 shrink-0 accent-brand-700"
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
                className="mt-0.5 h-4 w-4 shrink-0 accent-brand-700"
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
          </div>
        </div>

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

        {error && (
          <p role="alert" className="rounded-lg bg-red-50 px-4 py-3 text-red-800">
            {error}
          </p>
        )}

        <button type="submit" className="btn-primary w-full" disabled={!canSubmit}>
          {busy ? 'Starting…' : 'Start clipping'}
        </button>
      </form>
    </section>
  )
}
