// API client for the Universal Clipper web backend.
const API_BASE: string =
  (import.meta.env.VITE_API_URL as string | undefined) ?? 'http://localhost:8000'

export type JobStatus = 'queued' | 'running' | 'awaiting_selection' | 'done' | 'failed'
export type SourceType = 'youtube' | 'upload'

export interface JobOptions {
  num_clips: number
  language: string | null
  model: string
  /** Series 2 caption look. Defaults reproduce the classic renders. */
  caption_template: string
  brand_color: string | null
  /** Series 3 insight bias — strictly opt-in, defaults off. */
  use_insights: boolean
  /** Series 5: what kind of moment to rank for. */
  focus: 'mixed' | 'comedy' | 'educational'
  /** Series 5: 'review' pauses after scoring for a human pick (the
   * default); 'auto' renders the top-N end-to-end. */
  selection_mode: 'review' | 'auto'
  /** Series 7 reviewer agent (review-mode jobs only): 'assist'
   * (default) shows verdicts and pre-ticks high-confidence approves;
   * 'auto' is a deliberate opt-in that pre-selects the agent's picks
   * but still pauses for your Render click; 'off' disables it.
   * The agent never renders or publishes by itself. */
  review_agent: 'off' | 'assist' | 'auto'
  /** Series 8 interactive clips — opt-in per job, default off.
   * caption_emoji only takes effect with caption_emphasis. */
  punch_in: boolean
  caption_emphasis: boolean
  caption_emoji: boolean
  /** Series 8 Steps 2+3 — opt-in per job, default off.
   * cta_text only takes effect with cta_card. */
  sfx: boolean
  hook_overlay: boolean
  progress_bar: boolean
  cta_card: boolean
  cta_text: string
  /** Series 8 Step 4 thumbnail design. Classic = Series 2 look. */
  thumbnail_style: 'classic' | 'bold'
  /** Series 8 Step 5 — stock b-roll overlays (local folder
   * data/broll_local/<concept>/, or a free PIXABAY_API_KEY /
   * COVERR_API_KEY / PEXELS_API_KEY on the backend) and
   * split-screen layout. */
  broll: boolean
  layout: 'standard' | 'face' | 'full' | 'split'
}

/** Series 6: the LLM's standalone-short rubric for a candidate —
 * each axis 0-100 or null when ungraded. */
export interface CandidateRubric {
  /** First-3-seconds pull. */
  hook: number | null
  /** Makes sense without the full video. */
  standalone: number | null
  /** Satisfying peak or ending inside the clip. */
  payoff: number | null
  /** Would rewatch or share. */
  replay: number | null
}

/** Series 5: the LLM's scene classification of a candidate or clip.
 * Series 6: may also carry rubric grades from the same batched call. */
export interface CandidateTags {
  category: 'comedy' | 'emotional' | 'shocking' | 'insightful' | 'general'
  /** 0-100 — how strongly it fits its category. */
  score: number
  reason: string
  rubric?: CandidateRubric | null
}

/** Series 5: non-LLM signals for one review candidate. */
export interface CandidateSignals {
  /** Reaction-spike heuristic (loudness pattern) — NOT laughter
   * detection. Null when no audio track was available to judge. */
  reaction: boolean | null
  /** Max most-replayed heat (0-1) overlapping the range; null when
   * the platform exposed no heatmap for this video. */
  replay_heat: number | null
  /** Series 6: scene cuts per minute inside the range; null when
   * scene detection was unavailable. */
  scene_cuts_per_min: number | null
  /** Series 6: face-expression energy 0-100 (landmark-geometry
   * heuristic — NOT emotion recognition); null when unavailable. */
  expression: number | null
}

/** Series 7: the reviewer agent's verdict for one candidate.
 * confidence is approval confidence (0-1). gate: 'approve'
 * (>= 0.80, pre-ticked), 'reject' (<= 0.30), or 'needs_your_eye'
 * (middle — unticked, flagged for your call). */
export interface AgentVerdict {
  verdict: 'approve' | 'reject'
  confidence: number
  reason: string
  suggested_rank: number | null
  gate: 'approve' | 'reject' | 'needs_your_eye'
  needs_your_eye: boolean
  pre_selected: boolean
}

/** Factory P1: deterministic podcast sub-scores from the scorer,
 * each 0-100. Explanatory only — composite score/ranking unchanged.
 * Null/absent on records scored before P1. */
export interface SubScores {
  /** Opening pull: question/hook words in the first seconds. */
  hook: number
  /** Emotion/energy words, exclamations, loudness movement. */
  emotion: number
  /** Sentence completeness, low filler, clear pacing. */
  clarity: number
  /** Quotability + hook/emotion + duration fit. */
  shareability: number
}

/** Series 5: one scored candidate of a job paused in review mode. */
export interface Candidate {
  candidate_id: string
  start: number
  end: number
  duration: number
  hook_title: string
  /** Pipeline hook score, 0-100 scale. */
  base_score: number
  excerpt: string
  tags: CandidateTags | null
  signals: CandidateSignals
  /** Focus-reweighted score — drives the candidate ordering. */
  final_score: number
  /** Series 7 reviewer verdict, or null (agent off/unconfigured/
   * errored, or this candidate was skipped). */
  agent: AgentVerdict | null
  /** Factory P1 scorer sub-scores, or null on pre-P1 records. */
  sub_scores?: SubScores | null
  /** Factory P1 cached keyframe URLs (start/mid/end, path-only —
   * prefix with apiUrl()); empty until the keyframes endpoint runs. */
  keyframes?: string[]
}

/** Where a job came from (Series 3): null for hand-created jobs. */
export interface JobOrigin {
  type: 'monitor' | 'live'
  monitor_id?: string
  channel_name?: string
  session_id?: string
  window_index?: number
}

/** YouTube performance of a published clip (Series 3). */
export interface ClipStats {
  views: number
  likes: number | null
  comments: number | null
  fetched_at: number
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
  retry_confirmation_required?: boolean
  attempt_id?: string | null
  provider_id?: string | null
}

export type ApprovalStatus = 'pending' | 'approved' | 'rejected'

export interface ApprovalState {
  status: ApprovalStatus
  decided_at: number | null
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
  /** YouTube stats once published + refreshed (Series 3), else null. */
  stats: ClipStats | null
  /** Series 5: scene tags of this clip's source candidate, else null. */
  tags: CandidateTags | null
  /** Factory P0: human approval — publishing requires 'approved'. */
  approval: ApprovalState
  /** Factory P1 scorer sub-scores of the source candidate, or null. */
  sub_scores?: SubScores | null
  /** Factory P1 cached keyframe URLs (start/mid/end, path-only);
   * empty until the keyframes endpoint runs. */
  keyframes?: string[]
}

export interface Job {
  id: string
  source_type: SourceType
  source: string
  source_title?: string | null
  source_channel?: string | null
  source_duration?: number | null
  status: JobStatus
  /** Pause/resume: pause_requested is the click; paused is true only
   * once work actually stopped (running jobs stop at the next stage
   * boundary — the current Whisper/FFmpeg stage finishes first). */
  pause_requested?: boolean
  paused?: boolean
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
  /** Series 3: monitor/live origin of the job, null when hand-created. */
  origin: JobOrigin | null
  /** Series 3: last stats-refresh outcome for this job. */
  stats_status: string | null
  stats_message: string | null
  /** Series 4: the client (workspace) this job belongs to, if any. */
  client_id: string | null
  client_name: string | null
  /** Series 5: review candidates while awaiting_selection, else empty. */
  candidates: Candidate[]
  /** Series 5: scene-tagging outcome —
   * generating | ready | not_configured | failed, or null. */
  ai_status: string | null
  /** Series 8 Step 5: b-roll fetch outcome —
   * ready | not_configured | failed, or null when b-roll was off. */
  broll_status: string | null
  broll_message: string | null
  /** Series 5: the selection mode that actually ran ('review' | 'auto'
   * | 'auto (two-pass)'), or null for pre-Series-5 records. */
  selection_mode_effective: string | null
  /** Series 7 reviewer outcome: ok | not_configured | error | off,
   * or null when it never ran (auto/monitor/live jobs). */
  agent_status: string | null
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

/** Series 4: the App registers a handler here so any 401 from the API
 * (session expired / never logged in) flips the UI to the login screen. */
let unauthorizedHandler: (() => void) | null = null

export function setUnauthorizedHandler(fn: (() => void) | null): void {
  unauthorizedHandler = fn
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, {
    credentials: 'include',
    ...init,
  })
  if (res.status === 401 && !path.startsWith('/api/auth/')) {
    unauthorizedHandler?.()
  }
  if (!res.ok) {
    let detail = `${res.status} ${res.statusText}`
    try {
      const body: unknown = await res.json()
      if (body && typeof body === 'object' && 'detail' in body) {
        const reason = (body as { detail: unknown }).detail
        detail = Array.isArray(reason) ? reason.map(issue =>
          [issue.loc?.join('.'), issue.msg].filter(Boolean).join(' — ')).join(' · ') : String(reason)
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
  clientId?: string | null,
): Promise<Job> {
  return request<Job>('/api/jobs', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      source_type: 'youtube',
      url,
      options,
      client_id: clientId ?? null,
    }),
  })
}

export function createUploadJob(
  file: File,
  options: {
    num_clips: number
    model?: string
    language: string | null
    caption_template?: string
    brand_color?: string | null
    use_insights?: boolean
    client_id?: string | null
    focus?: string
    selection_mode?: string
    review_agent?: string
    punch_in?: boolean
    caption_emphasis?: boolean
    caption_emoji?: boolean
    sfx?: boolean
    hook_overlay?: boolean
    progress_bar?: boolean
    cta_card?: boolean
    cta_text?: string
    thumbnail_style?: string
    broll?: boolean
    layout?: string
  },
): Promise<Job> {
  const form = new FormData()
  form.append('file', file)
  form.append('num_clips', String(options.num_clips))
  if (options.model) form.append('model', options.model)
  if (options.language) form.append('language', options.language)
  if (options.caption_template) form.append('caption_template', options.caption_template)
  if (options.brand_color) form.append('brand_color', options.brand_color)
  if (options.use_insights) form.append('use_insights', 'true')
  if (options.client_id) form.append('client_id', options.client_id)
  if (options.focus) form.append('focus', options.focus)
  if (options.selection_mode) form.append('selection_mode', options.selection_mode)
  if (options.review_agent) form.append('review_agent', options.review_agent)
  if (options.punch_in) form.append('punch_in', 'true')
  if (options.caption_emphasis) form.append('caption_emphasis', 'true')
  if (options.caption_emoji) form.append('caption_emoji', 'true')
  if (options.sfx) form.append('sfx', 'true')
  if (options.hook_overlay) form.append('hook_overlay', 'true')
  if (options.progress_bar) form.append('progress_bar', 'true')
  if (options.cta_card) {
    form.append('cta_card', 'true')
    if (options.cta_text) form.append('cta_text', options.cta_text)
  }
  if (options.thumbnail_style && options.thumbnail_style !== 'classic') {
    form.append('thumbnail_style', options.thumbnail_style)
  }
  if (options.broll) form.append('broll', 'true')
  if (options.layout && options.layout !== 'standard') {
    form.append('layout', options.layout)
  }
  return request<Job>('/api/jobs', { method: 'POST', body: form })
}

/** Series 5 review mode: render the candidates the user picked.
 * Rendering runs in the background — poll getJob(); the job completes
 * as a normal done job whose clips are the selected ones. */
export function selectCandidates(jobId: string, candidateIds: string[]): Promise<Job> {
  return request<Job>(`/api/jobs/${jobId}/select`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ candidate_ids: candidateIds }),
  })
}

/** Pause a queued/running job (stage-boundary stop; see Job.paused). */
export function pauseJob(id: string): Promise<Job> {
  return request<Job>(`/api/jobs/${id}/pause`, { method: 'POST' })
}

export function resumeJob(id: string): Promise<Job> {
  return request<Job>(`/api/jobs/${id}/resume`, { method: 'POST' })
}

export async function deleteJob(id: string, deleteSource = false): Promise<void> {
  const res = await fetch(`${API_BASE}/api/jobs/${id}?delete_source=${deleteSource}`, {
    method: 'DELETE',
    credentials: 'include',
  })
  if (res.status === 401) unauthorizedHandler?.()
  if (!res.ok && res.status !== 204) throw new Error(`Delete failed: ${res.status}`)
}

export function clipFileUrl(jobId: string, clipId: string): string {
  return `${API_BASE}/api/jobs/${jobId}/clips/${clipId}/file`
}

/** Factory P1: extract (or fetch cached) start/mid/end keyframes for
 * a clip. Returns path-only URLs (prefix with apiUrl()); an empty
 * list means extraction failed softly — never an error state. */
export function getClipKeyframes(
  jobId: string,
  clipId: string,
): Promise<{ keyframes: string[] }> {
  return request<{ keyframes: string[] }>(
    `/api/jobs/${jobId}/clips/${clipId}/keyframes`,
  )
}

/** Factory P1: same, for a review candidate (cut from the source). */
export function getCandidateKeyframes(
  jobId: string,
  candidateId: string,
): Promise<{ keyframes: string[] }> {
  return request<{ keyframes: string[] }>(
    `/api/jobs/${jobId}/candidates/${candidateId}/keyframes`,
  )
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

/** Record the human approve/reject decision for one clip. */
export function setClipApproval(
  jobId: string,
  clipId: string,
  decision: ApprovalStatus,
): Promise<Job> {
  return request<Job>(`/api/jobs/${jobId}/clips/${clipId}/approval`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ decision }),
  })
}

export interface RejectDeleteAllResult {
  job: Job
  deleted: number
  skipped_published: number
  skipped_publishing: number
}

/** Reject AND delete every clip of one job — explicit user click
 * only (UI confirms first). Published / mid-publish clips are kept
 * by the backend and reported in the skipped counts. */
export function rejectDeleteAllClips(
  jobId: string,
): Promise<RejectDeleteAllResult> {
  return request<RejectDeleteAllResult>(
    `/api/jobs/${jobId}/clips/reject-delete-all`,
    { method: 'POST' },
  )
}

/** Bulk approve/reject — only ever an explicit user click. */
export function bulkSetClipApproval(
  jobId: string,
  clipIds: string[],
  decision: ApprovalStatus,
): Promise<Job> {
  return request<Job>(`/api/jobs/${jobId}/clips/approval`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ clip_ids: clipIds, decision }),
  })
}

/** Start a one-click publish. Returns the updated job; the publish itself
 * runs in the background — poll getJob() for the per-clip publish state. */
export function publishClip(
  jobId: string,
  clipId: string,
  platform: PublishPlatform,
  previous?: PublishState,
): Promise<Job> {
  let resolution = {}
  if (previous?.retry_confirmation_required) {
    if (!previous.attempt_id) throw new Error('Refresh the job before reconciling this upload.')
    const id = window.prompt(
      'Check ' + platform + ' first. If already posted, enter the YouTube video ID or Instagram reel code. Leave blank to retry only if absent. Cancel to keep checking.',
    )
    if (id === null) return getJob(jobId)
    const existing = id.trim()
    if (!existing && !window.confirm('I verified that the previous upload was not posted. Send it again?')) return getJob(jobId)
    resolution = {
      attempt_id: previous.attempt_id,
      existing_provider_id: existing || null,
      confirm_retry_unknown: !existing,
    }
  }
  return request<Job>(`/api/jobs/${jobId}/clips/${clipId}/publish`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ platform, ...resolution }),
  })
}


// ── Series 3: performance loop ──────────────────────────────────────────────

/** Refresh YouTube stats for a job's published clips. The outcome lands
 * on the job's stats_status/stats_message — including a clean
 * not_configured state when the stored YouTube token is missing. */
export function refreshStats(jobId: string): Promise<Job> {
  return request<Job>(`/api/jobs/${jobId}/refresh-stats`, { method: 'POST' })
}

export interface InsightsBucket {
  clips: number
  total_views: number
  avg_views: number
}

export interface Insights {
  buckets: Record<string, InsightsBucket>
  best_bucket: string | null
  overall_avg_views: number
  total_clips_with_stats: number
  /** Set only when a bucket qualifies (>= 1.5x overall avg, >= 3 clips). */
  boost_pattern: string | null
  boost_qualified: boolean
}

export function getInsights(): Promise<Insights> {
  return request<Insights>('/api/insights')
}

/** Series 6: feedback-dataset counts (the future ranker's training
 * data — review decisions, auto outcomes, publishes, performance). */
export interface FeedbackSummary {
  total_rows: number
  by_type: Record<string, number>
  review_decisions: { selected: number; rejected: number }
  /** Distinct clips carrying at least one performance (outcome) row. */
  labelled_clips: number
}

export function getFeedbackSummary(): Promise<FeedbackSummary> {
  return request<FeedbackSummary>('/api/feedback/summary')
}

/** Series 7 report card: agent-vs-human agreement. agreement_rate
 * is null until a decided agent call has met a human selection. */
export interface ReviewerReportCard {
  total: number
  decided: number
  agreed: number
  agreement_rate: number | null
  approve_total: number
  approve_agreed: number
  reject_total: number
  reject_agreed: number
  needs_your_eye_total: number
}

export function getReviewerReportCard(): Promise<ReviewerReportCard> {
  return request<ReviewerReportCard>('/api/reviewer/report-card')
}

// ── Series 3: channel monitors ──────────────────────────────────────────────

/** notify = new videos are only flagged as pending (the default — a
 * human clicks "Clip this" before any job exists). auto = a job is
 * created automatically; it must be chosen deliberately. */
export type MonitorMode = 'notify' | 'auto'

export interface MonitorOptions {
  num_clips: number
  caption_template: string
  brand_color: string | null
}

export interface PendingVideo {
  video_id: string
  title: string | null
  url: string
  detected_at: number
}

export interface Monitor {
  id: string
  channel_input: string
  channel_name: string
  mode: MonitorMode
  enabled: boolean
  baseline_video_id: string | null
  seen_video_ids: string[]
  pending_videos: PendingVideo[]
  options: MonitorOptions
  last_checked_at: number | null
  last_job_id: string | null
  created_at: number
  /** Series 4 workspace, if any. */
  client_id: string | null
  client_name: string | null
}

export function listMonitors(): Promise<Monitor[]> {
  return request<Monitor[]>('/api/monitors')
}

export function createMonitor(input: {
  channel_input: string
  mode: MonitorMode
  options: MonitorOptions
  client_id?: string | null
}): Promise<Monitor> {
  return request<Monitor>('/api/monitors', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(input),
  })
}

export function updateMonitor(
  id: string,
  patch: { enabled?: boolean; mode?: MonitorMode },
): Promise<Monitor> {
  return request<Monitor>(`/api/monitors/${id}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(patch),
  })
}

export async function deleteMonitor(id: string): Promise<void> {
  const res = await fetch(`${API_BASE}/api/monitors/${id}`, {
    method: 'DELETE',
    credentials: 'include',
  })
  if (res.status === 401) unauthorizedHandler?.()
  if (!res.ok && res.status !== 204) throw new Error(`Delete failed: ${res.status}`)
}

/** Explicitly clip the monitor's baseline (latest-at-add-time) video. */
export function clipLatest(monitorId: string): Promise<Job> {
  return request<Job>(`/api/monitors/${monitorId}/clip-latest`, { method: 'POST' })
}

/** The notify-mode gate: clip ONE pending video (marks it seen). */
export function clipPending(monitorId: string, videoId: string): Promise<Job> {
  return request<Job>(`/api/monitors/${monitorId}/clip-pending/${videoId}`, {
    method: 'POST',
  })
}

// ── Series 3: live mode ─────────────────────────────────────────────────────

export type LiveStatus = 'recording' | 'processing' | 'done' | 'stopped' | 'failed'

export interface LiveSession {
  id: string
  url: string | null
  status: LiveStatus
  window_minutes: number
  num_clips_per_window: number
  created_at: number
  started_at: number | null
  finished_at: number | null
  processed_until: number
  windows_done: number
  child_job_ids: string[]
  error: string | null
}

export function listLiveSessions(): Promise<LiveSession[]> {
  return request<LiveSession[]>('/api/live-sessions')
}

export function startLiveSession(input: {
  url: string
  window_minutes: number
  num_clips_per_window: number
}): Promise<LiveSession> {
  return request<LiveSession>('/api/live-sessions', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(input),
  })
}

export function stopLiveSession(id: string): Promise<LiveSession> {
  return request<LiveSession>(`/api/live-sessions/${id}/stop`, { method: 'POST' })
}

// ── Series 4: optional admin login ──────────────────────────────────────────

/** The gate exists only when the backend has CLIPPER_ADMIN_PASSWORD
 * set. When it doesn't, auth_required is false and every call is open —
 * the UI then shows no login screen and no logout button. */
export interface AuthState {
  auth_required: boolean
  authenticated: boolean
}

export function fetchMe(): Promise<AuthState> {
  return request<AuthState>('/api/auth/me')
}

export function login(password: string): Promise<AuthState> {
  return request<AuthState>('/api/auth/login', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ password }),
  })
}

export function logout(): Promise<AuthState> {
  return request<AuthState>('/api/auth/logout', { method: 'POST' })
}

// ── Series 4: clients (workspaces) ──────────────────────────────────────────

/** A client is an organising label — the brand/channel owner whose work
 * this is — with default caption look. Not an account: no logins. */
export interface Client {
  id: string
  name: string
  default_caption_template: string
  default_brand_color: string | null
  notes: string
  created_at: number
  job_count: number
}

export interface ClientInput {
  name: string
  default_caption_template: string
  default_brand_color: string | null
  notes: string
}

export function listClients(): Promise<Client[]> {
  return request<Client[]>('/api/clients')
}

export function createClient(input: ClientInput): Promise<Client> {
  return request<Client>('/api/clients', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(input),
  })
}

export function updateClient(id: string, patch: Partial<ClientInput>): Promise<Client> {
  return request<Client>(`/api/clients/${id}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(patch),
  })
}

export async function deleteClient(id: string): Promise<void> {
  const res = await fetch(`${API_BASE}/api/clients/${id}`, {
    method: 'DELETE',
    credentials: 'include',
  })
  if (res.status === 401) unauthorizedHandler?.()
  if (!res.ok && res.status !== 204) throw new Error(`Delete failed: ${res.status}`)
}

export type Diagnostic = { name: string; ready: boolean; detail: string; fix: string; vram_gb?: number | null }
export const diagnostics = () => request<Diagnostic[]>('/api/diagnostics')


export interface StorageStatus {
  free_bytes: number
  total_bytes: number
  retention_days: number
  eligible_files: number
  eligible_bytes: number
}
export function getStorageStatus(): Promise<StorageStatus> {
  return request<StorageStatus>('/api/storage')
}
export function pruneStorage(): Promise<{deleted: number; freed_bytes: number}> {
  return request('/api/storage/prune', { method: 'POST' })
}
