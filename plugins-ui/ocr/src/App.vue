<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import {
  FcBadge,
  FcBanner,
  FcButton,
  FcCard,
  FcEmptyState,
  FcModal,
  FcStatCard,
} from '@fuckclassroom/ui-kit'
import type { PluginUiClient, Theme } from '@fuckclassroom/plugin-ui-sdk'
import {
  applyThemeSmoothly,
  connectPluginBridge,
  extractErrorMessage,
  type BridgeMode,
} from './bridge'
import type { ClearOcrCacheResponse, OcrStatusResponse } from './types'
import { formatBytes } from './utils/format'

const ENGINE_LABELS: Record<string, string> = {
  auto: '自动选择 (auto)',
  rapidocr: 'RapidOCR (本地 ONNX)',
  tesseract: 'Tesseract OCR',
  ai: 'AI 视觉模型 OCR',
}

const bridgeMode = ref<BridgeMode>('connecting')
const bridgeError = ref('')
const currentTheme = ref<Theme>('light')
let client: PluginUiClient | null = null
let unsubscribeTheme: (() => void) | undefined

const statusData = ref<OcrStatusResponse | null>(null)
const loadingStatus = ref(false)
const confirmOpen = ref(false)
const clearingCache = ref(false)
const errorNotice = ref('')
const successNotice = ref('')

const isConnected = computed(() => bridgeMode.value === 'connected' && client !== null)

const effectiveEngine = computed<'rapidocr' | 'tesseract' | 'ai' | null>(() => {
  const s = statusData.value
  if (!s) return null
  if (s.engine === 'rapidocr') return s.rapidocr_available ? 'rapidocr' : null
  if (s.engine === 'tesseract') return s.tesseract_available ? 'tesseract' : null
  if (s.engine === 'ai') return s.ai_available ? 'ai' : null
  if (s.rapidocr_available) return 'rapidocr'
  if (s.tesseract_available) return 'tesseract'
  if (s.ai_available) return 'ai'
  return null
})

const effectiveEngineLabel = computed(() => {
  if (!effectiveEngine.value) return '无可用引擎'
  return ENGINE_LABELS[effectiveEngine.value] ?? effectiveEngine.value
})

const engineCards = computed(() => {
  const s = statusData.value
  return [
    {
      id: 'rapidocr',
      name: 'RapidOCR (ONNX Runtime)',
      available: Boolean(s?.rapidocr_available),
      selected: s?.engine === 'rapidocr' || effectiveEngine.value === 'rapidocr',
      description:
        '优先本地推理引擎，支持中英文排版、SHA-256 持久缓存与多线程并发，离线即可高速识别 PPT 截图。',
    },
    {
      id: 'tesseract',
      name: 'Tesseract OCR',
      available: Boolean(s?.tesseract_available),
      selected: s?.engine === 'tesseract' || effectiveEngine.value === 'tesseract',
      description:
        '系统级命令行 OCR 兜底引擎，需在系统 PATH 中安装 tesseract 可执行程序及对应语言包。',
    },
    {
      id: 'ai',
      name: 'AI 视觉模型 OCR',
      available: Boolean(s?.ai_available),
      selected: s?.engine === 'ai' || effectiveEngine.value === 'ai',
      description:
        '调用已配置的视觉大模型识别复杂公式与手写板书；需启用 AI 总结插件并配置服务地址、API Key 与视觉 OCR 模型。',
    },
  ]
})

async function loadStatus(): Promise<void> {
  if (!client) return
  loadingStatus.value = true
  errorNotice.value = ''

  try {
    statusData.value = await client.apiFetch<OcrStatusResponse>('status')
  } catch (error) {
    errorNotice.value = extractErrorMessage(error, '读取 OCR 引擎状态失败')
  } finally {
    loadingStatus.value = false
  }
}

async function confirmClearCache(): Promise<void> {
  if (!client) return
  clearingCache.value = true
  errorNotice.value = ''
  successNotice.value = ''

  try {
    const result = await client.apiFetch<ClearOcrCacheResponse>('cache/clear', {
      method: 'POST',
    })
    confirmOpen.value = false
    successNotice.value = `OCR 持久缓存已清理，共移除 ${result.deleted} 条缓存文件。`
    await loadStatus()
  } catch (error) {
    errorNotice.value = extractErrorMessage(error, '清理 OCR 缓存失败')
  } finally {
    clearingCache.value = false
  }
}

function closeConfirmModal(): void {
  if (clearingCache.value) return
  confirmOpen.value = false
}

function togglePreviewTheme(): void {
  const next: Theme = currentTheme.value === 'dark' ? 'light' : 'dark'
  currentTheme.value = next
  applyThemeSmoothly(next)
}

onMounted(async () => {
  const handle = await connectPluginBridge('ocr', (config) => {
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
  unsubscribeTheme?.()
  client?.destroy()
})
</script>

<template>
  <main class="plugin-page">
    <header class="plugin-header">
      <div class="plugin-header__titles">
        <span class="plugin-header__eyebrow">Slide OCR Diagnostics</span>
        <h1 class="plugin-header__title">PPT 文字识别诊断与缓存管理</h1>
        <p class="plugin-header__subtitle">
          查看本地 RapidOCR、Tesseract 与 AI 视觉引擎就绪状态、并发推理参数及图片识别持久缓存。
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
          @click="loadStatus"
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
      请在 FuckClassroom 桌面端主窗口中打开「PPT 文字识别」插件页面，以读取子进程 OCR 引擎状态与管理缓存。
    </FcBanner>

    <FcBanner v-else-if="bridgeMode === 'error'" tone="danger" title="插件桥接初始化失败">
      {{ bridgeError }}
    </FcBanner>

    <FcBanner
      v-if="statusData && !effectiveEngine"
      tone="warning"
      title="当前配置下暂无可用 OCR 引擎"
    >
      请检查 rapidocr-onnxruntime 依赖、系统 Tesseract 安装或 AI 视觉模型配置（桌面端「设置 → PPT OCR」）。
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
      title="清理完成"
      dismissible
      @dismiss="successNotice = ''"
    >
      {{ successNotice }}
    </FcBanner>

    <section class="stat-grid" aria-label="OCR 状态概览">
      <FcStatCard
        label="配置引擎策略"
        :value="statusData ? statusData.engine : '—'"
        :tone="statusData ? (effectiveEngine ? 'success' : 'danger') : 'neutral'"
        :hint="statusData ? `实际生效：${effectiveEngineLabel}` : '连接宿主后显示'"
      >
        <template v-if="statusData" #badge>
          <FcBadge :tone="effectiveEngine ? 'success' : 'danger'" size="sm" dot>
            {{ effectiveEngine ? '已就绪' : '不可用' }}
          </FcBadge>
        </template>
      </FcStatCard>

      <FcStatCard
        label="并发 Worker / ONNX 线程"
        :value="statusData ? `${statusData.workers} × ${statusData.onnx_threads}` : '—'"
        tone="primary"
        :hint="
          statusData
            ? `${statusData.workers} 个并发 Worker，每个分配 ${statusData.onnx_threads} 线程`
            : '等待读取运行参数'
        "
      />

      <FcStatCard
        label="图像缩放最大边"
        :value="statusData ? `${statusData.max_side} px` : '—'"
        tone="neutral"
        :hint="
          statusData
            ? `单课件上限 ${statusData.max_images} 张 · 方向分类${statusData.use_angle_cls ? '开启' : '关闭'}`
            : '等待读取图像参数'
        "
      />

      <FcStatCard
        label="持久缓存条目"
        :value="statusData ? statusData.cache.entries : 0"
        :tone="statusData?.cache.enabled ? 'primary' : 'neutral'"
        :hint="
          statusData
            ? `总占用 ${formatBytes(statusData.cache.size_bytes)}`
            : '等待读取缓存统计'
        "
      >
        <template v-if="statusData" #badge>
          <FcBadge :tone="statusData.cache.enabled ? 'success' : 'neutral'" size="sm">
            {{ statusData.cache.enabled ? '缓存已启用' : '缓存已关闭' }}
          </FcBadge>
        </template>
      </FcStatCard>
    </section>

    <FcCard
      title="识别引擎可用性诊断"
      subtitle="当策略设为 auto 时，系统按 RapidOCR → Tesseract → AI 视觉模型的顺序自动回退。"
    >
      <template v-if="statusData">
        <div class="engine-grid">
          <article
            v-for="item in engineCards"
            :key="item.id"
            class="engine-tile"
            :class="{ 'engine-tile--active': item.selected && item.available }"
          >
            <div class="engine-tile__head">
              <h3 class="engine-tile__name">{{ item.name }}</h3>
            </div>
            <div class="engine-tile__badges">
              <FcBadge :tone="item.available ? 'success' : 'neutral'" size="sm" dot>
                {{ item.available ? '可用' : '未就绪' }}
              </FcBadge>
              <FcBadge v-if="item.selected && item.available" tone="primary" size="sm">
                当前生效
              </FcBadge>
              <FcBadge v-else-if="statusData.engine === item.id" tone="warning" size="sm">
                已指定但不可用
              </FcBadge>
            </div>
            <p class="engine-tile__desc">{{ item.description }}</p>
          </article>
        </div>

        <div class="param-grid">
          <div class="param-item">
            <span class="param-item__label">配置引擎</span>
            <span class="param-item__value">{{ statusData.engine }}</span>
          </div>
          <div class="param-item">
            <span class="param-item__label">并发 Worker</span>
            <span class="param-item__value">{{ statusData.workers }}</span>
          </div>
          <div class="param-item">
            <span class="param-item__label">ONNX 线程数</span>
            <span class="param-item__value">{{ statusData.onnx_threads }}</span>
          </div>
          <div class="param-item">
            <span class="param-item__label">图片最大边</span>
            <span class="param-item__value">{{ statusData.max_side }} px</span>
          </div>
          <div class="param-item">
            <span class="param-item__label">180° 方向分类</span>
            <span class="param-item__value">{{ statusData.use_angle_cls ? '已启用' : '已关闭' }}</span>
          </div>
        </div>
      </template>

      <FcEmptyState
        v-else
        :title="loadingStatus ? '正在诊断 OCR 引擎...' : '暂无诊断信息'"
        description="连接至 FuckClassroom 桌面端后即可查看本地 OCR 引擎状态。"
      />
    </FcCard>

    <FcCard
      title="OCR 持久缓存管理"
      subtitle="RapidOCR 按图片 SHA-256 指纹与推理参数命名空间缓存识别结果，避免重复推理相同幻灯片。"
    >
      <div class="cache-panel">
        <div class="cache-panel__info">
          <div class="cache-panel__metrics">
            <FcBadge :tone="statusData?.cache.enabled ? 'success' : 'neutral'" dot>
              {{ statusData?.cache.enabled ? '持久缓存已开启' : '持久缓存未开启' }}
            </FcBadge>
            <FcBadge tone="primary">
              缓存文件：{{ statusData?.cache.entries ?? 0 }} 条
            </FcBadge>
            <FcBadge tone="neutral">
              磁盘占用：{{ formatBytes(statusData?.cache.size_bytes ?? 0) }}
            </FcBadge>
          </div>
          <p class="cache-panel__desc">
            若升级了 OCR 模型、调整了识别精度或希望释放本地磁盘缓存，可安全清空所有已保存的识别文本缓存；清空不会影响已生成的课次 Markdown 输出文件。
          </p>
        </div>

        <FcButton
          variant="danger"
          :disabled="!isConnected || !statusData || statusData.cache.entries === 0"
          :loading="clearingCache"
          @click="confirmOpen = true"
        >
          清空 OCR 缓存
        </FcButton>
      </div>
    </FcCard>

    <FcModal
      :open="confirmOpen"
      title="确认清空 OCR 缓存"
      subtitle="清空后，下次对相同课件图片执行 OCR 时将重新运行本地识别推理。"
      :closable="!clearingCache"
      :close-on-backdrop="!clearingCache"
      :close-on-esc="!clearingCache"
      @close="closeConfirmModal"
      @update:open="(open) => { if (!open) closeConfirmModal() }"
    >
      <p style="margin: 0">
        确定要清空所有本地 OCR 持久缓存吗？已生成的课次文档（<code>ppt_ocr.md</code>、<code>combined.md</code>）不会被删除。
      </p>
      <div v-if="statusData" class="modal-summary">
        <span>待清理条目：<strong>{{ statusData.cache.entries }} 条</strong></span>
        <span>预计释放空间：<strong>{{ formatBytes(statusData.cache.size_bytes) }}</strong></span>
      </div>

      <template #footer>
        <div class="modal-footer-actions">
          <FcButton variant="secondary" :disabled="clearingCache" @click="closeConfirmModal">
            取消
          </FcButton>
          <FcButton variant="danger" :loading="clearingCache" @click="confirmClearCache">
            确认清空缓存
          </FcButton>
        </div>
      </template>
    </FcModal>
  </main>
</template>
