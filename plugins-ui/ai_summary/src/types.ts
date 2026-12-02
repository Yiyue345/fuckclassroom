export interface AiSummaryStatusResponse {
  endpoint_configured: boolean
  model_configured: boolean
  api_key_configured: boolean
  configured: boolean
  base_url?: string
  model?: string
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

export interface LessonSummaryResponse {
  course_id: string
  course_title: string
  lesson_id: string
  lesson_title: string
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
