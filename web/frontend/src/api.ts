// API client for the Universal Clipper web backend.
const API_BASE: string =
  (import.meta.env.VITE_API_URL as string | undefined) ?? 'http://localhost:8000'

export type JobStatus = 'queued' | 'running' | 'done' | 'failed'
export type SourceType = 'youtube' | 'upload'

export interface JobOptions {
  num_clips: number
  language: string | null
  model: string
  /** Series 2 caption look. Defaults reproduce the classic renders. */
  caption_template: string
  brand_color: string | null
}

export type AiTextStatus =
  | 'not_generated'
  | 'generating'
  | 'ready'
  | 'edited'
  | 'failed'
  | 'not_configured'

export interface AiTextState {
  status: AiTextStatus
  title: string | null
  description: string | null
  /** Bare hashtag words, no leading '#'. */
  hashtags: string[]
  error: string | null
  /** Setup hint, present when status is 'not_configured'. */
  message: string | null
}

export type TrimStatus = 'idle' | 'rendering' | 'failed'

export interface TrimState {
  status: TrimStatus
  error: string | null
}

export type PublishPlatform = 'youtube' | 'instagram'
export type PublishStatus =
  | 'not_started'
  | 'not_configured'
  | 'publishing'
  | 'published'
  | 'failed'

export interface PublishState {
  status: PublishStatus
  url: string | null
  error: string | null
  /** Setup hint, present when status is 'not_configured'. */
  message: string | null
  published_at: number | null
}

export interface Clip {
  clip_id: string
  title: string
  score: number
  duration: number
  filename: string
  size_mb: number | null
  tracking_mode: string | null
  publish: Record<PublishPlatform, PublishState>
  /** Range in the source video (seconds), when recorded. */
  start: number | null
  end: number | null
  ai_text: AiTextState
  /** Path-only URL of the auto thumbnail (prefix with apiUrl()), or null. */
  thumbnail_url: string | null
  trim: TrimState
}

export interface Job {
  id: string
  source_type: SourceType
  source: string
  status: JobStatus
  step: string | null
  error: string | null
  created_at: number
  started_at: number | null
  finished_at: number | null
  options: JobOptions
  clips: Clip[]
  video_id: string | null
  thumbnail_url: string | null
  embed_url: string | null
  steps: string[]
  step_index: number
  step_label: string | null
  elapsed_seconds: number
  /** Real % inside the current step (Transcribing/Rendering only), else null. */
  step_progress: number | null
}

/** Client-side twin of the backend parser — used only for the live
 * thumbnail preview on the New Job form. Returns null if unparseable. */
export function parseYouTubeId(url: string): string | null {
  const m =
    /youtube\.com\/watch\?[^#]*\bv=([A-Za-z0-9_-]{11})/.exec(url) ??
    /youtube\.com\/(?:shorts|embed|live)\/([A-Za-z0-9_-]{11})/.exec(url) ??
    /youtu\.be\/([A-Za-z0-9_-]{11})/.exec(url)
  return m ? m[1] : null
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, init)
  if (!res.ok) {
    let detail = `${res.status} ${res.statusText}`
    try {
      const body: unknown = await res.json()
      if (body && typeof body === 'object' && 'detail' in body) {
        detail = String((body as { detail: unknown }).detail)
      }
    } catch {
      /* keep the status-line message */
    }
    throw new Error(detail)
  }
  return (await res.json()) as T
}

export function listJobs(): Promise<Job[]> {
  return request<Job[]>('/api/jobs')
}

export function getJob(id: string): Promise<Job> {
  return request<Job>(`/api/jobs/${id}`)
}

export function createYouTubeJob(
  url: string,
  options: Omit<JobOptions, 'model'> & { model?: string },
): Promise<Job> {
  return request<Job>('/api/jobs', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ source_type: 'youtube', url, options }),
  })
}

export function createUploadJob(
  file: File,
  options: {
    num_clips: number
    language: string | null
    caption_template?: string
    brand_color?: string | null
  },
): Promise<Job> {
  const form = new FormData()
  form.append('file', file)
  form.append('num_clips', String(options.num_clips))
  if (options.language) form.append('language', options.language)
  if (options.caption_template) form.append('caption_template', options.caption_template)
  if (options.brand_color) form.append('brand_color', options.brand_color)
  return request<Job>('/api/jobs', { method: 'POST', body: form })
}

export async function deleteJob(id: string): Promise<void> {
  const res = await fetch(`${API_BASE}/api/jobs/${id}`, { method: 'DELETE' })
  if (!res.ok && res.status !== 204) throw new Error(`Delete failed: ${res.status}`)
}

export function clipFileUrl(jobId: string, clipId: string): string {
  return `${API_BASE}/api/jobs/${jobId}/clips/${clipId}/file`
}

/** Prefix a path-only API URL (e.g. a clip's thumbnail_url) with the base. */
export function apiUrl(path: string): string {
  return `${API_BASE}${path}`
}

/** Kick off AI title/description/hashtag generation for all of a job's
 * clips. Returns the updated job; generation runs in the background —
 * poll getJob() for each clip's ai_text state. */
export function generateText(jobId: string): Promise<Job> {
  return request<Job>(`/api/jobs/${jobId}/generate-text`, { method: 'POST' })
}

/** Save user-edited publish text for one clip. */
export function updateClipText(
  jobId: string,
  clipId: string,
  text: { title: string; description: string; hashtags: string[] },
): Promise<Job> {
  return request<Job>(`/api/jobs/${jobId}/clips/${clipId}/text`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(text),
  })
}

/** Shift one clip's start/end (seconds, may be negative) and re-render
 * just that clip in the background. Poll getJob() for the trim state. */
export function trimClip(
  jobId: string,
  clipId: string,
  deltas: { start_delta: number; end_delta: number },
): Promise<Job> {
  return request<Job>(`/api/jobs/${jobId}/clips/${clipId}/trim`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(deltas),
  })
}

/** Start a one-click publish. Returns the updated job; the publish itself
 * runs in the background — poll getJob() for the per-clip publish state. */
export function publishClip(
  jobId: string,
  clipId: string,
  platform: PublishPlatform,
): Promise<Job> {
  return request<Job>(`/api/jobs/${jobId}/clips/${clipId}/publish`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ platform }),
  })
}
