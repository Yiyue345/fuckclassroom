<script setup lang="ts">
import type { PluginUiClient } from '@fuckclassroom/plugin-ui-sdk'
import {
  FcBadge,
  FcBanner,
  FcButton,
  FcEmptyState,
  FcModal,
} from '@fuckclassroom/ui-kit'
import type Hls from 'hls.js'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import {
  extractErrorMessage,
  fetchLiveLesson,
  fetchProtectedBlobUrl,
} from '../services/classroomApi'
import type {
  LiveLessonResponse,
  LivePptSlideItem,
  LiveQualityOption,
} from '../types/classroom'
import { formatOffsetClock } from '../utils/format'

const CLASSROOM_API_PREFIX = '/api/v1/plugins/classroom/'
const PPT_POLL_INTERVAL_MS = 8000

const props = defineProps<{
  client: PluginUiClient
  courseId: string
  lessonId: string
  lessonTitle: string
  scanEnabled: boolean
}>()

const videoRef = ref<HTMLVideoElement | null>(null)
const liveInfo = ref<LiveLessonResponse | null>(null)
const slides = ref<LivePptSlideItem[]>([])
const lastSlideId = ref(0)
const activeSlideId = ref<number | null>(null)
const followLatestSlide = ref(true)
const autoPollPpt = ref(true)

const selectedQualityId = ref('')
const loading = ref(false)
const pollingPpt = ref(false)
const loadError = ref<string | null>(null)
const streamStatus = ref<'idle' | 'connecting' | 'playing' | 'error'>('idle')
const streamError = ref<string | null>(null)
const zoomOpen = ref(false)

// Protected Blob URLs keyed by slide id (revoked on lesson switch / unmount)
const thumbBlobUrls = ref<Record<number, string>>({})
const fullBlobUrls = ref<Record<number, string>>({})
const slideLoadingMap = ref<Record<number, boolean>>({})

let hlsInstance: Hls | null = null
let pollTimer: number | undefined
let activeAbort: AbortController | null = null
let streamSeq = 0

const qualities = computed<LiveQualityOption[]>(() => liveInfo.value?.qualities ?? [])

const activeQuality = computed<LiveQualityOption | null>(() => {
  if (qualities.value.length === 0) return null
  return (
    qualities.value.find((q) => q.id === selectedQualityId.value)
    ?? qualities.value[0]
    ?? null
  )
})

const activeSlide = computed<LivePptSlideItem | null>(() => {
  if (slides.value.length === 0) return null
  if (activeSlideId.value !== null) {
    const found = slides.value.find((s) => s.id === activeSlideId.value)
    if (found) return found
  }
  return slides.value[slides.value.length - 1] ?? null
})

const activeSlideIndex = computed(() => {
  if (!activeSlide.value) return -1
  return slides.value.findIndex((s) => s.id === activeSlide.value!.id)
})

const activeSlideSrc = computed(() => {
  const slide = activeSlide.value
  if (!slide) return ''
  return fullBlobUrls.value[slide.id] || thumbBlobUrls.value[slide.id] || ''
})

function clearPollTimer(): void {
  if (pollTimer !== undefined) {
    window.clearTimeout(pollTimer)
    pollTimer = undefined
  }
}

function destroyHls(): void {
  if (hlsInstance) {
    hlsInstance.destroy()
    hlsInstance = null
  }
  if (videoRef.value) {
    videoRef.value.pause()
    videoRef.value.removeAttribute('src')
    videoRef.value.load()
  }
}

function revokeAllSlideBlobs(): void {
  for (const url of Object.values(thumbBlobUrls.value)) {
    URL.revokeObjectURL(url)
  }
  for (const url of Object.values(fullBlobUrls.value)) {
    URL.revokeObjectURL(url)
  }
  thumbBlobUrls.value = {}
  fullBlobUrls.value = {}
  slideLoadingMap.value = {}
}

async function attachStream(playlistUrl: string): Promise<void> {
  const seq = ++streamSeq
  destroyHls()
  streamError.value = null

  if (!playlistUrl) {
    streamStatus.value = 'idle'
    return
  }

  const videoEl = videoRef.value
  if (!videoEl) return

  const absolutePlaylist = new URL(playlistUrl, window.location.origin).href
  streamStatus.value = 'connecting'

  const { default: HlsCtor } = await import('hls.js')
  if (seq !== streamSeq || !videoRef.value) return

  if (HlsCtor.isSupported()) {
    const hls = new HlsCtor({
      lowLatencyMode: false,
      enableWorker: true,
      backBufferLength: 60,
      xhrSetup: (xhr: XMLHttpRequest, url: string) => {
        try {
          const resolved = new URL(url, window.location.origin)
          if (
            resolved.origin === window.location.origin
            && resolved.pathname.startsWith(CLASSROOM_API_PREFIX)
          ) {
            const token = props.client.getScopedToken()
            if (token) {
              xhr.setRequestHeader('Authorization', `Bearer ${token}`)
            }
          }
        } catch {
          // Ignore malformed URLs; browser fetch/XHR will reject naturally.
        }
      },
    })
    hlsInstance = hls

    hls.on(HlsCtor.Events.MANIFEST_PARSED, () => {
      streamStatus.value = 'playing'
      streamError.value = null
      videoEl.play().catch(() => {
        // Autoplay may be blocked before user gesture; controls remain ready.
      })
    })

    hls.on(HlsCtor.Events.ERROR, (_event, data) => {
      if (!data.fatal) return
      if (data.type === HlsCtor.ErrorTypes.NETWORK_ERROR) {
        streamError.value = '直播拉流遇到网络波动，正在尝试重新连接…'
        hls.startLoad()
      } else if (data.type === HlsCtor.ErrorTypes.MEDIA_ERROR) {
        streamError.value = '播放器正在尝试恢复媒体解码…'
        hls.recoverMediaError()
      } else {
        streamStatus.value = 'error'
        streamError.value = `直播播放中断（${data.details || '未知错误'}），请切换清晰度或点击重连。`
        destroyHls()
      }
    })

    hls.loadSource(absolutePlaylist)
    hls.attachMedia(videoEl)
  } else {
    streamStatus.value = 'error'
    streamError.value = '当前 WebView 环境不支持 MSE/HLS 播放。'
  }
}

async function ensureSlideThumb(slide: LivePptSlideItem, signal?: AbortSignal): Promise<void> {
  if (thumbBlobUrls.value[slide.id] || fullBlobUrls.value[slide.id]) return
  const targetUrl = slide.thumbnail_url || slide.image_url
  if (!targetUrl) return
  try {
    const blobUrl = await fetchProtectedBlobUrl(props.client, targetUrl, signal)
    if (signal?.aborted) {
      URL.revokeObjectURL(blobUrl)
      return
    }
    thumbBlobUrls.value = { ...thumbBlobUrls.value, [slide.id]: blobUrl }
  } catch {
    // Individual thumbnail failure should not disrupt stream or other slides.
  }
}

async function ensureSlideFull(slide: LivePptSlideItem, signal?: AbortSignal): Promise<void> {
  if (fullBlobUrls.value[slide.id] || !slide.image_url) return
  slideLoadingMap.value = { ...slideLoadingMap.value, [slide.id]: true }
  try {
    const blobUrl = await fetchProtectedBlobUrl(props.client, slide.image_url, signal)
    if (signal?.aborted) {
      URL.revokeObjectURL(blobUrl)
      return
    }
    fullBlobUrls.value = { ...fullBlobUrls.value, [slide.id]: blobUrl }
  } catch {
    // Fallback to thumbnail if available.
  } finally {
    const next = { ...slideLoadingMap.value }
    delete next[slide.id]
    slideLoadingMap.value = next
  }
}

const scanMessage = ref('')
const scanned = new Set<number>()
let scanQueue = Promise.resolve()
function scanSlide(id: number, signal?: AbortSignal) {
  if (!props.scanEnabled || scanned.has(id)) return
  scanned.add(id)
  const request = {course_id: props.courseId, lesson_id: props.lessonId, slide_id: id}
  scanQueue = scanQueue.then(async () => {
    if (signal?.aborted) return
    try {
      const data = await props.client.rpc<{matches: {sign?: {message: string}}[]}>('classroom.scan_slide', request)
      if (!signal?.aborted && data.matches.length) {
        scanMessage.value = data.matches.map(match => match.sign?.message || '检测到二维码，请查看课件').join(' · ')
      }
    } catch (error) {
      if (!signal?.aborted) scanMessage.value = extractErrorMessage(error, '二维码识别失败')
    }
  })
}

function mergeSlides(incoming: LivePptSlideItem[], nextLastId: number): void {
  if (incoming.length > 0) {
    const existingIds = new Set(slides.value.map((s) => s.id))
    const appended = incoming.filter((s) => !existingIds.has(s.id))
    if (appended.length > 0) {
      slides.value = [...slides.value, ...appended].sort((a, b) => a.id - b.id)
      const latest = slides.value[slides.value.length - 1]
      if (latest && (followLatestSlide.value || activeSlideId.value === null)) {
        activeSlideId.value = latest.id
      }
      const signal = activeAbort?.signal
      for (const slide of (existingIds.size ? appended : appended.slice(-1))) scanSlide(slide.id, signal)
      for (const slide of appended.slice(-12)) {
        void ensureSlideThumb(slide, signal)
      }
    }
  }
  if (nextLastId > lastSlideId.value) {
    lastSlideId.value = nextLastId
  }
}

function schedulePptPoll(): void {
  clearPollTimer()
  if (!autoPollPpt.value || !liveInfo.value?.is_live) return
  pollTimer = window.setTimeout(async () => {
    await refreshSlidesIncremental()
    schedulePptPoll()
  }, PPT_POLL_INTERVAL_MS)
}

async function refreshSlidesIncremental(): Promise<void> {
  if (pollingPpt.value) return
  pollingPpt.value = true
  try {
    const payload = await fetchLiveLesson(
      props.client,
      props.courseId,
      props.lessonId,
      lastSlideId.value,
    )
    liveInfo.value = payload
    mergeSlides(payload.slides, payload.last_id)
  } catch {
    // Transient polling failure; keep current stream and slides alive.
  } finally {
    pollingPpt.value = false
  }
}

async function loadLiveWorkspace(preserveQuality = true): Promise<void> {
  clearPollTimer()
  activeAbort?.abort()
  activeAbort = new AbortController()
  const signal = activeAbort.signal

  loading.value = true
  loadError.value = null

  try {
    const payload = await fetchLiveLesson(props.client, props.courseId, props.lessonId, 0)
    if (signal.aborted) return
    liveInfo.value = payload

    const available = payload.qualities
    if (
      !preserveQuality
      || !available.some((q) => q.id === selectedQualityId.value)
    ) {
      selectedQualityId.value = available[0]?.id ?? ''
    }

    mergeSlides(payload.slides, payload.last_id)

    const playlist = activeQuality.value?.playlist_url || payload.playlist_url
    if (playlist) {
      void attachStream(playlist)
    } else {
      destroyHls()
      streamStatus.value = 'idle'
    }

    schedulePptPoll()
  } catch (error) {
    if (signal.aborted) return
    loadError.value = extractErrorMessage(error, '无法加载直播信息')
    destroyHls()
    streamStatus.value = 'error'
  } finally {
    if (!signal.aborted) {
      loading.value = false
    }
  }
}

function selectQuality(quality: LiveQualityOption): void {
  if (selectedQualityId.value === quality.id && streamStatus.value === 'playing') return
  selectedQualityId.value = quality.id
  void attachStream(quality.playlist_url)
}

function selectSlide(slide: LivePptSlideItem): void {
  activeSlideId.value = slide.id
  const latest = slides.value[slides.value.length - 1]
  followLatestSlide.value = Boolean(latest && latest.id === slide.id)
  void ensureSlideFull(slide, activeAbort?.signal)
}

function stepSlide(delta: -1 | 1): void {
  const idx = activeSlideIndex.value
  if (idx < 0) return
  const target = slides.value[idx + delta]
  if (target) selectSlide(target)
}

function toggleAutoPoll(): void {
  autoPollPpt.value = !autoPollPpt.value
  if (autoPollPpt.value) {
    schedulePptPoll()
  } else {
    clearPollTimer()
  }
}

watch(
  activeSlide,
  (slide) => {
    if (slide) {
      void ensureSlideFull(slide, activeAbort?.signal)
      void ensureSlideThumb(slide, activeAbort?.signal)
    }
  },
  { immediate: true },
)

watch(
  () => `${props.courseId}:${props.lessonId}`,
  () => {
    clearPollTimer()
    destroyHls()
    revokeAllSlideBlobs()
    liveInfo.value = null
    scanned.clear()
    scanMessage.value = ''
    slides.value = []
    lastSlideId.value = 0
    activeSlideId.value = null
    followLatestSlide.value = true
    selectedQualityId.value = ''
    void loadLiveWorkspace(false)
  },
  { immediate: true },
)

onBeforeUnmount(() => {
  streamSeq += 1
  clearPollTimer()
  activeAbort?.abort()
  destroyHls()
  revokeAllSlideBlobs()
})
</script>

<template>
  <div class="cr-live-workspace">
    <FcBanner v-if="scanMessage" tone="info" :title="scanMessage" />
    <div class="cr-live-bar">
      <div class="cr-live-bar__left">
        <FcBadge
          :tone="liveInfo?.is_live ? 'success' : 'neutral'"
          :dot="Boolean(liveInfo?.is_live)"
          :pulse="Boolean(liveInfo?.is_live)"
          size="sm"
        >
          {{ liveInfo?.is_live ? 'HLS 直播中' : '直播状态检查中' }}
        </FcBadge>
        <FcBadge v-if="liveInfo?.ppt_running" tone="primary" size="sm">
          实时课件已开启
        </FcBadge>
        <span v-if="liveInfo?.room_name" class="cr-live-bar__meta">
          教室：{{ liveInfo.room_name }}
        </span>
      </div>

      <div class="cr-live-bar__right">
        <div v-if="qualities.length > 0" class="cr-quality-group" role="group" aria-label="直播清晰度切换">
          <button
            v-for="q in qualities"
            :key="q.id"
            type="button"
            class="cr-quality-btn"
            :class="{ 'cr-quality-btn--active': activeQuality?.id === q.id }"
            @click="selectQuality(q)"
          >
            {{ q.label }}
          </button>
        </div>

        <FcButton
          variant="secondary"
          size="sm"
          :loading="loading"
          @click="loadLiveWorkspace(true)"
        >
          重连直播
        </FcButton>
      </div>
    </div>

    <FcBanner v-if="loadError" tone="danger" title="直播加载失败">
      {{ loadError }}
      <template #action>
        <FcButton variant="secondary" size="sm" @click="loadLiveWorkspace(false)">重试</FcButton>
      </template>
    </FcBanner>

    <FcBanner v-else-if="streamError" tone="warning" title="流媒体提示">
      {{ streamError }}
    </FcBanner>

    <!-- Video + Live PPT Split Stage -->
    <div class="cr-live-stage">
      <!-- HLS Video Pane -->
      <div class="cr-video-pane">
        <div class="cr-video-frame">
          <video
            ref="videoRef"
            class="cr-video-el"
            controls
            playsinline
          />
          <div v-if="loading && streamStatus !== 'playing'" class="cr-video-overlay">
            <span class="fc-spinner" />
            <span>正在建立 HLS 直播连接…</span>
          </div>
          <div v-else-if="!activeQuality && !loading && !loadError" class="cr-video-overlay">
            <span>当前课次暂无可用的直播流地址</span>
          </div>
        </div>
        <div class="cr-video-caption">
          <span>{{ liveInfo?.lesson_title || lessonTitle }}</span>
          <span class="cr-muted-hint">
            {{ activeQuality ? `当前清晰度：${activeQuality.label}` : '等待流媒体元数据' }}
          </span>
        </div>
      </div>

      <!-- Synchronized Live PPT Pane -->
      <div class="cr-ppt-pane">
        <div class="cr-ppt-pane__head">
          <div class="cr-ppt-pane__title-row">
            <h4 class="cr-ppt-pane__title">同步课堂课件</h4>
            <span class="cr-muted-count fc-tabular">{{ slides.length }} 页</span>
          </div>
          <div class="cr-ppt-pane__actions">
            <button
              type="button"
              class="cr-chip-btn"
              :class="{ 'cr-chip-btn--active': followLatestSlide }"
              @click="followLatestSlide = !followLatestSlide"
            >
              跟随最新
            </button>
            <button
              type="button"
              class="cr-chip-btn"
              :class="{ 'cr-chip-btn--active': autoPollPpt }"
              @click="toggleAutoPoll"
            >
              {{ autoPollPpt ? '自动同步' : '已暂停同步' }}
            </button>
            <FcButton
              variant="ghost"
              size="sm"
              :loading="pollingPpt"
              @click="refreshSlidesIncremental"
            >
              刷新课件
            </FcButton>
          </div>
        </div>

        <div class="cr-ppt-viewer">
          <template v-if="activeSlide">
            <button
              type="button"
              class="cr-ppt-canvas-btn"
              title="点击放大查看高清课件"
              @click="zoomOpen = true"
            >
              <img
                v-if="activeSlideSrc"
                :src="activeSlideSrc"
                :alt="`课堂课件第 ${activeSlideIndex + 1} 页`"
                class="cr-ppt-img"
              />
              <div v-else class="cr-ppt-placeholder">
                <span class="fc-spinner" />
                <span>加载课件图片…</span>
              </div>
              <span class="cr-ppt-zoom-hint">点击放大</span>
            </button>

            <div class="cr-ppt-nav">
              <FcButton
                variant="secondary"
                size="sm"
                :disabled="activeSlideIndex <= 0"
                @click="stepSlide(-1)"
              >
                上一页
              </FcButton>
              <span class="cr-ppt-counter fc-tabular">
                第 {{ activeSlideIndex + 1 }} / {{ slides.length }} 页
                <template v-if="activeSlide.offset_seconds > 0">
                  · {{ formatOffsetClock(activeSlide.offset_seconds) }}
                </template>
              </span>
              <FcButton
                variant="secondary"
                size="sm"
                :disabled="activeSlideIndex >= slides.length - 1"
                @click="stepSlide(1)"
              >
                下一页
              </FcButton>
            </div>
          </template>

          <FcEmptyState
            v-else
            title="暂无同步课件页"
            :description="
              liveInfo?.ppt_running
                ? '教师切换翻页后将自动推送至此处。'
                : '本场直播暂未产生实时课件截帧，可点击「刷新课件」手动检查。'
            "
            compact
          />
        </div>

        <!-- Thumbnail Filmstrip -->
        <div v-if="slides.length > 0" class="cr-ppt-strip" aria-label="课件缩略图胶片条">
          <button
            v-for="(slide, idx) in slides"
            :key="slide.id"
            type="button"
            class="cr-ppt-thumb"
            :class="{ 'cr-ppt-thumb--active': activeSlide?.id === slide.id }"
            @click="selectSlide(slide)"
          >
            <img
              v-if="thumbBlobUrls[slide.id] || fullBlobUrls[slide.id]"
              :src="thumbBlobUrls[slide.id] || fullBlobUrls[slide.id]"
              :alt="`第 ${idx + 1} 页缩略图`"
              class="cr-ppt-thumb__img"
            />
            <span v-else class="cr-ppt-thumb__fallback fc-tabular">P{{ idx + 1 }}</span>
            <span class="cr-ppt-thumb__index fc-tabular">{{ idx + 1 }}</span>
          </button>
        </div>
      </div>
    </div>

    <!-- Zoom Lightbox Modal -->
    <FcModal
      v-model:open="zoomOpen"
      :title="`实时课件 · 第 ${activeSlideIndex + 1} / ${slides.length} 页`"
      :subtitle="activeSlide?.created_at || undefined"
      width="920px"
    >
      <div class="cr-ppt-zoom-stage">
        <img
          v-if="activeSlideSrc"
          :src="activeSlideSrc"
          :alt="`课堂课件放大预览第 ${activeSlideIndex + 1} 页`"
          class="cr-ppt-zoom-img"
        />
      </div>
      <template #footer>
        <FcButton
          variant="secondary"
          size="sm"
          :disabled="activeSlideIndex <= 0"
          @click="stepSlide(-1)"
        >
          上一页
        </FcButton>
        <FcButton
          variant="secondary"
          size="sm"
          :disabled="activeSlideIndex >= slides.length - 1"
          @click="stepSlide(1)"
        >
          下一页
        </FcButton>
        <FcButton variant="primary" size="sm" @click="zoomOpen = false">关闭</FcButton>
      </template>
    </FcModal>
  </div>
</template>
