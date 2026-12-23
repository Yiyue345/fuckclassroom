<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import {
  usePendingSubmit,
  FcBadge,
  FcBanner,
  FcButton,
  FcCard,
  FcEmptyState,
  FcModal,
  FcSearchInput,
  FcStatCard,
  FcTabs,
  type FcBannerTone,
  type FcTabItem,
  type FcTone,
} from '@fuckclassroom/ui-kit'
import type { PluginUiClient, Theme } from '@fuckclassroom/plugin-ui-sdk'
import {
  addLabWaitlist,
  connectLabSelectionBridge,
  deleteLabWaitlist,
  extractErrorMessage,
  fetchLabCourses,
  fetchLabSlots,
  fetchLabStatus,
  fetchLabSubjects,
  fetchLabWaitlist,
  startLabLogin,
  submitLabDrop,
  submitLabSelect,
} from './api'
import type {
  LabCourseItem,
  LabGroupScheduleItem,
  LabSemesterOption,
  LabSessionStatus,
  LabSlotItem,
  LabSubjectGroup,
  LabSubjectItem,
  LabWaitlistJob,
  LabWaitlistSummary,
} from './types'

interface PendingSelectAction {
  taskId: string
  groupId?: string
  subjectId?: string
  itemIds?: string
  description: string
}

interface PendingDropAction {
  taskId: string
  groupId?: string
  subjectId?: string
  description: string
}

interface PendingWaitlistAction {
  taskId: string
  groupId?: string
  subjectId?: string
  itemIds?: string
  defaultLabel: string
}

const clientRef = ref<PluginUiClient | null>(null)
const standalone = ref(false)
const standaloneReason = ref('')
const theme = ref<Theme>('light')
const initializing = ref(true)

const notice = ref<{ tone: FcBannerTone; title: string; text: string } | null>(null)

// Session & Summary
const session = ref<LabSessionStatus>({
  is_saved: false,
  is_valid: null,
  saved_at: null,
  checked_at: null,
  message: '等待连接本科教务会话',
})
const waitlistSummary = ref<LabWaitlistSummary>({ total: 0, active: 0, selected: 0 })
const statusLoading = ref(false)
const loginBusy = ref(false)

// Tabs
const activeTab = ref('browse')
const workspaceTabs = computed<FcTabItem[]>(() => [
  {
    id: 'browse',
    label: '实验课选课',
    badge: coursesTotal.value > 0 ? coursesTotal.value : undefined,
  },
  {
    id: 'waitlist',
    label: '候补任务监控',
    badge:
      waitlistSummary.value.active > 0
        ? waitlistSummary.value.active
        : waitlistJobs.value.length || undefined,
  },
])

// Step 1: Semester & Courses
const semesters = ref<LabSemesterOption[]>([])
const selectedSemester = ref('')
const coursesPage = ref(1)
const coursesTotal = ref(0)
const courses = ref<LabCourseItem[]>([])
const coursesSearch = ref('')
const coursesLoading = ref(false)
const selectedCourse = ref<LabCourseItem | null>(null)

// Step 2: Subjects / Groups
const subjectsLoading = ref(false)
const subjectGroups = ref<LabSubjectGroup[]>([])
const selectedSubject = ref<LabSubjectItem | null>(null)

// Step 3: Time Slots
const slotsLoading = ref(false)
const slots = ref<LabSlotItem[]>([])

// Modals (Select, Drop, Waitlist Add, Waitlist Delete)
const pendingSelect = ref<PendingSelectAction | null>(null)
const selecting = ref(false)

const pendingDrop = ref<PendingDropAction | null>(null)
const dropping = ref(false)

const pendingWaitlist = ref<PendingWaitlistAction | null>(null)
const waitlistLabelInput = ref('')
const waitlistIntervalInput = ref(30)
const addingWaitlist = ref(false)

// Waitlist Monitoring Tab
const waitlistJobs = ref<LabWaitlistJob[]>([])
const waitlistLoading = ref(false)
const deleteWaitlistTarget = ref<LabWaitlistJob | null>(null)
const deletingWaitlist = ref(false)

let disposeBridge = () => {}
let waitlistTimer: number | undefined

const PAGE_SIZE = 30

function setNotice(tone: FcBannerTone, title: string, text: string): void {
  notice.value = { tone, title, text }
}

function togglePreviewTheme(): void {
  const next: Theme = theme.value === 'dark' ? 'light' : 'dark'
  theme.value = next
  document.documentElement.dataset.theme = next
}

function firstText(record: Record<string, unknown>, keys: string[], fallback = ''): string {
  for (const key of keys) {
    const val = record[key]
    if (val !== undefined && val !== null && String(val).trim()) {
      return String(val).trim()
    }
  }
  return fallback
}

function isTruthyFlag(value: unknown): boolean {
  return value === true || value === 1 || value === '1' || value === 'true'
}

function courseTitle(course: LabCourseItem): string {
  return firstText(course, ['courseName', 'taskName', 'name'], `实验课程 #${course.id}`)
}

function courseMeta(course: LabCourseItem): string {
  return [
    firstText(course, ['courseCode', 'taskCode', 'code']),
    firstText(course, ['teacherName', 'teacher', 'teachers']),
    firstText(course, ['className', 'gradeName']),
  ]
    .filter(Boolean)
    .join(' · ')
}

function groupName(group: LabSubjectGroup): string {
  const info = group.groupInfo
  if (info) {
    return firstText(info as unknown as Record<string, unknown>, ['name', 'groupName'], '实验分组')
  }
  return group.type || '实验项目'
}

function subjectName(subject: LabSubjectItem): string {
  return firstText(subject, ['name', 'subjectName'], `实验项目 #${subject.id}`)
}

function formatSlotTimes(slot: LabSlotItem): string {
  const entries = slot.list ?? []
  if (entries.length === 0) return '时间未公布'
  return entries
    .map((item) => {
      const week = item.weekNum ? `第${item.weekNum}周` : ''
      const date = item.weekAndDate || ''
      const period =
        item.lessonBegin || item.lessonEnd
          ? `${item.lessonBegin ?? '—'}~${item.lessonEnd ?? '—'}节`
          : ''
      const room = item.roomName || ''
      return [week, date, period, room].filter(Boolean).join(' ')
    })
    .join('；')
}

function formatSlotTeachers(slot: LabSlotItem): string {
  const entries = slot.list ?? []
  const names = Array.from(
    new Set(entries.map((item) => String(item.tecName || '').trim()).filter(Boolean)),
  )
  return names.length > 0 ? names.join('、') : '教师未公布'
}

function formatGroupItemTime(item: LabGroupScheduleItem): string {
  const direct = firstText(item as Record<string, unknown>, ['time', 'schedule'])
  if (direct) return direct
  const week = item.weekNum ? `第${item.weekNum}周` : ''
  const date = item.weekAndDate || ''
  const period =
    item.lessonBegin || item.lessonEnd
      ? `${item.lessonBegin ?? '—'}~${item.lessonEnd ?? '—'}节`
      : ''
  const composed = [week, date, period].filter(Boolean).join(' ')
  return composed || '时间未公布'
}

function formatGroupItemTeacher(item: LabGroupScheduleItem): string {
  return firstText(item as Record<string, unknown>, ['tecName', 'teacherName', 'teacher', 'teachers'])
}

function formatGroupItemRoom(item: LabGroupScheduleItem): string {
  return firstText(item as Record<string, unknown>, ['roomName', 'room', 'labName', 'place'])
}

function groupHasTeachers(group: LabSubjectGroup): boolean {
  return (group.itemList ?? []).some((item) => Boolean(formatGroupItemTeacher(item)))
}

function groupHasRooms(group: LabSubjectGroup): boolean {
  return (group.itemList ?? []).some((item) => Boolean(formatGroupItemRoom(item)))
}

function groupSummaryTeachers(group: LabSubjectGroup): string {
  const set = new Set<string>()
  for (const item of group.itemList ?? []) {
    const t = formatGroupItemTeacher(item)
    if (t) set.add(t)
  }
  return Array.from(set).join('、')
}

const isGroupedCourse = computed(() =>
  subjectGroups.value.length > 0 && subjectGroups.value.every((g) => Boolean(g.groupInfo)),
)

function canWaitlistReason(reason: string | undefined): boolean {
  if (!reason) return true
  return ['已满', '尚未开始', '实验时间冲突', '理论课时间冲突'].includes(reason)
}

function formatEpoch(ts: number | null | undefined): string {
  if (!ts) return '—'
  return new Date(ts * 1000).toLocaleString('zh-CN', { hour12: false })
}

function formatIso(value: string | null | undefined): string {
  if (!value) return '—'
  const parsed = new Date(value)
  if (Number.isNaN(parsed.getTime())) return value
  return parsed.toLocaleString('zh-CN', { hour12: false })
}

function groupCapacityPercent(group: LabSubjectGroup): number {
  const sel = Number(group.selectCount)
  const max = Number(group.maxCount)
  if (!Number.isFinite(sel) || !Number.isFinite(max) || max <= 0) return 0
  return Math.min(100, Math.max(0, Math.round((sel / max) * 100)))
}

function isSubjectGroupEligible(group: LabSubjectGroup): boolean {
  const need = Number(group.needComplete)
  const done = Number(group.selectCount)
  return Number.isFinite(need) && Number.isFinite(done) && need > done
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
  if (session.value.is_saved) return '已保存（待使用）'
  return '未登录教务'
})

const filteredCourses = computed(() => {
  const term = coursesSearch.value.trim().toLowerCase()
  if (!term) return courses.value
  return courses.value.filter((course) =>
    [courseTitle(course), courseMeta(course), String(course.id)].join(' ').toLowerCase().includes(term),
  )
})

const totalCoursePages = computed(() => Math.max(1, Math.ceil(coursesTotal.value / PAGE_SIZE)))

function waitlistStatusTone(status: string): FcTone {
  if (status === 'selected') return 'success'
  if (status === 'expired') return 'danger'
  if (status === 'paused' || status === 'waiting_session') return 'warning'
  if (status === 'cancelled') return 'neutral'
  return 'primary'
}

function waitlistStatusText(job: LabWaitlistJob): string {
  if (job.status === 'waiting' || job.status === 'checking' || job.status === 'submitting') {
    return job.status_label || '运行中'
  }
  if (job.status === 'paused') return '已暂停（待核对）'
  if (job.status === 'waiting_session') return '等待登录 / 网络'
  return job.status_label || job.status
}

function waitlistDetailMessage(job: LabWaitlistJob): string {
  if (job.message && job.message.trim()) return job.message
  if (job.status === 'paused') return '请先核对已选状态'
  if (job.status === 'waiting_session') return '等待登录或网络恢复'
  return '后台正在按设定周期自动检查名额'
}

async function loadStatus(): Promise<void> {
  const client = clientRef.value
  if (!client) return
  statusLoading.value = true
  try {
    const data = await fetchLabStatus(client)
    session.value = data.session
    waitlistSummary.value = data.waitlist
  } catch (error) {
    setNotice('danger', '读取实验课状态失败', extractErrorMessage(error))
  } finally {
    statusLoading.value = false
  }
}

async function handleLogin(): Promise<void> {
  const client = clientRef.value
  if (!client) return
  loginBusy.value = true
  try {
    await startLabLogin(client)
    setNotice('info', '登录任务已提交', '可在任务中心查看进度')
  } catch (error) {
    setNotice('danger', '启动本科教务登录失败', extractErrorMessage(error))
  } finally {
    loginBusy.value = false
  }
}

async function loadCourses(page = coursesPage.value): Promise<void> {
  const client = clientRef.value
  if (!client) return
  coursesLoading.value = true
  try {
    const data = await fetchLabCourses(client, selectedSemester.value, page)
    semesters.value = data.semesters ?? []
    selectedSemester.value = data.semester ?? ''
    courses.value = data.courses ?? []
    coursesTotal.value = data.total ?? 0
    coursesPage.value = data.page ?? page

    selectedCourse.value = null
    subjectGroups.value = []
    selectedSubject.value = null
    slots.value = []

    if (courses.value.length > 0) {
      await selectCourse(courses.value[0])
    }
  } catch (error) {
    setNotice('danger', '读取实验课程失败', extractErrorMessage(error))
  } finally {
    coursesLoading.value = false
  }
}

async function selectCourse(course: LabCourseItem): Promise<void> {
  const client = clientRef.value
  if (!client) return
  selectedCourse.value = course
  selectedSubject.value = null
  slots.value = []
  subjectsLoading.value = true
  try {
    subjectGroups.value = await fetchLabSubjects(client, String(course.id))
  } catch (error) {
    subjectGroups.value = []
    setNotice('danger', '读取实验项目失败', extractErrorMessage(error))
  } finally {
    subjectsLoading.value = false
  }
}

async function selectSubject(subject: LabSubjectItem): Promise<void> {
  const client = clientRef.value
  const course = selectedCourse.value
  if (!client || !course) return
  if (selectedSubject.value && String(selectedSubject.value.id) === String(subject.id)) {
    selectedSubject.value = null
    slots.value = []
    return
  }
  selectedSubject.value = subject
  slotsLoading.value = true
  try {
    slots.value = await fetchLabSlots(client, String(course.id), String(subject.id))
  } catch (error) {
    slots.value = []
    setNotice('danger', '读取可选时间段失败', extractErrorMessage(error))
  } finally {
    slotsLoading.value = false
  }
}

async function loadWaitlist(silent = false): Promise<void> {
  const client = clientRef.value
  if (!client) return
  if (!silent) waitlistLoading.value = true
  try {
    const jobs = await fetchLabWaitlist(client)
    waitlistJobs.value = jobs
    waitlistSummary.value = {
      total: jobs.length,
      active: jobs.filter((j) => j.is_active).length,
      selected: jobs.filter((j) => j.status === 'selected').length,
    }
  } catch (error) {
    if (!silent) {
      setNotice('danger', '读取候补任务失败', extractErrorMessage(error))
    }
  } finally {
    if (!silent) waitlistLoading.value = false
  }
}

function openWaitlistModal(action: PendingWaitlistAction): void {
  pendingWaitlist.value = action
  waitlistLabelInput.value = action.defaultLabel.slice(0, 250)
  waitlistIntervalInput.value = 30
}

const { remaining, undo, waitForSubmit } = usePendingSubmit()

async function confirmSelect(): Promise<void> {
  const client = clientRef.value
  const pending = pendingSelect.value
  if (!client || !pending) return
  if (selecting.value) return
  selecting.value = true
  try {
    if (!await waitForSubmit()) return
    const res = await submitLabSelect(client, {
      task_id: pending.taskId,
      group_id: pending.groupId ?? '',
      subject_id: pending.subjectId ?? '',
      item_ids: pending.itemIds ?? '',
    })
    pendingSelect.value = null
    setNotice(
      res.verified ? 'success' : 'warning',
      res.verified ? '实验课选课成功' : '已提交，请核验状态',
      res.message,
    )
    if (selectedCourse.value) {
      await selectCourse(selectedCourse.value)
    }
  } catch (error) {
    setNotice('danger', '实验课选课失败', extractErrorMessage(error))
  } finally {
    selecting.value = false
  }
}

async function confirmDrop(): Promise<void> {
  const client = clientRef.value
  const pending = pendingDrop.value
  if (!client || !pending) return
  if (dropping.value) return
  dropping.value = true
  try {
    if (!await waitForSubmit()) return
    const res = await submitLabDrop(client, {
      task_id: pending.taskId,
      group_id: pending.groupId ?? '',
      subject_id: pending.subjectId ?? '',
    })
    pendingDrop.value = null
    setNotice(
      res.verified ? 'success' : 'warning',
      res.verified ? '实验退课成功' : '已提交退课，请核验',
      res.message,
    )
    if (selectedCourse.value) {
      await selectCourse(selectedCourse.value)
    }
  } catch (error) {
    setNotice('danger', '实验退课失败', extractErrorMessage(error))
  } finally {
    dropping.value = false
  }
}

async function confirmAddWaitlist(): Promise<void> {
  const client = clientRef.value
  const pending = pendingWaitlist.value
  if (!client || !pending) return

  const interval = Math.trunc(Number(waitlistIntervalInput.value))
  if (!Number.isFinite(interval) || interval < 15 || interval > 3600) {
    setNotice('warning', '轮询间隔无效', '轮询间隔必须是 15 到 3600 秒之间的整数。')
    return
  }

  addingWaitlist.value = true
  try {
    const res = await addLabWaitlist(client, {
      task_id: pending.taskId,
      group_id: pending.groupId ?? '',
      subject_id: pending.subjectId ?? '',
      item_ids: pending.itemIds ?? '',
      label: (waitlistLabelInput.value.trim() || pending.defaultLabel).slice(0, 250),
      interval,
    })
    pendingWaitlist.value = null
    setNotice(
      'success',
      res.created ? '已加入满员候补' : '已有相同候补任务',
      res.created
        ? `候补任务已启动（每 ${interval} 秒检查一次），保持桌面端运行即可自动尝试选课。`
        : '相同的实验候补任务已存在，可在「候补任务监控」中查看。',
    )
    await loadWaitlist(true)
  } catch (error) {
    setNotice('danger', '加入候补失败', extractErrorMessage(error))
  } finally {
    addingWaitlist.value = false
  }
}

async function confirmDeleteWaitlist(): Promise<void> {
  const client = clientRef.value
  const target = deleteWaitlistTarget.value
  if (!client || !target) return
  deletingWaitlist.value = true
  try {
    const res = await deleteLabWaitlist(client, target.id)
    deleteWaitlistTarget.value = null
    setNotice('info', '已取消 / 删除候补任务', res.message || '已取消后续候补尝试')
    await loadWaitlist()
  } catch (error) {
    setNotice('danger', '删除候补失败', extractErrorMessage(error))
  } finally {
    deletingWaitlist.value = false
  }
}

function syncVisibleWaitlist() {
  if (!document.hidden && waitlistJobs.value.some(job => job.is_active)) void loadWaitlist(true)
}

watch(waitlistJobs, (jobs, previous) => {
  const course = selectedCourse.value
  if (course && jobs.some(job => job.status === 'selected' &&
    String(job.target.task_id) === String(course.id) &&
    previous.some(old => old.id === job.id && old.status !== 'selected'))) {
    void selectCourse(course)
  }
})

watch(activeTab, (tab) => {
  if (tab === 'waitlist' && clientRef.value) {
    void loadWaitlist()
  }
})

onMounted(async () => {
  const { connection, dispose } = await connectLabSelectionBridge((config) => {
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
    await Promise.all([loadStatus(), loadWaitlist(true)])
    document.addEventListener('visibilitychange', syncVisibleWaitlist)
    waitlistTimer = window.setInterval(syncVisibleWaitlist, 10000)
  }
})

onBeforeUnmount(() => {
  document.removeEventListener('visibilitychange', syncVisibleWaitlist)
  if (waitlistTimer !== undefined) {
    window.clearInterval(waitlistTimer)
  }
  disposeBridge()
})
</script>

<template>
  <main class="page-shell lab-shell" data-fc-tag="bar">
    <!-- Page Header -->
    <header class="top-strip">
      <div class="page-title-group">
        <h1 class="page-title">实验选课</h1>
      </div>
      <div class="bar-group">
        <FcButton v-if="standalone" variant="ghost" size="sm" @click="togglePreviewTheme">
          切换{{ theme === 'dark' ? '浅色' : '深色' }}主题
        </FcButton>
        <FcButton
          variant="secondary"
          size="sm"
          :loading="statusLoading"
          :disabled="standalone || initializing"
          @click="loadStatus"
        >
          刷新状态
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

    <!-- Session & Semester Bar -->
    <section class="session-semester-bar" aria-label="教务会话与学期筛选">
      <div class="bar-group">
        <FcBadge :tone="sessionTone" dot>
          {{ sessionBadgeLabel }}
        </FcBadge>
        <span class="muted">
          {{ session.message || '尚未登录本科教务' }}
          <template v-if="session.checked_at"> · {{ formatIso(session.checked_at) }}</template>
        </span>
        <FcButton
          variant="primary"
          size="sm"
          :loading="loginBusy"
          :disabled="standalone"
          @click="handleLogin"
        >
          登录本科教务
        </FcButton>
      </div>

      <div class="bar-group">
        <select
          v-model="selectedSemester"
          class="fc-select"
          aria-label="选择实验学期"
          :disabled="standalone || coursesLoading || semesters.length === 0"
          @change="coursesPage = 1; loadCourses(1)"
        >
          <option v-if="semesters.length === 0" value="">默认当前学期</option>
          <option v-for="sem in semesters" :key="sem.value" :value="sem.value">
            {{ sem.text || sem.label || sem.value }}
          </option>
        </select>
        <FcButton
          variant="secondary"
          size="sm"
          :loading="coursesLoading"
          :disabled="standalone"
          @click="coursesPage = 1; loadCourses(1)"
        >
          查询实验课程
        </FcButton>
      </div>
    </section>

    <!-- Tabs -->
    <FcTabs
      v-model="activeTab"
      :items="workspaceTabs"
      variant="underline"
      aria-label="实验课工作区切换"
    />

    <!-- TAB 1: Sidebar-Left Grouped Lab Explorer (browse) -->
    <section v-if="activeTab === 'browse'" class="explorer-grid">
      <!-- LEFT SIDEBAR (320px): Courses List -->
      <section class="lab-pane lab-pane--sidebar" aria-label="实验课程列表">
        <div class="lab-pane__head">
          <div class="lab-pane__title-wrap">
            <h3 class="lab-pane__title">实验课程</h3>
            <span class="muted fc-tabular">{{ coursesTotal }} 门</span>
          </div>
        </div>

        <div class="lab-pane__search">
          <FcSearchInput
            v-model="coursesSearch"
            placeholder="过滤当前页实验课程…"
            :debounce="120"
          />
        </div>

        <FcEmptyState
          v-if="!coursesLoading && filteredCourses.length === 0"
          title="暂无实验课程"
          description="点击上方「查询实验课程」加载列表。"
          compact
        />

        <div v-else class="column-list">
          <button
            v-for="course in filteredCourses"
            :key="String(course.id)"
            type="button"
            class="course-item"
            :class="{
              'course-item--active': selectedCourse && String(selectedCourse.id) === String(course.id),
            }"
            @click="selectCourse(course)"
          >
            <span class="course-item-title">{{ courseTitle(course) }}</span>
            <span class="course-item-meta">
              {{ courseMeta(course) || `任务 ID: ${course.id}` }}
            </span>
          </button>
        </div>

        <div v-if="coursesTotal > PAGE_SIZE" class="pagination-row">
          <span class="fc-tabular">第 {{ coursesPage }} / {{ totalCoursePages }} 页</span>
          <div class="actions-row">
            <FcButton
              variant="secondary"
              size="sm"
              :disabled="standalone || coursesLoading || coursesPage <= 1"
              @click="coursesPage -= 1; loadCourses(coursesPage)"
            >
              上一页
            </FcButton>
            <FcButton
              variant="secondary"
              size="sm"
              :disabled="standalone || coursesLoading || coursesPage >= totalCoursePages"
              @click="coursesPage += 1; loadCourses(coursesPage)"
            >
              下一页
            </FcButton>
          </div>
        </div>
      </section>

      <!-- RIGHT MAIN PANE (1fr): Grouped Selection (Bundled Experiments) or Inline Subject Slots -->
      <section class="lab-pane lab-pane--main" aria-label="实验分组与排课明细">
        <div class="lab-pane__head">
          <div class="lab-pane__title-wrap">
            <h3 class="lab-pane__title">
              {{ selectedCourse ? courseTitle(selectedCourse) : '实验分组与安排' }}
            </h3>
            <FcBadge v-if="selectedCourse && subjectGroups.length > 0" tone="neutral" size="sm">
              {{ isGroupedCourse ? `按组选课 · 共 ${subjectGroups.length} 组` : `共 ${subjectGroups.length} 类` }}
            </FcBadge>
          </div>
          <FcButton
            v-if="selectedCourse"
            variant="ghost"
            size="sm"
            :loading="subjectsLoading"
            :disabled="standalone"
            @click="selectCourse(selectedCourse)"
          >
            刷新
          </FcButton>
        </div>

        <FcEmptyState
          v-if="!selectedCourse"
          title="尚未选择实验课程"
          description="从左侧选择一门实验课程查看可选分组与包含的各次实验安排。"
          compact
        />
        <FcEmptyState
          v-else-if="!subjectsLoading && subjectGroups.length === 0"
          title="暂无实验安排"
          description="该课程尚未发布实验分组或项目安排。"
          compact
        />

        <div v-else class="group-list">
          <article
            v-for="(group, gIdx) in subjectGroups"
            :key="group.groupInfo ? String(group.groupInfo.id) : gIdx"
            class="group-block"
            :class="{ 'group-block--selected': isTruthyFlag(group.hasSelect) }"
          >
            <!-- Mode A: Bundled Group Selection (1 Group = Multiple Experiments with separate times/teachers) -->
            <template v-if="group.groupInfo">
              <div class="group-head">
                <div class="group-head__info">
                  <div class="group-head__title-row">
                    <h4 class="group-title">{{ groupName(group) }}</h4>
                    <FcBadge
                      :tone="
                        isTruthyFlag(group.hasSelect)
                          ? 'success'
                          : group.unavailable_reason
                            ? 'danger'
                            : 'primary'
                      "
                      size="sm"
                    >
                      {{ isTruthyFlag(group.hasSelect) ? '已选该组' : group.unavailable_reason || '可选' }}
                    </FcBadge>
                    <span v-if="group.itemList?.length" class="muted fc-tabular">
                      含 {{ group.itemList.length }} 次实验
                    </span>
                    <span v-if="groupSummaryTeachers(group)" class="muted">
                      · 教师：{{ groupSummaryTeachers(group) }}
                    </span>
                  </div>
                  <div class="group-head__window muted fc-tabular">
                    选课窗口：{{ group.groupInfo.selectBeginTime || '未公布' }} 至
                    {{ group.groupInfo.selectEndTime || '未公布' }}
                  </div>
                </div>

                <div class="group-head__right">
                  <div class="group-cap">
                    <span class="group-cap__text fc-tabular">
                      {{ group.selectCount ?? '—' }} / {{ group.maxCount ?? '—' }}
                    </span>
                    <span class="group-cap__track" aria-hidden="true">
                      <span
                        class="group-cap__fill"
                        :class="{ 'group-cap__fill--full': groupCapacityPercent(group) >= 100 }"
                        :style="{ width: `${groupCapacityPercent(group)}%` }"
                      />
                    </span>
                  </div>

                  <div class="actions-row">
                    <FcButton
                      v-if="isTruthyFlag(group.hasSelect)"
                      variant="danger"
                      size="sm"
                      :disabled="standalone"
                      @click="
                        pendingDrop = {
                          taskId: String(selectedCourse.id),
                          groupId: String(group.groupInfo.id),
                          description: `${courseTitle(selectedCourse)} · ${groupName(group)}`,
                        }
                      "
                    >
                      退选该组
                    </FcButton>
                    <template v-else>
                      <FcButton
                        variant="primary"
                        size="sm"
                        :disabled="standalone || Boolean(group.unavailable_reason)"
                        @click="
                          pendingSelect = {
                            taskId: String(selectedCourse.id),
                            groupId: String(group.groupInfo.id),
                            description: `${courseTitle(selectedCourse)} · ${groupName(group)}`,
                          }
                        "
                      >
                        {{ group.unavailable_reason || '选此分组' }}
                      </FcButton>
                      <FcButton
                        v-if="canWaitlistReason(group.unavailable_reason)"
                        variant="secondary"
                        size="sm"
                        :disabled="standalone"
                        @click="
                          openWaitlistModal({
                            taskId: String(selectedCourse.id),
                            groupId: String(group.groupInfo.id),
                            defaultLabel: `${courseTitle(selectedCourse)} · ${groupName(group)}`,
                          })
                        "
                      >
                        候补
                      </FcButton>
                    </template>
                  </div>
                </div>
              </div>

              <!-- Bundled Experiments Schedule Table inside the Group -->
              <div v-if="group.itemList && group.itemList.length > 0" class="group-schedule-wrap">
                <table class="group-schedule-table">
                  <thead>
                    <tr>
                      <th>实验项目</th>
                      <th>上课时间</th>
                      <th v-if="groupHasTeachers(group)">授课教师</th>
                      <th v-if="groupHasRooms(group)">实验地点</th>
                    </tr>
                  </thead>
                  <tbody>
                    <tr v-for="(item, iIdx) in group.itemList" :key="iIdx">
                      <td class="group-schedule__name">{{ item.subjectName || item.name || `实验 ${iIdx + 1}` }}</td>
                      <td class="fc-tabular">{{ formatGroupItemTime(item) }}</td>
                      <td v-if="groupHasTeachers(group)">{{ formatGroupItemTeacher(item) || '—' }}</td>
                      <td v-if="groupHasRooms(group)">{{ formatGroupItemRoom(item) || '—' }}</td>
                    </tr>
                  </tbody>
                </table>
              </div>
            </template>

            <!-- Mode B: Subject-based selection with inline expandable slots -->
            <template v-else>
              <div class="group-head">
                <div class="group-head__info">
                  <div class="group-head__title-row">
                    <h4 class="group-title">{{ groupName(group) }}</h4>
                    <FcBadge tone="neutral" size="sm">{{ (group.list ?? []).length }} 项</FcBadge>
                  </div>
                  <div class="muted fc-tabular">
                    需完成 {{ group.needComplete ?? '—' }} 项 · 已完成 {{ group.selectCount ?? '—' }} 项
                  </div>
                </div>
              </div>

              <div class="subject-list">
                <div
                  v-for="subject in group.list ?? []"
                  :key="String(subject.id)"
                  class="subject-item"
                  :class="{
                    'subject-item--active':
                      selectedSubject && String(selectedSubject.id) === String(subject.id),
                  }"
                >
                  <div class="subject-head">
                    <div class="subject-head__left">
                      <span class="subject-name">{{ subjectName(subject) }}</span>
                      <span class="muted">
                        {{ subject.selectItemString || '尚未选择时间' }}
                      </span>
                    </div>
                    <div class="actions-row">
                      <FcBadge
                        :tone="
                          subject.selectItemString
                            ? 'success'
                            : isSubjectGroupEligible(group)
                              ? 'primary'
                              : 'neutral'
                        "
                        size="sm"
                      >
                        {{
                          subject.selectItemString
                            ? '已选'
                            : isSubjectGroupEligible(group)
                              ? '待选'
                              : '已满足'
                        }}
                      </FcBadge>
                      <FcButton
                        v-if="subject.selectItemString"
                        variant="danger"
                        size="sm"
                        :disabled="standalone"
                        @click="
                          pendingDrop = {
                            taskId: String(selectedCourse.id),
                            subjectId: String(subject.id),
                            description: `${courseTitle(selectedCourse)} · ${subjectName(subject)}`,
                          }
                        "
                      >
                        退课
                      </FcButton>
                      <FcButton
                        v-else
                        variant="secondary"
                        size="sm"
                        :disabled="standalone || !isSubjectGroupEligible(group)"
                        @click="selectSubject(subject)"
                      >
                        {{
                          selectedSubject && String(selectedSubject.id) === String(subject.id)
                            ? '收起时间'
                            : '选择时间'
                        }}
                      </FcButton>
                    </div>
                  </div>

                  <!-- Inline Time Slots Drawer -->
                  <div
                    v-if="selectedSubject && String(selectedSubject.id) === String(subject.id)"
                    class="inline-slots"
                  >
                    <div v-if="slotsLoading" class="muted">正在加载可选时间…</div>
                    <div v-else-if="slots.length === 0" class="muted">暂无可选实验时间段</div>
                    <table v-else class="group-schedule-table">
                      <thead>
                        <tr>
                          <th>实验时间</th>
                          <th>授课教师</th>
                          <th>状态</th>
                          <th style="text-align: right">操作</th>
                        </tr>
                      </thead>
                      <tbody>
                        <tr v-for="(slot, idx) in slots" :key="slot.item_ids || idx">
                          <td class="fc-tabular">{{ formatSlotTimes(slot) }}</td>
                          <td>{{ formatSlotTeachers(slot) }}</td>
                          <td>
                            <FcBadge :tone="slot.unavailable_reason ? 'danger' : 'primary'" size="sm">
                              {{ slot.unavailable_reason || '可选' }}
                            </FcBadge>
                          </td>
                          <td style="text-align: right">
                            <div class="actions-row" style="justify-content: flex-end">
                              <FcButton
                                variant="primary"
                                size="sm"
                                :disabled="standalone || Boolean(slot.unavailable_reason)"
                                @click="
                                  pendingSelect = {
                                    taskId: String(selectedCourse!.id),
                                    subjectId: String(selectedSubject!.id),
                                    itemIds: slot.item_ids,
                                    description: `${courseTitle(selectedCourse!)} · ${subjectName(selectedSubject!)} · ${formatSlotTimes(slot)}`,
                                  }
                                "
                              >
                                {{ slot.unavailable_reason || '选课' }}
                              </FcButton>
                              <FcButton
                                v-if="canWaitlistReason(slot.unavailable_reason)"
                                variant="secondary"
                                size="sm"
                                :disabled="standalone"
                                @click="
                                  openWaitlistModal({
                                    taskId: String(selectedCourse!.id),
                                    subjectId: String(selectedSubject!.id),
                                    itemIds: slot.item_ids,
                                    defaultLabel: `${courseTitle(selectedCourse!)} · ${subjectName(selectedSubject!)} · ${formatSlotTimes(slot)}`,
                                  })
                                "
                              >
                                候补
                              </FcButton>
                            </div>
                          </td>
                        </tr>
                      </tbody>
                    </table>
                  </div>
                </div>
              </div>
            </template>
          </article>
        </div>
      </section>
    </section>

    <!-- TAB 2: Waitlist Monitoring (waitlist) -->
    <section v-else class="form-stack">
      <section class="stats-grid" aria-label="候补任务统计">
        <FcStatCard
          label="进行中候补"
          :value="waitlistSummary.active"
          hint="保持桌面端运行即可自动轮询"
          :tone="waitlistSummary.active > 0 ? 'primary' : 'neutral'"
        />
        <FcStatCard
          label="已成功选上"
          :value="waitlistSummary.selected"
          hint="已通过教务系统核验"
          :tone="waitlistSummary.selected > 0 ? 'success' : 'neutral'"
        />
        <FcStatCard
          label="全部候补记录"
          :value="waitlistSummary.total"
          hint="包含已暂停、已结束与已取消"
          tone="neutral"
        />
      </section>

      <FcCard
        title="候补任务监控"
      >
        <template #actions>
          <FcButton
            variant="secondary"
            size="sm"
            :loading="waitlistLoading"
            :disabled="standalone"
            @click="loadWaitlist(false)"
          >
            刷新候补列表
          </FcButton>
        </template>

        <FcEmptyState
          v-if="!waitlistLoading && waitlistJobs.length === 0"
          title="暂无实验课候补任务"
          description="在「实验课选课」的分组或时间段旁点击「加入满员候补」，即可自动监测空位并尝试选课。"
        />

        <div v-else class="waitlist-grid">
          <article v-for="job in waitlistJobs" :key="job.id" class="waitlist-card">
            <div class="waitlist-head">
              <div>
                <h3 class="waitlist-title">{{ job.label || '实验课候补任务' }}</h3>
                <div class="muted mono">
                  task: {{ job.target.task_id }}
                  <template v-if="job.target.group_id"> · group: {{ job.target.group_id }}</template>
                  <template v-if="job.target.subject_id">
                    · subject: {{ job.target.subject_id }}
                  </template>
                </div>
              </div>
              <FcBadge
                :tone="waitlistStatusTone(job.status)"
                dot
                :pulse="Boolean(job.is_active)"
              >
                {{ waitlistStatusText(job) }}
              </FcBadge>
            </div>

            <div class="waitlist-meta fc-tabular">
              <span>轮询间隔：每 {{ job.interval }} 秒</span>
              <span>已检查 {{ job.checks }} 次</span>
              <span>提交尝试 {{ job.attempts }} 次</span>
              <span>下次检查：{{ formatEpoch(job.next_check) }}</span>
            </div>

            <div class="waitlist-msg">
              {{ waitlistDetailMessage(job) }}
            </div>

            <div class="waitlist-head" style="align-items: center">
              <span class="muted">更新于 {{ formatEpoch(job.updated_at) }}</span>
              <FcButton
                v-if="job.is_active || job.status === 'paused'"
                variant="danger"
                size="sm"
                :disabled="standalone"
                @click="deleteWaitlistTarget = job"
              >
                删除候补
              </FcButton>
            </div>
          </article>
        </div>
      </FcCard>
    </section>

    <!-- Confirm Select Modal -->
    <FcModal
      :open="pendingSelect !== null"
      title="确认实验课选课"
      subtitle="提交前会再次核对名额和时间。"
      :width="460"
      @update:open="(open) => { if (!open && !selecting) pendingSelect = null }"
    >
      <p v-if="pendingSelect" style="margin: 0; font-size: 14px; color: var(--text-soft)">
        确定要选课：<strong>{{ pendingSelect.description }}</strong> 吗？
      </p>
      <template #footer>
        <FcButton v-if="remaining" @click="undo">撤销（{{ remaining }} 秒）</FcButton>
        <FcButton v-else variant="ghost" :disabled="selecting" @click="pendingSelect = null">取消</FcButton>
        <FcButton variant="primary" :loading="selecting" @click="confirmSelect">确认选课</FcButton>
      </template>
    </FcModal>

    <!-- Confirm Drop Modal -->
    <FcModal
      :open="pendingDrop !== null"
      title="确认实验退课"
      subtitle="退课成功后原名额可能被其他同学抢占，请谨慎确认。"
      :width="460"
      @update:open="(open) => { if (!open && !dropping) pendingDrop = null }"
    >
      <p v-if="pendingDrop" style="margin: 0; font-size: 14px; color: var(--text-soft)">
        确定要退选：<strong>{{ pendingDrop.description }}</strong> 吗？
      </p>
      <template #footer>
        <FcButton v-if="remaining" @click="undo">撤销（{{ remaining }} 秒）</FcButton>
        <FcButton v-else variant="ghost" :disabled="dropping" @click="pendingDrop = null">取消</FcButton>
        <FcButton variant="danger" :loading="dropping" @click="confirmDrop">确认退课</FcButton>
      </template>
    </FcModal>

    <!-- Add Waitlist Modal -->
    <FcModal
      :open="pendingWaitlist !== null"
      title="加入满员候补"
      subtitle="设置自定义备注与检查间隔（15～3600 秒），出现空位后将自动尝试提交。"
      :width="480"
      @update:open="(open) => { if (!open) pendingWaitlist = null }"
    >
      <form class="form-stack" @submit.prevent="confirmAddWaitlist">
        <div class="field">
          <label class="field-label" for="wl-label">候补任务名称（label）</label>
          <input
            id="wl-label"
            v-model="waitlistLabelInput"
            class="fc-input"
            type="text"
            maxlength="250"
            placeholder="便于识别的课程与时间备注"
            :disabled="addingWaitlist"
            required
          />
        </div>

        <div class="field">
          <label class="field-label" for="wl-interval">检查间隔（秒，范围 15～3600）</label>
          <input
            id="wl-interval"
            v-model.number="waitlistIntervalInput"
            class="fc-input mono"
            type="number"
            min="15"
            max="3600"
            step="1"
            :disabled="addingWaitlist"
            required
          />
          <span class="muted">建议保持 30 秒及以上，避免过于频繁请求教务系统。</span>
        </div>
      </form>
      <template #footer>
        <FcButton variant="ghost" :disabled="addingWaitlist" @click="pendingWaitlist = null">
          取消
        </FcButton>
        <FcButton variant="primary" :loading="addingWaitlist" @click="confirmAddWaitlist">
          加入候补
        </FcButton>
      </template>
    </FcModal>

    <!-- Delete Waitlist Confirm Modal -->
    <FcModal
      :open="deleteWaitlistTarget !== null"
      title="确认删除候补任务"
      subtitle="将取消后续自动检查与尝试；若已有正在发出的请求，后台仍会核验该次结果。"
      :width="460"
      @update:open="(open) => { if (!open) deleteWaitlistTarget = null }"
    >
      <p v-if="deleteWaitlistTarget" style="margin: 0; font-size: 14px; color: var(--text-soft)">
        确定删除候补任务 <strong>{{ deleteWaitlistTarget.label || deleteWaitlistTarget.id }}</strong> 吗？
      </p>
      <template #footer>
        <FcButton
          variant="ghost"
          :disabled="deletingWaitlist"
          @click="deleteWaitlistTarget = null"
        >
          取消
        </FcButton>
        <FcButton variant="danger" :loading="deletingWaitlist" @click="confirmDeleteWaitlist">
          确认删除
        </FcButton>
      </template>
    </FcModal>
  </main>
</template>
