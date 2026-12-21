import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import type { CSSProperties, ReactNode } from 'react'
import { apiUrl, clipFileUrl, diagnostics, getInsights, listClients, listJobs, listMonitors } from '../api'
import type { Diagnostic, Insights, Job } from '../api'
import { PROMO_INSTAGRAM, PROMO_YOUTUBE, instagramEmbed, youtubeId } from '../promoVideo'

/* Dashboard — ported 1:1 from the approved prototype
 * (clipper-factory-ui-prototype/dashboard.html): pure-black full-bleed
 * scroll story, sunrise tokens panel #10130f / panel2 #191d16, ink
 * #fbfbf4, muted #bcc9b8, faint #97a892, emerald #14d98c, gold
 * #f2c14e, radius 14px, Bricolage /
 * Host / JetBrains. Prototype mock numbers are replaced by real API
 * data (jobs / diagnostics / insights) with honest empty states;
 * approval + opt-in behaviour is untouched (this page only reads). */

const DISPLAY = '"Bricolage Grotesque","Host Grotesk",sans-serif'
const BODY = '"Host Grotesk",system-ui,-apple-system,sans-serif'
const MONO = '"JetBrains Mono",ui-monospace,monospace'
const EASE = 'cubic-bezier(.22,.8,.3,1)'
const LINE = 'rgba(255,255,255,.08)'
const LINE2 = 'rgba(255,255,255,.15)'

function useReducedMotion(): boolean {
  const [reduced] = useState(
    () =>
      typeof window !== 'undefined' &&
      window.matchMedia('(prefers-reduced-motion: reduce)').matches,
  )
  return reduced
}

/** Scroll-reveal wrapper: adds .in when the block enters the viewport.
 * Reduced-motion users get the content immediately (CSS handles it);
 * without IntersectionObserver the content is shown at once.
 * (Exported for Pages.tsx — behaviour unchanged.) */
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

/** Prototype reveal: opacity + translateY(16px) + blur(6px), .6s ease.
 * Adds .in so word-split headings / kicker lines inside can key off it. */
function DashReveal({
  children,
  className = '',
  delayMs = 0,
}: {
  children: ReactNode
  className?: string
  delayMs?: number
}) {
  const reduced = useReducedMotion()
  const ref = useRef<HTMLDivElement>(null)
  const [inView, setInView] = useState(reduced)
  useEffect(() => {
    const el = ref.current
    if (!el || reduced) return
    if (typeof IntersectionObserver === 'undefined') {
      setInView(true)
      return
    }
    const io = new IntersectionObserver(
      (entries) => {
        for (const e of entries) {
          if (e.isIntersecting) {
            setInView(true)
            io.disconnect()
          }
        }
      },
      { threshold: 0.25 },
    )
    io.observe(el)
    return () => io.disconnect()
  }, [reduced])
  return (
    <div
      ref={ref}
      className={`${inView ? 'in' : ''} ${className}`}
      style={{
        opacity: inView ? 1 : 0,
        transform: inView ? 'none' : 'translateY(10px)',
        filter: 'none',
        transition: `opacity .6s ${EASE} ${delayMs}ms, transform .6s ${EASE} ${delayMs}ms, filter .6s ${EASE} ${delayMs}ms`,
      }}
    >
      {children}
    </div>
  )
}

/** Count-up number (prototype: 1.2s ease-out cubic on reveal). When the
 * real value arrives/changes after reveal it counts to the new value. */
function CountUp({ value, className = '' }: { value: number; className?: string }) {
  const reduced = useReducedMotion()
  const ref = useRef<HTMLSpanElement>(null)
  const [shown, setShown] = useState(0)
  const [inView, setInView] = useState(false)
  const shownRef = useRef(0)
  useEffect(() => {
    const el = ref.current
    if (!el) return
    if (reduced || typeof IntersectionObserver === 'undefined') {
      setInView(true)
      return
    }
    const io = new IntersectionObserver(
      (entries) => {
        for (const e of entries) {
          if (e.isIntersecting) {
            setInView(true)
            io.disconnect()
          }
        }
      },
      { threshold: 0.25 },
    )
    io.observe(el)
    return () => io.disconnect()
  }, [reduced])
  useEffect(() => {
    if (!inView) return
    if (reduced || value === 0) {
      shownRef.current = value
      setShown(value)
      return
    }
    const from = shownRef.current
    if (from === value) return
    let raf = 0
    let t0: number | null = null
    const frame = (ts: number) => {
      if (t0 === null) t0 = ts
      const p = Math.min(1, (ts - t0) / 1200)
      const e = 1 - Math.pow(1 - p, 3)
      const v = Math.round(from + (value - from) * e)
      shownRef.current = v
      setShown(v)
      if (p < 1) raf = requestAnimationFrame(frame)
    }
    raf = requestAnimationFrame(frame)
    return () => cancelAnimationFrame(raf)
  }, [inView, value, reduced])
  return (
    <span ref={ref} className={className}>
      {shown.toLocaleString()}
    </span>
  )
}

/** Word-level karaoke highlight (hero caption + captions tile). */
function Karaoke({
  words,
  stepMs,
  className = '',
  style,
  dimOpacity = 0.42,
}: {
  words: string[]
  stepMs: number
  className?: string
  style?: CSSProperties
  dimOpacity?: number
}) {
  const reduced = useReducedMotion()
  const [active, setActive] = useState(0)
  const key = words.join(' ')
  useEffect(() => {
    setActive(0)
    if (reduced || words.length < 2) return
    const t = setInterval(
      () => setActive((i) => (i + 1) % words.length),
      stepMs,
    )
    return () => clearInterval(t)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, stepMs, reduced])
  return (
    <p className={className} style={style}>
      {words.map((w, i) => (
        <span key={`${w}-${i}`}>
          <span
            style={{
              opacity: reduced || i === active ? 1 : dimOpacity,
              color: reduced || i === active ? '#14d98c' : undefined,
              transition: 'opacity .18s, color .18s',
            }}
          >
            {w}
          </span>
          {i < words.length - 1 ? ' ' : ''}
        </span>
      ))}
    </p>
  )
}

/** Prototype h2 word-split: each word rises in, 55ms apart, once the
 * enclosing DashReveal gains .in. */
function Words({ text }: { text: string }) {
  const reduced = useReducedMotion()
  return (
    <>
      {text.split(/\s+/).map((w, i) => (
        <span key={`${w}-${i}`}>
          <span
            className={
              reduced
                ? 'inline-block'
                : 'inline-block opacity-0 [transform:translateY(8px)] [.in_&]:opacity-100 [.in_&]:[transform:none]'
            }
            style={{
              transition: `opacity .5s ${EASE} ${i * 55}ms, transform .5s ${EASE} ${i * 55}ms`,
            }}
          >
            {w}
          </span>
          {i < text.split(/\s+/).length - 1 ? ' ' : ''}
        </span>
      ))}
    </>
  )
}

function SecHead({
  kicker,
  title,
  lede,
}: {
  kicker: string
  title: string
  lede: string
}) {
  return (
    <DashReveal className="mb-10">
      <p className="mb-2.5 flex items-center gap-3.5 text-[13px] font-semibold text-[#f2c14e]">
        {kicker}
        <span
          aria-hidden
          className="h-px w-[72px] origin-left scale-x-0 bg-[#14d98c] transition-transform duration-700 [.in_&]:scale-x-100"
          style={{ transitionDelay: '.15s', transitionTimingFunction: EASE }}
        />
      </p>
      <h2
        className="text-[clamp(28px,3.6vw,40px)] font-bold leading-[1.12] tracking-[-0.02em]"
        style={{ fontFamily: DISPLAY }}
      >
        <Words text={title} />
      </h2>
      <p className="mt-3.5 max-w-[62ch] text-[#bcc9b8]">{lede}</p>
    </DashReveal>
  )
}

/* Promo film: the vertical promo live on Instagram (@gtaalone),
 * embedded so it plays right here. Once the 16:9 film is on YouTube
 * and its link is pasted (saved in this browser) or set as
 * PROMO_YOUTUBE in src/promoVideo.ts, that embed takes over. */
function PromoVideo() {
  const [saved, setSaved] = useState(() => {
    try { return localStorage.getItem('clipper-promo-youtube') || '' } catch { return '' }
  })
  const [draft, setDraft] = useState('')
  const id = youtubeId(saved) || youtubeId(PROMO_YOUTUBE)
  const ig = instagramEmbed(PROMO_INSTAGRAM)
  const save = () => {
    const v = draft.trim()
    if (!youtubeId(v)) return
    try { localStorage.setItem('clipper-promo-youtube', v) } catch { /* private mode */ }
    setSaved(v); setDraft('')
  }
  const pasteBox = (
    <span className="flex w-full max-w-[520px] flex-wrap justify-center gap-2">
      <input
        value={draft}
        onChange={(e) => setDraft(e.target.value)}
        onKeyDown={(e) => { if (e.key === 'Enter') save() }}
        placeholder="Paste YouTube link or video ID"
        className="min-w-0 flex-1 rounded-[8px] border border-[rgba(255,255,255,0.15)] bg-black/40 px-3.5 py-2.5 text-sm text-[#fbfbf4] outline-none focus:border-[#14d98c]"
      />
      <button type="button" onClick={save} disabled={!youtubeId(draft)}
        className="rounded-[8px] bg-[#14d98c] px-4 py-2.5 text-sm font-semibold text-[#04150c] disabled:opacity-45">
        Show video
      </button>
    </span>
  )
  if (id) {
    return (
      <div className="overflow-hidden rounded-[14px] border border-[rgba(255,255,255,0.08)] bg-[#10130f]">
        <div className="relative aspect-video w-full">
          <iframe
            className="absolute inset-0 h-full w-full"
            src={`https://www.youtube-nocookie.com/embed/${id}?rel=0`}
            title="Universal Clipper — promo film"
            allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture"
            allowFullScreen
            loading="lazy"
          />
        </div>
      </div>
    )
  }
  return (
    <div className="overflow-hidden rounded-[14px] border border-[rgba(255,255,255,0.08)] bg-[#10130f]">
      <div className="grid grid-cols-[minmax(0,420px)_1fr] items-stretch max-[760px]:grid-cols-1">
        <div className="relative mx-auto aspect-[9/16] max-h-[640px] w-full max-w-[400px] max-[760px]:max-w-[340px]">
          <iframe
            className="absolute inset-0 h-full w-full border-0"
            src={ig}
            title="Universal Clipper — promo film on Instagram"
            allow="autoplay; clipboard-write; encrypted-media; picture-in-picture"
            allowFullScreen
            loading="lazy"
            scrolling="no"
          />
        </div>
        <div className="flex flex-col items-start justify-center gap-4 px-8 py-8 max-[760px]:items-center max-[760px]:px-6 max-[760px]:text-center">
          <p className="m-0 text-[12px] font-semibold uppercase tracking-[0.14em] text-[#14d98c]">Live on Instagram</p>
          <p className="m-0 max-w-[46ch] text-[#bcc9b8]">
            The promo film is playing right here — the same reel that is
            live on <span className="text-[#fbfbf4]">@gtaalone</span>. Podcast
            in, AI scores, you approve, it publishes.
          </p>
          <a
            href={PROMO_INSTAGRAM}
            target="_blank"
            rel="noreferrer"
            className="rounded-[8px] bg-[#14d98c] px-4 py-2.5 text-sm font-semibold text-[#04150c] no-underline"
          >
            Open reel on Instagram ↗
          </a>
          <p className="m-0 max-w-[46ch] text-sm text-[#8fa08b]">
            Uploaded the 16:9 film to YouTube? Paste the link and it
            takes over this section.
          </p>
          {pasteBox}
        </div>
      </div>
    </div>
  )
}

const BTN =
  'inline-flex items-center justify-center gap-2 rounded-[8px] border border-transparent px-[18px] py-[10px] text-sm font-semibold no-underline transition-[background-color,border-color,transform] duration-[180ms] active:scale-[0.98] disabled:cursor-not-allowed disabled:opacity-45 disabled:active:scale-100'
const BTN_PRIMARY = `${BTN} bg-[#14d98c] text-[#04150c] shadow-[0_8px_24px_rgba(20,217,140,0.18)] hover:bg-[#2fe39c]`
const BTN_GHOST = `${BTN} border-[rgba(255,255,255,0.15)] bg-transparent text-[#fbfbf4] hover:border-[rgba(255,255,255,0.32)]`
const WRAP = 'mx-auto w-full max-w-[1180px] px-6 max-[640px]:px-[18px]'
const PANEL =
  'rounded-[14px] border border-[rgba(255,255,255,0.08)] bg-[#10130f]'

function BarRow({
  label,
  value,
  animate = true,
}: {
  label: string
  value: number | null
  animate?: boolean
}) {
  const reduced = useReducedMotion()
  const [w, setW] = useState(0)
  useEffect(() => {
    if (value === null) {
      setW(0)
      return
    }
    if (reduced || !animate) {
      setW(value)
      return
    }
    const t = setTimeout(() => setW(value), 250)
    return () => clearTimeout(t)
  }, [value, animate, reduced])
  return (
    <div className="grid grid-cols-[104px_1fr_30px] items-center gap-2.5 text-[12.5px] text-[#bcc9b8] max-[640px]:grid-cols-[92px_1fr_28px]">
      <span>{label}</span>
      <span className="block h-[5px] overflow-hidden rounded-[3px] bg-[rgba(255,255,255,0.09)]">
        <span
          className="block h-full rounded-[3px] bg-[#14d98c]"
          style={{
            width: `${Math.max(0, Math.min(100, w))}%`,
            transition: `width 1s ${EASE}`,
          }}
        />
      </span>
      <span
        className="text-right text-[#fbfbf4]"
        style={{ fontFamily: MONO, fontVariantNumeric: 'tabular-nums' }}
      >
        {value === null ? '—' : Math.round(value)}
      </span>
    </div>
  )
}

/* ── How it works: the prototype's exact seven steps ────────────────── */
const WAVE = [34, 52, 70, 44, 82, 60, 38, 74, 90, 56, 42, 68, 84, 48, 62, 78, 40, 58, 72, 46]
const MOMENT =
  'flex items-center gap-3.5 rounded-[10px] border border-[rgba(255,255,255,0.08)] bg-[#10130f] px-4 py-3 max-[640px]:gap-2.5 max-[640px]:px-3 max-[640px]:py-[9px]'

interface Step {
  t: string
  d: string
  h: string
  p: string
  demo: ReactNode
}

const STEPS: Step[] = [
  {
    t: 'Podcast link',
    d: 'Paste a YouTube URL or drop a file',
    h: 'Start with a link, not a timeline',
    p: 'Paste a podcast or interview URL — or drop a local recording. Clipper downloads it once, keeps the source, and queues the job. Up to 8 GiB per file.',
    demo: (
      <div className="flex items-center gap-2.5 rounded-[8px] border border-[rgba(255,255,255,0.15)] bg-[#10130f] px-3.5 py-[11px] text-[13.5px] text-[#bcc9b8] max-[640px]:px-[11px] max-[640px]:py-[9px] max-[640px]:text-[12.5px]">
        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="#14d98c" strokeWidth="2" strokeLinecap="round" aria-hidden className="flex-none">
          <path d="M10 14a5 5 0 0 0 7 0l3-3a5 5 0 0 0-7-7l-1.7 1.7" />
          <path d="M14 10a5 5 0 0 0-7 0l-3 3a5 5 0 0 0 7 7l1.7-1.7" />
        </svg>
        <span className="overflow-hidden text-ellipsis whitespace-nowrap text-[#fbfbf4]" style={{ fontFamily: MONO }}>
          youtube.com/watch?v=founder-table-ep42
        </span>
        <span className="ml-auto" style={{ fontFamily: MONO }}>1:58:24</span>
      </div>
    ),
  },
  {
    t: 'Transcribe',
    d: 'Whisper medium on your GPU',
    h: 'Every word, timestamped',
    p: 'Whisper medium transcribes on the RTX 3050 — GPU only, never a silent CPU fallback. Word-level timestamps power the karaoke captions later. Live progress, cancellable any time.',
    demo: (
      <>
        <div className="flex h-14 items-center gap-[3px] max-[1020px]:h-[38px]" aria-hidden>
          {WAVE.map((h, i) => (
            <i
              key={i}
              className="min-h-[4px] flex-1 rounded-[2px] bg-[rgba(20,217,140,0.5)]"
              style={{ height: `${h}%` }}
            />
          ))}
        </div>
        <div className="mt-4 grid gap-2 text-sm max-[1020px]:gap-[5px] max-[1020px]:text-[13px]">
          <div className="text-[#97a892]">
            <span className="mr-2.5 text-xs text-[#14d98c]" style={{ fontFamily: MONO }}>11:58</span>
            …aur phir humne pricing badal di
          </div>
          <div className="text-[#fbfbf4]">
            <span className="mr-2.5 text-xs text-[#14d98c]" style={{ fontFamily: MONO }}>12:04</span>
            Pehle sau customers doston se nahi aate
          </div>
          <div className="text-[#97a892]">
            <span className="mr-2.5 text-xs text-[#14d98c]" style={{ fontFamily: MONO }}>12:11</span>
            strangers se aate hain, hamesha
          </div>
        </div>
      </>
    ),
  },
  {
    t: 'AI finds moments',
    d: 'Hooks, stories, complete thoughts',
    h: 'Moments that stand alone',
    p: 'Scoring looks for strong openings, stories, surprising claims and complete thoughts — and rejects mid-sentence starts, long silences and near-duplicate moments.',
    demo: (
      <div className="grid gap-2.5">
        {[
          ['92', '“Pehle sau customers…”', '12:04 · 48s · complete thought', 'Hook'],
          ['88', '“Pricing galti jo sab karte hain”', '31:40 · 41s · educational', 'Lesson'],
          ['85', '“Indore se shuru kiya tha”', '47:12 · 56s · story', 'Story'],
        ].map(([sc, mt, md, tag]) => (
          <div key={sc} className={MOMENT}>
            <span className="min-w-[38px] text-xl font-extrabold text-[#14d98c]" style={{ fontFamily: DISPLAY }}>{sc}</span>
            <span>
              <span className="text-sm font-semibold">{mt}</span>
              <br />
              <span className="text-[12.5px] text-[#97a892]">{md}</span>
            </span>
            <span className="ml-auto whitespace-nowrap rounded-[6px] border border-[rgba(255,255,255,0.15)] px-[9px] py-[3px] text-[11.5px] text-[#bcc9b8] max-[640px]:hidden">{tag}</span>
          </div>
        ))}
      </div>
    ),
  },
  {
    t: 'Reviewer scores',
    d: 'Gemini explains each verdict',
    h: 'A second opinion, with reasons',
    p: 'The AI reviewer reads each candidate and scores hook, context, interestingness, emotion and delivery — then explains its approve/reject recommendation in one line. Assist mode: it advises, never decides.',
    demo: (
      <>
        <div className="grid gap-[9px]">
          <BarRow label="Hook" value={96} animate={false} />
          <BarRow label="Context" value={90} animate={false} />
          <BarRow label="Emotion" value={85} animate={false} />
        </div>
        <p className="mb-0 mt-4 text-[13.5px]">
          “Opens on a claim, lands the payoff, needs no earlier context.”
        </p>
      </>
    ),
  },
  {
    t: 'You approve',
    d: 'The human gate',
    h: 'Nothing moves without you',
    p: 'Review clips fast — preview, transcript, score, reason. Approve, reject, or trim. Approval is stored with a timestamp and enforced by the backend: pending or rejected clips return 403 on publish.',
    demo: (
      <div className="flex items-center gap-4">
        <span className="grid h-[58px] w-[58px] flex-none place-items-center rounded-full border-2 border-[#14d98c] text-[#14d98c] max-[1020px]:h-[46px] max-[1020px]:w-[46px]">
          <svg width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round" aria-hidden>
            <path d="M4 12.5 9.5 18 20 6.5" />
          </svg>
        </span>
        <span>
          <b>Approved by you</b>
          <br />
          <span className="text-[13px] text-[#97a892]">Backend state: approved · ready to publish</span>
        </span>
      </div>
    ),
  },
  {
    t: 'Render 9:16',
    d: '1080×1920, captions, branding',
    h: 'Rendered like a channel, not a crop',
    p: 'Face-aware vertical framing, karaoke captions in the safe zone, consistent branding, normalised audio. Editing a rendered clip sends it back to pending — approval never carries over silently.',
    demo: (
      <div className="grid grid-cols-3 gap-3 max-[640px]:grid-cols-2 max-[640px]:gap-2">
        {[
          ['1080×1920', '9:16 vertical'],
          ['30 fps', 'H.264 MP4'],
          ['35–75s', 'Target duration'],
        ].map(([v, k], i) => (
          <div
            key={v}
            className={`rounded-[10px] border border-[rgba(255,255,255,0.08)] bg-[#10130f] p-3.5 max-[640px]:px-3 max-[640px]:py-2.5 ${i === 2 ? 'max-[640px]:col-span-2' : ''}`}
          >
            <div className="whitespace-nowrap text-xl font-extrabold max-[640px]:text-[17px]" style={{ fontFamily: DISPLAY }}>{v}</div>
            <div className="mt-0.5 whitespace-nowrap text-xs text-[#97a892] max-[640px]:text-[11px]">{k}</div>
          </div>
        ))}
      </div>
    ),
  },
  {
    t: 'Publish',
    d: 'Only what you approved',
    h: 'Out the door, on your word',
    p: 'Approved clips publish to YouTube Shorts or Instagram, now or on your schedule, with title and hashtag suggestions you can edit. Upload history is kept; duplicates are blocked.',
    demo: (
      <div className="grid gap-2.5">
        {[
          ['YT', 'YouTube Shorts', 'Private first, or scheduled'],
          ['IG', 'Instagram Reel', 'Same approved file'],
        ].map(([sc, mt, md]) => (
          <div key={sc} className={MOMENT}>
            <span className="min-w-[38px] text-[15px] font-extrabold text-[#14d98c]" style={{ fontFamily: DISPLAY }}>{sc}</span>
            <span>
              <span className="text-sm font-semibold">{mt}</span>
              <br />
              <span className="text-[12.5px] text-[#97a892]">{md}</span>
            </span>
            <span className="ml-auto whitespace-nowrap rounded-[6px] border border-[rgba(255,255,255,0.15)] px-[9px] py-[3px] text-[11.5px] text-[#bcc9b8] max-[640px]:hidden">Ready</span>
          </div>
        ))}
      </div>
    ),
  },
]

const TICKER = [
  'Podcast in', 'AI scores', 'You approve', '9:16 render',
  'Publish', '5–10 / day', 'RTX 3050', 'You approve, it grows',
]

const DEMO_KBD_CLIPS = [
  { t: '“Strangers se aate hain, doston se nahi”', m: 'Clip 02 · score 88 · 41s' },
  { t: '“Pricing galti jo sab karte hain”', m: 'Clip 03 · score 85 · 56s' },
  { t: '“Indore se shuru kiya tha, bina funding”', m: 'Clip 04 · score 83 · 49s' },
  { t: '“Haar woh hai jo ruk gaya”', m: 'Clip 05 · score 91 · 38s' },
]

export type DashPage = 'review' | 'new' | 'monitors' | 'insights' | 'clients' | 'publish' | 'live' | 'settings'

interface Props {
  onNewJob: () => void
  onOpenJob: (job: Job) => void
  onOpenReview: () => void
  onNavigate?: (page: DashPage) => void
}

export default function Dashboard({ onNewJob, onOpenJob, onOpenReview, onNavigate }: Props) {
  const reduced = useReducedMotion()
  const [jobs, setJobs] = useState<Job[] | null>(null)
  const [gpu, setGpu] = useState<Diagnostic | null>(null)
  const [gpuChecked, setGpuChecked] = useState(false)
  const [insights, setInsights] = useState<Insights | null>(null)
  const [monitorCount, setMonitorCount] = useState<number | null>(null)
  const [clientCount, setClientCount] = useState<number | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [step, setStep] = useState(0)
  const [auto, setAuto] = useState(!reduced)
  const [pinned, setPinned] = useState(false)
  const [gate, setGate] = useState<'pending' | 'approved' | 'rejected' | 'published'>('pending')
  const [kbdIdx, setKbdIdx] = useState(0)
  const [kbdMsg, setKbdMsg] = useState<string | null>(null)
  const [clock, setClock] = useState(0)
  // Full-bleed breakout measured from the actual parent (App <main>
  // padding / any container), so no horizontal overflow at any width.
  const [bleed, setBleed] = useState<{ ml: number; mt: number; mb: number; w: number | null; nav: number }>(
    { ml: 0, mt: 0, mb: 0, w: null, nav: 60 },
  )
  const rootRef = useRef<HTMLDivElement>(null)
  const storyRef = useRef<HTMLElement>(null)
  const heroCopyRef = useRef<HTMLDivElement>(null)
  const stageRef = useRef<HTMLDivElement>(null)
  const tickerRef = useRef<HTMLDivElement>(null)
  const progressRef = useRef<HTMLDivElement>(null)
  const panelRef = useRef<HTMLDivElement>(null)
  const railRef = useRef<HTMLSpanElement>(null)
  const heroVideoRef = useRef<HTMLVideoElement>(null)
  const bleedMlRef = useRef(0)
  const scrollIdxRef = useRef<number | null>(null)
  const stepRef = useRef(0)
  useEffect(() => {
    stepRef.current = step
  }, [step])

  useEffect(() => {
    let live = true
    let loaded = false
    let tick = 0
    const load = () => {
      if (document.hidden) return
      tick += 1
      listJobs()
        .then((js) => {
          if (!live) return
          loaded = true
          setJobs(js)
          setError(null)
        })
        .catch((e) => {
          // Keep the last good pipeline on a transient poll failure;
          // only the first load surfaces the honest error banner.
          if (live && !loaded)
            setError(e instanceof Error ? e.message : String(e))
        })
      if (tick % 3 !== 1) return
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
      listMonitors()
        .then((m) => live && setMonitorCount(m.length))
        .catch(() => live && setMonitorCount(null))
      listClients()
        .then((c) => live && setClientCount(c.length))
        .catch(() => live && setClientCount(null))
    }
    load()
    const timer = setInterval(load, 5000)
    return () => {
      live = false
      clearInterval(timer)
    }
  }, [])

  /* Break out of the App container to full-bleed black, and learn the
   * real sticky-header height so the pinned story sits below it. */
  useLayoutEffect(() => {
    const measure = () => {
      const root = rootRef.current
      const parent = root?.parentElement
      if (!root || !parent) return
      const cs = getComputedStyle(parent)
      const rect = root.getBoundingClientRect()
      const naturalLeft = rect.left + window.scrollX - bleedMlRef.current
      const ml = -naturalLeft
      bleedMlRef.current = ml
      const header = document.querySelector('header')
      setBleed({
        ml,
        mt: -(parseFloat(cs.paddingTop) || 0),
        mb: -(parseFloat(cs.paddingBottom) || 0),
        w: document.documentElement.clientWidth,
        nav: header ? header.getBoundingClientRect().height : 60,
      })
    }
    measure()
    document.fonts?.ready.then(measure).catch(() => undefined)
    window.addEventListener('resize', measure)
    return () => window.removeEventListener('resize', measure)
  }, [])

  const isPinned = () =>
    (window.innerWidth > 1020 && window.innerHeight >= 560) ||
    (window.innerWidth <= 1020 && window.innerHeight >= 620)

  /* Scroll engine: progress bar, hero parallax, ticker velocity and
   * the pinned How-it-works steps (7 equal segments + hysteresis). */
  useEffect(() => {
    let ticking = false
    let lastY = window.scrollY || 0
    let lastPinned = isPinned()
    setPinned(lastPinned)
    const update = () => {
      ticking = false
      const y = window.scrollY || 0
      const max = document.documentElement.scrollHeight - window.innerHeight
      if (progressRef.current) {
        progressRef.current.style.transform = `scaleX(${max > 0 ? y / max : 0})`
      }
      if (!reduced) {
        const hp = Math.max(0, Math.min(1, y / Math.max(1, window.innerHeight)))
        if (heroCopyRef.current) {
          heroCopyRef.current.style.transform = `translateY(${hp * -26}px)`
          heroCopyRef.current.style.opacity = String(1 - hp * 0.35)
        }
        if (stageRef.current) {
          stageRef.current.style.transform = `translateY(${hp * 34}px) scale(${1 - hp * 0.025})`
        }
      }
      const track = tickerRef.current as (HTMLDivElement & { _v?: number }) | null
      if (track) track._v = (track._v ?? 0) + Math.max(-14, Math.min(14, (y - lastY) * 0.08))
      lastY = y
      if (isPinned() && storyRef.current) {
        const r = storyRef.current.getBoundingClientRect()
        const total = storyRef.current.offsetHeight - window.innerHeight
        if (total > 0) {
          const p = Math.max(0, Math.min(1, -r.top / total))
          const raw = Math.max(0, Math.min(STEPS.length - 1, Math.floor(p * STEPS.length)))
          let idx = raw
          if (scrollIdxRef.current !== null && raw !== scrollIdxRef.current) {
            const seg = 1 / STEPS.length
            const margin = seg * 0.08
            if (raw > scrollIdxRef.current && p < (scrollIdxRef.current + 1) * seg + margin) idx = scrollIdxRef.current
            else if (raw < scrollIdxRef.current && p > scrollIdxRef.current * seg - margin) idx = scrollIdxRef.current
          }
          scrollIdxRef.current = idx
          if (idx !== stepRef.current) setStep(idx)
          // Continuous prototype motion: panel slides/scales/fades with
          // scroll progress inside the segment, rail fills smoothly.
          const segP = Math.max(0, Math.min(1, p * STEPS.length - idx))
          if (panelRef.current) {
            const d = segP - 0.5
            panelRef.current.style.transform = `translateY(${(-d * 26).toFixed(1)}px) scale(${(1 - Math.abs(d) * 0.035).toFixed(3)})`
            panelRef.current.style.opacity = String(1 - Math.abs(d) * 0.55)
          }
          if (railRef.current) {
            const fill = Math.max(0, Math.min(1, (idx + segP) / (STEPS.length - 1)))
            if (window.innerWidth > 1020) railRef.current.style.height = `${fill * 92}%`
            else railRef.current.style.width = `calc((100% - 48px) * ${fill})`
          }
        }
      }
    }
    const onScroll = () => {
      if (!ticking) {
        ticking = true
        requestAnimationFrame(update)
      }
    }
    const onResize = () => {
      const now = isPinned()
      if (now !== lastPinned) {
        lastPinned = now
        scrollIdxRef.current = null
        setPinned(now)
      }
      onScroll()
    }
    window.addEventListener('scroll', onScroll, { passive: true })
    window.addEventListener('resize', onResize)
    update()
    return () => {
      window.removeEventListener('scroll', onScroll)
      window.removeEventListener('resize', onResize)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [reduced])

  /* Ticker drift (scroll velocity feeds it, as in the prototype). */
  useEffect(() => {
    let raf = 0
    let x = 0
    const loop = () => {
      const track = tickerRef.current as (HTMLDivElement & { _v?: number }) | null
      if (track) {
        track._v = (track._v ?? 0) * 0.94
        x -= 0.65 + track._v
        const half = track.scrollWidth / 2
        if (half > 0) {
          if (-x >= half) x += half
          if (x > 0) x -= half
        }
        track.style.transform = `translateX(${x}px)`
      }
      raf = requestAnimationFrame(loop)
    }
    raf = requestAnimationFrame(loop)
    return () => cancelAnimationFrame(raf)
  }, [])

  /* Step autoplay — only when the story is NOT scroll-pinned. */
  useEffect(() => {
    if (!auto || reduced) return
    const t = setInterval(() => {
      if (document.hidden || isPinned()) return
      setStep((s) => (s === STEPS.length - 1 ? 0 : s + 1))
    }, 4200)
    return () => clearInterval(t)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [auto, reduced])

  const scrollToStep = (i: number): boolean => {
    if (!isPinned() || !storyRef.current) return false
    const total = storyRef.current.offsetHeight - window.innerHeight
    const top = storyRef.current.getBoundingClientRect().top + (window.scrollY || 0)
    window.scrollTo({ top: top + total * ((i + 0.5) / STEPS.length), behavior: 'smooth' })
    return true
  }
  const goStep = (i: number) => {
    setAuto(false)
    if (!scrollToStep(i)) setStep(Math.max(0, Math.min(STEPS.length - 1, i)))
  }

  /* ── Real data derivations ─────────────────────────────────────── */
  const counts = {
    queued: jobs?.filter((j) => j.status === 'queued').length ?? 0,
    running: jobs?.filter((j) => j.status === 'running').length ?? 0,
    awaiting: jobs?.filter((j) => j.status === 'awaiting_selection').length ?? 0,
    done: jobs?.filter((j) => j.status === 'done').length ?? 0,
    failed: jobs?.filter((j) => j.status === 'failed').length ?? 0,
  }
  const allClips = (jobs ?? []).flatMap((j) => j.clips.map((clip) => ({ job: j, clip })))
  const pendingApproval = allClips.filter(
    ({ clip }) => (clip.approval?.status ?? 'pending') === 'pending',
  ).length
  const approvedClips = allClips.filter(({ clip }) => clip.approval?.status === 'approved')
  const publishedCount = allClips.filter(
    ({ clip }) => clip.publish.youtube.status === 'published' || clip.publish.instagram.status === 'published',
  ).length
  const now = new Date()
  const todayStart = new Date(now)
  todayStart.setHours(0, 0, 0, 0)
  const approvedToday = approvedClips.filter(
    ({ clip }) => clip.approval.decided_at !== null && clip.approval.decided_at * 1000 >= todayStart.getTime(),
  ).length
  const monday = new Date(todayStart)
  monday.setDate(todayStart.getDate() - ((now.getDay() + 6) % 7))
  const week = Array.from({ length: 7 }, (_, i) => {
    const day = new Date(monday)
    day.setDate(monday.getDate() + i)
    const next = new Date(day)
    next.setDate(day.getDate() + 1)
    const n = approvedClips.filter(({ clip }) => {
      if (clip.approval.decided_at === null) return false
      const t = clip.approval.decided_at * 1000
      return t >= day.getTime() && t < next.getTime()
    }).length
    return {
      label: ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'][i],
      approved: n,
      today: day.toDateString() === now.toDateString(),
      past: i < ((now.getDay() + 6) % 7),
    }
  })
  const best = [...allClips].sort((a, b) => b.clip.score - a.clip.score)[0] ?? null
  const bestCandidate =
    !best
      ? (jobs ?? [])
          .flatMap((j) => j.candidates.map((c) => ({ job: j, c })))
          .sort((a, b) => b.c.final_score - a.c.final_score)[0] ?? null
      : null
  const heroScore = best
    ? Math.round(best.clip.score * 100)
    : bestCandidate
      ? Math.round(bestCandidate.c.final_score)
      : null
  const heroDuration = best?.clip.duration ?? bestCandidate?.c.duration ?? 48
  const avgDuration =
    allClips.length > 0
      ? Math.round(allClips.reduce((a, { clip }) => a + clip.duration, 0) / allClips.length)
      : 48
  const heroBars: { label: string; value: number | null }[] = best?.clip.sub_scores
    ? [
        { label: 'Hook', value: best.clip.sub_scores.hook },
        { label: 'Emotion', value: best.clip.sub_scores.emotion },
        { label: 'Clarity', value: best.clip.sub_scores.clarity },
        { label: 'Shareability', value: best.clip.sub_scores.shareability },
      ]
    : bestCandidate?.c.tags?.rubric
      ? [
          { label: 'Hook', value: bestCandidate.c.tags.rubric.hook },
          { label: 'Standalone', value: bestCandidate.c.tags.rubric.standalone },
          { label: 'Payoff', value: bestCandidate.c.tags.rubric.payoff },
          { label: 'Replay', value: bestCandidate.c.tags.rubric.replay },
        ]
      : ['Hook', 'Emotion', 'Clarity', 'Shareability'].map((label) => ({
          label,
          value: null,
        }))
  const heroVerdict = best
    ? best.clip.approval?.status === 'approved'
      ? 'APPROVED BY YOU'
      : best.clip.approval?.status === 'rejected'
        ? 'REJECTED'
        : heroScore !== null && heroScore >= 85
          ? 'STRONG APPROVE'
          : 'AWAITING YOUR YES'
    : bestCandidate
      ? bestCandidate.c.agent?.gate === 'approve'
        ? 'STRONG APPROVE'
        : 'AWAITING YOUR YES'
      : 'AWAITING FIRST JOB'
  const captionWords = best
    ? best.clip.title.split(/\s+/).filter(Boolean).slice(0, 11)
    : ['Pehle', 'sau', 'customers', 'doston', 'se', 'nahi', 'aate,', 'strangers', 'se', 'aate', 'hain.']

  /* Hero phone clock / progress loop over the hero clip's duration. */
  useEffect(() => {
    if (reduced) {
      setClock(Math.round(heroDuration * 0.38))
      return
    }
    const t0 = Date.now()
    const t = setInterval(() => {
      setClock(Math.floor(((Date.now() - t0) / 1000) % Math.max(1, heroDuration)))
    }, 200)
    return () => clearInterval(t)
  }, [reduced, heroDuration])

  /* Hero clip video: muted loop, pauses off-screen; reduced-motion
   * never autoplays (poster + click to play instead). */
  useEffect(() => {
    const v = heroVideoRef.current
    if (!v || reduced) return
    const io = new IntersectionObserver(
      (entries) => {
        for (const e of entries) {
          if (e.isIntersecting) v.play().catch(() => undefined)
          else v.pause()
        }
      },
      { threshold: 0.35 },
    )
    io.observe(v)
    return () => io.disconnect()
  }, [reduced, best?.clip.clip_id])

  /* Keyboard review demo (A / R / →), prototype behaviour. */
  const kbdClips =
    allClips.length > 0
      ? allClips.slice(0, 4).map(({ clip }, i) => ({
          t: `“${clip.title}”`,
          m: `Clip ${String(i + 1).padStart(2, '0')} · score ${Math.round(clip.score * 100)} · ${Math.round(clip.duration)}s`,
        }))
      : DEMO_KBD_CLIPS
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.metaKey || e.ctrlKey || e.altKey) return
      const tag = (e.target as HTMLElement | null)?.tagName ?? ''
      if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return
      const k = e.key.toLowerCase()
      if (k === 'a') setKbdMsg('Approved — publish unlocked. Momentum building.')
      else if (k === 'r') setKbdMsg('Rejected — good eye. Next clip could be the one.')
      else if (e.key === 'ArrowRight') {
        setKbdIdx((i) => (i + 1) % Math.max(1, kbdClips.length))
        setKbdMsg(null)
      }
    }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [kbdClips.length])

  const fmtClock = (s: number) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')}`
  const todayName = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'][(now.getDay() + 6) % 7]
  const sparkMax = Math.max(1, ...week.map((d) => d.approved))
  const sparkPoints = week
    .map((d, i) => `${(i * 220) / 6},${30 - (d.approved / sparkMax) * 27}`)
    .join(' ')
  const queueRows = [
    ...(jobs ?? []).filter((j) => j.status === 'running'),
    ...(jobs ?? []).filter((j) => j.status === 'queued'),
    ...(jobs ?? []).filter((j) => j.status === 'awaiting_selection' || j.status === 'done'),
  ].slice(0, 3)
  const pipelineJobs = (jobs ?? []).slice(0, 4)
  const jobPct = (j: Job) =>
    j.status === 'done' || j.status === 'awaiting_selection'
      ? 100
      : j.status === 'queued'
        ? 0
        : j.step_progress !== null
          ? Math.round(j.step_progress)
          : j.steps.length > 0
            ? Math.round(((j.step_index + 1) / j.steps.length) * 100)
            : 0
  const jobMeta = (j: Job) => {
    const pending = j.clips.filter((c) => (c.approval?.status ?? 'pending') === 'pending').length
    const approved = j.clips.filter((c) => c.approval?.status === 'approved').length
    const published = j.clips.filter(
      (c) => c.publish.youtube.status === 'published' || c.publish.instagram.status === 'published',
    ).length
    switch (j.status) {
      case 'running':
        return `${j.step_label ?? j.step ?? 'Working'} · Whisper medium · GPU`
      case 'queued':
        return 'Queued · waits for the GPU worker'
      case 'awaiting_selection':
        return `Awaiting review · ${j.candidates.length} candidates`
      case 'failed':
        return j.error ?? 'Failed'
      default:
        return `Rendered · ${approved} approved · ${published} published${pending ? ` · ${pending} pending` : ''}`
    }
  }
  const jobStatusText = (j: Job) =>
    j.status === 'running'
      ? `${jobPct(j)}%`
      : j.status === 'queued'
        ? 'Queued'
        : j.status === 'awaiting_selection'
          ? `${j.candidates.length} to pick`
          : j.status === 'failed'
            ? 'Failed'
            : 'Done'

  const chip =
    'inline-flex max-w-full items-center gap-2 whitespace-nowrap rounded-full border border-[rgba(255,255,255,0.15)] bg-[#10130f] px-[13px] py-1.5 text-[13px] text-[#bcc9b8]'
  const tile =
    'flex flex-col rounded-[14px] border border-[rgba(255,255,255,0.08)] bg-[#10130f] p-6 transition-colors duration-200 hover:border-[rgba(255,255,255,0.15)]'
  const tileH = 'text-[19px] font-bold leading-[1.25] tracking-[-0.02em]'
  const tileP = 'mb-0 mt-2 text-sm text-[#bcc9b8]'
  const qrow =
    'flex items-center gap-3 rounded-[8px] border border-[rgba(255,255,255,0.08)] bg-[#0a0a0a] px-3 py-[9px] text-[13px] text-[#bcc9b8]'
  // Short GPU chip (prototype: "RTX 3050 · 2.8 / 4.0 GB VRAM"). The
  // diagnostics detail is a long sentence that already embeds VRAM,
  // workers and queue — parse the name + used VRAM out of it so the
  // chip stays one line with no duplicate VRAM figure.
  const gpuShort = (() => {
    if (!gpu) return { name: '', vram: '' }
    const model = gpu.detail.match(/RTX\s*\d{3,4}(?:\s*Ti)?/i)?.[0]
    const name =
      model ??
      gpu.detail
        .split('·')[0]
        .replace(/NVIDIA|GeForce|Laptop GPU/gi, '')
        .trim() ??
      ''
    const used = gpu.detail.match(/\(([\d.]+) GB used\)/)?.[1]
    const total = gpu.vram_gb != null ? gpu.vram_gb.toFixed(1) : null
    const vram =
      used && total
        ? `${Number(used).toFixed(1)} / ${total} GB VRAM`
        : total
          ? `${total} GB VRAM`
          : ''
    return { name: name || 'GPU', vram }
  })()

  return (
    <div
      ref={rootRef}
      className="bg-black text-[#fbfbf4]"
      style={
        {
          fontFamily: BODY,
          fontSize: 16,
          lineHeight: 1.55,
          marginLeft: bleed.ml,
          marginTop: bleed.mt,
          marginBottom: bleed.mb,
          width: bleed.w ?? undefined,
          '--dash-nav': `${bleed.nav}px`,
        } as CSSProperties
      }
    >
      {/* Scroll progress (emerald → gold) */}
      {!reduced && (
        <div
          ref={progressRef}
          aria-hidden
          className="fixed left-0 top-0 z-[80] h-[2px] w-full origin-left"
          style={{
            background: 'linear-gradient(90deg,#14d98c,#f2c14e)',
            transform: 'scaleX(0)',
          }}
        />
      )}

      {/* ── Hero ─────────────────────────────────────────────────── */}
      <div
        className="overflow-x-clip border-b pb-[72px] pt-[76px]"
        style={{
          borderColor: LINE,
          background:
            'radial-gradient(760px 420px at 80% -10%,rgba(242,193,78,.14),transparent 60%),radial-gradient(720px 380px at 15% 0%,rgba(20,217,140,.10),transparent 62%)',
        }}
      >
        <div className={`${WRAP} grid grid-cols-[minmax(0,1.05fr)_minmax(0,0.95fr)] items-center gap-14 max-[1020px]:grid-cols-1 max-[1020px]:gap-11`}>
          <div ref={heroCopyRef} className="min-w-0" style={{ willChange: 'transform,opacity' }}>
            <p className="mb-4 flex items-center gap-3 text-[12.5px] font-bold uppercase tracking-[0.22em] text-[#f2c14e]">
              <span aria-hidden className="h-px w-10 bg-[#14d98c]" />
              Universal Clipper · Personal Shorts Factory
            </p>
            <h1
              className="text-[clamp(42px,5.8vw,72px)] font-extrabold leading-[1.02] tracking-[-0.02em]"
              style={{ fontFamily: DISPLAY }}
            >
              Long podcasts in.
              <br />
              <span className="text-[#14d98c]">Approved Shorts</span> out.
              <br />
              Growth, every day.
            </h1>
            <p className="mb-0 mt-5 max-w-[52ch] text-lg text-[#bcc9b8]">
              Universal Clipper watches a two-hour podcast, finds the moments
              worth clipping, scores them, and renders vertical Shorts.{' '}
              <b className="text-[#fbfbf4]">Every clip you approve moves your channel forward</b>{' '}
              — five to ten Shorts a day from your own RTX 3050, and
              consistency starts compounding.
            </p>
            <div className="mt-[30px] flex flex-wrap gap-3">
              <button type="button" className={BTN_PRIMARY} onClick={onOpenReview}>
                Open the Review Studio
              </button>
              <a href="#how" className={BTN_GHOST}>
                See how it works
              </a>
            </div>
            <div className="mt-[34px] flex flex-wrap gap-2.5">
              <span className={chip}>
                <span aria-hidden className="h-[7px] w-[7px] flex-none rounded-full bg-[#14d98c]" />
                Today{' '}
                <b className="font-semibold text-[#fbfbf4]">
                  {jobs === null
                    ? 'loading…'
                    : `${approvedToday} / 10 approved · ${approvedToday >= 10 ? 'day won' : approvedToday >= 5 ? 'on pace' : `${10 - approvedToday} to go`}`}
                </b>
              </span>
              <span className={chip}>
                <span
                  aria-hidden
                  className={`h-[7px] w-[7px] flex-none rounded-full ${gpu?.ready ? 'bg-[#14d98c]' : 'bg-[#e8b34b]'}`}
                />
                {gpu ? (
                  <>
                    {gpuShort.name}
                    {gpuShort.vram && (
                      <>
                        {' '}· <b className="font-semibold text-[#fbfbf4]">{gpuShort.vram}</b>
                      </>
                    )}
                  </>
                ) : gpuChecked ? (
                  'GPU status unavailable'
                ) : (
                  'Checking the factory floor…'
                )}
              </span>
              <span className={chip}>
                <span aria-hidden className="h-[7px] w-[7px] flex-none rounded-full bg-[#e8b34b]" />
                1 GPU worker ·{' '}
                <b className="font-semibold text-[#fbfbf4]">
                  {jobs === null ? '…' : `${counts.queued} queued${counts.running ? ` · ${counts.running} running` : ''}`}
                </b>
              </span>
            </div>
          </div>

          {/* Studio stage: phone + scored clip awaiting approval */}
          <div
            ref={stageRef}
            className="relative"
            style={{ willChange: 'transform,opacity' }}
            aria-label="Product preview: a scored clip awaiting approval"
          >
            <div className={`${PANEL} grid grid-cols-[auto_1fr] items-center gap-[22px] p-5 max-[640px]:grid-cols-1 max-[640px]:justify-items-center`}>
              <div
                aria-hidden
                className="relative aspect-[9/16] w-[min(228px,72vw)] flex-none overflow-hidden rounded-[30px] border border-[rgba(255,255,255,0.16)] shadow-[0_30px_60px_rgba(0,0,0,0.55)]"
                style={{ background: 'linear-gradient(168deg,#24382c 0%,#12241a 52%,#0a1710 100%)' }}
              >
                {best ? (
                  <video
                    ref={heroVideoRef}
                    className="absolute inset-0 z-[1] h-full w-full object-cover"
                    src={clipFileUrl(best.job.id, best.clip.clip_id)}
                    poster={best.clip.thumbnail_url ? apiUrl(best.clip.thumbnail_url) : undefined}
                    muted
                    loop
                    playsInline
                    autoPlay={!reduced}
                    preload="metadata"
                    onTimeUpdate={(e) => setClock(Math.floor(e.currentTarget.currentTime))}
                    onClick={(e) => {
                      const v = e.currentTarget
                      if (v.paused) v.play().catch(() => undefined)
                      else v.pause()
                    }}
                    aria-label={`Playing clip: ${best.clip.title}`}
                  />
                ) : null}
                <div
                  aria-hidden={best ? true : undefined}
                  className={`absolute inset-0 overflow-hidden ${best ? 'z-0' : 'z-[1]'}`}
                  style={{
                    background:
                      'radial-gradient(90% 55% at 72% 22%,rgba(20,217,140,.28),transparent 58%),linear-gradient(165deg,#1c2b22,#0b1711 58%,#050b08)',
                  }}
                >
                  <span
                    className="absolute right-[18px] top-24 h-[54px] w-[54px] rounded-full blur-[2px]"
                    style={{ background: 'radial-gradient(circle,rgba(255,255,255,.9),rgba(20,217,140,.25) 42%,transparent 70%)' }}
                  />
                  <span className="absolute left-1/2 top-[31%] h-[150px] w-[118px] [transform:translateX(-58%)]">
                    <span
                      className="absolute bottom-0 left-2 h-[92px] w-[104px] rounded-b-[18px] rounded-t-[52px]"
                      style={{
                        background: 'linear-gradient(150deg,#202b26,#0c1210 75%)',
                        boxShadow: 'inset -14px 0 24px rgba(20,217,140,.16)',
                      }}
                    />
                    <span
                      className="absolute left-[34px] top-0 h-[62px] w-[52px]"
                      style={{
                        borderRadius: '46% 46% 42% 42%',
                        background: 'linear-gradient(145deg,#3a2b22,#17100c 72%)',
                        boxShadow: 'inset -10px 0 18px rgba(20,217,140,.28)',
                      }}
                    />
                    <span className="absolute left-[30px] top-[-4px] h-[34px] w-[60px] bg-[#090909]" style={{ borderRadius: '50% 50% 38% 38%' }} />
                    <span className="absolute left-[25px] top-[18px] h-11 w-[70px] rounded-t-[40px] border-[5px] border-b-0 border-[#111]">
                      <span className="absolute -left-3 top-[30px] h-7 w-3.5 rounded-[7px] border border-[rgba(255,255,255,0.18)] bg-[#161616]" />
                      <span className="absolute -right-3 top-[30px] h-7 w-3.5 rounded-[7px] border border-[rgba(255,255,255,0.18)] bg-[#161616]" />
                    </span>
                  </span>
                  <span className="absolute right-3 top-[150px] h-[90px] w-[72px] -rotate-[18deg]">
                    <span
                      className="absolute right-0 top-0 h-[58px] w-6 rounded-[14px] border border-[rgba(255,255,255,0.22)] shadow-[0_10px_24px_rgba(0,0,0,0.5)]"
                      style={{ background: 'repeating-linear-gradient(0deg,#222 0 3px,#101010 3px 6px)' }}
                    />
                    <span className="absolute right-7 top-12 h-[5px] w-[58px] origin-right rotate-[38deg] rounded-[3px] bg-[#222]" />
                  </span>
                  <span className="absolute bottom-[118px] left-4 right-4 flex h-7 items-center gap-[3px] opacity-75">
                    {[30, 62, 44, 88, 54, 76, 38, 66, 48, 82, 36, 58].map((h, i) => (
                      <i key={i} className="flex-1 rounded-[2px] bg-[rgba(20,217,140,0.65)]" style={{ height: `${h}%` }} />
                    ))}
                  </span>
                </div>
                <span
                  aria-hidden
                  className="pointer-events-none absolute inset-0 z-[1]"
                  style={{ background: 'radial-gradient(120% 60% at 50% 0%,rgba(255,255,255,.14),transparent 55%)' }}
                />
                <div className="absolute left-3.5 right-3.5 top-3.5 z-[2] flex justify-between text-[10px] text-[rgba(255,255,255,0.85)]">
                  <span className="max-w-[55%] overflow-hidden text-ellipsis whitespace-nowrap font-semibold">
                    {best?.job.source_channel || best?.job.source_title || bestCandidate?.job.source_channel || 'Your Shorts factory'}
                  </span>
                  <span className="whitespace-nowrap text-[9px] text-[rgba(255,255,255,0.78)]" style={{ fontFamily: MONO }}>
                    1080×1920 · 30fps
                  </span>
                </div>
                <div className="absolute left-3.5 right-3.5 top-11 z-[2]">
                  <div className="line-clamp-2 text-[15px] font-bold leading-[1.2]" style={{ fontFamily: DISPLAY }}>
                    {best
                      ? best.clip.title
                      : bestCandidate
                        ? bestCandidate.c.hook_title
                        : 'Building a D2C brand from Indore'}
                  </div>
                  <span className="mt-2 inline-block rounded-[5px] bg-[#14d98c] px-2 py-[3px] text-[10px] font-bold tracking-[0.04em] text-[#04150c]">
                    {heroScore !== null && heroScore >= 85 ? 'HOOK IN 2 SECONDS' : 'AWAITING YOUR YES'}
                  </span>
                </div>
                <Karaoke
                  words={captionWords.length > 0 ? captionWords : ['Your', 'next', 'clip']}
                  stepMs={420}
                  className="absolute bottom-[52px] left-3.5 right-3.5 z-[4] m-0 rounded-[8px] px-2 py-1.5 text-[19px] font-extrabold leading-[1.28] [text-shadow:0_2px_14px_rgba(0,0,0,0.6)]"
                  style={{
                    fontFamily: DISPLAY,
                    background: 'linear-gradient(90deg,rgba(0,0,0,.55),rgba(0,0,0,.18))',
                  }}
                />
                <div className="absolute bottom-4 left-3.5 right-3.5 z-[2] flex justify-between text-[10px] text-[rgba(255,255,255,0.75)]">
                  <span>@yourshortsfactory</span>
                  <span style={{ fontFamily: MONO }}>
                    {fmtClock(clock)} / {fmtClock(heroDuration)}
                  </span>
                </div>
                <div
                  className="absolute bottom-0 left-0 z-[3] h-[3px] bg-[#14d98c]"
                  style={{ width: `${Math.min(100, (clock / Math.max(1, heroDuration)) * 100)}%` }}
                />
              </div>

              <div className="min-w-0 max-[640px]:w-full">
                <div className="text-[15px] font-semibold leading-[1.35]">
                  {best
                    ? `“${best.clip.title}”`
                    : bestCandidate
                      ? `“${bestCandidate.c.hook_title}”`
                      : '“Pehle sau customers doston se nahi aate”'}
                </div>
                <div className="mt-1 text-[12.5px] text-[#97a892]">
                  {best
                    ? `Score ${heroScore} · ${Math.round(best.clip.duration)}s · ${best.clip.approval?.status ?? 'pending'}`
                    : bestCandidate
                      ? `Candidate · ${Math.round(bestCandidate.c.duration)}s · awaiting your pick`
                      : jobs === null
                        ? 'Loading your factory…'
                        : 'No clips yet — your first scored clip lands here'}
                </div>
                <div className="mt-[18px] flex items-baseline gap-2.5">
                  <span className="text-[44px] font-extrabold leading-none" style={{ fontFamily: DISPLAY }}>
                    {heroScore === null ? '—' : <CountUp value={heroScore} />}
                  </span>
                  <span className="text-[13px] text-[#97a892]">/ 100</span>
                  <span className="ml-auto rounded-[6px] border border-[rgba(20,217,140,0.4)] bg-[rgba(20,217,140,0.1)] px-2.5 py-1 text-xs font-bold text-[#14d98c]">
                    {heroVerdict}
                  </span>
                </div>
                <div className="mt-4 grid gap-[9px]">
                  {heroBars.map((b) => (
                    <BarRow key={b.label} label={b.label} value={b.value} />
                  ))}
                </div>
                {heroBars.every((b) => b.value === null) && best && (
                  <div className="mt-2 text-[12px] text-[#97a892]">
                    Sub-scores naye jobs par aayenge — ye clip purana hai.
                  </div>
                )}
                <div className="mt-[18px] flex items-start gap-2.5 border-t pt-3.5 text-[13px] text-[#bcc9b8]" style={{ borderColor: LINE }}>
                  <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="#14d98c" strokeWidth="2" strokeLinecap="round" aria-hidden className="mt-0.5 flex-none">
                    <rect x="4" y="11" width="16" height="10" rx="2" />
                    <path d="M8 11V7a4 4 0 0 1 8 0v4" />
                  </svg>
                  <span>
                    Reviewer recommends.{' '}
                    <b className="text-[#fbfbf4]">You decide — that is your power.</b>{' '}
                    Publishing unlocks only with your approval, enforced by the backend.
                  </span>
                </div>
              </div>
            </div>
            <div className="absolute -bottom-4 -right-2 rounded-[10px] border border-[rgba(242,193,78,0.35)] bg-[#191d16] px-3.5 py-2.5 text-[12.5px] shadow-[0_16px_36px_rgba(0,0,0,0.45)] max-[640px]:right-0">
              {jobs === null ? (
                'Checking for clips ready for your yes…'
              ) : pendingApproval > 0 ? (
                <>
                  {pendingApproval} clip{pendingApproval === 1 ? '' : 's'} ready for your yes ·{' '}
                  <b className="text-[#f2c14e]">almost there</b>
                </>
              ) : counts.running + counts.queued > 0 ? (
                <>
                  Factory working · <b className="text-[#f2c14e]">clips soon</b>
                </>
              ) : (
                <>
                  No clips waiting · <b className="text-[#f2c14e]">start a job</b>
                </>
              )}
            </div>
          </div>
        </div>
      </div>

      {error && (
        <div className={`${WRAP} pt-6`}>
          <p role="alert" className="m-0 rounded-[14px] border border-[rgba(240,113,138,0.4)] bg-[rgba(240,113,138,0.08)] px-4 py-3 text-[#f5c2d4]">
            Could not load your jobs ({error}). Is the backend running? The
            numbers below stay empty until it answers — nothing here is made up.
          </p>
        </div>
      )}

      {/* ── Stats strip ──────────────────────────────────────────── */}
      <div className="border-b" style={{ borderColor: LINE }}>
        <div className={`${WRAP} grid grid-cols-4 max-[1020px]:grid-cols-2`}>
          {[
            {
              value: jobs === null ? null : jobs.length,
              unit: '',
              lab: `Jobs through the factory${counts.running ? ` · ${counts.running} running now` : ''}${counts.queued ? ` · ${counts.queued} queued` : ''}`,
            },
            {
              value: jobs === null ? null : allClips.length,
              unit: '',
              lab: `Clips made · typical ${avgDuration}s, right in the 35–75s sweet spot`,
            },
            {
              value: jobs === null ? null : approvedClips.length,
              unit: '',
              lab: `Approved by you · ${pendingApproval} waiting for your yes`,
            },
            {
              value: jobs === null ? null : publishedCount,
              unit: '',
              lab: 'Published — every one approved first. Zero without your approval, always.',
            },
          ].map((s, i) => (
            <DashReveal
              key={s.lab}
              delayMs={i * 70}
              className={`border-l border-[rgba(255,255,255,0.08)] py-[30px] pl-7 pr-7 max-[640px]:px-[18px] max-[640px]:py-[22px] ${
                i === 0 ? 'border-l-0 pl-0 max-[640px]:pl-0' : ''
              } ${i % 2 === 0 ? 'max-[1020px]:border-l-0 max-[1020px]:pl-0' : ''} ${
                i >= 2 ? 'max-[1020px]:border-t' : ''
              }`}
            >
              <div
                className="text-[38px] font-extrabold leading-none text-white max-[640px]:text-[30px]"
                style={{ fontFamily: DISPLAY, fontVariantNumeric: 'tabular-nums' }}
              >
                {s.value === null ? '—' : <CountUp value={s.value} />}
                {s.unit && <span className="text-lg font-semibold text-[#f2c14e]">{s.unit}</span>}
              </div>
              <div className="mt-2 max-w-[24ch] text-[13.5px] text-[#bcc9b8]">{s.lab}</div>
            </DashReveal>
          ))}
        </div>
      </div>

      {/* ── Ticker ───────────────────────────────────────────────── */}
      <div aria-hidden className="overflow-hidden whitespace-nowrap border-b bg-[#050505] py-3.5" style={{ borderColor: LINE }}>
        <div
          ref={tickerRef}
          className="inline-flex gap-11 pr-11 text-xs uppercase tracking-[0.14em] text-[#97a892]"
          style={{ fontFamily: MONO, willChange: 'transform' }}
        >
          {[...TICKER, ...TICKER].map((t, i) =>
            i % 2 === 1 ? (
              <b key={i} className="font-semibold text-[#14d98c]">{t}</b>
            ) : (
              <span key={i}>{t}</span>
            ),
          )}
        </div>
      </div>

      {/* ── How it works (scroll-driven story) ───────────────────── */}
      <section
        id="how"
        ref={storyRef}
        className={
          'py-[88px] max-[640px]:py-[60px] min-[1021px]:[@media(min-height:560px)]:h-[320vh] min-[1021px]:[@media(min-height:560px)]:py-0 max-[1020px]:[@media(min-height:620px)]:h-[460vh] max-[1020px]:[@media(min-height:620px)]:py-0'
        }
      >
        <div
          className={
            `${WRAP} min-[1021px]:[@media(min-height:560px)]:sticky min-[1021px]:[@media(min-height:560px)]:top-[var(--dash-nav)] min-[1021px]:[@media(min-height:560px)]:flex min-[1021px]:[@media(min-height:560px)]:min-h-[calc(100dvh_-_var(--dash-nav))] min-[1021px]:[@media(min-height:560px)]:flex-col min-[1021px]:[@media(min-height:560px)]:justify-center min-[1021px]:[@media(min-height:560px)]:pb-[18px] min-[1021px]:[@media(min-height:560px)]:pt-[18px] max-[1020px]:[@media(min-height:620px)]:sticky max-[1020px]:[@media(min-height:620px)]:top-[var(--dash-nav)] max-[1020px]:[@media(min-height:620px)]:flex max-[1020px]:[@media(min-height:620px)]:h-[calc(100dvh_-_var(--dash-nav))] max-[1020px]:[@media(min-height:620px)]:flex-col max-[1020px]:[@media(min-height:620px)]:overflow-hidden max-[1020px]:[@media(min-height:620px)]:pb-3.5 max-[1020px]:[@media(min-height:620px)]:pt-3.5`
          }
        >
          <div className="dash-sechead-wrap min-[1021px]:[@media(min-height:560px)]:[&>div]:mb-[18px] min-[1021px]:[@media(max-height:719px)]:[&_p:last-child]:hidden min-[1021px]:[@media(max-height:719px)]:[&_h2]:text-[30px] max-[1020px]:[@media(min-height:620px)]:[&>div]:mb-2.5 max-[1020px]:[@media(min-height:620px)]:[&_h2]:text-[clamp(23px,6vw,32px)] max-[1020px]:[@media(min-height:620px)]:[&_p:last-child]:mt-1.5 max-[1020px]:[@media(min-height:620px)]:[&_p:last-child]:line-clamp-2 max-[1020px]:[@media(min-height:620px)]:[&_p:last-child]:text-[13.5px] max-[1020px]:[@media(max-height:740px)]:[&_p:last-child]:hidden">
            <SecHead
              kicker="How it works"
              title="From one podcast link to a week of Shorts"
              lede="Seven steps, one good habit. The machine does the watching, scoring and rendering. You do the part that builds the channel — choosing what carries your name."
            />
          </div>
          <div className="dash-flow grid grid-cols-[300px_1fr] items-start gap-12 max-[1020px]:grid-cols-1 max-[1020px]:gap-7 max-[1020px]:[@media(min-height:620px)]:flex max-[1020px]:[@media(min-height:620px)]:min-h-0 max-[1020px]:[@media(min-height:620px)]:flex-1 max-[1020px]:[@media(min-height:620px)]:flex-col max-[1020px]:[@media(min-height:620px)]:gap-3">
            <ol className="dash-steps relative m-0 list-none p-0 max-[1020px]:[@media(min-height:620px)]:flex max-[1020px]:[@media(min-height:620px)]:flex-none max-[1020px]:[@media(min-height:620px)]:justify-between">
              {/* progress rail: vertical on desktop, horizontal on mobile */}
              <span
                aria-hidden
                className="dash-rail absolute bottom-[18px] left-[15px] top-[18px] w-px max-[1020px]:[@media(min-height:620px)]:bottom-auto max-[1020px]:[@media(min-height:620px)]:left-6 max-[1020px]:[@media(min-height:620px)]:right-6 max-[1020px]:[@media(min-height:620px)]:top-[15px] max-[1020px]:[@media(min-height:620px)]:h-px max-[1020px]:[@media(min-height:620px)]:w-auto"
                style={{ background: LINE2 }}
              />
              <span
                ref={railRef}
                aria-hidden
                className="dash-rail-fill absolute left-[15px] top-[18px] h-[var(--flow-h)] w-px bg-[#14d98c] max-[1020px]:[@media(min-height:620px)]:left-6 max-[1020px]:[@media(min-height:620px)]:top-[15px] max-[1020px]:[@media(min-height:620px)]:h-px max-[1020px]:[@media(min-height:620px)]:w-[var(--flow-w)]"
                style={
                  {
                    transition: `height .5s ${EASE}, width .5s ${EASE}`,
                    '--flow-h': `${(step / (STEPS.length - 1)) * 92}%`,
                    '--flow-w': `calc((100% - 48px) * ${step / (STEPS.length - 1)})`,
                  } as CSSProperties
                }
              />
              {STEPS.map((s, i) => {
                const active = i === step
                const done = i < step
                return (
                  <li key={s.t} className="max-[1020px]:[@media(min-height:620px)]:min-w-0 max-[1020px]:[@media(min-height:620px)]:flex-1">
                    <button
                      type="button"
                      aria-label={`Step ${i + 1}: ${s.t}`}
                      aria-current={active ? 'step' : undefined}
                      onClick={() => goStep(i)}
                      className="dash-step-btn flex w-full items-start gap-4 rounded-[10px] border-none bg-transparent py-[13px] pl-0 pr-2.5 text-left text-[#bcc9b8] min-[1021px]:[@media(min-height:560px)]:py-2 max-[1020px]:[@media(min-height:620px)]:flex-col max-[1020px]:[@media(min-height:620px)]:items-center max-[1020px]:[@media(min-height:620px)]:gap-[5px] max-[1020px]:[@media(min-height:620px)]:px-px max-[1020px]:[@media(min-height:620px)]:py-0"
                    >
                      <span
                        className={`relative z-[1] grid h-[31px] w-[31px] flex-none place-items-center rounded-full border text-[12.5px] font-semibold transition-all duration-300 ${
                          active
                            ? 'border-[#14d98c] bg-[#14d98c] text-[#04150c] max-[1020px]:[@media(min-height:620px)]:scale-[1.14] max-[1020px]:[@media(min-height:620px)]:shadow-[0_0_0_5px_rgba(20,217,140,0.14)]'
                            : done
                              ? 'border-[rgba(20,217,140,0.55)] bg-black text-[#14d98c]'
                              : 'border-[rgba(255,255,255,0.15)] bg-black text-[#97a892]'
                        }`}
                        style={{ transitionTimingFunction: EASE }}
                      >
                        {i + 1}
                      </span>
                      <span>
                        <span
                          className={`dash-step-t block text-[15px] font-semibold transition-colors duration-200 max-[1020px]:[@media(min-height:620px)]:h-[23px] max-[1020px]:[@media(min-height:620px)]:overflow-hidden max-[1020px]:[@media(min-height:620px)]:text-center max-[1020px]:[@media(min-height:620px)]:text-[10px] max-[1020px]:[@media(min-height:620px)]:leading-[1.15] ${
                            active ? 'text-[#fbfbf4]' : 'text-[#bcc9b8]'
                          }`}
                        >
                          {s.t}
                        </span>
                        <span className="dash-step-d mt-0.5 block text-[13px] text-[#97a892] max-[1020px]:[@media(min-height:620px)]:hidden">
                          {s.d}
                        </span>
                      </span>
                    </button>
                  </li>
                )
              })}
            </ol>
            <div className="dash-panel-wrap max-[1020px]:[@media(min-height:620px)]:flex max-[1020px]:[@media(min-height:620px)]:min-h-0 max-[1020px]:[@media(min-height:620px)]:flex-1 max-[1020px]:[@media(min-height:620px)]:flex-col">
              <div
                ref={panelRef}
                aria-live="polite"
                className={`dash-panel ${PANEL} sticky top-[92px] min-h-[348px] p-8 max-[1020px]:static max-[640px]:px-5 max-[640px]:py-6 min-[1021px]:[@media(min-height:560px)]:static min-[1021px]:[@media(min-height:560px)]:min-h-[330px] min-[1021px]:[@media(min-height:560px)]:p-7 max-[1020px]:[@media(min-height:620px)]:min-h-0 max-[1020px]:[@media(min-height:620px)]:flex-1 max-[1020px]:[@media(min-height:620px)]:overflow-hidden max-[1020px]:[@media(min-height:620px)]:p-5 max-[1020px]:[@media(max-height:740px)]:p-4`}
              >
                <div key={step} className="dash-panel-fade">
                  <p className="dash-panel-kicker mb-2 mt-0 text-[12.5px] font-semibold text-[#14d98c]">
                    Step {step + 1} of 7
                  </p>
                  <h3
                    className="text-[26px] font-bold leading-[1.2] tracking-[-0.02em] max-[1020px]:[@media(min-height:620px)]:text-[23px] max-[1020px]:[@media(max-height:740px)]:text-[21px]"
                    style={{ fontFamily: DISPLAY }}
                  >
                    {STEPS[step].h}
                  </h3>
                  <p className="mb-0 mt-3 max-w-[56ch] text-[#bcc9b8] max-[1020px]:[@media(min-height:620px)]:mt-2 max-[1020px]:[@media(min-height:620px)]:text-sm max-[1020px]:[@media(min-height:620px)]:leading-[1.48]">
                    {STEPS[step].p}
                  </p>
                  <div className="dash-panel-demo mt-[26px] rounded-[10px] border border-[rgba(255,255,255,0.08)] bg-[#0a0a0a] p-5 min-[1021px]:[@media(min-height:560px)]:mt-5 min-[1021px]:[@media(min-height:560px)]:p-4 max-[1020px]:[@media(min-height:620px)]:mt-4 max-[1020px]:[@media(min-height:620px)]:p-3.5 max-[1020px]:[@media(max-height:740px)]:mt-3 max-[1020px]:[@media(max-height:740px)]:p-3">
                    {STEPS[step].demo}
                  </div>
                </div>
              </div>
              <div className="mt-[22px] flex flex-wrap items-center gap-2.5 max-[1020px]:[@media(min-height:620px)]:mt-2.5 max-[1020px]:[@media(min-height:620px)]:flex-none">
                <button
                  type="button"
                  className={BTN_GHOST}
                  disabled={step === 0}
                  onClick={() => goStep(Math.max(0, step - 1))}
                >
                  Back
                </button>
                <button
                  type="button"
                  className={BTN_PRIMARY}
                  onClick={() => goStep(step === STEPS.length - 1 ? 0 : step + 1)}
                >
                  {step === STEPS.length - 1 ? 'Back to start' : 'Next step'}
                </button>
                <span className="flex-1" />
                <span className="text-[12.5px] text-[#97a892] max-[1020px]:[@media(min-height:620px)]:order-first max-[1020px]:[@media(min-height:620px)]:w-full max-[1020px]:[@media(min-height:620px)]:text-center max-[1020px]:[@media(min-height:620px)]:text-[11.5px] max-[1020px]:[@media(max-height:740px)]:hidden">
                  {!auto
                      ? 'You are in control — step through at your pace'
                      : pinned
                        ? 'Scroll to move through the steps — or click any step'
                        : 'Auto-playing — click any step to take over'}
                </span>
              </div>
            </div>
          </div>
        </div>
      </section>

      {/* ── Inside the factory (bento) ───────────────────────────── */}
      <section id="features" className="pb-[88px] pt-2 max-[640px]:pb-[60px]">
        <div className={WRAP}>
          <SecHead
            kicker="Inside the factory"
            title="Built to keep you posting"
            lede="Each panel below is a small live demo of the real behaviour. Try the approval gate — that one yes is where growth starts."
          />
          <div className="grid grid-cols-6 gap-4">
            <DashReveal className="col-span-4 max-[1020px]:col-span-3 max-[640px]:col-span-6">
              <article className={`${tile} h-full`}>
                <h3 className={tileH} style={{ fontFamily: DISPLAY }}>Your yes is the product</h3>
                <p className={tileP}>
                  AI does the heavy lifting — recommending, scoring, rendering —
                  and your approval turns it into growth. Every decision is
                  stored with a timestamp, trimming resets approval for a fresh
                  look, and rejected clips can never publish, even through the
                  API. Control stays with you, momentum stays with the channel.
                </p>
                <div className="mt-auto pt-[18px]">
                  <div className="flex flex-wrap items-center gap-2.5">
                    <button
                      type="button"
                      className={BTN_PRIMARY}
                      disabled={gate === 'approved' || gate === 'published'}
                      onClick={() => setGate('approved')}
                    >
                      {gate === 'approved' || gate === 'published' ? (
                        <>
                          <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden>
                            <path d="M4 12.5 9.5 18 20 6.5" />
                          </svg>
                          Approved
                        </>
                      ) : (
                        'Approve clip'
                      )}
                    </button>
                    <button type="button" className={BTN_GHOST} onClick={() => setGate('rejected')}>
                      Reject
                    </button>
                    <button
                      type="button"
                      className={BTN_GHOST}
                      disabled={gate !== 'approved'}
                      onClick={() => setGate('published')}
                    >
                      Publish to YouTube
                    </button>
                    <span className="w-full text-[13px] text-[#bcc9b8]" aria-live="polite">
                      {gate === 'approved' && (
                        <>State: <b className="text-[#f2c14e]">approved</b> — publishing unlocked — nice, one more step forward.</>
                      )}
                      {gate === 'published' && (
                        <>State: <b className="text-[#f2c14e]">approved</b> — in the real factory this uploads now. (Demo: nothing sent.)</>
                      )}
                      {gate === 'rejected' && (
                        <>State: <b className="text-[#f2c14e]">rejected</b> — this clip stays unpublished. The next one may be the winner.</>
                      )}
                      {gate === 'pending' && (
                        <>State: <b className="text-[#f2c14e]">pending</b> — one yes away from publishing.</>
                      )}
                    </span>
                  </div>
                </div>
              </article>
            </DashReveal>

            <DashReveal delayMs={70} className="col-span-2 max-[1020px]:col-span-3 max-[640px]:col-span-6">
              <article className={`${tile} h-full`}>
                <h3 className={tileH} style={{ fontFamily: DISPLAY }}>Today's factory</h3>
                <p className={tileP}>
                  {approvedToday >= 10
                    ? 'Approved today — the day is won.'
                    : `Approved today — ${10 - approvedToday} more and the day is won.`}
                </p>
                <div className="mt-auto pt-[18px]">
                  <div className="text-[52px] font-extrabold leading-none" style={{ fontFamily: DISPLAY }}>
                    {jobs === null ? '—' : <CountUp value={approvedToday} />}
                    <span className="text-[26px] text-[#97a892]"> / 10</span>
                  </div>
                  <div
                    className="mt-4 grid grid-cols-5 gap-1.5"
                    role="img"
                    aria-label={`${Math.min(10, approvedToday)} of 10 clip slots filled today`}
                  >
                    {Array.from({ length: 10 }, (_, i) => (
                      <i
                        key={i}
                        className={`h-[26px] rounded-[6px] border ${
                          i < Math.min(10, approvedToday)
                            ? 'border-[#14d98c]'
                            : 'border-[rgba(255,255,255,0.15)] bg-transparent'
                        }`}
                        style={
                          i < Math.min(10, approvedToday)
                            ? { background: 'linear-gradient(180deg,#2fe39c,#14d98c)' }
                            : undefined
                        }
                      />
                    ))}
                  </div>
                  <p className="mb-0 mt-2.5 text-[13px] font-semibold">
                    <b className="text-[#f2c14e]">{approvedToday} of 10</b> clips today —{' '}
                    {approvedToday >= 10
                      ? 'day won, growth compounding'
                      : `${10 - approvedToday} to go${approvedToday >= 5 ? ', you are on pace' : ''}`}
                  </p>
                  <svg className="mt-3.5 block" width="100%" height="34" viewBox="0 0 220 34" preserveAspectRatio="none" aria-hidden>
                    <polyline points={sparkPoints} fill="none" stroke="#f2c14e" strokeWidth="2.5" strokeLinecap="round" />
                    <circle cx="220" cy={30 - (week[6].approved / sparkMax) * 27} r="3.5" fill="#f2c14e" />
                  </svg>
                  <div className="mt-4 flex items-center gap-2 border-t pt-3.5 text-[12.5px] text-[#bcc9b8]" style={{ borderColor: LINE }}>
                    <span>Week</span>
                    <span className="ml-auto inline-flex gap-1" aria-hidden>
                      {week.map((d) => (
                        <i
                          key={d.label}
                          className={`h-[7px] w-[7px] rounded-full border ${
                            d.today
                              ? 'border-[#14d98c] bg-[#14d98c]'
                              : d.past
                                ? 'border-[rgba(20,217,140,0.45)] bg-[rgba(20,217,140,0.45)]'
                                : 'border-[rgba(255,255,255,0.15)] bg-transparent'
                          }`}
                        />
                      ))}
                    </span>
                    <span>{todayName} today</span>
                  </div>
                </div>
              </article>
            </DashReveal>

            <DashReveal delayMs={140} className="col-span-3 max-[640px]:col-span-6">
              <article className={`${tile} h-full`}>
                <h3 className={tileH} style={{ fontFamily: DISPLAY }}>One GPU worker, on purpose</h3>
                <p className={tileP}>
                  Your RTX 3050 is enough. Clipper runs one GPU-heavy job at a
                  time, shows name and VRAM use, and never silently falls back
                  to CPU — steady progress, job after job.
                </p>
                <div className="mt-auto grid gap-2 pt-[18px]">
                  {queueRows.length > 0 ? (
                    queueRows.map((j) => (
                      <div key={j.id} className={qrow}>
                        <span className="min-w-0 overflow-hidden text-ellipsis whitespace-nowrap">
                          {j.source_title || j.source}
                        </span>
                        <span
                          className={`ml-auto whitespace-nowrap text-[11.5px] font-semibold ${
                            j.status === 'running'
                              ? 'text-[#14d98c]'
                              : j.status === 'queued'
                                ? 'text-[#97a892]'
                                : 'text-[#bcc9b8]'
                          }`}
                        >
                          {j.status === 'running'
                            ? `${j.step_label ?? j.step ?? 'Working'} · ${jobPct(j)}%`
                            : j.status === 'queued'
                              ? 'Queued'
                              : j.status === 'awaiting_selection'
                                ? `${j.candidates.length} clips to pick`
                                : `${j.clips.length} clips ready`}
                        </span>
                      </div>
                    ))
                  ) : (
                    <>
                      <div className={qrow}>
                        <span>{jobs === null ? 'Loading the queue…' : 'No jobs yet'}</span>
                        <span className="ml-auto whitespace-nowrap text-[11.5px] font-semibold text-[#97a892]">
                          {jobs === null ? '…' : 'GPU idle'}
                        </span>
                      </div>
                      <div className={qrow}>
                        <span>Your first podcast</span>
                        <span className="ml-auto whitespace-nowrap text-[11.5px] font-semibold text-[#97a892]">Queued next</span>
                      </div>
                      <button type="button" className={`${BTN_PRIMARY} justify-self-start`} onClick={onNewJob}>
                        Start a new job
                      </button>
                    </>
                  )}
                </div>
              </article>
            </DashReveal>

            <DashReveal delayMs={210} className="col-span-3 max-[640px]:col-span-6">
              <article className={`${tile} h-full`}>
                <h3 className={tileH} style={{ fontFamily: DISPLAY }}>Captions that keep up</h3>
                <p className={tileP}>
                  Word-level karaoke highlighting in Devanagari or English, timed
                  to the voice. Hindi stays Hindi — language is set explicitly,
                  never guessed into the wrong script.
                </p>
                <div className="mt-auto pt-[18px]">
                  <Karaoke
                    words={['हार', 'वह', 'है', 'जो', 'रुक', 'गया,', 'चलने', 'वाला', 'कभी', 'नहीं', 'हारता।']}
                    stepMs={460}
                    dimOpacity={0.68}
                    className="m-0 text-2xl font-extrabold leading-[1.35] text-[#d7e2dc]"
                    style={{ fontFamily: DISPLAY }}
                  />
                  <div className="mt-3.5 flex flex-wrap gap-2">
                    {['Devanagari', 'English', 'Safe-zone placed'].map((c) => (
                      <span key={c} className="rounded-full border border-[rgba(255,255,255,0.15)] px-2.5 py-1 text-xs text-[#bcc9b8]">
                        {c}
                      </span>
                    ))}
                  </div>
                </div>
              </article>
            </DashReveal>

            <DashReveal delayMs={280} className="col-span-3 max-[640px]:col-span-6">
              <article className={`${tile} h-full`}>
                <h3 className={tileH} style={{ fontFamily: DISPLAY }}>Ten clips reviewed before your chai cools</h3>
                <p className={tileP}>
                  The Review Studio is built for momentum: one clip at a time,
                  score and reason beside it, keyboard-first decisions. Try it —
                  press the keys.
                </p>
                <div className="mt-auto pt-[18px]">
                  <div className="mb-3.5 rounded-[10px] border border-[rgba(255,255,255,0.08)] bg-[#0a0a0a] px-4 py-3.5">
                    <div className="overflow-hidden text-ellipsis whitespace-nowrap text-sm font-semibold">
                      {kbdClips[kbdIdx % kbdClips.length]?.t}
                    </div>
                    <div className="mt-0.5 text-[12.5px] text-[#97a892]">
                      {kbdClips[kbdIdx % kbdClips.length]?.m}
                    </div>
                    <div className="mt-2.5 text-[12.5px] font-semibold text-[#bcc9b8]" aria-live="polite">
                      {kbdMsg ?? 'Pending — your call, your channel.'}
                    </div>
                  </div>
                  <div className="flex flex-wrap items-center gap-2 text-[13px] text-[#bcc9b8]">
                    <kbd className="rounded-[6px] border border-b-2 border-[rgba(255,255,255,0.15)] bg-[#191d16] px-[9px] py-[3px] text-xs text-[#fbfbf4]" style={{ fontFamily: MONO }}>A</kbd>
                    approve
                    <kbd className="rounded-[6px] border border-b-2 border-[rgba(255,255,255,0.15)] bg-[#191d16] px-[9px] py-[3px] text-xs text-[#fbfbf4]" style={{ fontFamily: MONO }}>R</kbd>
                    reject
                    <kbd className="rounded-[6px] border border-b-2 border-[rgba(255,255,255,0.15)] bg-[#191d16] px-[9px] py-[3px] text-xs text-[#fbfbf4]" style={{ fontFamily: MONO }}>→</kbd>
                    next clip
                  </div>
                </div>
              </article>
            </DashReveal>

            <DashReveal delayMs={350} className="col-span-3 max-[640px]:col-span-6">
              <article className={`${tile} h-full`}>
                <h3 className={tileH} style={{ fontFamily: DISPLAY }}>Automation stays behind your switch</h3>
                <p className={tileP}>
                  Channel monitors notify by default; auto-clipping only if you
                  deliberately turn it on. Scoring boosts default off. The
                  reviewer works in assist mode. Nothing runs “directly” behind
                  your back.
                </p>
                <div className="mt-auto grid gap-2 pt-[18px]">
                  {[
                    ['Channel monitor', 'Notify only', 'text-[#bcc9b8]'],
                    ['Scoring boost', 'Off', 'text-[#97a892]'],
                    ['Reviewer', 'Assist mode', 'text-[#bcc9b8]'],
                    ['Auto-publish', 'Permanently off', 'text-[#97a892]'],
                  ].map(([k, v, cls]) => (
                    <div key={k} className={qrow}>
                      <span>{k}</span>
                      <span className={`ml-auto whitespace-nowrap text-[11.5px] font-semibold ${cls}`}>{v}</span>
                    </div>
                  ))}
                </div>
              </article>
            </DashReveal>
          </div>
        </div>
      </section>

      {/* ── Factory board ────────────────────────────────────────── */}
      <section id="factory" className="pb-[88px] pt-2 max-[640px]:pb-[60px]">
        <div className={WRAP}>
          <SecHead
            kicker="Factory board"
            title="Today is already moving"
            lede="Sources in, clips out, a calendar filling up as you approve. Jobs survive restarts and re-queue after a crash — progress is never lost."
          />
          <div className="grid grid-cols-[1.25fr_0.75fr] items-stretch gap-4 max-[1020px]:grid-cols-1">
            <DashReveal>
              <div className={`${PANEL} flex h-full flex-col overflow-hidden`}>
                <div className="flex items-center gap-3 border-b px-[22px] py-[18px]" style={{ borderColor: LINE }}>
                  <h3 className="text-base font-bold tracking-[-0.02em]" style={{ fontFamily: DISPLAY }}>Pipeline</h3>
                  <span className="ml-auto text-[12.5px] text-[#97a892]">
                    1 GPU worker · Whisper medium
                    {jobs !== null && jobs.length > 0
                      ? ` · ${counts.queued} queued · ${counts.running} running · ${counts.awaiting} awaiting your pick · ${counts.done} done · ${counts.failed} failed`
                      : ''}
                  </span>
                </div>
                {pipelineJobs.length > 0 ? (
                  pipelineJobs.map((j, i) => (
                    <DashReveal key={j.id} delayMs={i * 70}>
                      <button
                        type="button"
                        onClick={() => onOpenJob(j)}
                        className={`grid w-full grid-cols-[1fr_auto] gap-x-4 gap-y-1.5 bg-transparent px-[22px] py-4 text-left text-[#fbfbf4] transition-colors duration-200 hover:bg-[rgba(255,255,255,0.03)] ${
                          i < pipelineJobs.length - 1 ? 'border-b' : ''
                        }`}
                        style={{ borderColor: LINE }}
                      >
                        <span className="min-w-0">
                          <span className="block overflow-hidden text-ellipsis whitespace-nowrap text-[14.5px] font-semibold">
                            {j.source_title || j.source}
                          </span>
                          <span className="block text-[12.5px] text-[#97a892]">{jobMeta(j)}</span>
                        </span>
                        <span className="flex items-center gap-2 self-center">
                          <span
                            className={`whitespace-nowrap text-xs font-semibold ${
                              j.status === 'running' || j.status === 'awaiting_selection'
                                ? 'text-[#14d98c]'
                                : j.status === 'queued'
                                  ? 'text-[#97a892]'
                                  : j.status === 'failed'
                                    ? 'text-[#f0718a]'
                                    : 'text-[#bcc9b8]'
                            }`}
                          >
                            {jobStatusText(j)}
                          </span>
                        </span>
                        <span className="col-span-full block h-1 overflow-hidden rounded-[2px] bg-[rgba(255,255,255,0.09)]">
                          <span
                            className="block h-full bg-[#14d98c]"
                            style={{
                              width: `${jobPct(j)}%`,
                              transition: 'width .6s linear',
                            }}
                          />
                        </span>
                      </button>
                    </DashReveal>
                  ))
                ) : (
                  <div className="px-[22px] py-8">
                    <p className="m-0 font-semibold">
                      {jobs === null
                        ? 'Loading the pipeline…'
                        : error
                          ? 'Pipeline unavailable — backend did not answer.'
                          : 'No jobs yet — the factory is quiet.'}
                    </p>
                    <p className="mb-0 mt-1 text-sm text-[#bcc9b8]">
                      Your first job takes one link. Jobs, clips and approvals
                      will show up here as real work flows through.
                    </p>
                    {jobs !== null && !error && (
                      <button type="button" className={`${BTN_PRIMARY} mt-4`} onClick={onNewJob}>
                        Create your first job
                      </button>
                    )}
                  </div>
                )}
              </div>
            </DashReveal>

            <DashReveal delayMs={70}>
              <div className={`${PANEL} flex h-full flex-col overflow-hidden`}>
                <div className="flex items-center gap-3 border-b px-[22px] py-[18px]" style={{ borderColor: LINE }}>
                  <h3 className="text-base font-bold tracking-[-0.02em]" style={{ fontFamily: DISPLAY }}>Publishing week</h3>
                  <span className="ml-auto text-[12.5px] text-[#97a892]">approved clips</span>
                </div>
                <div className="grid flex-1 grid-cols-7 content-stretch gap-1.5 px-[18px] py-5 max-[640px]:grid-cols-4">
                  {week.map((d, i) => (
                    <DashReveal key={d.label} delayMs={i * 70} className="min-w-0">
                      <div
                        className={`flex h-full min-h-[92px] min-w-0 flex-col items-center justify-center overflow-hidden rounded-[10px] border bg-[#0a0a0a] px-0.5 py-2.5 text-center max-[640px]:min-h-[76px] ${
                          d.today
                            ? 'border-[rgba(242,193,78,0.65)] shadow-[0_0_0_1px_rgba(242,193,78,0.25),0_10px_28px_rgba(242,193,78,0.08)]'
                            : 'border-[rgba(255,255,255,0.08)]'
                        }`}
                      >
                        <div className="text-[11px] font-semibold text-[#97a892]">{d.label}</div>
                        <div
                          className={`mt-1 text-[19px] font-extrabold ${d.today ? 'text-[#f2c14e]' : ''}`}
                          style={{ fontFamily: DISPLAY }}
                        >
                          {jobs === null ? '—' : d.approved}
                        </div>
                        <div className="whitespace-nowrap text-[11px] text-[#97a892]">
                          {d.today ? 'today' : d.past ? 'approved' : 'planned'}
                        </div>
                      </div>
                    </DashReveal>
                  ))}
                </div>
                <p className="m-0 px-[22px] pb-5 text-[13px] text-[#bcc9b8]">
                  Every planned day is a day your channel shows up. Scheduled
                  publishing only uses clips you already approved.
                  {insights && insights.total_clips_with_stats > 0 ? (
                    <>
                      {' '}
                      So far:{' '}
                      <b className="text-[#fbfbf4]">
                        {Math.round(insights.overall_avg_views).toLocaleString()} average views
                      </b>{' '}
                      across {insights.total_clips_with_stats} published clip
                      {insights.total_clips_with_stats === 1 ? '' : 's'} with stats
                      {insights.best_bucket
                        ? ` — strongest opening pattern: ${insights.best_bucket}.`
                        : '.'}
                    </>
                  ) : (
                    ' No published-clip stats yet — real view averages land here once clips are live.'
                  )}
                </p>
              </div>
            </DashReveal>
          </div>
        </div>
      </section>


      {/* ── Promo film ───────────────────────────────────────────── */}
      <section id="promo" className="pb-[88px] pt-2 max-[640px]:pb-[60px]">
        <div className={WRAP}>
          <SecHead
            kicker="Watch the film"
            title="Universal Clipper, in forty seconds"
            lede="Podcast in, AI scores, you approve, it publishes — the whole factory in one short film."
          />
          <DashReveal><PromoVideo /></DashReveal>
        </div>
      </section>

      {/* ── Every room in the factory ────────────────────────────── */}
      <section id="rooms" className="pb-[88px] pt-2 max-[640px]:pb-[60px]">
        <div className={WRAP}>
          <SecHead
            kicker="Every room in the factory"
            title="One dashboard, every door"
            lede="The whole platform from here — review, monitors, publishing, insights, clients. Live counts, honest empty states, one click to each room."
          />
          <div className="grid grid-cols-4 gap-4 max-[1020px]:grid-cols-2 max-[520px]:grid-cols-1">
            {([
              { page: 'review' as DashPage, t: 'Jobs & Review', d: 'Pick a job, review its clips, approve with your own yes.', stat: jobs === null ? 'loading…' : `${pendingApproval} awaiting your call` },
              { page: 'new' as DashPage, t: 'New Job', d: 'Paste a podcast link or drop a file. Hindi by default, 10 clips.', stat: counts.running ? `${counts.running} running · ${counts.queued} queued` : 'GPU ready when you are' },
              { page: 'publish' as DashPage, t: 'Publish Queue', d: 'Only approved clips leave. Locked stays locked, history kept.', stat: jobs === null ? 'loading…' : `${publishedCount} published so far` },
              { page: 'monitors' as DashPage, t: 'Monitors', d: 'Channels watched for you. Notify by default, auto only if you choose.', stat: monitorCount === null ? 'checking…' : `${monitorCount} channel${monitorCount === 1 ? '' : 's'} watched` },
              { page: 'live' as DashPage, t: 'Live Mode', d: 'Clip a live stream while it runs, moments as they happen.', stat: 'Opt-in, never direct' },
              { page: 'insights' as DashPage, t: 'Insights', d: 'What actually performed — views, patterns, strongest openings.', stat: insights && insights.total_clips_with_stats > 0 ? `${Math.round(insights.overall_avg_views).toLocaleString()} avg views` : 'Stats land after publishing' },
              { page: 'clients' as DashPage, t: 'Clients', d: 'Separate workspaces per channel, each with its own defaults.', stat: clientCount === null ? 'checking…' : `${clientCount} workspace${clientCount === 1 ? '' : 's'}` },
              { page: 'settings' as DashPage, t: 'Settings', d: 'Model, language, captions, theme — your factory, your rules.', stat: gpu ? `${gpuShort.name}${gpuShort.vram ? ` · ${gpuShort.vram}` : ''}` : 'Checking the floor…' },
            ]).map((r, i) => (
              <DashReveal key={r.page} delayMs={(i % 4) * 70} className="min-w-0">
                <button
                  type="button"
                  onClick={() => (r.page === 'review' ? onOpenReview() : r.page === 'new' ? onNewJob() : onNavigate?.(r.page))}
                  className={`${tile} h-full w-full text-left`}
                >
                  <span className="flex items-center justify-between gap-2">
                    <span className={tileH} style={{ fontFamily: DISPLAY }}>{r.t}</span>
                    <span aria-hidden className="text-[#14d98c]">→</span>
                  </span>
                  <span className={tileP}>{r.d}</span>
                  <span className="mt-auto pt-4 text-[12.5px] font-semibold text-[#f2c14e]">{r.stat}</span>
                </button>
              </DashReveal>
            ))}
          </div>
        </div>
      </section>

      {/* ── CTA ──────────────────────────────────────────────────── */}
      <section className="border-t bg-[#0a0a0a] py-[88px] max-[640px]:py-[60px]" style={{ borderColor: LINE }}>
        <div className={`${WRAP} grid grid-cols-[1.2fr_0.8fr] items-center gap-12 max-[1020px]:grid-cols-1 max-[1020px]:gap-7`}>
          <DashReveal>
            <h2
              className="max-w-[16ch] text-[clamp(28px,3.6vw,40px)] font-bold leading-[1.12] tracking-[-0.02em]"
              style={{ fontFamily: DISPLAY }}
            >
              <Words text="Your next ten Shorts are waiting." />
            </h2>
            <p className="mb-0 mt-3.5 max-w-[62ch] text-[#bcc9b8]">
              Open the Review Studio: ten scored clips, your approval
              gate, the reviewer explaining itself. Approve a few, and the week
              starts filling itself.
            </p>
          </DashReveal>
          <DashReveal delayMs={70}>
            <button
              type="button"
              className={`${BTN_PRIMARY} px-[26px] py-3.5 text-[15px]`}
              onClick={onOpenReview}
            >
              Open Review Studio
            </button>
            <p className="mb-0 mt-3.5 text-[13px] text-[#97a892]">
              {pendingApproval > 0
                ? `${pendingApproval} clip${pendingApproval === 1 ? '' : 's'} waiting for your yes. Nothing publishes without your approval.`
                : 'Nothing publishes without your approval — human approval always.'}
            </p>
          </DashReveal>
        </div>
      </section>
    </div>
  )
}
