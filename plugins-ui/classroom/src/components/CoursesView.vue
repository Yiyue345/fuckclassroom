<script setup lang="ts">
import {
  FcBadge,
  FcBanner,
  FcButton,
  FcCard,
  FcEmptyState,
  FcProgressBar,
  FcSearchInput,
  FcStatCard,
} from '@fuckclassroom/ui-kit'
import { computed, ref } from 'vue'
import type {
  CourseItem,
  FileSummary,
  LiveLessonItem,
  SessionStatus,
  TaskSummary,
  TermItem,
} from '../types/classroom'
import {
  formatDateTime,
  formatFileSize,
  formatTermName,
  formatTimeRange,
  taskStatusLabel,
  taskStatusTone,
} from '../utils/format'

const props = defineProps<{
  session: SessionStatus | null
  courses: CourseItem[]
  liveLessons: LiveLessonItem[]
  recentTasks: TaskSummary[]
  runningTaskCount: number
  completedTaskCount: number
  fileSummary: FileSummary
  selectedTerm: TermItem | null
  courseError: string | null
  liveError: string | null
  fromCache?: boolean
  loading: boolean
  connected: boolean
  authBusy: 'login' | 'verify' | 'logout' | null
}>()

const emit = defineEmits<{
  (e: 'open-course', courseId: string): void
  (e: 'enter-live', item: LiveLessonItem): void
  (e: 'open-downloads'): void
  (e: 'auth-login'): void
  (e: 'refresh'): void
}>()

const searchQuery = ref('')
const liveOnly = ref(false)

const isLoggingIn = computed(
  () => Boolean(props.session?.is_logging_in) || props.authBusy === 'login' || props.authBusy === 'verify',
)

const selectedTermLabel = computed(() => formatTermName(props.selectedTerm))

const liveCourseMap = computed(() => {
  const map = new Map<string, LiveLessonItem[]>()
  for (const live of props.liveLessons) {
    const list = map.get(live.course_id) ?? []
    list.push(live)
    map.set(live.course_id, list)
  }
  return map
})

const filteredCourses = computed(() => {
  const q = searchQuery.value.trim().toLowerCase()
  return props.courses.filter((course) => {
    if (liveOnly.value && !liveCourseMap.value.has(course.id)) {
      return false
    }
    if (!q) return true
    return (
      course.title.toLowerCase().includes(q)
      || course.teacher.toLowerCase().includes(q)
      || course.type.toLowerCase().includes(q)
      || course.model.toLowerCase().includes(q)
    )
  })
})

function courseLiveItems(courseId: string): LiveLessonItem[] {
  return liveCourseMap.value.get(courseId) ?? []
}
</script>

<template>
  <div class="cr-stack">
    <!-- Offline Cache Banner -->
    <FcBanner
      v-if="connected && !session?.is_logged_in && (fromCache || courses.length > 0)"
      tone="info"
      :title="isLoggingIn ? '正在登录，当前显示本地缓存' : '当前显示本地缓存'"
    >
      <template v-if="!isLoggingIn" #action>
        <FcButton
          variant="primary"
          size="sm"
          :loading="authBusy === 'login'"
          @click="emit('auth-login')"
        >
          立即登录
        </FcButton>
      </template>
    </FcBanner>

    <!-- Error Notices -->
    <FcBanner v-if="courseError" tone="warning" title="课程列表同步异常">
      {{ courseError }}
    </FcBanner>
    <FcBanner v-if="liveError" tone="warning" title="直播状态检查受限">
      {{ liveError }}
    </FcBanner>

    <!-- 2-Column Top Grid: Live Spotlight + Semester KPI Overview -->
    <div class="cr-overview-top" :class="{ 'cr-overview-top--split': liveLessons.length > 0 }">
      <section v-if="liveLessons.length > 0" class="cr-live-strip" aria-label="正在直播的课次">
        <div class="cr-live-strip__head">
          <div class="cr-live-strip__title-group">
            <h2 class="cr-section-title">正在直播</h2>
            <FcBadge tone="success" dot pulse size="sm">{{ liveLessons.length }} 场</FcBadge>
          </div>
        </div>

        <div class="cr-live-grid">
          <article
            v-for="item in liveLessons"
            :key="`${item.course_id}:${item.lesson_id}`"
            class="cr-live-card"
          >
            <div class="cr-live-card__body">
              <div class="cr-live-card__meta">
                <span class="cr-live-card__course">{{ item.course_title }}</span>
                <span v-if="item.room_name" class="cr-live-card__room">{{ item.room_name }}</span>
              </div>
              <h3 class="cr-live-card__lesson">{{ item.lesson_title }}</h3>
              <div class="cr-live-card__foot">
                <span v-if="item.lecturer">主讲：{{ item.lecturer }}</span>
                <span class="fc-tabular">{{ formatTimeRange(item.start_at, item.end_at) }}</span>
              </div>
            </div>
            <div class="cr-live-card__action">
              <FcButton variant="primary" size="sm" @click="emit('enter-live', item)">
                进入直播
              </FcButton>
            </div>
          </article>
        </div>
      </section>

      <section class="cr-stats-group" aria-label="学期概览指标">
        <div class="cr-stats-group__head">
          <h2 class="cr-section-title">学期概览</h2>
          <span v-if="selectedTermLabel" class="cr-term-label">{{ selectedTermLabel }}</span>
        </div>
        <div class="cr-stats-grid" :class="{ 'cr-stats-grid--compact': liveLessons.length > 0 }">
          <FcStatCard
            label="当前学期课程"
            :value="courses.length"
            :hint="selectedTermLabel || '全部已同步课程'"
            tone="primary"
          />
          <FcStatCard
            label="正在直播"
            :value="liveLessons.length"
            :hint="liveLessons.length > 0 ? '点击左侧卡片进入直播' : '当前无直播课次'"
            :tone="liveLessons.length > 0 ? 'success' : 'neutral'"
          >
            <template v-if="liveLessons.length > 0" #badge>
              <FcBadge tone="success" dot pulse size="sm">直播中</FcBadge>
            </template>
          </FcStatCard>
          <FcStatCard
            label="已下载文件"
            :value="fileSummary.count"
            :hint="`占用 ${formatFileSize(fileSummary.size_bytes)}`"
            tone="neutral"
            clickable
            @click="emit('open-downloads')"
          />
          <FcStatCard
            label="后台任务"
            :value="runningTaskCount"
            :hint="`已完成 ${completedTaskCount} 项`"
            :tone="runningTaskCount > 0 ? 'warning' : 'neutral'"
          />
        </div>
      </section>
    </div>

    <!-- Main Courses Section -->
    <FcCard>
      <template #header>
        <div class="cr-card-head-inline">
          <h2 class="cr-section-title">课程目录</h2>
          <span v-if="selectedTermLabel" class="cr-term-label">{{ selectedTermLabel }}</span>
          <span class="cr-muted-count fc-tabular">
            显示 {{ filteredCourses.length }} / {{ courses.length }} 门
          </span>
        </div>
      </template>

      <template #actions>
        <div class="cr-toolbar">
          <FcSearchInput
            v-model="searchQuery"
            placeholder="搜索课程名、授课教师或类型…"
            :debounce="150"
            class="cr-toolbar__search"
          />
          <button
            type="button"
            class="cr-filter-toggle"
            :class="{ 'cr-filter-toggle--active': liveOnly }"
            :aria-pressed="liveOnly"
            :disabled="liveLessons.length === 0 && !liveOnly"
            @click="liveOnly = !liveOnly"
          >
            <span class="cr-filter-toggle__dot" aria-hidden="true" />
            仅看直播中
          </button>
        </div>
      </template>

      <!-- Restoring / Logging-in State -->
      <div
        v-if="connected && isLoggingIn && !session?.is_logged_in && courses.length === 0"
        class="cr-auth-loading"
        role="status"
        aria-live="polite"
      >
        <span class="fc-spinner" aria-hidden="true" />
        <span class="cr-auth-loading__text">正在恢复登录状态…</span>
      </div>

      <!-- Unauthenticated Empty State -->
      <FcEmptyState
        v-else-if="connected && session && !session.is_logged_in && courses.length === 0 && !fromCache"
        title="尚未登录课程录播账号"
      >
        <template #action>
          <FcButton
            variant="primary"
            :loading="authBusy === 'login'"
            @click="emit('auth-login')"
          >
            立即登录
          </FcButton>
        </template>
      </FcEmptyState>

      <!-- Loading Skeleton State -->
      <div v-else-if="loading && courses.length === 0" class="cr-course-grid">
        <div v-for="n in 6" :key="n" class="cr-skeleton-card" aria-hidden="true" />
      </div>

      <!-- Empty Search or Empty Term -->
      <FcEmptyState
        v-else-if="filteredCourses.length === 0"
        :title="courses.length === 0 ? '当前学期暂无课程' : '没有匹配的课程'"
        compact
      >
        <template #action>
          <FcButton v-if="searchQuery || liveOnly" variant="secondary" size="sm" @click="searchQuery = ''; liveOnly = false">
            重置筛选
          </FcButton>
          <FcButton v-else-if="session?.is_logged_in" variant="secondary" size="sm" @click="emit('refresh')">
            重新拉取
          </FcButton>
          <FcButton v-else variant="primary" size="sm" @click="emit('auth-login')">
            立即登录
          </FcButton>
        </template>
      </FcEmptyState>

      <!-- Responsive Course Cards -->
      <div v-else class="cr-course-grid">
        <article
          v-for="course in filteredCourses"
          :key="course.id"
          class="cr-course-card"
          tabindex="0"
          role="button"
          @click="emit('open-course', course.id)"
          @keydown.enter.prevent="emit('open-course', course.id)"
          @keydown.space.prevent="emit('open-course', course.id)"
        >
          <div class="cr-course-card__top">
            <div class="cr-course-card__badges">
              <FcBadge
                v-if="courseLiveItems(course.id).length > 0"
                tone="success"
                dot
                pulse
                size="sm"
              >
                直播中
              </FcBadge>
              <FcBadge v-if="course.type" tone="neutral" size="sm">
                {{ course.type }}
              </FcBadge>
              <FcBadge v-if="course.model" tone="primary" size="sm">
                {{ course.model }}
              </FcBadge>
            </div>
            <span v-if="course.lesson_count !== null" class="cr-course-card__count fc-tabular">
              {{ course.lesson_count }} 课次
            </span>
          </div>

          <h3 class="cr-course-card__title" :title="course.title">
            {{ course.title }}
          </h3>

          <div class="cr-course-card__meta">
            <span class="cr-meta-item">
              <svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5">
                <circle cx="8" cy="5.2" r="2.7" />
                <path d="M3 13.5c.8-2.4 2.7-3.7 5-3.7s4.2 1.3 5 3.7" stroke-linecap="round" />
              </svg>
              {{ course.teacher || '未标注教师' }}
            </span>
            <span v-if="course.start_at || course.end_at" class="cr-meta-item fc-tabular">
              <svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5">
                <rect x="2.2" y="3" width="11.6" height="10.6" rx="1.8" />
                <path d="M2.2 6.2h11.6M5.4 1.8v2.4M10.6 1.8v2.4" stroke-linecap="round" />
              </svg>
              {{ (course.start_at || '').slice(0, 10) || '—' }}
              <template v-if="course.end_at"> ~ {{ course.end_at.slice(0, 10) }}</template>
            </span>
          </div>

          <div class="cr-course-card__footer">
            <span class="cr-course-card__cta">查看课次与资源</span>
            <div class="cr-course-card__quick">
              <FcButton
                v-if="courseLiveItems(course.id).length > 0"
                variant="primary"
                size="sm"
                @click.stop="emit('enter-live', courseLiveItems(course.id)[0]!)"
              >
                进入直播
              </FcButton>
              <span v-else class="cr-course-card__arrow" aria-hidden="true">→</span>
            </div>
          </div>
        </article>
      </div>
    </FcCard>

    <!-- Recent Background Tasks Strip -->
    <FcCard
      v-if="recentTasks.length > 0"
      title="近期后台任务"
    >
      <div class="cr-task-list">
        <div v-for="task in recentTasks" :key="task.id" class="cr-task-item">
          <div class="cr-task-item__head">
            <div class="cr-task-item__title-wrap">
              <FcBadge :tone="taskStatusTone(task.status)" size="sm" :dot="task.status === 'running'" :pulse="task.status === 'running'">
                {{ taskStatusLabel(task.status) }}
              </FcBadge>
              <span class="cr-task-item__title">{{ task.title }}</span>
            </div>
            <span class="cr-task-item__time fc-tabular">{{ formatDateTime(task.updated_at) }}</span>
          </div>
          <FcProgressBar
            v-if="task.status === 'running' || task.status === 'queued'"
            :value="task.progress"
            :indeterminate="task.status === 'queued'"
            :tone="task.status === 'running' ? 'primary' : 'warning'"
            size="sm"
            show-percent
          />
        </div>
      </div>
    </FcCard>
  </div>
</template>
