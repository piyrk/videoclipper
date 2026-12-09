// API client for the Universal Clipper web backend.
const API_BASE: string =
  (import.meta.env.VITE_API_URL as string | undefined) ?? 'http://localhost:8000'

export type JobStatus = 'queued' | 'running' | 'done' | 'failed'
export type SourceType = 'youtube' | 'upload'

export interface JobOptions {
  num_clips: number
  language: string | null
  model: string
}

export interface Clip {
  clip_id: string
  title: string
  score: number
  duration: number
  filename: string
  size_mb: number | null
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
  options: { num_clips: number; language: string | null },
): Promise<Job> {
  const form = new FormData()
  form.append('file', file)
  form.append('num_clips', String(options.num_clips))
  if (options.language) form.append('language', options.language)
  return request<Job>('/api/jobs', { method: 'POST', body: form })
}

export async function deleteJob(id: string): Promise<void> {
  const res = await fetch(`${API_BASE}/api/jobs/${id}`, { method: 'DELETE' })
  if (!res.ok && res.status !== 204) throw new Error(`Delete failed: ${res.status}`)
}

export function clipFileUrl(jobId: string, clipId: string): string {
  return `${API_BASE}/api/jobs/${jobId}/clips/${clipId}/file`
}
