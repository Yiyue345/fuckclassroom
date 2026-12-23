<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import {
  SCOPE_ORDER,
  TYPE_META,
  classifyDownloadFile,
  formatFileSize,
  formatRelativeTime,
  loadVisitHistory,
  rankSearchItems,
  recordSearchVisit,
  splitHighlight,
  stripSearchPrefix,
  type RankedSearchItem,
  type SearchItem,
  type SearchScope,
  type VisitHistory,
} from '../searchRanker'
import { useRuntimeStore } from '../stores/runtime'
import { useTasksStore } from '../stores/tasks'
import { taskResult } from '../taskResult'

interface CourseEntry {
  id: string
  title: string
  teacher?: string | null
  lesson_count?: number | null
}

interface LiveLessonEntry {
  course_id: string
  lesson_id: string
  course_title: string
  lesson_title: string
}

interface DownloadFileEntry {
  name: string
  course_title?: string | null
  lesson_title?: string | null
  size_bytes?: number
  relative_path?: string
}

interface OverviewPayload {
  courses?: CourseEntry[]
  live_lessons?: LiveLessonEntry[]
}

interface DownloadsPayload {
  files?: DownloadFileEntry[]
}

const QUICK_PREFIXES = ['课程:', '课件:', '笔记:'] as const

const props = defineProps<{ items: { label: string; url: string }[] }>()
const emit = defineEmits<{ close: [] }>()

const runtime = useRuntimeStore()
const tasks = useTasksStore()
const router = useRouter()

const dialog = ref<HTMLDialogElement>()
const inputEl = ref<HTMLInputElement>()
const scopeBar = ref<HTMLElement>()
const scopeLine = ref<HTMLElement>()

const query = ref('')
const explicitScope = ref<SearchScope>('all')
const index = ref(0)
const now = ref(Date.now())
const history = ref<VisitHistory>(loadVisitHistory())
const courses = ref<CourseEntry[]>([])
const liveLessons = ref<LiveLessonEntry[]>([])
const downloads = ref<DownloadFileEntry[]>([])
const abort = new AbortController()

function taskStatusText(status: string, progress?: number, message?: string): string {
  if (status === 'running') {
    return typeof progress === 'number' && Number.isFinite(progress)
      ? `进行中 · ${Math.round(progress)}%`
      : '进行中'
  }
  if (status === 'succeeded') return '已完成'
  if (status === 'failed') return '失败'
  if (status === 'cancelled') return '已取消'
  return message || ''
}

const allItems = computed<SearchItem[]>(() => {
  const list: SearchItem[] = []
  const liveByCourse = new Map<string, LiveLessonEntry>()
  for (const live of liveLessons.value) {
    if (live.course_id && !liveByCourse.has(live.course_id)) {
      liveByCourse.set(live.course_id, live)
    }
  }

  const seenCourseIds = new Set<string>()
  for (const course of courses.value) {
    seenCourseIds.add(course.id)
    const live = liveByCourse.get(course.id)
    const lessonInfo = live?.lesson_title
      || (typeof course.lesson_count === 'number' && course.lesson_count > 0 ? `${course.lesson_count} 讲` : '')
    list.push({
      id: `course:${course.id}`,
      type: 'course',
      title: course.title,
      sub: [course.teacher, lessonInfo].filter(Boolean).join(' · '),
      url: live
        ? `/plugin/classroom?course_id=${encodeURIComponent(course.id)}&lesson_id=${encodeURIComponent(live.lesson_id)}`
        : `/plugin/classroom?course_id=${encodeURIComponent(course.id)}`,
      live: Boolean(live),
    })
  }

  for (const live of liveLessons.value) {
    if (!live.course_id || seenCourseIds.has(live.course_id)) continue
    seenCourseIds.add(live.course_id)
    list.push({
      id: `course:${live.course_id}`,
      type: 'course',
      title: live.course_title || live.lesson_title,
      sub: live.lesson_title || '',
      url: `/plugin/classroom?course_id=${encodeURIComponent(live.course_id)}&lesson_id=${encodeURIComponent(live.lesson_id)}`,
      live: true,
    })
  }

  for (const file of downloads.value) {
    const fileType = classifyDownloadFile(file.name)
    if (!fileType) continue
    const context = [
      file.course_title,
      file.lesson_title,
      !file.course_title && !file.lesson_title ? formatFileSize(file.size_bytes) : '',
    ].filter(Boolean).join(' · ')
    list.push({
      id: `file:${file.relative_path || file.name}`,
      type: fileType,
      title: file.name,
      sub: context,
      url: '/plugin/classroom?tab=downloads&q=' + encodeURIComponent((file.lesson_title || file.name).slice(0, 120)),
    })
  }

  for (const task of tasks.tasks) {
    list.push({
      id: `task:${task.id}`,
      type: 'task',
      title: task.title,
      sub: taskStatusText(task.status, task.progress, task.message),
      url: taskResult(task.result_url) || '/tasks',
    })
  }

  const seenCmdUrls = new Set<string>()
  for (const item of props.items) {
    if (seenCmdUrls.has(item.url)) continue
    seenCmdUrls.add(item.url)
    list.push({
      id: `cmd:${item.url}`,
      type: 'cmd',
      title: item.label,
      sub: '',
      url: item.url,
    })
  }

  return list
})

const ranked = computed(() =>
  rankSearchItems(allItems.value, query.value, explicitScope.value, history.value, now.value),
)
const matches = computed(() => ranked.value.items)
const activeScope = computed<SearchScope>(() => ranked.value.scope)
const showRecentHeading = computed(() => !ranked.value.term && activeScope.value === 'all' && matches.value.length > 0)

watch([query, explicitScope], () => {
  index.value = 0
})

watch(
  () => matches.value.length,
  (len) => {
    if (index.value >= len) index.value = Math.max(0, len - 1)
  },
)

function alignScopeLine() {
  const bar = scopeBar.value
  const line = scopeLine.value
  if (!bar || !line) return
  const active = bar.querySelector<HTMLElement>('.cmd-scope.active')
  if (!active) return
  line.style.width = `${active.offsetWidth}px`
  line.style.transform = `translateX(${active.offsetLeft}px)`
}

watch(activeScope, () => {
  void nextTick(alignScopeLine)
})

function selectScope(scope: SearchScope) {
  explicitScope.value = scope
  const stripped = stripSearchPrefix(query.value)
  if (stripped !== query.value) {
    query.value = stripped
  }
  index.value = 0
  inputEl.value?.focus()
}

function stepScope(delta: number) {
  const currentIdx = SCOPE_ORDER.indexOf(activeScope.value)
  const nextIdx = (currentIdx + delta + SCOPE_ORDER.length) % SCOPE_ORDER.length
  selectScope(SCOPE_ORDER[nextIdx])
}

function applyPrefix(prefix: string) {
  const term = stripSearchPrefix(query.value).trim()
  query.value = term ? `${prefix}${term}` : prefix
  explicitScope.value = 'all'
  index.value = 0
  void nextTick(() => {
    const el = inputEl.value
    if (!el) return
    el.focus()
    el.setSelectionRange(el.value.length, el.value.length)
  })
}

function clearQuery() {
  query.value = ''
  explicitScope.value = 'all'
  index.value = 0
  inputEl.value?.focus()
}

function move(delta: number) {
  const size = matches.value.length
  if (!size) return
  index.value = (index.value + delta + size) % size
  void nextTick(() => dialog.value?.querySelector('.cmd-row.sel')?.scrollIntoView({ block: 'nearest' }))
}

function open(i: number) {
  const entry = matches.value[i]
  if (!entry) return
  history.value = recordSearchVisit(entry.item.id)
  emit('close')
  void router.push(entry.item.url)
}

function rowSubtitle(entry: RankedSearchItem): string {
  const parts: string[] = []
  if (entry.item.sub) parts.push(entry.item.sub)
  if (entry.lastVisited) parts.push(formatRelativeTime(entry.lastVisited, now.value))
  return parts.join(' · ')
}

function tagClass(item: SearchItem): string {
  return item.live ? 'live' : item.type
}

function tagLabel(item: SearchItem): string {
  return item.live ? '直播' : TYPE_META[item.type].label
}

onMounted(() => {
  now.value = Date.now()
  history.value = loadVisitHistory()
  void runtime.setOverlayOpen(true)
  dialog.value?.showModal()
  window.addEventListener('resize', alignScopeLine)
  void nextTick(() => {
    inputEl.value?.focus()
    alignScopeLine()
    requestAnimationFrame(alignScopeLine)
  })

  if (props.items.some((item) => item.url === '/plugin/classroom' || item.url.startsWith('/plugin/classroom?'))) {
    void runtime
      .request<DownloadsPayload>('/api/v1/plugins/classroom/downloads', { signal: abort.signal })
      .then((data) => {
        downloads.value = Array.isArray(data.files) ? data.files : []
      })
      .catch(() => {
        downloads.value = []
      })

    void runtime
      .request<OverviewPayload>('/api/v1/plugins/classroom/overview', { signal: abort.signal })
      .then((result) => {
        courses.value = Array.isArray(result.courses) ? result.courses : []
        liveLessons.value = Array.isArray(result.live_lessons) ? result.live_lessons : []
      })
      .catch(() => {
        courses.value = []
        liveLessons.value = []
      })
  }
})

onUnmounted(() => {
  abort.abort()
  window.removeEventListener('resize', alignScopeLine)
  void runtime.setOverlayOpen(false)
})
</script>

<template>
  <dialog
    ref="dialog"
    class="cmd-box"
    aria-label="搜索"
    @cancel="emit('close')"
    @click.self="emit('close')"
    @keydown.down.prevent="move(1)"
    @keydown.up.prevent="move(-1)"
    @keydown.alt.left.prevent="stepScope(-1)"
    @keydown.alt.right.prevent="stepScope(1)"
  >
    <div class="cmd-top">
      <span class="cmd-ico" aria-hidden="true">
        <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6">
          <circle cx="7" cy="7" r="4.6" />
          <path d="M10.6 10.6L13.8 13.8" stroke-linecap="round" />
        </svg>
      </span>
      <input
        ref="inputEl"
        v-model="query"
        autofocus
        class="cmd-in"
        placeholder="搜索课程、课件或笔记（支持 课件:关键词）"
        @keydown.enter.prevent="open(index)"
      />
      <button v-if="query || explicitScope !== 'all'" type="button" class="cmd-clear" @click="clearQuery">清空</button>
      <button type="button" class="kbd cmd-esc" @click="emit('close')">Esc</button>
    </div>

    <div ref="scopeBar" class="cmd-scope-bar" role="tablist" aria-label="搜索范围">
      <button
        v-for="scope in SCOPE_ORDER"
        :key="scope"
        type="button"
        role="tab"
        class="cmd-scope"
        :class="{ active: activeScope === scope }"
        :aria-selected="activeScope === scope"
        @click="selectScope(scope)"
      >
        {{ TYPE_META[scope].label }}
      </button>
      <span ref="scopeLine" class="cmd-scope-line" aria-hidden="true" />
    </div>

    <div class="cmd-list" role="listbox" aria-label="搜索结果">
      <div v-if="showRecentHeading" class="cmd-section-label">最近与常用</div>

      <button
        v-for="(entry, i) in matches"
        :key="entry.item.id"
        type="button"
        role="option"
        class="cmd-row"
        :class="{ sel: i === index }"
        :aria-selected="i === index"
        @click="open(i)"
      >
        <span class="cmd-row-ico" aria-hidden="true">
          <svg v-if="entry.item.type === 'course'" width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5">
            <path d="M2.5 3.5h4.5c.8 0 1 .4 1 1v8c0-.6-.4-1-1-1H2.5v-8zm11 0H9c-.8 0-1 .4-1 1v8c0-.6.4-1 1-1h4.5v-8z" />
          </svg>
          <svg v-else-if="entry.item.type === 'slide'" width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5">
            <rect x="2" y="3" width="12" height="8.5" rx="1.2" />
            <path d="M5.5 14h5M8 11.5V14" />
          </svg>
          <svg v-else-if="entry.item.type === 'note'" width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5">
            <path d="M4 2.5h5.5L12.5 5.5V13.5H4z" />
            <path d="M6 8h4.5M6 10.5h3" />
          </svg>
          <svg v-else-if="entry.item.type === 'video'" width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5">
            <rect x="2" y="3.5" width="9" height="9" rx="1.2" />
            <path d="M11 6.5l3-1.8v6.6L11 9.5" />
          </svg>
          <svg v-else-if="entry.item.type === 'task'" width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5">
            <circle cx="8" cy="8" r="5.5" />
            <path d="M8 5v3.2l2.1 1.4" />
          </svg>
          <svg v-else width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5">
            <path d="M3 4.5h10M3 8h10M3 11.5h6" />
          </svg>
        </span>

        <span class="cmd-row-main">
          <span class="cmd-row-title">
            <template v-for="(seg, segIdx) in splitHighlight(entry.item.title, ranked.term)" :key="segIdx">
              <mark v-if="seg.hit">{{ seg.text }}</mark>
              <template v-else>{{ seg.text }}</template>
            </template>
          </span>
          <span v-if="rowSubtitle(entry)" class="cmd-row-sub">{{ rowSubtitle(entry) }}</span>
        </span>

        <span class="cmd-tag" :class="tagClass(entry.item)">{{ tagLabel(entry.item) }}</span>
      </button>

      <div v-if="!matches.length" class="cmd-empty">没有找到匹配内容</div>
    </div>

    <div class="cmd-foot">
      <div class="cmd-hint-btns">
        <button
          v-for="prefix in QUICK_PREFIXES"
          :key="prefix"
          type="button"
          class="cmd-prefix-hint"
          @click="applyPrefix(prefix)"
        >
          {{ prefix }}
        </button>
      </div>
      <span class="cmd-foot-keys">↑↓ 选择 · Enter 打开</span>
    </div>
  </dialog>
</template>
