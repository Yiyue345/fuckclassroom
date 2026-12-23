export interface AcademicSessionStatus {
  is_saved: boolean
  is_valid: boolean | null
  saved_at: string | null
  checked_at: string | null
  message: string
}

export interface Hy2ProxyStatus {
  enabled: boolean
  running: boolean
  healthy: boolean
  port: number | null
  message: string
  building: boolean
}

export interface SelectionBatchInfo {
  student_id: number
  turn_id: number
  label: string
  is_open?: boolean
  start_at?: string | null
  end_at?: string | null
}

export interface SelectionViewSummary {
  key: string
  label: string
  count: number
}

export interface AutoSelectionSchedulerStats {
  running: boolean
  total: number
  active: number
}

export interface SelectionOverviewResponse {
  session: AcademicSessionStatus
  hy2: Hy2ProxyStatus
  batches: SelectionBatchInfo[]
  current_batch: SelectionBatchInfo | null
  info: {
    updated_at: string | null
    views: SelectionViewSummary[]
  }
  auto_selection: AutoSelectionSchedulerStats
}

export interface TaskPayload {
  id: string
  title: string
  status: string
  progress: number
  created_at?: string
  updated_at?: string
}

export interface TaskStartResponse {
  ok: boolean
  task: TaskPayload
}

export interface TaskStatusResponse {
  id: string
  title: string
  status: string
  progress: number
  message: string
  error: string | null
}

export interface LogoutResponse {
  ok: boolean
  status: AcademicSessionStatus
}

export interface SelectionCourseRow {
  lesson_id: number | null
  course_name: string
  course_code: string
  lesson_name: string
  lesson_code: string
  teachers: string
  time: string
  campus: string
  credits: number | string | null
  course_type: string
  course_property?: string
  department: string
  selected_count: number | null
  max_count: number | null
  is_selected: boolean
}

export interface SelectionCourseSection {
  label: string
  courses: SelectionCourseRow[]
}

export interface TimetableItem {
  lesson_id: number | null
  course_name: string
  time: string
  campus: string
}

export interface SelectionInfoViewResponse {
  session: AcademicSessionStatus
  info: {
    active_view: string
    title: string
    updated_at: string | null
    student_id: number | null
    turn_id: number | null
    courses: SelectionCourseRow[]
    batches: SelectionBatchInfo[]
    current_batch: SelectionBatchInfo | null
  }
  course_sections: SelectionCourseSection[]
  timetable: TimetableItem[]
  views: Record<string, string>
  auto_lesson_ids: number[]
}

export interface FacetOption {
  value: string
  label: string
}

export interface CatalogCourseRow extends Record<string, unknown> {
  lesson_id: number
  course_name: string
  course_code: string
  lesson_name: string
  lesson_code: string
  credits: number | string | null
  teachers: string
  department: string
  course_type: string
  course_property?: string
  exam_mode?: string
  teach_language?: string
  time: string
  campus: string
  selected_count: number | null
  max_count: number | null
  available_count: number | null
  is_full?: boolean
  is_selected?: boolean
  matched_targets?: string[]
  total_periods?: number | null
  remark?: string
}

export interface CatalogQueryParams {
  q?: string
  department?: string
  campus?: string
  weekday?: string
  only_available?: boolean
  sort_by?: string
  sort_dir?: 'asc' | 'desc'
  page?: number
  page_size?: number
}

export interface CatalogQueryResponse {
  items: CatalogCourseRow[]
  total: number
  page: number
  page_size: number
  facets: {
    semesters?: FacetOption[]
    departments?: FacetOption[]
    campuses?: FacetOption[]
    weekdays?: FacetOption[]
    [key: string]: FacetOption[] | undefined
  }
  updated_at: string | null
}

export interface AutoSelectionJob {
  id: string
  lesson_id: number
  student_id: number
  turn_id: number
  batch_label: string
  start_at: string
  end_at: string
  course: Partial<SelectionCourseRow>
  status: string
  status_label?: string
  is_active?: boolean
  attempts: number
  message: string
  capacity_checks: number
  last_selected_count: number | null
  max_count: number | null
  monitor_capacity: boolean
  next_attempt_at: string | null
  last_attempt_at: string | null
  created_at: string
  updated_at: string
}

export interface AutoSelectionListResponse {
  jobs: AutoSelectionJob[]
  scheduler: AutoSelectionSchedulerStats
}

export interface AutoSelectionEnqueueResponse {
  ok: boolean
  created: boolean
  job: AutoSelectionJob
}

export interface AutoSelectionMutationResponse {
  ok: boolean
  job?: AutoSelectionJob
}
