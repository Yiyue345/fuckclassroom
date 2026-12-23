export interface LabSessionStatus {
  is_saved: boolean
  is_valid: boolean | null
  saved_at: string | null
  checked_at: string | null
  message: string
}

export interface LabWaitlistSummary {
  total: number
  active: number
  selected: number
}

export interface LabStatusResponse {
  session: LabSessionStatus
  waitlist: LabWaitlistSummary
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

export interface LabSemesterOption {
  value: string
  text?: string
  label?: string
}

export interface LabCourseItem {
  id: string | number
  courseName?: string
  taskName?: string
  name?: string
  courseCode?: string
  taskCode?: string
  code?: string
  teacherName?: string
  teacher?: string
  teachers?: string
  className?: string
  gradeName?: string
  [key: string]: unknown
}

export interface LabCoursesResponse {
  semesters: LabSemesterOption[]
  semester: string
  courses: LabCourseItem[]
  total: number
  page: number
}

export interface LabGroupInfo {
  id: string | number
  name?: string
  groupName?: string
  selectBeginTime?: string
  selectEndTime?: string
}

export interface LabGroupScheduleItem {
  subjectName?: string
  name?: string
  time?: string
  schedule?: string
  weekNum?: string | number
  weekAndDate?: string
  lessonBegin?: string | number
  lessonEnd?: string | number
  tecName?: string
  teacherName?: string
  teacher?: string
  teachers?: string
  roomName?: string
  room?: string
  labName?: string
  place?: string
  [key: string]: unknown
}

export interface LabSubjectItem {
  id: string | number
  name?: string
  subjectName?: string
  selectItemString?: string
  [key: string]: unknown
}

export interface LabSubjectGroup {
  type?: string
  needComplete?: number | string
  selectCount?: number | string
  maxCount?: number | string
  hasSelect?: boolean | number | string
  unavailable_reason?: string
  groupInfo?: LabGroupInfo
  itemList?: LabGroupScheduleItem[]
  list?: LabSubjectItem[]
}

export interface LabSlotScheduleEntry {
  id: string | number
  weekNum?: string | number
  weekAndDate?: string
  lessonBegin?: string | number
  lessonEnd?: string | number
  tecName?: string
  roomName?: string
  [key: string]: unknown
}

export interface LabSlotItem {
  list?: LabSlotScheduleEntry[]
  item_ids: string
  unavailable_reason?: string
  isFull?: boolean | number | string
  isEnding?: boolean | number | string
  notBegin?: boolean | number | string
  isConflict?: boolean | number | string
  isTheoryConflict?: boolean | number | string
  [key: string]: unknown
}

export interface LabActionResult {
  verified: boolean
  message: string
}

export interface LabWaitlistTarget {
  task_id: string
  group_id: string
  subject_id: string
  item_ids: string
}

export interface LabWaitlistJob {
  id: string
  target: LabWaitlistTarget
  label: string
  status: string
  status_label: string
  is_active: boolean
  message: string
  interval: number
  created_at: number
  updated_at: number
  next_check: number | null
  checks: number
  attempts: number
  cancel_requested?: boolean
}

export interface LabWaitlistAddResponse {
  id: string
  created: boolean
}

export interface LabWaitlistDeleteResponse {
  message: string
}
