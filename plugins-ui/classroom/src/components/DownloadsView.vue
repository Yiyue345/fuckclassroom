<script setup lang="ts">
import type { PluginUiClient, SignedMedia } from '@fuckclassroom/plugin-ui-sdk'
import {
  FcBadge,
  FcBanner,
  FcButton,
  FcCard,
  FcDataTable,
  FcModal,
  FcSearchInput,
  FcStatCard,
  type FcSortDirection,
  type FcTableColumn,
  type FcTableSortChange,
} from '@fuckclassroom/ui-kit'
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import {
  deleteDownloadedFile,
  extractErrorMessage,
  signDownloadMedia,
} from '../services/classroomApi'
import type { DownloadedFileItem, FileCategory } from '../types/classroom'
import {
  fileCategoryLabel,
  fileCategoryTone,
  formatDateTime,
  formatFileSize,
  inferFileCategory,
  isPreviewableFile,
} from '../utils/format'

type TableRow = Record<string, unknown> & DownloadedFileItem & { category: FileCategory }

const props = defineProps<{
  client: PluginUiClient | null
  files: DownloadedFileItem[]
  aiSummaryEnabled?: boolean
  loading: boolean
  error: string | null
}>()

const emit = defineEmits<{
  (e: 'refresh'): void
  (e: 'notify', payload: { tone: 'info' | 'success' | 'warning' | 'danger'; title: string; detail?: string }): void
}>()

const searchQuery = ref(new URLSearchParams(location.search).get('q')?.slice(0, 120) ?? '')
const categoryFilter = ref<'all' | FileCategory>('all')
const sortKey = ref<string>('modified_at')
const sortDir = ref<FcSortDirection>('desc')

// Preview modal state
const previewOpen = ref(false)
const previewFile = ref<DownloadedFileItem | null>(null)
const previewMedia = ref<SignedMedia | null>(null)
const previewLoading = ref(false)
const previewError = ref<string | null>(null)

// Export loading state
const exportingPath = ref<string | null>(null)

// Delete confirmation modal state
const deleteOpen = ref(false)
const deleteTarget = ref<DownloadedFileItem | null>(null)
const deleting = ref(false)

const selected = ref<string[]>([])

// Fluent 2 right-click context menu state
const contextMenu = ref<{
  open: boolean
  x: number
  y: number
  file: DownloadedFileItem | null
}>({
  open: false,
  x: 0,
  y: 0,
  file: null,
})

function closeContextMenu(): void {
  if (contextMenu.value.open) {
    contextMenu.value.open = false
    contextMenu.value.file = null
  }
}

function canSummarizeFile(file: DownloadedFileItem | null): boolean {
  return props.aiSummaryEnabled !== false && Boolean(file?.course_id && file?.lesson_id)
}

async function openAiSummary(file: DownloadedFileItem): Promise<void> {
  if (!props.client || !file.course_id || !file.lesson_id) return
  try {
    await props.client.apiFetch('_navigate', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        target: 'ai_summary',
        course_id: file.course_id,
        lesson_id: file.lesson_id,
      }),
    })
  } catch (error) {
    emit('notify', {
      tone: 'danger',
      title: '打开 AI 总结失败',
      detail: extractErrorMessage(error),
    })
  }
}

function handleRowContextMenu(rawRow: Record<string, unknown>, _index: number, event: MouseEvent): void {
  event.preventDefault()
  const row = asRow(rawRow)
  const menuW = 228
  const extraPreview = isPreviewableFile(row.name) ? 36 : 0
  const extraAi = canSummarizeFile(row) ? 36 : 0
  const menuH = 212 + extraPreview + extraAi
  const pad = 8
  const x = Math.min(Math.max(pad, event.clientX), Math.max(pad, window.innerWidth - menuW - pad))
  const y = Math.min(Math.max(pad, event.clientY), Math.max(pad, window.innerHeight - menuH - pad))
  contextMenu.value = {
    open: true,
    x,
    y,
    file: row,
  }
}

async function copyText(text: string, label: string): Promise<void> {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text)
    } else {
      const el = document.createElement('textarea')
      el.value = text
      el.style.position = 'fixed'
      el.style.opacity = '0'
      document.body.appendChild(el)
      el.select()
      document.execCommand('copy')
      el.remove()
    }
    emit('notify', { tone: 'success', title: `已复制${label}` })
  } catch {
    emit('notify', { tone: 'danger', title: `复制${label}失败` })
  }
}

function runContextAction(
  action: 'reveal' | 'open' | 'preview' | 'ai-summary' | 'export' | 'copy-name' | 'copy-path' | 'delete',
): void {
  const file = contextMenu.value.file
  closeContextMenu()
  if (!file) return
  if (action === 'reveal') {
    void fileAction('reveal', file.relative_path)
  } else if (action === 'open') {
    void fileAction('open', file.relative_path)
  } else if (action === 'preview') {
    void openPreview(file)
  } else if (action === 'ai-summary') {
    void openAiSummary(file)
  } else if (action === 'export') {
    void handleExport(file)
  } else if (action === 'copy-name') {
    void copyText(file.name, '文件名')
  } else if (action === 'copy-path') {
    void copyText(file.relative_path, '相对路径')
  } else if (action === 'delete') {
    requestDelete(file)
  }
}

function handleGlobalKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape') closeContextMenu()
}

function handleGlobalPointerDown(event: MouseEvent): void {
  if (!contextMenu.value.open) return
  const target = event.target as HTMLElement | null
  if (target?.closest('.cr-context-menu')) return
  closeContextMenu()
}

onMounted(() => {
  window.addEventListener('pointerdown', handleGlobalPointerDown, true)
  window.addEventListener('keydown', handleGlobalKeydown)
  window.addEventListener('scroll', closeContextMenu, true)
  window.addEventListener('resize', closeContextMenu)
})

onBeforeUnmount(() => {
  window.removeEventListener('pointerdown', handleGlobalPointerDown, true)
  window.removeEventListener('keydown', handleGlobalKeydown)
  window.removeEventListener('scroll', closeContextMenu, true)
  window.removeEventListener('resize', closeContextMenu)
})

async function fileAction(action: 'open' | 'reveal' | 'delete-many', path?: string) {
  if (!props.client || deleting.value) return
  const batch = action === 'delete-many'
  if (batch && !window.confirm('确认删除所选的 ' + selected.value.length + ' 个文件？')) return
  deleting.value = true
  try {
    await props.client.apiFetch(batch ? 'downloads/delete-many' : 'downloads/local/' + action, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(batch ? {relative_paths: selected.value} : {relative_path: path}),
    })
    if (batch) {
      selected.value = []
      emit('refresh')
    }
  } catch (error) {
    emit('notify', {tone: 'danger', title: '文件操作失败', detail: extractErrorMessage(error)})
  } finally {
    deleting.value = false
  }
}

const columns: FcTableColumn<Record<string, unknown>>[] = [
  { key: 'name', label: '文件名', minWidth: 240, sortable: true },
  { key: 'course_title', label: '课程 / 课次', minWidth: 210, sortable: true },
  { key: 'category', label: '类型', width: 108, sortable: true },
  { key: 'size_bytes', label: '大小', width: 112, align: 'right', numeric: true, sortable: true },
  { key: 'modified_at', label: '修改时间', width: 156, numeric: true, sortable: true },
  { key: 'actions', label: '操作', width: 420, align: 'right' },
]

const totalBytes = computed(() =>
  props.files.reduce((sum, item) => sum + (item.size_bytes || 0), 0),
)

const videoCount = computed(() =>
  props.files.filter((item) => inferFileCategory(item.name) === 'video').length,
)

const docCount = computed(() =>
  props.files.filter((item) => inferFileCategory(item.name) === 'document').length,
)

const enrichedRows = computed<TableRow[]>(() =>
  props.files.map((file) => ({
    ...file,
    category: inferFileCategory(file.name),
  })),
)

const filteredAndSortedRows = computed<TableRow[]>(() => {
  const q = searchQuery.value.trim().toLowerCase()
  const filtered = enrichedRows.value.filter((row) => {
    if (categoryFilter.value !== 'all' && row.category !== categoryFilter.value) {
      return false
    }
    if (!q) return true
    return (
      row.name.toLowerCase().includes(q)
      || (row.course_title ?? '').toLowerCase().includes(q)
      || (row.lesson_title ?? '').toLowerCase().includes(q)
      || row.relative_path.toLowerCase().includes(q)
    )
  })

  if (!sortKey.value || !sortDir.value) return filtered

  const factor = sortDir.value === 'asc' ? 1 : -1
  return [...filtered].sort((a, b) => {
    const key = sortKey.value
    if (key === 'size_bytes') {
      return (a.size_bytes - b.size_bytes) * factor
    }
    const left = String(a[key] ?? '')
    const right = String(b[key] ?? '')
    return left.localeCompare(right, 'zh-Hans-CN', { numeric: true }) * factor
  })
})

const previewCategory = computed<FileCategory>(() =>
  previewFile.value ? inferFileCategory(previewFile.value.name) : 'other',
)

function asRow(raw: Record<string, unknown>): TableRow {
  return raw as TableRow
}

function handleSortChange(change: FcTableSortChange): void {
  sortKey.value = change.key
  sortDir.value = change.dir
}

async function openPreview(file: DownloadedFileItem): Promise<void> {
  if (!props.client) return
  previewFile.value = file
  previewMedia.value = null
  previewError.value = null
  previewOpen.value = true
  previewLoading.value = true

  const cat = inferFileCategory(file.name)
  const purpose = cat === 'video' ? 'video' : cat === 'audio' ? 'audio' : 'image'

  try {
    previewMedia.value = await signDownloadMedia(props.client, file.relative_path, purpose)
  } catch (error) {
    previewError.value = extractErrorMessage(error, '无法签发文件预览链接')
  } finally {
    previewLoading.value = false
  }
}

function closePreview(): void {
  previewOpen.value = false
  previewMedia.value = null
  previewFile.value = null
}

async function handleExport(file: DownloadedFileItem): Promise<void> {
  if (!props.client) return
  exportingPath.value = file.relative_path
  try {
    const signed = await signDownloadMedia(props.client, file.relative_path, 'download')
    const anchor = document.createElement('a')
    anchor.href = signed.fullUrl
    anchor.download = file.name
    anchor.rel = 'noopener'
    document.body.appendChild(anchor)
    anchor.click()
    anchor.remove()
    emit('notify', {
      tone: 'info',
      title: `已开始导出：${file.name}`,
    })
  } catch (error) {
    emit('notify', {
      tone: 'danger',
      title: '导出文件失败',
      detail: extractErrorMessage(error),
    })
  } finally {
    exportingPath.value = null
  }
}

function requestDelete(file: DownloadedFileItem): void {
  deleteTarget.value = file
  deleteOpen.value = true
}

async function confirmDelete(): Promise<void> {
  if (!props.client || !deleteTarget.value) return
  const target = deleteTarget.value
  deleting.value = true
  try {
    await deleteDownloadedFile(props.client, target.relative_path)
    selected.value = selected.value.filter(path => path !== target.relative_path)
    deleteOpen.value = false
    deleteTarget.value = null
    emit('notify', {
      tone: 'success',
      title: `已删除本地文件：${target.name}`,
    })
    emit('refresh')
  } catch (error) {
    emit('notify', {
      tone: 'danger',
      title: '删除文件失败',
      detail: extractErrorMessage(error),
    })
  } finally {
    deleting.value = false
  }
}
</script>

<template>
  <div class="cr-stack">
    <!-- File Stats Strip -->
    <section class="cr-stats-grid cr-stats-grid--3" aria-label="本地下载库统计">
      <FcStatCard
        label="已下载文件总数"
        :value="files.length"
        :hint="`累计占用 ${formatFileSize(totalBytes)}`"
        tone="primary"
      />
      <FcStatCard
        label="录播视频"
        :value="videoCount"
        hint="可直接播放"
        tone="success"
      />
      <FcStatCard
        label="课件与字幕文档"
        :value="docCount"
        hint="支持一键导出至本地浏览器下载目录"
        tone="neutral"
      />
    </section>

    <FcBanner v-if="error" tone="danger" title="读取本地下载列表失败">
      {{ error }}
      <template #action>
        <FcButton variant="secondary" size="sm" @click="emit('refresh')">重试</FcButton>
      </template>
    </FcBanner>

    <!-- Table Card -->
    <FcCard>
      <template #header>
        <div class="cr-card-head-inline">
          <h2 class="cr-section-title">本地文件库</h2>
          <span class="cr-muted-count fc-tabular">
            显示 {{ filteredAndSortedRows.length }} / {{ files.length }} 项
          </span>
        </div>
      </template>

      <template #actions>
        <div class="cr-toolbar">
          <FcSearchInput
            v-model="searchQuery"
            placeholder="搜索文件名、课程名或课次…"
            :debounce="150"
            class="cr-toolbar__search"
          />
          <div class="cr-mini-filters" role="group" aria-label="按文件类型筛选">
            <button
              v-for="opt in [
                { id: 'all', label: '全部' },
                { id: 'video', label: '视频' },
                { id: 'audio', label: '音频' },
                { id: 'document', label: '课件/文档' },
                { id: 'other', label: '其他' },
              ] as const"
              :key="opt.id"
              type="button"
              class="cr-chip-btn"
              :class="{ 'cr-chip-btn--active': categoryFilter === opt.id }"
              @click="categoryFilter = opt.id"
            >
              {{ opt.label }}
            </button>
          </div>
          <FcButton variant="secondary" size="sm" :loading="loading" @click="emit('refresh')">
            刷新
          </FcButton>
        </div>
      </template>

      <div class="cr-toolbar">
        <FcButton size="sm" @click="selected = filteredAndSortedRows.slice(0,500).map(r => r.relative_path)">选择筛选结果（最多 500 项）</FcButton>
        <FcButton size="sm" :disabled="!selected.length" @click="selected = []">取消选择</FcButton>
        <FcButton size="sm" variant="danger" :disabled="!selected.length || selected.length > 500 || deleting" @click="fileAction('delete-many')">删除所选 ({{ selected.length }})</FcButton>
      </div>
      <FcDataTable
        :columns="columns"
        :rows="filteredAndSortedRows"
        row-key="relative_path"
        :row-height="54"
        :max-height="540"
        :sort-key="sortKey"
        :sort-dir="sortDir"
        :loading="loading"
        empty-text="当前没有符合条件的已下载文件"
        striped
        @sort-change="handleSortChange"
        @row-contextmenu="handleRowContextMenu"
      >
        <template #cell-name="{ row }">
          <input v-model="selected" type="checkbox" :value="asRow(row).relative_path" :aria-label="'选择 ' + asRow(row).name" />
          <div class="cr-file-cell">
            <span class="cr-file-cell__name" :title="asRow(row).name">
              {{ asRow(row).name }}
            </span>
            <span class="cr-file-cell__path" :title="asRow(row).relative_path">
              {{ asRow(row).relative_path }}
            </span>
          </div>
        </template>

        <template #cell-course_title="{ row }">
          <div class="cr-file-cell">
            <span class="cr-file-cell__course">
              {{ asRow(row).course_title || '未归类课程' }}
            </span>
            <span v-if="asRow(row).lesson_title" class="cr-file-cell__path">
              {{ asRow(row).lesson_title }}
            </span>
          </div>
        </template>

        <template #cell-category="{ row }">
          <FcBadge :tone="fileCategoryTone(asRow(row).category)" size="sm">
            {{ fileCategoryLabel(asRow(row).category) }}
          </FcBadge>
        </template>

        <template #cell-size_bytes="{ row }">
          <span class="fc-tabular">{{ asRow(row).size_label || formatFileSize(asRow(row).size_bytes) }}</span>
        </template>

        <template #cell-modified_at="{ row }">
          <span class="fc-tabular cr-muted-text">
            {{ formatDateTime(asRow(row).modified_at || asRow(row).updated_at) }}
          </span>
        </template>

        <template #cell-actions="{ row }">
          <div class="cr-table-actions">
            <FcButton size="sm" variant="ghost" @click="fileAction('open', asRow(row).relative_path)">打开</FcButton>
            <FcButton
              size="sm"
              variant="ghost"
              title="在本地文件资源管理器中定位该文件"
              @click="fileAction('reveal', asRow(row).relative_path)"
            >
              在文件夹中打开
            </FcButton>
            <FcButton
              v-if="isPreviewableFile(asRow(row).name)"
              variant="primary"
              size="sm"
              :disabled="!client"
              @click.stop="openPreview(asRow(row))"
            >
              播放预览
            </FcButton>
            <FcButton
              variant="secondary"
              size="sm"
              :disabled="!client"
              :loading="exportingPath === asRow(row).relative_path"
              @click.stop="handleExport(asRow(row))"
            >
              导出
            </FcButton>
            <FcButton
              variant="ghost"
              size="sm"
              class="cr-danger-text-btn"
              :disabled="!client"
              @click.stop="requestDelete(asRow(row))"
            >
              删除
            </FcButton>
          </div>
        </template>
      </FcDataTable>
    </FcCard>

    <!-- Right-Click Fluent Context Menu -->
    <Teleport to="body">
      <div
        v-if="contextMenu.open && contextMenu.file"
        class="cr-context-menu"
        role="menu"
        aria-label="文件操作菜单"
        :style="{ left: `${contextMenu.x}px`, top: `${contextMenu.y}px` }"
        @contextmenu.prevent
      >
        <button
          type="button"
          class="cr-context-menu__item cr-context-menu__item--primary"
          role="menuitem"
          :disabled="!client || deleting"
          @click="runContextAction('reveal')"
        >
          <svg class="cr-context-menu__icon" viewBox="0 0 16 16" fill="none" aria-hidden="true">
            <path d="M1.75 3.5A1.25 1.25 0 0 1 3 2.25h3.1c.33 0 .65.13.88.37l.9.9H13A1.25 1.25 0 0 1 14.25 4.75v7.5A1.25 1.25 0 0 1 13 13.5H3a1.25 1.25 0 0 1-1.25-1.25v-8.75Z" stroke="currentColor" stroke-width="1.25" stroke-linejoin="round" />
          </svg>
          <span>在文件资源管理器中打开</span>
        </button>

        <button
          type="button"
          class="cr-context-menu__item"
          role="menuitem"
          :disabled="!client || deleting"
          @click="runContextAction('open')"
        >
          <svg class="cr-context-menu__icon" viewBox="0 0 16 16" fill="none" aria-hidden="true">
            <path d="M6.5 3.5H3.75A1.25 1.25 0 0 0 2.5 4.75v7.5A1.25 1.25 0 0 0 3.75 13.5h7.5a1.25 1.25 0 0 0 1.25-1.25V9.5M9.5 2.5h4v4M13.5 2.5 7.5 8.5" stroke="currentColor" stroke-width="1.25" stroke-linecap="round" stroke-linejoin="round" />
          </svg>
          <span>用默认应用打开</span>
        </button>

        <button
          v-if="isPreviewableFile(contextMenu.file.name)"
          type="button"
          class="cr-context-menu__item"
          role="menuitem"
          :disabled="!client"
          @click="runContextAction('preview')"
        >
          <svg class="cr-context-menu__icon" viewBox="0 0 16 16" fill="none" aria-hidden="true">
            <path d="M4.5 3.25 12.25 8 4.5 12.75V3.25Z" stroke="currentColor" stroke-width="1.25" stroke-linejoin="round" />
          </svg>
          <span>播放预览</span>
        </button>

        <button
          v-if="canSummarizeFile(contextMenu.file)"
          type="button"
          class="cr-context-menu__item"
          role="menuitem"
          :disabled="!client"
          @click="runContextAction('ai-summary')"
        >
          <svg class="cr-context-menu__icon" viewBox="0 0 16 16" fill="none" aria-hidden="true">
            <path d="M8 2.2l1.4 4.1 4.1 1.7-4.1 1.4L8 13.8l-1.4-4.4-4.1-1.4 4.1-1.7L8 2.2z" stroke="currentColor" stroke-width="1.25" stroke-linejoin="round" />
          </svg>
          <span>AI 总结</span>
        </button>

        <button
          type="button"
          class="cr-context-menu__item"
          role="menuitem"
          :disabled="!client"
          @click="runContextAction('export')"
        >
          <svg class="cr-context-menu__icon" viewBox="0 0 16 16" fill="none" aria-hidden="true">
            <path d="M8 2.5v7.5m0 0-2.75-2.75M8 10l2.75-2.75M2.75 12.75h10.5" stroke="currentColor" stroke-width="1.25" stroke-linecap="round" stroke-linejoin="round" />
          </svg>
          <span>导出副本</span>
        </button>

        <div class="cr-context-menu__sep" role="separator" />

        <button
          type="button"
          class="cr-context-menu__item"
          role="menuitem"
          @click="runContextAction('copy-name')"
        >
          <svg class="cr-context-menu__icon" viewBox="0 0 16 16" fill="none" aria-hidden="true">
            <rect x="5.25" y="5.25" width="8" height="8" rx="1.25" stroke="currentColor" stroke-width="1.25" />
            <path d="M3.75 10.75h-.5a1.25 1.25 0 0 1-1.25-1.25v-6a1.25 1.25 0 0 1 1.25-1.25h6a1.25 1.25 0 0 1 1.25 1.25v.5" stroke="currentColor" stroke-width="1.25" stroke-linecap="round" />
          </svg>
          <span>复制文件名</span>
        </button>

        <button
          type="button"
          class="cr-context-menu__item"
          role="menuitem"
          @click="runContextAction('copy-path')"
        >
          <svg class="cr-context-menu__icon" viewBox="0 0 16 16" fill="none" aria-hidden="true">
            <path d="M3 5.5h10M3 8.5h7M3 11.5h5" stroke="currentColor" stroke-width="1.25" stroke-linecap="round" />
          </svg>
          <span>复制相对路径</span>
        </button>

        <div class="cr-context-menu__sep" role="separator" />

        <button
          type="button"
          class="cr-context-menu__item cr-context-menu__item--danger"
          role="menuitem"
          :disabled="!client || deleting"
          @click="runContextAction('delete')"
        >
          <svg class="cr-context-menu__icon" viewBox="0 0 16 16" fill="none" aria-hidden="true">
            <path d="M2.75 4.25h10.5M6 4.25V3a1 1 0 0 1 1-1h2a1 1 0 0 1 1 1v1.25M4.5 4.25l.5 8.5a1.25 1.25 0 0 0 1.25 1.15h3.5A1.25 1.25 0 0 0 11 12.75l.5-8.5" stroke="currentColor" stroke-width="1.25" stroke-linecap="round" stroke-linejoin="round" />
          </svg>
          <span>删除本地文件</span>
        </button>
      </div>
    </Teleport>

    <!-- Inline Media Preview Modal (via HMAC signMedia) -->
    <FcModal
      v-model:open="previewOpen"
      :title="previewFile?.name || '媒体预览'"
      :subtitle="
        previewFile
          ? [previewFile.course_title, previewFile.lesson_title, previewFile.size_label]
              .filter(Boolean)
              .join(' · ')
          : undefined
      "
      width="860px"
      @close="closePreview"
    >
      <div class="cr-preview-modal">
        <FcBanner v-if="previewError" tone="danger" title="预览签发失败">
          {{ previewError }}
        </FcBanner>

        <div v-else-if="previewLoading" class="cr-preview-loading">
          <span class="fc-spinner" />
          <span>正在准备播放…</span>
        </div>

        <template v-else-if="previewMedia">
          <video
            v-if="previewCategory === 'video'"
            :key="previewMedia.fullUrl"
            :src="previewMedia.fullUrl"
            class="cr-preview-video"
            controls
            autoplay
            playsinline
          />
          <div v-else-if="previewCategory === 'audio'" class="cr-audio-stage">
            <audio
              :key="previewMedia.fullUrl"
              :src="previewMedia.fullUrl"
              controls
              autoplay
              class="cr-audio-el"
            />
          </div>
          <img
            v-else-if="previewCategory === 'image'"
            :src="previewMedia.fullUrl"
            :alt="previewFile?.name || '预览图片'"
            class="cr-ppt-zoom-img"
          />
        </template>
      </div>

      <template #footer>
        <FcButton
          v-if="previewFile"
          variant="secondary"
          size="sm"
          @click="handleExport(previewFile)"
        >
          下载/导出
        </FcButton>
        <FcButton variant="primary" size="sm" @click="closePreview">关闭</FcButton>
      </template>
    </FcModal>

    <!-- Delete Confirmation Modal -->
    <FcModal
      v-model:open="deleteOpen"
      title="确认删除本地文件"
      width="460px"
    >
      <p class="cr-confirm-copy">
        确定要永久删除以下本地文件吗？删除后将无法自动恢复（仍可从课程详情重新下载）。
      </p>
      <div v-if="deleteTarget" class="cr-confirm-file">
        <div class="cr-confirm-file__name">{{ deleteTarget.name }}</div>
        <div class="cr-confirm-file__meta">
          <span>{{ deleteTarget.relative_path }}</span>
          <span class="fc-tabular">{{ deleteTarget.size_label }}</span>
        </div>
      </div>

      <template #footer>
        <FcButton variant="secondary" size="sm" :disabled="deleting" @click="deleteOpen = false">
          取消
        </FcButton>
        <FcButton variant="danger" size="sm" :loading="deleting" @click="confirmDelete">
          确认删除
        </FcButton>
      </template>
    </FcModal>
  </div>
</template>
