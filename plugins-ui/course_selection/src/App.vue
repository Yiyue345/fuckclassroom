<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import {
  usePendingSubmit,
  FcBanner,
  FcButton,
  FcDataTable,
  FcEmptyState,
  FcModal,
  FcSearchInput,
  FcStatCard,
  FcSwitch,
  FcTabs,
  type FcBannerTone,
  type FcSortDirection,
  type FcTabItem,
  type FcTableColumn,
  type FcTableSortChange,
  type FcTone,
} from '@fuckclassroom/ui-kit'
import type { PluginUiClient, Theme } from '@fuckclassroom/plugin-ui-sdk'
import {
  checkHy2Proxy,
  connectCourseSelectionBridge,
  deleteAutoSelectionJob,
  enqueueAutoSelection,
  extractErrorMessage,
  fetchAutoSelectionJobs,
  fetchOverview,
  fetchSelectionInfoView,
  fetchSelectionTask,
  logoutAcademicSession,
  queryCatalog,
  refreshCatalogSnapshot,
  refreshSelectionInfo,
  startAcademicLogin,
  startAutoSelectionJob,
  stopAutoSelectionJob,
  verifyAcademicSession,
} from './api'
import type {
  AcademicSessionStatus,
  AutoSelectionJob,
  AutoSelectionSchedulerStats,
  CatalogCourseRow,
  FacetOption,
  Hy2ProxyStatus,
  SelectionBatchInfo,
  SelectionCourseRow,
  SelectionCourseSection,
  SelectionViewSummary,
  TaskStatusResponse,
  TimetableItem,
} from './types'

type InfoTableRow = SelectionCourseRow & Record<string, unknown>

const clientRef = ref<PluginUiClient | null>(null)
const standalone = ref(false)
const standaloneReason = ref('')
const theme = ref<Theme>('light')
const initializing = ref(true)

const notice = ref<{ tone: FcBannerTone; title: string; text: string } | null>(null)

// Overview state
const session = ref<AcademicSessionStatus>({
  is_saved: false,
  is_valid: null,
  saved_at: null,
  checked_at: null,
  message: '等待连接本科教务会话',
})

const hy2 = ref<Hy2ProxyStatus>({
  enabled: false,
  running: false,
  healthy: false,
  port: null,
  message: '未启用',
  building: false,
})

const batches = ref<SelectionBatchInfo[]>([])
const currentBatch = ref<SelectionBatchInfo | null>(null)
const infoViews = ref<SelectionViewSummary[]>([
  { key: 'major-plan', label: '培养方案', count: 0 },
  { key: 'all', label: '全部课程', count: 0 },
  { key: 'retake', label: '重修选课', count: 0 },
  { key: 'selected', label: '已选课程', count: 0 },
])
const infoUpdatedAt = ref<string | null>(null)
const scheduler = ref<AutoSelectionSchedulerStats>({ running: false, total: 0, active: 0 })

const overviewLoading = ref(false)
const authBusy = ref(false)
const hy2Checking = ref(false)
const logoutModalOpen = ref(false)

// Active Workspace Tab
const activeTab = ref('info')
const diagnostics = new URLSearchParams(location.search).get('diagnostics') === '1'
const workspaceTabs = computed<FcTabItem[]>(() => [
  { id: 'info', label: '选课信息' },
  ...(diagnostics ? [{ id: 'captures', label: '接口记录' }] : []),
  {
    id: 'catalog',
    label: '全校开课目录',
    badge: catalogTotal.value > 0 ? catalogTotal.value : undefined,
  },
  {
    id: 'auto',
    label: '定时选课队列',
    badge: scheduler.value.active > 0 ? scheduler.value.active : scheduler.value.total || undefined,
  },
  {
    id: 'timetable',
    label: '已选课表',
    badge: timetableItems.value.length > 0 ? timetableItems.value.length : undefined,
  },
])

// Info Tab State
const activeViewKey = ref('major-plan')
const selectedBatchKey = ref('')
const infoLoading = ref(false)
const infoRefreshing = ref(false)
const infoSections = ref<SelectionCourseSection[]>([])
const infoSearch = ref('')
const infoFilterOpen = ref(false)
const infoOnlyOpen = ref(false)
const autoLessonIds = ref<number[]>([])
const queuingLessonId = ref<number | null>(null)

const infoViewTabs = computed<FcTabItem[]>(() =>
  infoViews.value.map((view) => ({
    id: view.key,
    label: view.label,
    badge: view.count,
  })),
)

// Catalog Tab State (Virtual-Scroll Showcase)
const catalogFilters = reactive({
  q: '',
  department: '',
  campus: '',
  weekday: '',
  only_available: false,
  sort_by: 'lesson_id',
  sort_dir: 'asc' as 'asc' | 'desc',
  page: 1,
  page_size: 50,
})
const catalogLoading = ref(false)
const catalogRefreshing = ref(false)
const catalogItems = ref<CatalogCourseRow[]>([])
const catalogTotal = ref(0)
const catalogUpdatedAt = ref<string | null>(null)
const catalogFacets = ref<{
  semesters: FacetOption[]
  departments: FacetOption[]
  campuses: FacetOption[]
}>({
  semesters: [],
  departments: [],
  campuses: [],
})
const catalogRefreshSemester = ref('')
const catalogQueueBatchKey = ref('pending')
const catalogLoadedOnce = ref(false)

// Auto-Selection Tab State
const autoJobs = ref<AutoSelectionJob[]>([])
const autoLoading = ref(false)
const autoSubmitting = ref(false)
const autoActionJobId = ref<string | null>(null)
const autoFormLessonId = ref('')
const autoFormBatchKey = ref('pending')
const deleteTargetJob = ref<AutoSelectionJob | null>(null)
const deletingJob = ref(false)

// Timetable Tab State
const timetableLoading = ref(false)
const timetableItems = ref<TimetableItem[]>([])
const selectedCourses = ref<SelectionCourseRow[]>([])
const timetableWeekday = ref('')

let disposeBridge = () => {}
let autoRefreshTimer: number | undefined
let isUnmounted = false

const WEEKDAY_OPTIONS = [
  { value: '', label: '全部星期' },
  { value: '1', label: '星期一' },
  { value: '2', label: '星期二' },
  { value: '3', label: '星期三' },
  { value: '4', label: '星期四' },
  { value: '5', label: '星期五' },
  { value: '6', label: '星期六' },
  { value: '7', label: '星期日' },
]

const catalogColumns: readonly FcTableColumn<Record<string, unknown>>[] = [
  { key: 'course_name', label: '课程 / 教学班', minWidth: 230, sortable: true },
  { key: 'teachers', label: '任课教师', width: 130, sortable: true },
  { key: 'department', label: '开课学院', width: 150, sortable: true },
  { key: 'time', label: '上课时间地点', minWidth: 220 },
  { key: 'credits', label: '学分', width: 78, align: 'right', sortable: true, numeric: true },
  {
    key: 'available_count',
    label: '余量 / 容量',
    width: 140,
    align: 'right',
    sortable: true,
    numeric: true,
  },
  { key: 'actions', label: '操作', width: 136, align: 'right' },
]

const infoColumns: readonly FcTableColumn<Record<string, unknown>>[] = [
  { key: 'course_name', label: '课程', minWidth: 210 },
  { key: 'teachers', label: '教师', width: 112 },
  { key: 'time', label: '时间地点', minWidth: 190 },
  { key: 'credits', label: '学分', width: 68, align: 'right', numeric: true },
  { key: 'capacity', label: '人数', width: 152, align: 'right', numeric: true },
  { key: 'status', label: '状态', width: 96 },
  { key: 'actions', label: '操作', width: 148, align: 'right' },
]

function setNotice(tone: FcBannerTone, title: string, text: string): void {
  notice.value = { tone, title, text }
}

function togglePreviewTheme(): void {
  const next: Theme = theme.value === 'dark' ? 'light' : 'dark'
  theme.value = next
  document.documentElement.dataset.theme = next
}

function formatTime(value: string | null | undefined): string {
  if (!value) return '—'
  const parsed = new Date(value)
  if (Number.isNaN(parsed.getTime())) return value
  return parsed.toLocaleString('zh-CN', { hour12: false })
}

function batchKeyOf(batch: SelectionBatchInfo): string {
  return `${batch.student_id}:${batch.turn_id}`
}

const sessionTone = computed<FcTone>(() => {
  if (session.value.is_valid === true) return 'success'
  if (session.value.is_valid === false) return 'danger'
  if (session.value.is_saved) return 'warning'
  return 'neutral'
})

const sessionBadgeLabel = computed(() => {
  if (session.value.is_valid === true) return '教务会话有效'
  if (session.value.is_valid === false) return '会话已失效'
  if (session.value.is_saved) return '已保存（待验证）'
  return '未登录教务'
})

const hy2Tone = computed<FcTone>(() => {
  if (!hy2.value.enabled) return 'neutral'
  if (hy2.value.building) return 'warning'
  if (hy2.value.running && hy2.value.healthy) return 'success'
  if (hy2.value.running) return 'warning'
  return 'danger'
})

const hy2BadgeText = computed(() => {
  if (!hy2.value.enabled) return 'Hy2 未启用'
  if (hy2.value.building) return 'Hy2 构建中'
  if (hy2.value.running && hy2.value.healthy) {
    return hy2.value.port ? `Hy2 正常 :${hy2.value.port}` : 'Hy2 正常'
  }
  if (hy2.value.running) return 'Hy2 连接异常'
  return 'Hy2 未运行'
})

const filteredInfoSections = computed(() => {
  const term = infoSearch.value.trim().toLowerCase()
  const onlyOpen = infoOnlyOpen.value
  if (!term && !onlyOpen) return infoSections.value
  return infoSections.value
    .map((sec) => ({
      label: sec.label,
      courses: sec.courses.filter((c) => {
        if (onlyOpen && !isEnrolled(c) && isFull(c)) return false
        if (!term) return true
        return [c.course_name, c.course_code, c.lesson_name, c.lesson_code, c.teachers, c.department, c.time]
          .join(' ')
          .toLowerCase()
          .includes(term)
      }),
    }))
    .filter((sec) => sec.courses.length > 0)
})

const filteredInfoCount = computed(() =>
  filteredInfoSections.value.reduce((sum, sec) => sum + sec.courses.length, 0),
)

function capacityPercent(row: SelectionCourseRow): number {
  if (!row.max_count || row.max_count <= 0) return 0
  return Math.min(100, Math.round(((row.selected_count ?? 0) / row.max_count) * 100))
}

function infoStatusMeta(row: SelectionCourseRow): { tone: FcTone; label: string } {
  if (isEnrolled(row)) return { tone: 'success', label: '已选' }
  if (row.lesson_id && autoLessonIds.value.includes(row.lesson_id)) {
    return { tone: 'primary', label: '队列中' }
  }
  if (isFull(row)) return { tone: 'danger', label: '已满' }
  return { tone: 'neutral', label: '可选' }
}

const catalogPages = computed(() =>
  Math.max(1, Math.ceil(catalogTotal.value / catalogFilters.page_size)),
)

const totalSelectedCredits = computed(() => {
  let sum = 0
  for (const row of selectedCourses.value) {
    const val = Number(row.credits)
    if (Number.isFinite(val)) sum += val
  }
  return Number.isInteger(sum) ? String(sum) : sum.toFixed(1)
})

const filteredTimetable = computed(() => {
  if (!timetableWeekday.value) return timetableItems.value
  const map: Record<string, string[]> = {
    '1': ['星期一', '周一'],
    '2': ['星期二', '周二'],
    '3': ['星期三', '周三'],
    '4': ['星期四', '周四'],
    '5': ['星期五', '周五'],
    '6': ['星期六', '周六'],
    '7': ['星期日', '星期天', '周日', '周天'],
  }
  const needles = map[timetableWeekday.value] ?? []
  return timetableItems.value.filter((item) => needles.some((n) => item.time.includes(n)))
})

function jobStatusTone(status: string): FcTone {
  if (status === 'selected') return 'success'
  if (status === 'failed' || status === 'expired' || status === 'full') return 'danger'
  if (status === 'waiting_session' || status === 'waiting_capacity' || status === 'retrying') {
    return 'warning'
  }
  if (status === 'cancelled') return 'neutral'
  return 'primary'
}

function asCatalogRow(row: Record<string, unknown>): CatalogCourseRow {
  return row as CatalogCourseRow
}

function asInfoRow(row: Record<string, unknown>): SelectionCourseRow {
  return row as InfoTableRow
}

async function loadOverview(): Promise<void> {
  const client = clientRef.value
  if (!client) return
  overviewLoading.value = true
  try {
    const data = await fetchOverview(client)
    session.value = data.session
    hy2.value = data.hy2
    batches.value = data.batches ?? []
    currentBatch.value = data.current_batch ?? null
    if (data.info?.views?.length) {
      infoViews.value = data.info.views
    }
    infoUpdatedAt.value = data.info?.updated_at ?? null
    scheduler.value = data.auto_selection

    if (!selectedBatchKey.value && data.current_batch) {
      selectedBatchKey.value = batchKeyOf(data.current_batch)
    }
    if (catalogQueueBatchKey.value === 'pending' && data.current_batch) {
      catalogQueueBatchKey.value = batchKeyOf(data.current_batch)
    }
    if (autoFormBatchKey.value === 'pending' && data.current_batch) {
      autoFormBatchKey.value = batchKeyOf(data.current_batch)
    }
  } catch (error) {
    setNotice('danger', '加载选课总览失败', extractErrorMessage(error))
  } finally {
    overviewLoading.value = false
  }
}

const autoCounts = ref(false)
const counting = ref(false)
const submitting = ref(false)
const activeJob = ref('')
type LiveCounts = Record<string, { selected_count: number; max_count: number }>
let infoRevision = ''
let liveCounts: LiveCounts = {}

function applyLiveCounts() {
  for (const section of infoSections.value) for (const row of section.courses) {
    const count = liveCounts[String(row.lesson_id)]
    if (!count || !Number.isFinite(count.selected_count)) continue
    row.selected_count = count.selected_count
    if (count.max_count > 0) row.max_count = count.max_count
  }
}

async function refreshCounts() {
  if (!clientRef.value || counting.value || infoLoading.value) return
  counting.value = true
  const revision = infoRevision
  try {
    const data = await clientRef.value.apiFetch<{ courses: LiveCounts }>('counts')
    if (revision !== infoRevision) return
    liveCounts = data.courses ?? {}
    applyLiveCounts()
  } catch (error) {
    autoCounts.value = false
    setNotice('danger', '刷新人数失败', extractErrorMessage(error))
  } finally { counting.value = false }
}
function isFull(row: SelectionCourseRow) {
  return !!row.max_count && (row.selected_count ?? 0) >= row.max_count
}
function isEnrolled(row: SelectionCourseRow) {
  return row.is_selected || activeViewKey.value === 'selected'
}
const { remaining, undo, waitForSubmit } = usePendingSubmit()

async function submitLesson(row: SelectionCourseRow) {
  if (!row.lesson_id || !clientRef.value || submitting.value) return
  const drop = isEnrolled(row)
  const title = drop ? '退课' : '选课'
  if (!window.confirm('确认' + title + '：' + row.course_name + ' · ' + (row.lesson_code || row.lesson_id) + '？')) return
  submitting.value = true
  const view = activeViewKey.value
  const lessonId = row.lesson_id
  try {
    if (!await waitForSubmit()) {
      submitting.value = false
      return
    }
    const result = await clientRef.value.apiFetch<{task:{id:string}}>(drop ? 'info/drop' : 'info/select', {
      method:'POST', headers:{'Content-Type':'application/json'},
      body:JSON.stringify({lesson_id:lessonId, view}),
    })
    activeJob.value = result.task.id
    setNotice('info', title + '任务已提交', row.course_name)
  } catch (error) {
    submitting.value = false
    setNotice('danger', title + '失败', extractErrorMessage(error))
  }
}
let checkingJob = false
async function checkJob() {
  if (!clientRef.value || !activeJob.value || checkingJob) return
  checkingJob = true
  try {
    const job = await clientRef.value.apiFetch<{status:string;error?:string}>('operations/' + encodeURIComponent(activeJob.value))
    if (job.status === 'running') return
    setNotice(job.status === 'succeeded' ? 'success' : 'danger', job.status === 'succeeded' ? '操作完成' : '操作未完成', job.error || '')
    activeJob.value = ''
    submitting.value = false
    if (job.status === 'succeeded') await syncSelection()
    else await loadInfoView()
  } catch (error) {
    activeJob.value = ''
    submitting.value = false
    setNotice('warning', '请在任务中心核对结果', extractErrorMessage(error))
  } finally { checkingJob = false }
}

async function loadInfoView(viewKey = activeViewKey.value): Promise<void> {
  const client = clientRef.value
  if (!client) return
  infoLoading.value = true
  try {
    const data = await fetchSelectionInfoView(client, viewKey)
    session.value = data.session
    if (viewKey !== activeViewKey.value) return
    const revision = JSON.stringify([data.info?.student_id, data.info?.turn_id, data.info?.updated_at])
    if (revision !== infoRevision) liveCounts = {}
    infoRevision = revision
    infoSections.value = data.course_sections ?? []
    applyLiveCounts()
    infoUpdatedAt.value = data.info?.updated_at ?? null
    autoLessonIds.value = data.auto_lesson_ids ?? []
    if (data.info?.batches?.length) {
      batches.value = data.info.batches
    }
    if (data.info?.current_batch) {
      currentBatch.value = data.info.current_batch
      if (!selectedBatchKey.value) {
        selectedBatchKey.value = batchKeyOf(data.info.current_batch)
      }
    }
    if (viewKey === 'selected') {
      timetableItems.value = data.timetable ?? []
      selectedCourses.value = data.info?.courses ?? []
    }
  } catch (error) {
    setNotice('danger', '读取选课信息失败', extractErrorMessage(error))
  } finally {
    infoLoading.value = false
  }
}

async function loadTimetable(): Promise<void> {
  const client = clientRef.value
  if (!client) return
  timetableLoading.value = true
  try {
    const data = await fetchSelectionInfoView(client, 'selected')
    timetableItems.value = data.timetable ?? []
    selectedCourses.value = data.info?.courses ?? []
  } catch (error) {
    setNotice('danger', '读取已选课表失败', extractErrorMessage(error))
  } finally {
    timetableLoading.value = false
  }
}

const advanced = ref(false)
const filters = ref<Record<string,string>>({})
const periods = ref<string[]>([])
const targetsOnly = ref(false)
const fields = {
  course_name:'课程名称', lesson_name:'教学班名称', course_code:'课程代码', lesson_code:'教学班代码',
  room:'教室', credits_min:'最低学分', credits_max:'最高学分', week_start:'起始周', week_end:'结束周',
  selected_count_min:'最少已选人数', selected_count_max:'最多已选人数',
}
const facets = {
  semester_id:['semesters','学期'], department_id:['departments','院系'], campus_id:['campuses','校区'],
  course_type_id:['course_types','课程类别'], exam_mode_id:['exam_modes','考核方式'], grade:['grades','年级'], weekday:['weekdays','星期'],
} as const
type Options = Record<string,{label:string;value:string}[]>
const options = ref<Options>({})
const teacherTerm = ref('')
const teachers = ref<{id:string;name:string;department:string;code:string}[]>([])
async function findTeachers() {
  if (!clientRef.value || !teacherTerm.value.trim()) return
  try {
    const data = await clientRef.value.apiFetch<{teachers:typeof teachers.value}>('catalog/teachers?q=' + encodeURIComponent(teacherTerm.value.trim()))
    teachers.value = data.teachers
    filters.value.teacher_id = ''
  } catch (error) { setNotice('danger','查询教师失败',extractErrorMessage(error)) }
}
async function loadAdvanced(client: PluginUiClient) {
  const query = new URLSearchParams({page:String(catalogFilters.page),page_size:String(catalogFilters.page_size)})
  for (const [key,value] of Object.entries(filters.value)) if (value) query.set(key,value)
  for (const period of periods.value) query.append('periods',period)
  if (targetsOnly.value) query.set('targets_only','1')
  const data = await client.apiFetch<{courses:CatalogCourseRow[];options:Options;pagination:{total:number}}>('catalog/search?' + query)
  options.value = data.options
  catalogItems.value = data.courses
  catalogTotal.value = data.pagination.total
}
const captures = ref<{name:string;request_count:number;updated_at:string}[]>([])
const duration = ref(180)
const captureText = ref('')
const captureBusy = ref(false)
async function captureAction(action:'list'|'start'|'read', name='') {
  const client = clientRef.value
  if (!client || captureBusy.value) return
  captureBusy.value = true
  try {
    if (action === 'list') captures.value = await client.apiFetch<typeof captures.value>('captures')
    if (action === 'read') captureText.value = (await client.apiFetch<{content:string}>('captures/' + encodeURIComponent(name))).content
    if (action === 'start') {
      const result = await client.apiFetch<{task:{id:string}}>('captures?duration_seconds=' + Number(duration.value), {method:'POST'})
      setNotice('success','抓取任务已提交',result.task.id)
    }
  } catch(error) { setNotice('danger','接口记录操作失败',extractErrorMessage(error)) }
  finally { captureBusy.value = false }
}

async function loadCatalog(resetPage = false): Promise<void> {
  const client = clientRef.value
  if (!client) return
  if (resetPage) catalogFilters.page = 1
  catalogLoading.value = true
  try {
    if (advanced.value) return await loadAdvanced(client)
    const data = await queryCatalog(client, {
      q: catalogFilters.q.trim(),
      department: catalogFilters.department,
      campus: catalogFilters.campus,
      weekday: catalogFilters.weekday,
      only_available: catalogFilters.only_available,
      sort_by: catalogFilters.sort_by,
      sort_dir: catalogFilters.sort_dir,
      page: catalogFilters.page,
      page_size: catalogFilters.page_size,
    })
    catalogItems.value = data.items ?? []
    catalogTotal.value = data.total ?? 0
    catalogUpdatedAt.value = data.updated_at ?? null
    catalogFacets.value = {
      semesters: data.facets?.semesters ?? [],
      departments: data.facets?.departments ?? [],
      campuses: data.facets?.campuses ?? [],
    }
    catalogLoadedOnce.value = true
  } catch (error) {
    setNotice('danger', '查询全校开课目录失败', extractErrorMessage(error))
  } finally {
    catalogLoading.value = false
  }
}

async function loadAutoJobs(silent = false): Promise<void> {
  const client = clientRef.value
  if (!client) return
  if (!silent) autoLoading.value = true
  try {
    const data = await fetchAutoSelectionJobs(client)
    autoJobs.value = data.jobs ?? []
    scheduler.value = data.scheduler
    autoLessonIds.value = data.jobs.filter((j) => j.is_active).map((j) => j.lesson_id)
  } catch (error) {
    if (!silent) {
      setNotice('danger', '读取定时选课队列失败', extractErrorMessage(error))
    }
  } finally {
    if (!silent) autoLoading.value = false
  }
}

async function handleLogin(): Promise<void> {
  const client = clientRef.value
  if (!client) return
  authBusy.value = true
  try {
    const res = await startAcademicLogin(client, true)
    setNotice('info', '正在登录教务系统', '')
    const task = await pollSelectionTaskUntilDone(client, res.task.id, {
      onProgress: task => setNotice('info', '正在登录教务系统', task.message || ''),
    })
    if (isUnmounted) return
    if (!task) {
      setNotice('warning', '登录仍在进行', '请在任务中心查看结果')
      return
    }
    if (task.status === 'succeeded') {
      setNotice('success', '教务登录成功', '')
      await Promise.all([loadOverview(), loadInfoView()])
    } else {
      setNotice('warning', task.status === 'cancelled' ? '登录已取消' : '登录失败', task.error || task.message || '')
    }
  } catch (error) {
    setNotice('danger', '启动教务登录失败', extractErrorMessage(error))
  } finally {
    authBusy.value = false
  }
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => window.setTimeout(resolve, ms))
}

async function pollSelectionTaskUntilDone(
  client: PluginUiClient,
  taskId: string,
  options: {
    onProgress?: (task: TaskStatusResponse) => void
    intervalMs?: number
    timeoutMs?: number
  } = {},
): Promise<TaskStatusResponse | null> {
  const intervalMs = options.intervalMs ?? 800
  const deadline = Date.now() + (options.timeoutMs ?? 300_000)
  while (!isUnmounted && Date.now() < deadline) {
    const snapshot = await fetchSelectionTask(client, taskId)
    if (isUnmounted) return null
    if (
      snapshot.status === 'succeeded' ||
      snapshot.status === 'failed' ||
      snapshot.status === 'cancelled'
    ) {
      return snapshot
    }
    options.onProgress?.(snapshot)
    await sleep(intervalMs)
  }
  return null
}

async function handleVerify(): Promise<void> {
  const client = clientRef.value
  if (!client) return
  authBusy.value = true
  try {
    const res = await verifyAcademicSession(client)
    setNotice('info', '正在验证教务会话', '请稍候…')
    const finalTask = await pollSelectionTaskUntilDone(client, res.task.id, {
      timeoutMs: 90_000,
      onProgress: (task) => {
        if (task.message) setNotice('info', '正在验证教务会话', task.message)
      },
    })
    if (!finalTask) return
    await loadOverview()
    if (finalTask.status === 'succeeded') {
      setNotice('success', '教务会话有效', finalTask.message || '当前教务登录状态可用')
    } else if (finalTask.status === 'failed') {
      setNotice('danger', '教务会话验证失败', finalTask.error || finalTask.message || '请重新登录教务')
    } else {
      setNotice('warning', '会话验证已取消', finalTask.message || '')
    }
  } catch (error) {
    setNotice('danger', '验证教务会话失败', extractErrorMessage(error))
  } finally {
    authBusy.value = false
  }
}

async function confirmLogout(): Promise<void> {
  const client = clientRef.value
  if (!client) return
  authBusy.value = true
  try {
    const res = await logoutAcademicSession(client)
    session.value = res.status
    logoutModalOpen.value = false
    setNotice('info', '已退出本科教务会话', res.status.message || '已清除本地保存的教务登录状态')
  } catch (error) {
    setNotice('danger', '退出教务会话失败', extractErrorMessage(error))
  } finally {
    authBusy.value = false
  }
}

async function handleCheckHy2(): Promise<void> {
  const client = clientRef.value
  if (!client) return
  hy2Checking.value = true
  try {
    hy2.value = await checkHy2Proxy(client)
    setNotice(
      hy2.value.healthy ? 'success' : 'warning',
      'Hy2 代理连通性检测完成',
      hy2.value.message || (hy2.value.healthy ? '代理工作正常' : '代理当前不可用'),
    )
  } catch (error) {
    setNotice('danger', '检测 Hy2 代理失败', extractErrorMessage(error))
  } finally {
    hy2Checking.value = false
  }
}

async function handleRefreshInfo(): Promise<void> {
  const client = clientRef.value
  if (!client || infoRefreshing.value) return
  infoRefreshing.value = true
  try {
    const res = await refreshSelectionInfo(client, activeViewKey.value, selectedBatchKey.value)
    setNotice('info', '正在刷新选课信息', '正在向教务系统拉取最新数据…')
    const finalTask = await pollSelectionTaskUntilDone(client, res.task.id, {
      timeoutMs: 300_000,
      onProgress: (task) => {
        if (task.message) {
          setNotice(
            'info',
            '正在刷新选课信息',
            task.progress > 0 ? `${task.message}（${task.progress}%）` : task.message,
          )
        }
      },
    })
    if (!finalTask) {
      if (!isUnmounted) {
        setNotice('warning', '刷新耗时较长', '任务仍在后台运行，请稍后在任务中心查看进度。')
      }
      return
    }
    if (finalTask.status === 'succeeded') {
      await Promise.all([loadOverview(), loadInfoView(activeViewKey.value)])
      setNotice('success', '选课信息已更新', finalTask.message || '已同步最新选课数据')
    } else if (finalTask.status === 'failed') {
      const reason =
        finalTask.error ||
        finalTask.message ||
        '教务系统未返回可用的选课记录，请检查登录状态或稍后重试。'
      setNotice('danger', '刷新选课信息失败', reason)
      void loadOverview()
    } else {
      setNotice('warning', '已取消刷新选课信息', finalTask.message || '任务已取消')
    }
  } catch (error) {
    setNotice('danger', '刷新选课信息失败', extractErrorMessage(error))
  } finally {
    infoRefreshing.value = false
  }
}

async function handleRefreshCatalog(): Promise<void> {
  const client = clientRef.value
  if (!client || catalogRefreshing.value) return
  catalogRefreshing.value = true
  try {
    const res = await refreshCatalogSnapshot(client, catalogRefreshSemester.value)
    setNotice('info', '正在刷新全校开课目录', '正在拉取本学期全校开课数据…')
    const finalTask = await pollSelectionTaskUntilDone(client, res.task.id, {
      timeoutMs: 360_000,
      onProgress: (task) => {
        if (task.message) {
          setNotice(
            'info',
            '正在刷新全校开课目录',
            task.progress > 0 ? `${task.message}（${task.progress}%）` : task.message,
          )
        }
      },
    })
    if (!finalTask) {
      if (!isUnmounted) {
        setNotice('warning', '刷新耗时较长', '任务仍在后台运行，请稍后在任务中心查看进度。')
      }
      return
    }
    if (finalTask.status === 'succeeded') {
      await loadCatalog(false)
      setNotice('success', '全校开课目录已更新', finalTask.message || '已同步最新开课数据')
    } else if (finalTask.status === 'failed') {
      const reason =
        finalTask.error ||
        finalTask.message ||
        '全校开课刷新失败，请检查教务会话后重试。'
      setNotice('danger', '刷新全校开课失败', reason)
    } else {
      setNotice('warning', '已取消刷新全校开课', finalTask.message || '任务已取消')
    }
  } catch (error) {
    setNotice('danger', '刷新全校开课失败', extractErrorMessage(error))
  } finally {
    catalogRefreshing.value = false
  }
}

function handleCatalogSortChange(payload: FcTableSortChange): void {
  if (!payload.dir) {
    catalogFilters.sort_by = 'lesson_id'
    catalogFilters.sort_dir = 'asc'
  } else {
    catalogFilters.sort_by = payload.key
    catalogFilters.sort_dir = payload.dir
  }
  void loadCatalog(true)
}

function resetCatalogFilters(): void {
  filters.value = {}
  periods.value = []
  targetsOnly.value = false
  teacherTerm.value = ''
  teachers.value = []
  catalogFilters.q = ''
  catalogFilters.department = ''
  catalogFilters.campus = ''
  catalogFilters.weekday = ''
  catalogFilters.only_available = false
  catalogFilters.sort_by = 'lesson_id'
  catalogFilters.sort_dir = 'asc'
  void loadCatalog(true)
}

async function handleQueueFromInfo(course: SelectionCourseRow): Promise<void> {
  const client = clientRef.value
  if (!client || !course.lesson_id) return
  queuingLessonId.value = course.lesson_id
  try {
    const res = await enqueueAutoSelection(client, course.lesson_id)
    if (!autoLessonIds.value.includes(course.lesson_id)) {
      autoLessonIds.value = [...autoLessonIds.value, course.lesson_id]
    }
    setNotice(
      'success',
      res.created ? '已加入定时选课队列' : '课程已在定时选课队列中',
      `${course.course_name || `教学班 ${course.lesson_id}`} · ${res.job.message}`,
    )
    void loadAutoJobs(true)
  } catch (error) {
    setNotice('danger', '加入定时选课失败', extractErrorMessage(error))
  } finally {
    queuingLessonId.value = null
  }
}

async function handleQueueFromCatalog(course: CatalogCourseRow): Promise<void> {
  const client = clientRef.value
  if (!client || !course.lesson_id) return
  queuingLessonId.value = course.lesson_id
  try {
    const batchKey = catalogQueueBatchKey.value || 'pending'
    const res = await enqueueAutoSelection(client, course.lesson_id, batchKey)
    if (!autoLessonIds.value.includes(course.lesson_id)) {
      autoLessonIds.value = [...autoLessonIds.value, course.lesson_id]
    }
    setNotice(
      'success',
      res.created ? '已加入定时选课队列' : '该课程已在队列中',
      `${course.course_name || `教学班 ${course.lesson_id}`}（${res.job.batch_label}）`,
    )
    void loadAutoJobs(true)
  } catch (error) {
    setNotice('danger', '加入定时选课失败', extractErrorMessage(error))
  } finally {
    queuingLessonId.value = null
  }
}

async function handleManualEnqueue(): Promise<void> {
  const client = clientRef.value
  if (!client) return
  const lessonId = Number(autoFormLessonId.value.trim())
  if (!Number.isInteger(lessonId) || lessonId <= 0) {
    setNotice('warning', '教学班 ID 无效', '请输入正整数的教学班 ID（lesson_id）。')
    return
  }
  autoSubmitting.value = true
  try {
    const batchKey = autoFormBatchKey.value === '__info__' ? undefined : autoFormBatchKey.value
    const res = await enqueueAutoSelection(client, lessonId, batchKey)
    autoFormLessonId.value = ''
    setNotice(
      'success',
      res.created ? '定时选课任务已创建' : '已存在相同的定时选课任务',
      `教学班 ${lessonId} · ${res.job.message}`,
    )
    await loadAutoJobs()
  } catch (error) {
    setNotice('danger', '创建定时选课任务失败', extractErrorMessage(error))
  } finally {
    autoSubmitting.value = false
  }
}

async function handleStartJob(job: AutoSelectionJob): Promise<void> {
  const client = clientRef.value
  if (!client) return
  autoActionJobId.value = job.id
  try {
    await startAutoSelectionJob(client, job.id)
    setNotice('success', '已启动定时选课任务', `${job.course?.course_name || job.lesson_id} 已恢复调度`)
    await loadAutoJobs()
  } catch (error) {
    setNotice('danger', '启动任务失败', extractErrorMessage(error))
  } finally {
    autoActionJobId.value = null
  }
}

async function handleStopJob(job: AutoSelectionJob): Promise<void> {
  const client = clientRef.value
  if (!client) return
  autoActionJobId.value = job.id
  try {
    await stopAutoSelectionJob(client, job.id)
    setNotice('info', '已停止定时选课任务', `${job.course?.course_name || job.lesson_id} 已暂停`)
    await loadAutoJobs()
  } catch (error) {
    setNotice('danger', '停止任务失败', extractErrorMessage(error))
  } finally {
    autoActionJobId.value = null
  }
}

async function confirmDeleteJob(): Promise<void> {
  const client = clientRef.value
  const target = deleteTargetJob.value
  if (!client || !target) return
  deletingJob.value = true
  try {
    await deleteAutoSelectionJob(client, target.id)
    deleteTargetJob.value = null
    setNotice('info', '已删除定时选课任务', `教学班 ${target.lesson_id} 已从队列移除`)
    await loadAutoJobs()
  } catch (error) {
    setNotice('danger', '删除任务失败', extractErrorMessage(error))
  } finally {
    deletingJob.value = false
  }
}

async function syncSelection() {
  await Promise.all([loadOverview(), loadInfoView(), loadTimetable()])
  await refreshCounts()
}

function syncVisibleQueue() {
  if (!document.hidden && scheduler.value.active > 0) void loadAutoJobs(true)
}

watch(autoJobs, (jobs, previous) => {
  if (jobs.some(job => job.status === 'selected' &&
    previous.some(old => old.id === job.id && old.status !== 'selected'))) {
    void syncSelection()
  }
})

watch(activeViewKey, (nextView) => {
  if (clientRef.value) {
    void loadInfoView(nextView)
  }
})

watch(activeTab, (tab) => {
  if (!clientRef.value) return
  if (tab === 'captures') void captureAction('list')
  if (tab === 'catalog' && !catalogLoadedOnce.value) {
    void loadCatalog(true)
  } else if (tab === 'auto') {
    void loadAutoJobs()
  } else if (tab === 'timetable') {
    void loadTimetable()
  }
})

onMounted(async () => {
  const { connection, dispose } = await connectCourseSelectionBridge((config) => {
    theme.value = config.theme
  })
  disposeBridge = dispose
  clientRef.value = connection.client
  standalone.value = connection.standalone
  standaloneReason.value = connection.reason ?? ''
  theme.value = connection.theme
  document.documentElement.dataset.theme = connection.theme
  initializing.value = false

  if (connection.client) {
    await Promise.all([loadOverview(), loadInfoView('major-plan'), loadAutoJobs(true)])
    const tab = new URLSearchParams(window.location.search).get('tab')
    if (tab && workspaceTabs.value.some(item => item.id === tab)) activeTab.value = tab
    document.addEventListener('visibilitychange', syncVisibleQueue)
    autoRefreshTimer = window.setInterval(() => {
      void checkJob()
      if (!document.hidden && activeTab.value === 'info' && autoCounts.value) void refreshCounts()
      syncVisibleQueue()
    }, 8000)
  }
})

onBeforeUnmount(() => {
  document.removeEventListener('visibilitychange', syncVisibleQueue)
  isUnmounted = true
  if (autoRefreshTimer !== undefined) {
    window.clearInterval(autoRefreshTimer)
  }
  disposeBridge()
})
</script>

<template>
  <main class="page-shell cs-shell" data-fc-tag="dot">
    <!-- Header -->
    <header class="top-strip">
      <div class="page-title-group">
        <h1 class="page-title">本科选课</h1>
      </div>
      <div class="toolbar-group">
        <FcButton v-if="standalone" variant="ghost" size="sm" @click="togglePreviewTheme">
          切换{{ theme === 'dark' ? '浅色' : '深色' }}主题
        </FcButton>
        <FcButton
          variant="secondary"
          size="sm"
          :loading="overviewLoading"
          :disabled="standalone || initializing"
          @click="loadOverview"
        >
          刷新
        </FcButton>
      </div>
    </header>

    <FcBanner v-if="standalone" tone="warning" title="预览模式">
      请在桌面应用中打开此功能。
    </FcBanner>

    <FcBanner
      v-if="notice"
      :tone="notice.tone"
      :title="notice.title"
      dismissible
      @dismiss="notice = null"
    >
      {{ notice.text }}
    </FcBanner>

    <div v-if="remaining" class="fc-undo" role="status">
      {{ remaining }} 秒后提交
      <FcButton size="sm" @click="undo">撤销</FcButton>
    </div>

    <!-- Top Academic Session + Hy2 Proxy Strip -->
    <section class="status-bar" aria-label="教务会话与代理状态">
      <div class="status-group">
        <span class="dot-status dot-status--strong">
          <span class="status-dot" :class="`status-dot--${sessionTone}`" aria-hidden="true" />
          {{ sessionBadgeLabel }}
        </span>
        <span class="status-text">
          {{ session.message || '尚未登录本科教务' }}
          <template v-if="session.checked_at"> · 校验于 {{ formatTime(session.checked_at) }}</template>
        </span>
        <div class="toolbar-group">
          <FcButton
            variant="primary"
            size="sm"
            :loading="authBusy"
            :disabled="standalone"
            @click="handleLogin"
          >
            登录 / 刷新
          </FcButton>
          <FcButton
            variant="secondary"
            size="sm"
            :loading="authBusy"
            :disabled="standalone || !session.is_saved"
            @click="handleVerify"
          >
            验证
          </FcButton>
          <FcButton
            variant="ghost"
            size="sm"
            :disabled="standalone || !session.is_saved"
            @click="logoutModalOpen = true"
          >
            退出
          </FcButton>
        </div>
      </div>

      <!-- Compact Hy2 Proxy Status (diagnostics only) -->
      <div v-if="diagnostics" class="hy2-status" :title="hy2.message">
        <span class="dot-status">
          <span
            class="status-dot"
            :class="[`status-dot--${hy2Tone}`, { 'status-dot--pulse': hy2.building }]"
            aria-hidden="true"
          />
          {{ hy2BadgeText }}
        </span>
        <span class="status-text">{{ hy2.message }}</span>
        <FcButton
          variant="ghost"
          size="sm"
          :loading="hy2Checking"
          :disabled="standalone"
          @click="handleCheckHy2"
        >
          检测代理
        </FcButton>
      </div>
    </section>

    <!-- 4 Workspace Tabs -->
    <FcTabs
      v-model="activeTab"
      :items="workspaceTabs"
      variant="underline"
      aria-label="选课工作区切换"
    />

    <!-- TAB 1: 选课信息 (info) -->
    <section v-if="activeTab === 'info'" class="section-stack">
      <div class="panel-head">
        <div class="panel-head__title-group">
          <h2 class="panel-title">选课信息</h2>
          <span class="muted">
            {{ infoUpdatedAt ? `更新于 ${formatTime(infoUpdatedAt)}` : '暂无数据，请先登录并刷新' }}
          </span>
        </div>
        <div class="toolbar-group">
          <select
            v-model="selectedBatchKey"
            class="fc-select"
            aria-label="选择选课批次"
            :disabled="standalone || batches.length === 0"
          >
            <option value="">默认当前批次</option>
            <option v-for="batch in batches" :key="batchKeyOf(batch)" :value="batchKeyOf(batch)">
              {{ batch.label }}{{ batch.is_open ? '（开放中）' : '' }}
            </option>
          </select>
          <FcButton
            variant="primary"
            size="sm"
            :loading="infoRefreshing"
            :disabled="standalone"
            @click="handleRefreshInfo"
          >
            刷新选课信息
          </FcButton>
          <FcButton
            variant="secondary"
            size="sm"
            :loading="infoLoading"
            :disabled="standalone"
            @click="loadInfoView(activeViewKey)"
          >
            重新加载
          </FcButton>
        </div>
      </div>

      <div class="info-toolbar">
        <FcTabs
          v-model="activeViewKey"
          :items="infoViewTabs"
          variant="underline"
          aria-label="选课信息分类"
        />
        <div class="info-toolbar__controls">
          <div class="info-search-wrap">
            <FcSearchInput
              v-model="infoSearch"
              placeholder="筛选课程或教师"
              :debounce="150"
            />
          </div>
          <FcButton
            variant="secondary"
            size="sm"
            :class="{ 'filter-toggle--active': infoFilterOpen || infoOnlyOpen || autoCounts }"
            :aria-expanded="infoFilterOpen"
            @click="infoFilterOpen = !infoFilterOpen"
          >
            {{ infoFilterOpen ? '收起筛选' : '筛选' }}
          </FcButton>
        </div>
      </div>

      <div v-if="infoFilterOpen" class="filter-drawer">
        <label class="drawer-check">
          <input v-model="infoOnlyOpen" type="checkbox" />
          <span>仅看未满课程</span>
        </label>
        <label class="drawer-check">
          <input v-model="autoCounts" type="checkbox" />
          <span>自动刷新人数</span>
        </label>
        <FcButton
          variant="secondary"
          size="sm"
          :loading="counting"
          :disabled="standalone"
          @click="refreshCounts"
        >
          刷新人数
        </FcButton>
        <span class="muted fc-tabular drawer-count">共 {{ filteredInfoCount }} 门</span>
      </div>

      <FcEmptyState
        v-if="!infoLoading && filteredInfoSections.length === 0"
        title="当前视图暂无课程"
        description="请先登录本科教务并点击「刷新选课信息」，或切换其他视图与关键词。"
      />

      <div v-else class="section-stack">
        <div v-for="(sec, sIdx) in filteredInfoSections" :key="sec.label || sIdx" class="course-section">
          <div v-if="sec.label" class="section-head">
            <strong class="section-head__title">{{ sec.label }}</strong>
            <span class="section-head__count fc-tabular">{{ sec.courses.length }} 门</span>
          </div>

          <FcDataTable
            class="cs-info-table"
            :columns="infoColumns"
            :rows="sec.courses as InfoTableRow[]"
            row-key="lesson_id"
            :virtual="sec.courses.length > 40"
            :row-height="54"
            :max-height="460"
            :loading="infoLoading"
            empty-text="暂无课程"
          >
            <template #cell-course_name="{ row }">
              <div class="course-cell-title">
                <span>{{ asInfoRow(row).course_name || asInfoRow(row).lesson_name || '未命名课程' }}</span>
              </div>
              <div class="course-cell-sub">
                <span class="mono">{{ asInfoRow(row).course_code || '—' }}</span>
                <span> · 班号 </span>
                <span class="mono">{{ asInfoRow(row).lesson_code || asInfoRow(row).lesson_id || '—' }}</span>
                <template v-if="asInfoRow(row).course_property"> · {{ asInfoRow(row).course_property }}</template>
              </div>
            </template>

            <template #cell-time="{ row }">
              <div class="schedule-text" :title="asInfoRow(row).time">
                {{ asInfoRow(row).time || '未公布' }}
              </div>
              <div v-if="asInfoRow(row).campus" class="muted">{{ asInfoRow(row).campus }}</div>
            </template>

            <template #cell-credits="{ row }">
              <span class="fc-tabular">{{ asInfoRow(row).credits ?? '—' }}</span>
            </template>

            <template #cell-capacity="{ row }">
              <div class="cap-cell">
                <span v-if="asInfoRow(row).max_count" class="cap-bar" aria-hidden="true">
                  <span
                    class="cap-fill"
                    :class="{ 'cap-fill--full': isFull(asInfoRow(row)) }"
                    :style="{ width: `${capacityPercent(asInfoRow(row))}%` }"
                  />
                </span>
                <span class="cap-value fc-tabular">
                  {{
                    asInfoRow(row).max_count !== null && asInfoRow(row).selected_count !== null
                      ? `${asInfoRow(row).selected_count}/${asInfoRow(row).max_count}`
                      : '—'
                  }}
                </span>
              </div>
            </template>

            <template #cell-status="{ row }">
              <span class="dot-status">
                <span
                  class="status-dot"
                  :class="`status-dot--${infoStatusMeta(asInfoRow(row)).tone}`"
                  aria-hidden="true"
                />
                {{ infoStatusMeta(asInfoRow(row)).label }}
              </span>
            </template>

            <template #cell-actions="{ row }">
              <div v-if="asInfoRow(row).lesson_id" class="row-actions">
                <FcButton
                  v-if="isEnrolled(asInfoRow(row))"
                  size="sm"
                  variant="danger"
                  :disabled="standalone || submitting"
                  @click="submitLesson(asInfoRow(row))"
                >
                  退课
                </FcButton>
                <template v-else-if="!isFull(asInfoRow(row))">
                  <FcButton
                    size="sm"
                    variant="primary"
                    :disabled="standalone || submitting"
                    @click="submitLesson(asInfoRow(row))"
                  >
                    选课
                  </FcButton>
                  <FcButton
                    v-if="!autoLessonIds.includes(asInfoRow(row).lesson_id!)"
                    size="sm"
                    variant="ghost"
                    :loading="queuingLessonId === asInfoRow(row).lesson_id"
                    :disabled="standalone"
                    @click="handleQueueFromInfo(asInfoRow(row))"
                  >
                    定时
                  </FcButton>
                </template>
                <FcButton
                  v-else-if="!autoLessonIds.includes(asInfoRow(row).lesson_id!)"
                  size="sm"
                  variant="secondary"
                  :loading="queuingLessonId === asInfoRow(row).lesson_id"
                  :disabled="standalone"
                  @click="handleQueueFromInfo(asInfoRow(row))"
                >
                  候补
                </FcButton>
                <span v-else class="muted">—</span>
              </div>
              <span v-else class="muted">—</span>
            </template>
          </FcDataTable>
        </div>
      </div>
    </section>

    <!-- TAB 2: 全校开课目录 (catalog) -->
    <section v-else-if="activeTab === 'catalog'" class="section-stack">
      <div class="panel-head">
        <div class="panel-head__title-group">
          <h2 class="panel-title">全校开课目录</h2>
          <span class="muted fc-tabular">
            {{
              catalogUpdatedAt
                ? `更新于 ${formatTime(catalogUpdatedAt)} · 共 ${catalogTotal} 门`
                : '点击「刷新开课目录」拉取本学期课程'
            }}
          </span>
        </div>
        <div class="toolbar-group">
          <select
            v-if="catalogFacets.semesters.length > 0"
            v-model="catalogRefreshSemester"
            class="fc-select"
            aria-label="刷新学期"
            :disabled="standalone || catalogRefreshing"
          >
            <option value="">默认学期</option>
            <option v-for="sem in catalogFacets.semesters" :key="sem.value" :value="sem.value">
              {{ sem.label }}
            </option>
          </select>
          <FcButton
            variant="primary"
            size="sm"
            :loading="catalogRefreshing"
            :disabled="standalone"
            @click="handleRefreshCatalog"
          >
            刷新开课目录
          </FcButton>
          <FcButton
            variant="secondary"
            size="sm"
            :loading="catalogLoading"
            :disabled="standalone"
            @click="loadCatalog(false)"
          >
            重新查询
          </FcButton>
        </div>
      </div>

      <div class="toolbar">
        <FcButton size="sm" variant="secondary" :disabled="catalogLoading" @click="advanced = !advanced; loadCatalog(true)">
          {{ advanced ? '返回常用筛选' : '在线筛选' }}
        </FcButton>
        <div class="toolbar-group">
          <span class="muted">一键加入队列批次：</span>
          <select
            v-model="catalogQueueBatchKey"
            class="fc-select"
            style="height: 30px; font-size: 12px"
            aria-label="目录一键加入定时选课批次"
            :disabled="standalone"
          >
            <option value="pending">等待正式选课批次</option>
            <option v-for="batch in batches" :key="batchKeyOf(batch)" :value="batchKeyOf(batch)">
              {{ batch.label }}
            </option>
          </select>
          <FcButton variant="ghost" size="sm" :disabled="standalone" @click="resetCatalogFilters">
            清空筛选条件
          </FcButton>
        </div>
      </div>

      <div v-if="advanced" class="filter-grid" style="grid-template-columns:repeat(auto-fit,minmax(140px,1fr))">
        <input v-for="(label,key) in fields" :key="key" class="fc-input" v-model="filters[key]" :aria-label="label" :placeholder="label" maxlength="100" />
        <select v-for="(spec,key) in facets" :key="key" v-model="filters[key]" class="fc-select" :aria-label="spec[1]">
          <option :value="undefined">{{ spec[1] }}</option>
          <option v-for="o in options[spec[0]]" :key="o.value" :value="o.value">{{ o.label }}</option>
        </select>
        <select v-model="filters.compulsory" class="fc-select" aria-label="修读类型">
          <option :value="undefined">修读类型</option><option value="COMPULSORY">必修</option><option value="ELECTIVE">选修</option>
        </select>
        <label>节次 <select multiple v-model="periods" class="fc-select"><option v-for="o in options.periods" :key="o.value" :value="o.value">{{ o.label }}</option></select></label>
        <input class="fc-input" v-model="teacherTerm" placeholder="教师姓名或工号" maxlength="80" @keyup.enter="findTeachers" />
        <FcButton size="sm" @click="findTeachers">查询教师</FcButton>
        <select class="fc-select" v-model="filters.teacher_id" aria-label="教师">
          <option value="">全部教师</option>
          <option v-for="t in teachers" :key="t.id" :value="t.id">{{ t.name }} · {{ t.code }} · {{ t.department }}</option>
        </select>
        <label><input type="checkbox" v-model="targetsOnly" /> 仅匹配目标教学班</label>
        <FcButton size="sm" :loading="catalogLoading" @click="loadCatalog(true)">查询</FcButton>
      </div>
      <div v-else class="filter-grid">
        <FcSearchInput
          v-model="catalogFilters.q"
          placeholder="搜索课程名、代码、教师、教学班、时间地点…"
          :debounce="260"
          :loading="catalogLoading"
          @search="loadCatalog(true)"
        />

        <details class="more-filters">
          <summary>更多筛选</summary>
          <select
            v-model="catalogFilters.department"
            class="fc-select"
            aria-label="按开课学院筛选"
            :disabled="standalone"
            @change="loadCatalog(true)"
          >
            <option value="">全部学院</option>
            <option
              v-for="opt in catalogFacets.departments"
              :key="opt.value"
              :value="opt.value"
            >
              {{ opt.label }}
            </option>
          </select>

          <select
            v-model="catalogFilters.campus"
            class="fc-select"
            aria-label="按校区筛选"
            :disabled="standalone"
            @change="loadCatalog(true)"
          >
            <option value="">全部校区</option>
            <option v-for="opt in catalogFacets.campuses" :key="opt.value" :value="opt.value">
              {{ opt.label }}
            </option>
          </select>

          <select
            v-model="catalogFilters.weekday"
            class="fc-select"
            aria-label="按星期筛选"
            :disabled="standalone"
            @change="loadCatalog(true)"
          >
            <option v-for="w in WEEKDAY_OPTIONS" :key="w.value" :value="w.value">
              {{ w.label }}
            </option>
          </select>
        </details>
        <FcSwitch
          v-model="catalogFilters.only_available"
          label="仅看有余量"
          :disabled="standalone"
          @change="loadCatalog(true)"
        />
      </div>

      <!-- Virtual-Scroll FcDataTable -->
      <FcDataTable
        class="cs-catalog-table"
        :columns="catalogColumns"
        :rows="catalogItems"
        row-key="lesson_id"
        :virtual="true"
        :row-height="58"
        :max-height="520"
        :sort-key="catalogFilters.sort_by"
        :sort-dir="catalogFilters.sort_dir as FcSortDirection"
        :loading="catalogLoading"
        striped
        empty-text="未找到匹配的开课记录，可清空筛选条件或先刷新全校开课目录"
        @sort-change="handleCatalogSortChange"
      >
        <template #cell-course_name="{ row }">
          <div class="course-cell-title">
            <span>{{ asCatalogRow(row).course_name || asCatalogRow(row).lesson_name || '未命名课程' }}</span>
            <span v-if="asCatalogRow(row).is_selected" class="dot-status dot-status--inline">
              <span class="status-dot status-dot--success" aria-hidden="true" />
              已选
            </span>
            <span v-if="(asCatalogRow(row).matched_targets?.length ?? 0) > 0" class="dot-status dot-status--inline">
              <span class="status-dot status-dot--warning" aria-hidden="true" />
              命中关注
            </span>
          </div>
          <div class="course-cell-sub mono">
            #{{ asCatalogRow(row).lesson_id }} · {{ asCatalogRow(row).course_code || '—' }} · {{ asCatalogRow(row).lesson_code || '—' }}
          </div>
        </template>

        <template #cell-teachers="{ row }">
          <span>{{ asCatalogRow(row).teachers || '未公布' }}</span>
        </template>

        <template #cell-department="{ row }">
          <span>{{ asCatalogRow(row).department || '—' }}</span>
        </template>

        <template #cell-time="{ row }">
          <div class="schedule-text" :title="asCatalogRow(row).time">
            {{ asCatalogRow(row).time || '未公布' }}
          </div>
          <div v-if="asCatalogRow(row).campus" class="muted">{{ asCatalogRow(row).campus }}</div>
        </template>

        <template #cell-credits="{ row }">
          <span class="fc-tabular">{{ asCatalogRow(row).credits ?? '—' }}</span>
        </template>

        <template #cell-available_count="{ row }">
          <div class="avail-cell">
            <span
              class="avail-count fc-tabular"
              :class="
                (asCatalogRow(row).available_count ?? 0) > 0
                  ? 'avail-count--open'
                  : asCatalogRow(row).is_full
                    ? 'avail-count--full'
                    : ''
              "
            >
              余 {{ asCatalogRow(row).available_count ?? '—' }}
            </span>
            <span class="muted fc-tabular">
              {{ asCatalogRow(row).selected_count ?? '—' }}/{{ asCatalogRow(row).max_count ?? '—' }}
            </span>
          </div>
        </template>

        <template #cell-actions="{ row }">
          <span
            v-if="autoLessonIds.includes(asCatalogRow(row).lesson_id)"
            class="dot-status"
          >
            <span class="status-dot status-dot--primary" aria-hidden="true" />
            队列中
          </span>
          <FcButton
            v-else
            variant="secondary"
            size="sm"
            :loading="queuingLessonId === asCatalogRow(row).lesson_id"
            :disabled="standalone || Boolean(asCatalogRow(row).is_selected)"
            @click="handleQueueFromCatalog(asCatalogRow(row))"
          >
            加入定时选课
          </FcButton>
        </template>
      </FcDataTable>

      <!-- Server-Side Pagination Controls -->
      <div class="pagination-bar">
        <span class="fc-tabular">
          共 {{ catalogTotal }} 门课程 · 第 {{ catalogFilters.page }} / {{ catalogPages }} 页（每页 {{ catalogFilters.page_size }} 条）
        </span>
        <div class="toolbar-group">
          <FcButton
            variant="secondary"
            size="sm"
            :disabled="standalone || catalogLoading || catalogFilters.page <= 1"
            @click="catalogFilters.page -= 1; loadCatalog(false)"
          >
            上一页
          </FcButton>
          <FcButton
            variant="secondary"
            size="sm"
            :disabled="standalone || catalogLoading || catalogFilters.page >= catalogPages"
            @click="catalogFilters.page += 1; loadCatalog(false)"
          >
            下一页
          </FcButton>
        </div>
      </div>
    </section>

    <!-- TAB 3: 定时选课队列 (auto) -->
    <section v-else-if="activeTab === 'auto'" class="section-stack">
      <section class="stats-grid" aria-label="定时选课调度状态">
        <FcStatCard
          label="调度器状态"
          :value="scheduler.running ? '运行中' : '未运行'"
          :hint="scheduler.running ? '自动轮询待选任务' : '未启动'"
          :tone="scheduler.running ? 'success' : 'neutral'"
        />
        <FcStatCard
          label="进行中任务"
          :value="scheduler.active"
          hint="等待开放 / 监测空位 / 重试中"
          :tone="scheduler.active > 0 ? 'primary' : 'neutral'"
        />
        <FcStatCard
          label="队列总任务数"
          :value="scheduler.total"
          hint="包含已完成、已停止与历史任务"
          tone="neutral"
        />
      </section>

      <div class="panel-section">
        <div class="panel-head">
          <h2 class="panel-title">添加定时选课任务</h2>
        </div>
        <form class="enqueue-form" @submit.prevent="handleManualEnqueue">
          <div class="field">
            <label class="field-label" for="auto-batch">目标选课批次</label>
            <select
              id="auto-batch"
              v-model="autoFormBatchKey"
              class="fc-select"
              :disabled="standalone || autoSubmitting"
            >
              <option value="pending">等待正式选课批次（从目录匹配）</option>
              <option value="__info__">使用当前缓存选课批次（从选课信息匹配）</option>
              <option v-for="batch in batches" :key="batchKeyOf(batch)" :value="batchKeyOf(batch)">
                {{ batch.label }}{{ batch.start_at ? ` · ${batch.start_at}` : '' }}
              </option>
            </select>
          </div>

          <div class="field">
            <label class="field-label" for="auto-lesson-id">教学班 ID（lesson_id）</label>
            <input
              id="auto-lesson-id"
              v-model="autoFormLessonId"
              class="fc-input mono"
              type="number"
              min="1"
              step="1"
              placeholder="例如 104857"
              :disabled="standalone || autoSubmitting"
              required
            />
          </div>

          <FcButton
            type="submit"
            variant="primary"
            :loading="autoSubmitting"
            :disabled="standalone"
          >
            加入定时队列
          </FcButton>
        </form>
      </div>

      <div class="panel-section">
        <div class="panel-head">
          <h2 class="panel-title">任务队列列表</h2>
          <FcButton
            variant="secondary"
            size="sm"
            :loading="autoLoading"
            :disabled="standalone"
            @click="loadAutoJobs(false)"
          >
            刷新队列
          </FcButton>
        </div>

        <FcEmptyState
          v-if="!autoLoading && autoJobs.length === 0"
          title="暂无定时选课任务"
          description="可在「选课信息」或「全校开课目录」中点击「定时」/「候补」，或使用上方表单手动添加。"
        />

        <div v-else class="job-list">
          <article v-for="job in autoJobs" :key="job.id" class="job-card">
            <div class="job-card-head">
              <div>
                <h3 class="job-title">
                  {{ job.course?.course_name || job.course?.lesson_name || `教学班 #${job.lesson_id}` }}
                </h3>
                <div class="muted mono">
                  lesson_id: {{ job.lesson_id }}
                  <template v-if="job.course?.lesson_code"> · {{ job.course.lesson_code }}</template>
                </div>
              </div>
              <span class="dot-status">
                <span
                  class="status-dot"
                  :class="[`status-dot--${jobStatusTone(job.status)}`, { 'status-dot--pulse': Boolean(job.is_active) }]"
                  aria-hidden="true"
                />
                {{ job.status_label || job.status }}
              </span>
            </div>

            <div class="job-meta">
              <span>批次：{{ job.batch_label }}</span>
              <span v-if="job.course?.teachers">教师：{{ job.course.teachers }}</span>
              <span v-if="job.start_at || job.end_at">
                窗口：{{ job.start_at || '—' }} ~ {{ job.end_at || '—' }}
              </span>
              <span v-if="job.max_count !== null" class="fc-tabular">
                人数：{{ job.last_selected_count ?? '—' }}/{{ job.max_count }}
              </span>
              <span class="fc-tabular">
                尝试 {{ job.attempts }} 次 · 监测 {{ job.capacity_checks }} 次
              </span>
            </div>

            <div class="job-message">
              {{ job.message }}
            </div>

            <div class="job-footer">
              <span class="muted">
                下次执行：{{ formatTime(job.next_attempt_at) }}
              </span>
              <div class="toolbar-group">
                <FcButton
                  v-if="job.status === 'cancelled' || job.status === 'failed'"
                  variant="primary"
                  size="sm"
                  :loading="autoActionJobId === job.id"
                  :disabled="standalone"
                  @click="handleStartJob(job)"
                >
                  启动
                </FcButton>
                <FcButton
                  v-if="job.is_active"
                  variant="secondary"
                  size="sm"
                  :loading="autoActionJobId === job.id"
                  :disabled="standalone"
                  @click="handleStopJob(job)"
                >
                  停止
                </FcButton>
                <FcButton
                  v-if="!job.is_active"
                  variant="danger"
                  size="sm"
                  :disabled="standalone"
                  @click="deleteTargetJob = job"
                >
                  删除
                </FcButton>
              </div>
            </div>
          </article>
        </div>
      </div>
    </section>

    <!-- TAB 4: 已选课表 (timetable) -->
    <section v-else-if="activeTab === 'timetable'" class="section-stack">
      <section class="stats-grid">
        <FcStatCard
          label="已选课程数"
          :value="selectedCourses.length"
          hint="来自「已选课程」视图"
          tone="success"
        />
        <FcStatCard
          label="已选总学分"
          :value="totalSelectedCredits"
          hint="按已公布学分汇总"
          tone="primary"
        />
        <FcStatCard
          label="已公布上课安排"
          :value="timetableItems.length"
          hint="含明确上课时间与地点的条目"
          tone="neutral"
        />
      </section>

      <div class="panel-section">
        <div class="panel-head">
          <h2 class="panel-title">已选课程时间安排</h2>
          <div class="toolbar-group">
            <select
              v-model="timetableWeekday"
              class="fc-select"
              aria-label="按星期筛选课表"
            >
              <option v-for="w in WEEKDAY_OPTIONS" :key="w.value" :value="w.value">
                {{ w.label }}
              </option>
            </select>
            <FcButton
              variant="secondary"
              size="sm"
              :loading="timetableLoading"
              :disabled="standalone"
              @click="loadTimetable"
            >
              刷新课表
            </FcButton>
          </div>
        </div>

        <FcEmptyState
          v-if="!timetableLoading && filteredTimetable.length === 0"
          title="暂无已选课表记录"
          description="请先在「选课信息」中刷新课程数据，或切换星期筛选条件。"
        />

        <div v-else class="timetable-grid">
          <article
            v-for="(item, idx) in filteredTimetable"
            :key="item.lesson_id ?? idx"
            class="timetable-card"
          >
            <div class="course-cell-title">
              <span>{{ item.course_name || `教学班 #${item.lesson_id}` }}</span>
            </div>
            <div class="schedule-text">{{ item.time }}</div>
            <div v-if="item.campus || item.lesson_id" class="muted">
              <template v-if="item.campus">{{ item.campus }}</template>
              <template v-if="item.campus && item.lesson_id"> · </template>
              <span v-if="item.lesson_id" class="mono">lesson_id: {{ item.lesson_id }}</span>
            </div>
          </article>
        </div>
      </div>
    </section>

    <section v-if="activeTab === 'captures'" class="panel-section">
      <div class="panel-head">
        <h2 class="panel-title">接口记录</h2>
      </div>
      <div class="toolbar">
        <label>抓取时长（秒） <input class="fc-input" type="number" v-model.number="duration" min="30" max="900" /></label>
        <FcButton :disabled="standalone || captureBusy" @click="captureAction('start')">开始抓取</FcButton>
        <FcButton :disabled="standalone || captureBusy" @click="captureAction('list')">刷新</FcButton>
      </div>
      <p v-for="item in captures" :key="item.name">
        <FcButton variant="ghost" @click="captureAction('read',item.name)">{{ item.name }}</FcButton>
        {{ item.request_count }} 条 · {{ item.updated_at }}
      </p>
      <pre style="white-space:pre-wrap;overflow-wrap:anywhere">{{ captureText }}</pre>
    </section>

    <!-- Logout Confirm Modal -->
    <FcModal
      v-model:open="logoutModalOpen"
      title="确认退出本科教务登录"
      subtitle="退出后将清除本机保存的本科教务登录态，正在运行的定时选课任务将等待重新登录。"
      :width="440"
    >
      <p style="margin: 0; font-size: 14px; color: var(--text-soft)">
        确定要退出当前本科教务会话吗？
      </p>
      <template #footer>
        <FcButton variant="ghost" :disabled="authBusy" @click="logoutModalOpen = false">取消</FcButton>
        <FcButton variant="danger" :loading="authBusy" @click="confirmLogout">确认退出</FcButton>
      </template>
    </FcModal>

    <!-- Delete Auto-Selection Job Confirm Modal -->
    <FcModal
      :open="deleteTargetJob !== null"
      title="确认删除定时选课任务"
      subtitle="删除后不可恢复，如需再次抢课需重新加入队列。"
      :width="440"
      @update:open="(open) => { if (!open) deleteTargetJob = null }"
    >
      <p v-if="deleteTargetJob" style="margin: 0; font-size: 14px; color: var(--text-soft)">
        确定删除
        <strong>{{ deleteTargetJob.course?.course_name || `教学班 #${deleteTargetJob.lesson_id}` }}</strong>
        （批次：{{ deleteTargetJob.batch_label }}）吗？
      </p>
      <template #footer>
        <FcButton variant="ghost" :disabled="deletingJob" @click="deleteTargetJob = null">
          取消
        </FcButton>
        <FcButton variant="danger" :loading="deletingJob" @click="confirmDeleteJob">
          确认删除
        </FcButton>
      </template>
    </FcModal>
  </main>
</template>
