export interface TaskSnapshot {
  paused?: boolean
  id: string
  title: string
  status: string
  progress: number
  message?: string
  detail_progress?: number | null
  detail_message?: string | null
  result_url?: string | null
  error?: string | null
  created_at?: string
  updated_at?: string
}

export interface ExtractResponse {
  ok: boolean
  task: TaskSnapshot
}

export interface BatchLessonStatus {
  course_id: string
  lesson_id: string
  label: string
  status: 'queued' | 'running' | 'succeeded' | 'failed' | 'cancelled'
  progress: number
  message: string
  error?: string | null
  asr_status?: 'queued' | 'prefetching' | 'audio_ready' | 'running' | 'succeeded' | 'failed' | 'skipped' | 'cancelled'
  asr_progress?: number
  asr_message?: string
  ocr_status?: 'queued' | 'running' | 'succeeded' | 'failed' | 'skipped' | 'cancelled'
  ocr_progress?: number
  ocr_message?: string
}

export interface BatchStageEntry {
  index: number
  course_id: string
  lesson_id: string
  label: string
  status: string
  progress: number
  message: string
}

export interface BatchSnapshot {
  task_id: string
  total: number
  completed: number
  succeeded: number
  failed: number
  current_index: number | null
  current: BatchLessonStatus | null
  active_asr?: BatchStageEntry[]
  active_ocr?: BatchStageEntry[]
  prefetched_count?: number
  prefetch_limit?: number
  items: BatchLessonStatus[]
}

export interface BatchExtractResponse {
  ok: boolean
  count: number
  items: Array<{ course_id: string; lesson_id: string }>
  task: TaskSnapshot
  batch?: BatchSnapshot
}

export interface TaskStatusResponse {
  ok: boolean
  task: TaskSnapshot
  batch?: BatchSnapshot | null
}

export interface ActiveBatchResponse {
  ok: boolean
  task: TaskSnapshot | null
  batch: BatchSnapshot | null
}

export interface TermSummary {
  id: string
  name: string
  current: boolean
}

export interface CourseSummary {
  id: string
  title: string
  teacher: string
  lesson_count?: number | null
}

export interface ProcessingCoursesResponse {
  logged_in: boolean
  from_cache?: boolean
  terms: TermSummary[]
  selected_term_id: string | null
  default_term_id: string | null
  courses: CourseSummary[]
}

export interface LessonSummary {
  id: string
  title: string
  start_at: string
  end_at: string
  duration_seconds?: number | null
  lecturer: string
  status_label: string
  is_live: boolean
  has_video: boolean
  has_ppt: boolean
  has_outputs: boolean
  has_transcript: boolean
  has_ppt_ocr?: boolean
  has_summary: boolean
  output_files: string[]
}

export interface ProcessingLessonsResponse {
  logged_in?: boolean
  from_cache?: boolean
  course_id: string
  course_title: string
  teacher: string
  lessons: LessonSummary[]
}

export interface SelectedLessonEntry {
  courseId: string
  lessonId: string
  courseTitle: string
  lessonTitle: string
}

export interface OutputRecord {
  markdown?: string
  text?: string
  relative_path: string
  root: 'outputs'
  size_bytes: number
  modified_at: string
}

export interface LessonOutputsResponse {
  has_video: boolean
  course_id: string
  course_title: string
  lesson_id: string
  lesson_title: string
  outputs: Record<string, OutputRecord>
}

export interface RecentLessonEntry {
  courseId: string
  lessonId: string
  label: string
}
