export interface AiSummaryStatusResponse {
  endpoint_configured: boolean
  model_configured: boolean
  api_key_configured: boolean
  configured: boolean
  base_url?: string
  model?: string
}

export interface LocalLessonItem {
  course_id: string | null
  lesson_id: string | null
  course_title: string
  lesson_title: string
  has_transcript: boolean
  has_combined: boolean
  has_ppt_ocr?: boolean
  has_summary: boolean
  can_summarize: boolean
  modified_at: string
  relative_dir: string
}

export interface LocalLessonsResponse {
  lessons: LocalLessonItem[]
  total: number
  summarized_count: number
  pending_count: number
}

export interface TaskSnapshot {
  id: string
  title: string
  status: string
  progress: number
  message?: string
  result_url?: string | null
  error?: string | null
}

export interface SummarizeResponse {
  ok: boolean
  task: TaskSnapshot
}

export interface TaskStatusResponse {
  ok: boolean
  task: TaskSnapshot
}

export interface LessonSummaryResponse {
  course_id: string
  course_title: string
  lesson_id: string
  lesson_title: string
  relative_dir?: string
  markdown?: string
  text?: string
  relative_path: string
  root: 'outputs'
  size_bytes: number
  modified_at: string
}

export interface RecentLessonEntry {
  courseId: string
  lessonId: string
  label: string
}
