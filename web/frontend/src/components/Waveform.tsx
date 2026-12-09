import { useEffect, useRef, useState } from 'react'

/** Waveform strip (extras pack).
 *
 * Data source: the clip record carries NO per-clip energy data, so the
 * peaks are computed client-side — the clip file is fetched and decoded
 * with WebAudio (OfflineAudioContext.decodeAudioData), then reduced to
 * ~64 peak buckets. Results are cached per URL in a module-level Map,
 * so the theater view reuses the card's decode for free.
 *
 * Everything is lazy and failure-silent: decoding starts only when the
 * strip approaches the viewport (IntersectionObserver) and is scheduled
 * off the critical path (requestIdleCallback); the poster/video paints
 * first regardless. ANY failure (network, CORS, decode) hides the
 * strip without a trace. */

const BUCKETS = 64

const peaksCache = new Map<string, Promise<Float32Array | null>>()

function computePeaks(url: string): Promise<Float32Array | null> {
  const cached = peaksCache.get(url)
  if (cached) return cached
  const promise = (async () => {
    try {
      const res = await fetch(url)
      if (!res.ok) return null
      const raw = await res.arrayBuffer()
      const Ctor =
        window.OfflineAudioContext ??
        (window as unknown as { webkitOfflineAudioContext?: typeof OfflineAudioContext })
          .webkitOfflineAudioContext
      if (!Ctor) return null
      const ctx = new Ctor(1, 1, 44100)
      const audio = await ctx.decodeAudioData(raw)
      const ch0 = audio.getChannelData(0)
      const ch1 = audio.numberOfChannels > 1 ? audio.getChannelData(1) : null
      const peaks = new Float32Array(BUCKETS)
      const perBucket = Math.max(1, Math.floor(ch0.length / BUCKETS))
      // Stride-sample inside each bucket: full peak accuracy isn't
      // needed for a 64-bar strip and long clips stay cheap.
      const stride = Math.max(1, Math.floor(perBucket / 240))
      for (let b = 0; b < BUCKETS; b++) {
        let max = 0
        const start = b * perBucket
        const end = Math.min(ch0.length, start + perBucket)
        for (let i = start; i < end; i += stride) {
          const v = ch1 ? (Math.abs(ch0[i]) + Math.abs(ch1[i])) / 2 : Math.abs(ch0[i])
          if (v > max) max = v
        }
        peaks[b] = max
      }
      return peaks
    } catch {
      return null
    }
  })()
  peaksCache.set(url, promise)
  return promise
}

function drawPeaks(canvas: HTMLCanvasElement, peaks: Float32Array) {
  const dpr = window.devicePixelRatio || 1
  const width = canvas.clientWidth
  const height = canvas.clientHeight
  if (width === 0 || height === 0) return
  canvas.width = Math.round(width * dpr)
  canvas.height = Math.round(height * dpr)
  const g = canvas.getContext('2d')
  if (!g) return
  g.scale(dpr, dpr)
  g.clearRect(0, 0, width, height)
  const barSlot = width / BUCKETS
  const barWidth = Math.max(1.5, barSlot * 0.55)
  const mid = height / 2
  for (let i = 0; i < BUCKETS; i++) {
    const amp = Math.max(0.06, Math.min(1, peaks[i]))
    const h = amp * (height - 4)
    const x = i * barSlot + (barSlot - barWidth) / 2
    // Emerald bars; louder buckets read deeper, quieter ones paler.
    g.fillStyle = `rgba(4, 120, 87, ${0.35 + amp * 0.6})`
    g.beginPath()
    g.roundRect(x, mid - h / 2, barWidth, h, barWidth / 2)
    g.fill()
  }
}

export default function Waveform({
  src,
  className = '',
  tone = 'light',
}: {
  src: string
  className?: string
  /** 'light' = strip on the white card body; 'dark' = inside the theater panel header area. */
  tone?: 'light' | 'dark'
}) {
  const wrapRef = useRef<HTMLDivElement>(null)
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const [peaks, setPeaks] = useState<Float32Array | null>(null)
  const [hidden, setHidden] = useState(false)

  useEffect(() => {
    let live = true
    const el = wrapRef.current
    if (!el) return
    const start = () => {
      void computePeaks(src).then((p) => {
        if (!live) return
        if (p) setPeaks(p)
        else setHidden(true)
      })
    }
    const io = new IntersectionObserver(
      (entries) => {
        if (!entries[0]?.isIntersecting) return
        io.disconnect()
        // Off the critical path: decode when the browser is idle.
        if ('requestIdleCallback' in window) {
          window.requestIdleCallback(start, { timeout: 2500 })
        } else {
          setTimeout(start, 60)
        }
      },
      { rootMargin: '160px' },
    )
    io.observe(el)
    return () => {
      live = false
      io.disconnect()
    }
  }, [src])

  useEffect(() => {
    if (peaks && canvasRef.current) drawPeaks(canvasRef.current, peaks)
  }, [peaks])

  if (hidden) return null

  return (
    <div
      ref={wrapRef}
      className={`${tone === 'dark' ? 'bg-white/5' : 'bg-paper'} rounded-lg px-2 py-1.5 ${className}`}
      aria-hidden={!peaks}
    >
      <canvas
        ref={canvasRef}
        className="h-9 w-full"
        role="img"
        aria-label={peaks ? 'Audio waveform of this clip' : undefined}
      />
    </div>
  )
}
