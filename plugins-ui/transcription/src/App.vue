<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import {
  FcBadge,
  FcBanner,
  FcButton,
  FcCard,
  FcDataTable,
  FcEmptyState,
  FcModal,
  FcProgressBar,
  FcSearchInput,
  FcStatCard,
  FcTabs,
  type FcTabItem,
  type FcTableColumn,
} from '@fuckclassroom/ui-kit'
import type { PluginUiClient, Theme } from '@fuckclassroom/plugin-ui-sdk'
import {
  applyThemeSmoothly,
  connectPluginBridge,
  extractErrorMessage,
  type BridgeMode,
} from './bridge'
import type {
  ActiveDownloadTask,
  AsrModelStatus,
  DeleteModelResponse,
  DownloadModelResponse,
  TranscriptionStatusResponse,
} from './types'
import { ESTIMATED_MODEL_SIZES, encodeModelPath, formatBytes } from './utils/format'

const bridgeMode = ref<BridgeMode>('connecting')
const bridgeError = ref('')
const currentTheme = ref<Theme>('light')
let client: PluginUiClient | null = null
let unsubscribeTheme: (() => void) | undefined
let pollTimer: number | undefined

const statusData = ref<TranscriptionStatusResponse | null>(null)
const loadingStatus = ref(false)
const searchQuery = ref('')
const filterTab = ref('all')

const downloadingModels = ref<Record<string, boolean>>({})
const deleteTarget = ref<AsrModelStatus | null>(null)
const deletingModel = ref(false)
const errorNotice = ref('')
const successNotice = ref('')

const isConnected = computed(() => bridgeMode.value === 'connected' && client !== null)

const activeTaskByModel = computed<Record<string, ActiveDownloadTask>>(() => {
  const map: Record<string, ActiveDownloadTask> = {}
  for (const task of statusData.value?.active_download_tasks ?? []) {
    map[task.model] = task
  }
  return map
})

const configuredModelInstalled = computed(() => {
  if (!statusData.value) return false
  return statusData.value.installed_models.includes(statusData.value.model)
})

const totalInstalledBytes = computed(() => {
  if (!statusData.value) return 0
  return statusData.value.models.reduce(
    (sum, item) => sum + (item.installed ? item.size_bytes : 0),
    0,
  )
})

const filterTabs = computed<FcTabItem[]>(() => {
  const models = statusData.value?.models ?? []
  const installedCount = models.filter((m) => m.installed).length
  return [
    { id: 'all', label: '全部模型', badge: models.length },
    { id: 'installed', label: '已安装', badge: installedCount },
    { id: 'available', label: '未安装', badge: models.length - installedCount },
  ]
})

const filteredRows = computed<Array<AsrModelStatus & Record<string, unknown>>>(() => {
  const models = statusData.value?.models ?? []
  const keyword = searchQuery.value.trim().toLowerCase()
  return models
    .filter((item) => {
      if (filterTab.value === 'installed' && !item.installed) return false
      if (filterTab.value === 'available' && item.installed) return false
      if (keyword && !item.model.toLowerCase().includes(keyword)) return false
      return true
    })
    .map((item) => ({ ...item }))
})

const columns: readonly FcTableColumn<Record<string, unknown>>[] = [
  { key: 'model', label: '模型名称', minWidth: 200 },
  { key: 'installed', label: '状态', width: 150 },
  { key: 'size', label: '占用 / 预估大小', width: 150, numeric: true },
  { key: 'path', label: '本地缓存路径', minWidth: 220 },
  { key: 'actions', label: '操作', width: 210, align: 'right' },
]

function asModelRow(row: Record<string, unknown>): AsrModelStatus {
  return row as unknown as AsrModelStatus
}

function sizeDisplay(row: AsrModelStatus): string {
  if (row.installed) {
    if (row.size_label) return row.size_label
    if (row.size_bytes > 0) return formatBytes(row.size_bytes)
    return '已缓存'
  }
  return ESTIMATED_MODEL_SIZES[row.model] ?? '按需下载'
}

function scheduleNextPoll(): void {
  window.clearTimeout(pollTimer)
  if (!isConnected.value) return
  const hasActive = (statusData.value?.active_download_tasks.length ?? 0) > 0
  if (hasActive) {
    pollTimer = window.setTimeout(() => {
      void loadStatus(true)
    }, 2500)
  }
}

async function loadStatus(silent = false): Promise<void> {
  if (!client) return
  if (!silent) {
    loadingStatus.value = true
    errorNotice.value = ''
  }

  try {
    const data = await client.apiFetch<TranscriptionStatusResponse>('status')
    statusData.value = data
  } catch (error) {
    if (!silent) {
      errorNotice.value = extractErrorMessage(error, '读取本地语音转写状态失败')
    }
  } finally {
    if (!silent) {
      loadingStatus.value = false
    }
    scheduleNextPoll()
  }
}

async function startDownload(modelName: string): Promise<void> {
  if (!client) return
  downloadingModels.value = { ...downloadingModels.value, [modelName]: true }
  errorNotice.value = ''
  successNotice.value = ''

  try {
    const response = await client.apiFetch<DownloadModelResponse>('models/download', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ model: modelName }),
    })
    successNotice.value = `模型 ${modelName} 下载任务已启动（任务 ID：${response.task.id}）。`
    await loadStatus(true)
  } catch (error) {
    errorNotice.value = extractErrorMessage(error, `启动模型 ${modelName} 下载失败`)
  } finally {
    const next = { ...downloadingModels.value }
    delete next[modelName]
    downloadingModels.value = next
  }
}

function openDeleteModal(row: AsrModelStatus): void {
  deleteTarget.value = row
}

function closeDeleteModal(): void {
  if (deletingModel.value) return
  deleteTarget.value = null
}

async function confirmDeleteModel(): Promise<void> {
  if (!client || !deleteTarget.value) return
  const target = deleteTarget.value
  deletingModel.value = true
  errorNotice.value = ''
  successNotice.value = ''

  try {
    await client.apiFetch<DeleteModelResponse>(`models/${encodeModelPath(target.model)}`, {
      method: 'DELETE',
    })
    deleteTarget.value = null
    successNotice.value = `已删除本地缓存模型 ${target.model}。`
    await loadStatus(true)
  } catch (error) {
    errorNotice.value = extractErrorMessage(error, `删除模型 ${target.model} 失败`)
  } finally {
    deletingModel.value = false
  }
}

function togglePreviewTheme(): void {
  const next: Theme = currentTheme.value === 'dark' ? 'light' : 'dark'
  currentTheme.value = next
  applyThemeSmoothly(next)
}

onMounted(async () => {
  const handle = await connectPluginBridge('transcription', (config) => {
    currentTheme.value = config.theme
  })
  client = handle.client
  bridgeMode.value = handle.mode
  bridgeError.value = handle.errorMessage
  currentTheme.value = handle.theme
  unsubscribeTheme = handle.unsubscribeTheme

  if (handle.mode === 'connected') {
    await loadStatus()
  }
})

onBeforeUnmount(() => {
  window.clearTimeout(pollTimer)
  unsubscribeTheme?.()
  client?.destroy()
})
</script>

<template>
  <main class="plugin-page">
    <header class="plugin-header">
      <div class="plugin-header__titles">
        <span class="plugin-header__eyebrow">Local Whisper ASR</span>
        <h1 class="plugin-header__title">本地语音转写与 ASR 模型管理</h1>
        <p class="plugin-header__subtitle">
          诊断 CPU / CUDA 加速环境，管理本地 faster-whisper 模型缓存与后台下载任务。
        </p>
      </div>
      <div class="plugin-header__actions">
        <FcBadge v-if="bridgeMode === 'connected'" tone="success" dot>
          已连接桌面宿主
        </FcBadge>
        <FcBadge v-else-if="bridgeMode === 'connecting'" tone="primary" dot pulse>
          正在建立宿主桥接
        </FcBadge>
        <FcBadge v-else-if="bridgeMode === 'standalone'" tone="warning" dot>
          独立预览模式
        </FcBadge>
        <FcBadge v-else tone="danger" dot>桥接失败</FcBadge>

        <FcButton
          v-if="isConnected"
          size="sm"
          variant="secondary"
          :loading="loadingStatus"
          @click="loadStatus()"
        >
          刷新诊断状态
        </FcButton>

        <FcButton
          v-if="bridgeMode === 'standalone'"
          size="sm"
          variant="ghost"
          @click="togglePreviewTheme"
        >
          切换{{ currentTheme === 'dark' ? '浅色' : '深色' }}预览
        </FcButton>
      </div>
    </header>

    <FcBanner
      v-if="bridgeMode === 'standalone'"
      tone="info"
      title="当前处于独立预览模式（未检测到宿主 #child 凭证）"
    >
      请在 FuckClassroom 桌面端主窗口中打开「本地语音转写」插件页面，以实时读取推理硬件状态并管理本地 Whisper 模型。
    </FcBanner>

    <FcBanner v-else-if="bridgeMode === 'error'" tone="danger" title="插件桥接初始化失败">
      {{ bridgeError }}
    </FcBanner>

    <FcBanner
      v-if="statusData?.model_status_error"
      tone="warning"
      title="模型状态检查提示"
    >
      {{ statusData.model_status_error }}
    </FcBanner>

    <FcBanner
      v-if="errorNotice"
      tone="danger"
      title="操作失败"
      dismissible
      @dismiss="errorNotice = ''"
    >
      {{ errorNotice }}
    </FcBanner>

    <FcBanner
      v-if="successNotice"
      tone="success"
      title="操作完成"
      dismissible
      @dismiss="successNotice = ''"
    >
      {{ successNotice }}
    </FcBanner>

    <section class="stat-grid" aria-label="语音转写运行诊断">
      <FcStatCard
        label="推理加速环境"
        :value="
          statusData
            ? statusData.cuda_available
              ? `CUDA (${statusData.cuda_device_count} GPU)`
              : statusData.cpu_available
                ? 'CPU 推理'
                : '运行库未就绪'
            : '—'
        "
        :tone="
          statusData
            ? statusData.cuda_available
              ? 'success'
              : statusData.cpu_available
                ? 'primary'
                : 'danger'
            : 'neutral'
        "
        :hint="
          statusData
            ? statusData.cuda_available
              ? `CTranslate2 ${statusData.ctranslate2_version || '可用'}`
              : statusData.cuda_reason || `CTranslate2 ${statusData.ctranslate2_version || '未知'}`
            : '连接宿主后显示硬件检测结果'
        "
      >
        <template v-if="statusData" #badge>
          <FcBadge :tone="statusData.cuda_available ? 'success' : 'neutral'" size="sm" dot>
            {{ statusData.cuda_available ? 'GPU 加速' : 'CPU 模式' }}
          </FcBadge>
        </template>
      </FcStatCard>

      <FcStatCard
        label="当前配置模型"
        :value="statusData?.model ?? '—'"
        :tone="statusData ? (configuredModelInstalled ? 'success' : 'warning') : 'neutral'"
        :hint="
          statusData
            ? `已缓存 ${statusData.installed_models.length} / ${statusData.models.length} 个模型 · 共 ${formatBytes(totalInstalledBytes)}`
            : '等待读取配置'
        "
      >
        <template v-if="statusData" #badge>
          <FcBadge :tone="configuredModelInstalled ? 'success' : 'warning'" size="sm">
            {{ configuredModelInstalled ? '已缓存' : '待下载' }}
          </FcBadge>
        </template>
      </FcStatCard>

      <FcStatCard
        label="设备与计算精度"
        :value="statusData ? `${statusData.device.toUpperCase()} / ${statusData.compute_type}` : '—'"
        tone="primary"
        :hint="
          statusData
            ? `auto 设备当前解析为 ${statusData.auto_device.toUpperCase()}`
            : '等待读取推理配置'
        "
      />

      <FcStatCard
        label="活动下载任务"
        :value="statusData ? statusData.active_download_tasks.length : 0"
        :tone="(statusData?.active_download_tasks.length ?? 0) > 0 ? 'primary' : 'neutral'"
        :hint="
          (statusData?.active_download_tasks.length ?? 0) > 0
            ? '正在自动每 2.5 秒刷新下载进度'
            : '当前无进行中的模型下载'
        "
      >
        <template v-if="statusData" #badge>
          <FcBadge
            :tone="statusData.active_download_tasks.length > 0 ? 'primary' : 'neutral'"
            size="sm"
            dot
            :pulse="statusData.active_download_tasks.length > 0"
          >
            {{ statusData.active_download_tasks.length > 0 ? '下载中' : '空闲' }}
          </FcBadge>
        </template>
      </FcStatCard>
    </section>

    <FcCard
      v-if="statusData"
      title="硬件与计算精度支持矩阵"
      subtitle="由本地 CTranslate2 运行时自动探测，修改默认模型或推理设备请前往桌面端「设置 → 语音转写」。"
    >
      <div class="runtime-grid">
        <div class="runtime-box">
          <div class="runtime-box__head">
            <span class="runtime-box__title">CPU 推理引擎</span>
            <FcBadge :tone="statusData.cpu_available ? 'success' : 'danger'" size="sm" dot>
              {{ statusData.cpu_available ? '可用' : '不可用' }}
            </FcBadge>
          </div>
          <p class="runtime-box__desc">
            CTranslate2 版本：{{ statusData.ctranslate2_version || '未安装' }}
          </p>
          <div class="pill-list">
            <FcBadge
              v-for="ct in statusData.compute_types.cpu"
              :key="`cpu-${ct}`"
              :tone="statusData.compute_type === ct ? 'primary' : 'neutral'"
              size="sm"
            >
              {{ ct }}
            </FcBadge>
          </div>
        </div>

        <div class="runtime-box">
          <div class="runtime-box__head">
            <span class="runtime-box__title">NVIDIA CUDA 加速</span>
            <FcBadge :tone="statusData.cuda_available ? 'success' : 'warning'" size="sm" dot>
              {{ statusData.cuda_available ? `可用 (${statusData.cuda_device_count} 卡)` : '未就绪' }}
            </FcBadge>
          </div>
          <p class="runtime-box__desc">
            {{
              statusData.cuda_available
                ? '已检测到可用的 CUDA 12 / cuDNN 9 推理环境。'
                : statusData.cuda_reason || '未检测到可用的 CUDA 加速环境。'
            }}
          </p>
          <div class="pill-list">
            <FcBadge
              v-for="ct in statusData.compute_types.cuda"
              :key="`cuda-${ct}`"
              :tone="statusData.compute_type === ct ? 'primary' : 'neutral'"
              size="sm"
            >
              {{ ct }}
            </FcBadge>
            <FcBadge v-if="statusData.compute_types.cuda.length === 0" tone="neutral" size="sm">
              无可用 CUDA 精度
            </FcBadge>
          </div>
        </div>
      </div>
    </FcCard>

    <FcCard
      v-if="statusData && statusData.active_download_tasks.length > 0"
      title="进行中的模型下载"
      subtitle="模型文件从 Hugging Face 缓存至本地目录，下载期间请保持网络连接。"
    >
      <div class="download-list">
        <div
          v-for="task in statusData.active_download_tasks"
          :key="task.id"
          class="download-item"
        >
          <div class="download-item__head">
            <div class="model-cell">
              <span class="model-name">{{ task.model }}</span>
              <FcBadge tone="primary" size="sm" dot pulse>
                {{ task.status === 'queued' ? '排队中' : '下载中' }}
              </FcBadge>
            </div>
            <span class="plugin-header__subtitle">#{{ task.id }}</span>
          </div>
          <FcProgressBar
            :value="task.progress"
            :indeterminate="task.status === 'queued' && task.progress === 0"
            tone="primary"
            label="下载进度"
            show-percent
          />
        </div>
      </div>
    </FcCard>

    <FcCard
      title="faster-whisper 语音模型库"
      subtitle="按需下载到本地磁盘，或清理不再使用的模型缓存以释放存储空间。"
    >
      <template v-if="statusData">
        <div class="table-toolbar">
          <FcTabs
            v-model="filterTab"
            :items="filterTabs"
            variant="segmented"
            aria-label="模型安装状态筛选"
          />
          <div class="table-toolbar__search">
            <FcSearchInput
              v-model="searchQuery"
              placeholder="筛选模型名称（如 small, turbo）"
              aria-label="筛选语音模型"
            />
          </div>
        </div>

        <FcDataTable
          :columns="columns"
          :rows="filteredRows"
          row-key="model"
          :row-height="54"
          :virtual="false"
          :loading="loadingStatus"
          empty-text="没有匹配的语音模型"
        >
          <template #cell-model="{ row }">
            <div class="model-cell">
              <span class="model-name">{{ asModelRow(row).model }}</span>
              <FcBadge
                v-if="statusData && asModelRow(row).model === statusData.model"
                tone="primary"
                size="sm"
              >
                当前配置
              </FcBadge>
            </div>
          </template>

          <template #cell-installed="{ row }">
            <FcBadge
              v-if="activeTaskByModel[asModelRow(row).model]"
              tone="primary"
              size="sm"
              dot
              pulse
            >
              下载中 {{ Math.round(activeTaskByModel[asModelRow(row).model].progress) }}%
            </FcBadge>
            <FcBadge
              v-else-if="asModelRow(row).installed"
              tone="success"
              size="sm"
              dot
            >
              已安装
            </FcBadge>
            <FcBadge v-else tone="neutral" size="sm" dot>
              未安装
            </FcBadge>
          </template>

          <template #cell-size="{ row }">
            {{ sizeDisplay(asModelRow(row)) }}
          </template>

          <template #cell-path="{ row }">
            <span
              class="path-cell"
              :title="asModelRow(row).path || '尚未下载到本地'"
            >
              {{ asModelRow(row).path || '—' }}
            </span>
          </template>

          <template #cell-actions="{ row }">
            <div class="row-actions">
              <FcButton
                size="sm"
                :variant="asModelRow(row).installed ? 'secondary' : 'primary'"
                :loading="
                  Boolean(downloadingModels[asModelRow(row).model]) ||
                  Boolean(activeTaskByModel[asModelRow(row).model])
                "
                :disabled="!isConnected"
                @click="startDownload(asModelRow(row).model)"
              >
                {{ asModelRow(row).installed ? '校验 / 重下' : '下载模型' }}
              </FcButton>

              <FcButton
                v-if="asModelRow(row).installed"
                size="sm"
                variant="danger"
                :disabled="!isConnected || Boolean(activeTaskByModel[asModelRow(row).model])"
                @click="openDeleteModal(asModelRow(row))"
              >
                删除缓存
              </FcButton>
            </div>
          </template>
        </FcDataTable>
      </template>

      <FcEmptyState
        v-else
        :title="loadingStatus ? '正在加载模型列表...' : '暂无模型状态数据'"
        description="连接至 FuckClassroom 桌面端后即可查看本地已安装的 faster-whisper 模型。"
      />
    </FcCard>

    <FcModal
      :open="deleteTarget !== null"
      title="确认删除本地语音模型缓存"
      subtitle="此操作仅删除本地磁盘上的模型权重文件，后续仍可随时重新下载。"
      :closable="!deletingModel"
      :close-on-backdrop="!deletingModel"
      :close-on-esc="!deletingModel"
      @close="closeDeleteModal"
      @update:open="(open) => { if (!open) closeDeleteModal() }"
    >
      <template v-if="deleteTarget">
        <p style="margin: 0">
          确定要删除模型 <strong>{{ deleteTarget.model }}</strong> 吗？
        </p>
        <div class="modal-details">
          <div class="modal-details__row">
            <span class="modal-details__label">占用空间</span>
            <span class="modal-details__value">{{ sizeDisplay(deleteTarget) }}</span>
          </div>
          <div class="modal-details__row">
            <span class="modal-details__label">缓存路径</span>
            <span class="modal-details__value">{{ deleteTarget.path || '默认模型缓存目录' }}</span>
          </div>
        </div>
      </template>

      <template #footer>
        <div class="modal-footer-actions">
          <FcButton variant="secondary" :disabled="deletingModel" @click="closeDeleteModal">
            取消
          </FcButton>
          <FcButton variant="danger" :loading="deletingModel" @click="confirmDeleteModel">
            确认删除缓存模型
          </FcButton>
        </div>
      </template>
    </FcModal>
  </main>
</template>
