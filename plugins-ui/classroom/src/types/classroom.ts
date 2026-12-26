export type WorkspaceTabId = 'courses' | 'detail' | 'downloads'

export interface SessionStatus {
  is_logged_in: boolean
  is_logging_in?: boolean
  message: string
  saved_at: string | null
  cookie_count: number
}

export interface TermItem {
  id: string
  name: string
  year: string
  season: string
  begin_date: string
  end_date: string
  current: boolean
}

export interface TermsResponse {
  terms: TermItem[]
  default_term_id: string | null
  current_term_id: string | null
  updated_at: string
  from_cache: boolean
  stale: boolean
  error: string | null
}

export interface CourseItem {
  id: string
  title: string
  teacher: string
  type: string
  model: string
  start_at: string
  end_at: string
  lesson_count: number | null
}

export interface LiveLessonItem {
  course_id: string
  course_title: string
  lesson_id: string
  lesson_title: string
  lecturer: string
  room_name: string
  start_at: string
  end_at: string
}

export interface TaskSummary {
  id: string
  title: string
  status: string
  progress: number
  created_at: string
  updated_at: string
  detail?: string
  message?: string
  error?: string | null
}

export interface FileSummary {
  count: number
  size_bytes: number
}

export interface OverviewResponse {
  session: SessionStatus
  terms: TermItem[]
  default_term_id: string | null
  current_term_id?: string | null
  updated_at?: string
  from_cache?: boolean
  cache_updated_at?: string | null
  stale?: boolean
  error?: string | null
  selected_term_id: string | null
  courses: CourseItem[]
  course_error: string | null
  live_lessons: LiveLessonItem[]
  live_error: string | null
  recent_tasks: TaskSummary[]
  running_task_count: number
  completed_task_count: number
  file_summary: FileSummary
}

export interface CoursesResponse {
  courses: CourseItem[]
  term_id: string | null
  page: number
  page_size: number
  from_cache?: boolean
  cache_updated_at?: string | null
}

export interface LessonResourceItem {
  id: string
  kind: string
  title: string
  url: string | null
  file_type: string | null
  status: string | null
  recording_key?: string | null
  is_downloadable: boolean
}

export interface LessonActionItem {
  id: string
  label: string
  rpc_method: string
}

export interface LessonItem {
  transcribed?: boolean
  id: string
  title: string
  status_label: string
  start_at: string
  end_at: string
  duration_seconds: number | null
  lecturer: string
  is_live: boolean
  room_name: string
  resources: LessonResourceItem[]
  actions: LessonActionItem[]
}

export interface CourseDetailResponse {
  needs_refresh?: boolean
  from_cache?: boolean
  cache_updated_at?: string | null
  ai_summary_enabled?: boolean
  course: CourseItem
  lessons: LessonItem[]
}

export interface LiveQualityOption {
  id: string
  label: string
  playlist_url: string
}

export interface LivePptSlideItem {
  id: number
  image_url: string
  thumbnail_url: string
  created_at: string
  offset_seconds: number
}

export interface LiveLessonResponse {
  course_id: string
  lesson_id: string
  course_title: string
  lesson_title: string
  lecturer: string
  room_name: string
  start_at: string
  end_at: string
  is_live: boolean
  ppt_running: boolean
  official_url: string
  qualities: LiveQualityOption[]
  playlist_url: string
  slides: LivePptSlideItem[]
  total: number
  last_id: number
}

export interface DownloadedFileItem {
  name: string
  relative_path: string
  size_bytes: number
  size_label: string
  updated_at: string
  root: 'downloads'
  modified_at: string
  course_title: string | null
  lesson_title: string | null
  course_id?: string | null
  lesson_id?: string | null
}

export interface DownloadGroup {
  course_title: string | null
  lesson_title: string | null
  files: DownloadedFileItem[]
}

export interface DownloadsResponse {
  files: DownloadedFileItem[]
  groups: DownloadGroup[]
  ai_summary_enabled?: boolean
}

export interface TaskActionResponse {
  ok: boolean
  task: TaskSummary
}

export interface LogoutResponse {
  ok: boolean
  session: SessionStatus
}

export interface DeleteDownloadResponse {
  ok: boolean
}

export type FileCategory = 'video' | 'audio' | 'document' | 'image' | 'other'

export interface NoticeBanner {
  id: number
  tone: 'info' | 'success' | 'warning' | 'danger'
  title: string
  detail?: string
}
