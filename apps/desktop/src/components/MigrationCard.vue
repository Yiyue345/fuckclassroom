<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { HttpError, errorText } from '../bridge'
import type {
  ManagedDirKind,
  MigrationAction,
  MigrationPlanRequest,
  MigrationPlanResponse,
  MigrationReceiptState,
  MigrationRollbackResponse,
  MigrationRunRequest,
  MigrationRunResponse,
  MigrationStatusResponse,
  TaskRecord,
} from '../bridge'
import { useRuntimeStore } from '../stores/runtime'
import { useTasksStore } from '../stores/tasks'
import ConfirmDialog from './ConfirmDialog.vue'

const MIGRATION_TASK_TITLE = '迁移桌面数据'
const MIGRATION_TASK_KEY = 'desktop-data-migration'

const router = useRouter()
const runtime = useRuntimeStore()
const tasksStore = useTasksStore()

const status = ref<MigrationStatusResponse | null>(null)
const statusLoading = ref(false)
const statusError = ref('')

const sourceDir = ref('')
const overwrite = ref(false)

const plan = ref<MigrationPlanResponse | null>(null)
const plannedSignature = ref('')
const planLoading = ref(false)
const actionError = ref('')
const layoutMismatchFromServer = ref(false)

const startingRun = ref(false)
const rollingBack = ref(false)
const rollbackConfirmOpen = ref(false)
const copiedPathKey = ref('')

const showConflicts = ref(false)
const showLegacyPlugins = ref(false)
const showTaskLogs = ref(false)

const trackedTaskId = ref<string | null>(null)
const fallbackTask = ref<TaskRecord | null>(null)
const lastCompletedNoticeId = ref<string | null>(null)

function normalizePath(raw: string | undefined | null): string {
  if (!raw) return ''
  return raw.replace(/\\/g, '/').replace(/\/+$/, '').toLowerCase()
}

const isManagedLayout = computed(() => {
  if (layoutMismatchFromServer.value) return false
  const current = status.value
  if (!current) return true
  const root = normalizePath(current.target_root)
  if (!root) return false
  const { data_dir, plugins_dir, models_dir, logs_dir } = current.paths
  return (
    normalizePath(data_dir) === `${root}/data` &&
    normalizePath(plugins_dir) === `${root}/plugins` &&
    normalizePath(models_dir) === `${root}/models` &&
    normalizePath(logs_dir) === `${root}/logs`
  )
})

const targetPathRows = computed(() => {
  const paths = status.value?.paths ?? runtime.runtimeInfo?.paths
  return [
    {
      key: 'data',
      label: '数据目录 (data)',
      value: paths?.data_dir || runtime.bootstrap.dataDir || '—',
      dirKind: 'data' as ManagedDirKind,
    },
    {
      key: 'plugins',
      label: '插件目录 (plugins)',
      value: paths?.plugins_dir || '—',
      dirKind: 'plugins' as ManagedDirKind,
    },
    {
      key: 'models',
      label: '模型目录 (models)',
      value: paths?.models_dir || '—',
      dirKind: 'models' as ManagedDirKind,
    },
  ]
})

const migrationTask = computed<TaskRecord | null>(() => {
  if (trackedTaskId.value) {
    const live = tasksStore.tasks.find((item) => item.id === trackedTaskId.value)
    if (live) return live
  }
  const activeFromStore = tasksStore.tasks.find(
    (item) =>
      item.status === 'running' &&
      (item.id === MIGRATION_TASK_KEY || item.title === MIGRATION_TASK_TITLE),
  )
  if (activeFromStore) return activeFromStore
  return fallbackTask.value
})

const isMigrationRunning = computed(
  () =>
    migrationTask.value?.status === 'running' ||
    status.value?.active_task?.status === 'running',
)

const currentSignature = computed(() => `${sourceDir.value.trim()}|${overwrite.value ? '1' : '0'}`)
const isPlanStale = computed(() => Boolean(plan.value && plannedSignature.value !== currentSignature.value))

const copyableCount = computed(() => {
  if (!plan.value) return 0
  return (plan.value.estimated_actions.copy ?? 0) + (plan.value.estimated_actions.overwrite ?? 0)
})

const headerPill = computed<{ label: string; tone: string; pulse?: boolean }>(() => {
  if (isMigrationRunning.value) {
    return { label: '迁移进行中', tone: 'tone-primary', pulse: true }
  }
  if (!isManagedLayout.value) {
    return { label: '开发非受管布局', tone: 'tone-amber' }
  }
  const receiptState = status.value?.receipt?.state
  if (receiptState === 'complete') {
    return { label: '存在迁移回执', tone: 'tone-green' }
  }
  if (receiptState === 'rolled_back') {
    return { label: '上次迁移已回滚', tone: 'tone-neutral' }
  }
  if (receiptState === 'rolling_back') {
    return { label: '回滚中', tone: 'tone-amber', pulse: true }
  }
  if (receiptState === 'in_progress') {
    return { label: '上次迁移未完成', tone: 'tone-amber' }
  }
  return { label: '无损迁移就绪', tone: 'tone-neutral' }
})

const canRollback = computed(() => {
  const receipt = status.value?.receipt
  if (!status.value?.has_receipt || !receipt) return false
  if (isMigrationRunning.value || rollingBack.value || startingRun.value) return false
  return receipt.state !== 'rolled_back'
})

const rollbackDisabledReason = computed(() => {
  if (isMigrationRunning.value) return '数据迁移任务正在进行中，完成后才能执行回滚'
  const state = status.value?.receipt?.state
  if (state === 'rolled_back') return '当前迁移回执已回滚，无需重复操作'
  return ''
})

const isInterruptedReceipt = computed(() => {
  const state = status.value?.receipt?.state
  return state === 'in_progress' || state === 'rolling_back'
})

const rollbackConfirmDetail = computed(() => {
  const receipt = status.value?.receipt
  if (!receipt) return ''
  return [
    `来源目录：${receipt.source_root}`,
    `目标根目录：${receipt.target_root}`,
    `回执记录：${receipt.file_count.toLocaleString()} 个文件，${receipt.directory_count.toLocaleString()} 个新建目录`,
    '',
    '回滚将安全移除本次迁移新复制的文件、从自动备份还原被覆盖的旧文件，并清理空目录；原始 0.2.0 目录不受任何影响。',
  ].join('\n')
})

function formatBytes(raw: number): string {
  if (!Number.isFinite(raw) || raw <= 0) return '0 B'
  const units = ['B', 'KB', 'MB', 'GB', 'TB']
  let value = raw
  let idx = 0
  while (value >= 1024 && idx < units.length - 1) {
    value /= 1024
    idx += 1
  }
  return `${value >= 100 || idx === 0 ? value.toFixed(0) : value.toFixed(2)} ${units[idx]}`
}

function receiptStateMeta(state: MigrationReceiptState): { label: string; tone: string } {
  if (state === 'complete') return { label: '已完成', tone: 'tone-green' }
  if (state === 'rolled_back') return { label: '已回滚', tone: 'tone-neutral' }
  if (state === 'in_progress') return { label: '进行中 / 中断', tone: 'tone-amber' }
  return { label: '回滚中', tone: 'tone-amber' }
}

function actionLabel(action: MigrationAction): { label: string; tone: string } {
  if (action === 'overwrite') return { label: '备份后覆盖', tone: 'tone-amber' }
  if (action === 'conflict') return { label: '冲突跳过', tone: 'tone-red' }
  if (action === 'copy') return { label: '待复制', tone: 'tone-primary' }
  return { label: '已相同跳过', tone: 'tone-neutral' }
}

function taskStatusMeta(task: TaskRecord): { label: string; tone: string } {
  if (task.status === 'running') {
    return task.cancel_requested
      ? { label: '取消中', tone: 'tone-amber' }
      : { label: '迁移中', tone: 'tone-primary' }
  }
  if (task.status === 'succeeded') return { label: '已完成', tone: 'tone-green' }
  if (task.status === 'failed') return { label: '迁移失败', tone: 'tone-red' }
  if (task.status === 'cancelled') return { label: '已取消', tone: 'tone-neutral' }
  return { label: task.status, tone: 'tone-neutral' }
}

function isLayoutMismatchError(error: unknown): boolean {
  const message = errorText(error).toLowerCase()
  return (
    error instanceof HttpError &&
    error.status === 409 &&
    message.includes('managed desktop directory layout')
  )
}

function friendlyMigrationError(error: unknown): string {
  const message = errorText(error)
  if (isLayoutMismatchError(error)) {
    layoutMismatchFromServer.value = true
    return '当前后端未运行在桌面受管目录布局（要求 data / plugins / models / logs 位于同一受管根目录），因此无法执行迁移。'
  }
  if (message.includes('Legacy data directory is missing or invalid')) {
    return '旧版数据目录不存在或不是有效文件夹，请核对路径后重试。'
  }
  if (message.includes('Source and target must be separate directory trees')) {
    return '来源目录与当前桌面目标目录存在包含或重叠关系，请选择独立的旧版 0.2.0 data 目录。'
  }
  if (message.includes('Desktop data migration is running')) {
    return '当前已有数据迁移任务正在运行，请等待其结束后再操作。'
  }
  return message
}

async function fetchStatus() {
  if (!runtime.ready || !runtime.isDesktopBackend) return
  statusLoading.value = true
  statusError.value = ''
  try {
    const data = await runtime.request<MigrationStatusResponse>('/api/v1/migration/status')
    status.value = data
    layoutMismatchFromServer.value = false
    if (data.active_task) {
      trackedTaskId.value = data.active_task.id
      fallbackTask.value = data.active_task
    } else if (fallbackTask.value?.status === 'running') {
      fallbackTask.value = null
    }
    if (!sourceDir.value && data.receipt?.source_root) {
      sourceDir.value = data.receipt.source_root
    }
  } catch (error) {
    statusError.value = errorText(error)
  } finally {
    statusLoading.value = false
  }
}

async function runPlan() {
  const trimmed = sourceDir.value.trim()
  if (!trimmed) {
    actionError.value = '请先输入旧版 0.2.0 的 data 目录绝对路径。'
    return
  }
  actionError.value = ''
  planLoading.value = true
  try {
    const body: MigrationPlanRequest = {
      source_dir: trimmed,
      overwrite: overwrite.value,
    }
    const result = await runtime.request<MigrationPlanResponse>('/api/v1/migration/plan', {
      method: 'POST',
      body: JSON.stringify(body),
      signal: AbortSignal.timeout(60_000),
    })
    plan.value = result
    plannedSignature.value = currentSignature.value
    showConflicts.value = result.conflicts.length > 0 && result.conflicts.length <= 8
    showLegacyPlugins.value = result.skipped_legacy_plugins.length > 0 && result.skipped_legacy_plugins.length <= 8
    runtime.pushToast(
      `预检完成：扫描 ${result.file_count} 个文件，待处理 ${result.estimated_actions.copy + result.estimated_actions.overwrite} 项`,
      'info',
    )
  } catch (error) {
    actionError.value = friendlyMigrationError(error)
    plan.value = null
    plannedSignature.value = ''
  } finally {
    planLoading.value = false
  }
}

async function startMigration() {
  const trimmed = sourceDir.value.trim()
  if (!trimmed || isMigrationRunning.value) return
  actionError.value = ''
  startingRun.value = true
  try {
    const body: MigrationRunRequest = {
      source_dir: trimmed,
      overwrite: overwrite.value,
    }
    const result = await runtime.request<MigrationRunResponse>('/api/v1/migration/run', {
      method: 'POST',
      body: JSON.stringify(body),
      signal: AbortSignal.timeout(60_000),
    })
    trackedTaskId.value = result.task.id
    fallbackTask.value = result.task
    lastCompletedNoticeId.value = null
    showTaskLogs.value = true
    void tasksStore.fetchSnapshot()
    runtime.pushToast(
      result.already_running ? '已有桌面数据迁移任务正在运行，已接管进度跟踪' : '已启动无损数据迁移后台任务',
      'info',
    )
  } catch (error) {
    actionError.value = friendlyMigrationError(error)
    runtime.pushToast(`启动迁移失败：${actionError.value}`, 'error')
  } finally {
    startingRun.value = false
  }
}

function requestRollback() {
  if (!canRollback.value) return
  rollbackConfirmOpen.value = true
}

async function confirmRollback() {
  if (!canRollback.value) return
  rollingBack.value = true
  actionError.value = ''
  try {
    const result = await runtime.request<MigrationRollbackResponse>('/api/v1/migration/rollback', {
      method: 'POST',
      body: JSON.stringify({}),
      signal: AbortSignal.timeout(120_000),
    })
    rollbackConfirmOpen.value = false
    plan.value = null
    plannedSignature.value = ''
    runtime.pushToast(`迁移已回滚，共还原/清理 ${result.result.rolled_back_files} 个文件`, 'success')
    await fetchStatus()
    void runtime.refreshRuntimeInfo()
  } catch (error) {
    actionError.value = friendlyMigrationError(error)
    runtime.pushToast(`回滚失败：${actionError.value}`, 'error')
    rollbackConfirmOpen.value = false
  } finally {
    rollingBack.value = false
  }
}

async function copyPath(key: string, value: string) {
  if (!value || value === '—') return
  try {
    await navigator.clipboard.writeText(value)
    copiedPathKey.value = key
    window.setTimeout(() => {
      if (copiedPathKey.value === key) copiedPathKey.value = ''
    }, 1800)
  } catch {
    // Ignore clipboard failure in restricted webview.
  }
}

async function openDir(kind: ManagedDirKind) {
  try {
    await runtime.openManagedDir(kind)
  } catch (error) {
    runtime.pushToast(`无法打开目录：${errorText(error)}`, 'error')
  }
}

watch(
  () => [runtime.ready, runtime.isDesktopBackend] as const,
  ([isReady, isDesktop]) => {
    if (isReady && isDesktop) {
      void fetchStatus()
    }
  },
)

watch(
  () => [migrationTask.value?.id, migrationTask.value?.status] as const,
  ([taskId, taskStatus], [prevId, prevStatus]) => {
    if (!taskId || !taskStatus) return
    const finished = taskStatus === 'succeeded' || taskStatus === 'failed' || taskStatus === 'cancelled'
    const transitionedFromRunning = prevStatus === 'running' && prevId === taskId && finished
    if (transitionedFromRunning && lastCompletedNoticeId.value !== taskId) {
      lastCompletedNoticeId.value = taskId
      void fetchStatus()
      if (taskStatus === 'succeeded') {
        plan.value = null
        plannedSignature.value = ''
        runtime.pushToast('桌面数据无损迁移已完成，已生成可回滚回执', 'success')
      } else if (taskStatus === 'failed') {
        runtime.pushToast(`桌面数据迁移失败：${migrationTask.value?.error || '请查看任务日志'}`, 'error')
      } else if (taskStatus === 'cancelled') {
        runtime.pushToast('桌面数据迁移已取消', 'warning')
      }
    }
  },
)

onMounted(() => {
  if (runtime.ready && runtime.isDesktopBackend) {
    void fetchStatus()
  }
})
</script>

<template>
  <section class="card migration-card" aria-labelledby="migration-card-title">
    <div class="card-head">
      <div>
        <div class="plugin-title-line">
          <h2 id="migration-card-title">旧版数据迁移（0.2.0 → 0.3.0）</h2>
          <span class="status-pill" :class="headerPill.tone">
            <span v-if="headerPill.pulse" class="pulse-dot" />
            {{ headerPill.label }}
          </span>
        </div>
        <p>
          从旧版 0.2.0 <code>data/</code> 目录无损复制账号凭据、缓存、本地模型与桌面兼容插件至当前受管目录，全程 SHA-256 校验并支持一键回滚。
        </p>
      </div>
      <button
        type="button"
        class="btn-subtle btn-compact"
        :disabled="statusLoading || !runtime.ready || !runtime.isDesktopBackend"
        @click="fetchStatus"
      >
        {{ statusLoading ? '刷新中…' : '刷新状态' }}
      </button>
    </div>

    <div v-if="statusError" class="inline-alert" role="alert">
      <span>获取迁移状态失败：{{ statusError }}</span>
      <button type="button" class="btn-ghost" @click="fetchStatus">重试</button>
    </div>

    <!-- Non-managed Dev Layout Hint -->
    <div v-if="!isManagedLayout" class="status-banner tone-amber migration-banner" role="status">
      <div class="status-banner-copy">
        <span class="status-pill tone-amber">非受管目录布局</span>
        <div>
          <strong>当前运行在开发环境或自定义目录布局下，暂不支持直接执行桌面数据迁移。</strong>
          <p class="banner-sub">
            迁移引擎要求 <code>data</code>、<code>plugins</code>、<code>models</code> 与 <code>logs</code> 位于同一桌面受管根目录下，以避免覆盖工作区源码目录。
          </p>
        </div>
      </div>
    </div>

    <!-- Target Managed Paths -->
    <div class="migration-subsection">
      <div class="migration-subhead">
        <span>当前目标受管目录</span>
        <code v-if="status?.target_root" class="migration-root-chip" :title="status.target_root">
          根目录：{{ status.target_root }}
        </code>
      </div>
      <dl class="migration-path-grid">
        <div v-for="row in targetPathRows" :key="row.key" class="migration-path-row">
          <dt>{{ row.label }}</dt>
          <dd>
            <code class="path-code" :title="row.value">{{ row.value }}</code>
            <div class="path-actions">
              <button
                type="button"
                class="btn-micro"
                :disabled="row.value === '—'"
                @click="copyPath(row.key, row.value)"
              >
                {{ copiedPathKey === row.key ? '已复制' : '复制' }}
              </button>
              <button
                type="button"
                class="btn-micro"
                :disabled="!runtime.ready || row.value === '—'"
                @click="openDir(row.dirKind)"
              >
                打开
              </button>
            </div>
          </dd>
        </div>
      </dl>
    </div>

    <!-- Source Input & Options -->
    <div class="migration-subsection">
      <div class="field-group">
        <label for="migration-source-dir" class="field-label">旧版 0.2.0 数据目录路径</label>
        <p class="field-hint">
          请输入旧版 0.2.0 项目的 <code>data</code> 文件夹绝对路径（不会修改或删除源目录中的任何文件）。
        </p>
        <div class="migration-input-row">
          <input
            id="migration-source-dir"
            v-model="sourceDir"
            type="text"
            class="text-input migration-path-input"
            autocomplete="off"
            spellcheck="false"
            placeholder="例如：D:\fuckclassroom\data 或旧版 0.2.0 data 目录路径"
            :disabled="planLoading || startingRun || rollingBack || isMigrationRunning"
            @keydown.enter.prevent="runPlan"
          >
          <button
            type="button"
            class="btn-subtle"
            :disabled="!sourceDir.trim() || planLoading || startingRun || rollingBack || isMigrationRunning || !runtime.ready || !runtime.isDesktopBackend"
            @click="runPlan"
          >
            {{ planLoading ? '预检扫描中…' : '预检迁移计划' }}
          </button>
        </div>
      </div>

      <div class="migration-toggle-row">
        <div class="setting-label-col">
          <label for="migration-overwrite" class="field-label">覆盖冲突文件（自动备份旧文件）</label>
          <p class="field-hint">
            关闭时将自动跳过目标目录中内容不同的同名文件；开启后会在覆盖前自动备份原有文件，仍可通过回执完整回滚。
          </p>
        </div>
        <label class="switch" :class="{ 'is-disabled': planLoading || startingRun || rollingBack || isMigrationRunning }">
          <input
            id="migration-overwrite"
            v-model="overwrite"
            type="checkbox"
            :disabled="planLoading || startingRun || rollingBack || isMigrationRunning"
          >
          <span class="switch-track" aria-hidden="true" />
        </label>
      </div>
    </div>

    <div v-if="actionError" class="inline-alert migration-inline-alert" role="alert">
      <span>{{ actionError }}</span>
      <button type="button" class="btn-ghost" @click="actionError = ''">关闭</button>
    </div>

    <!-- Live Background Migration Task Progress (via useTasksStore) -->
    <div
      v-if="migrationTask"
      class="migration-task-panel"
      :class="{
        'is-failed': migrationTask.status === 'failed',
        'is-done': migrationTask.status === 'succeeded',
      }"
      role="region"
      aria-label="数据迁移任务实时进度"
    >
      <div class="task-head">
        <div class="task-title-group">
          <span class="status-pill" :class="taskStatusMeta(migrationTask).tone">
            <span v-if="migrationTask.status === 'running' && !migrationTask.cancel_requested" class="pulse-dot" />
            {{ taskStatusMeta(migrationTask).label }}
          </span>
          <strong class="task-title">{{ migrationTask.title }}</strong>
          <code class="task-id" :title="migrationTask.id">{{ migrationTask.id.slice(0, 8) }}</code>
        </div>
        <div class="task-controls">
          <span class="task-percent">{{ migrationTask.progress }}%</span>
          <button
            type="button"
            class="btn-micro"
            @click="showTaskLogs = !showTaskLogs"
          >
            {{ showTaskLogs ? '收起日志' : `日志 (${migrationTask.logs.length})` }}
          </button>
          <button
            type="button"
            class="btn-micro"
            @click="router.push('/tasks')"
          >
            任务中心
          </button>
        </div>
      </div>

      <div
        class="task-progress-track"
        role="progressbar"
        :aria-valuenow="migrationTask.progress"
        aria-valuemin="0"
        aria-valuemax="100"
      >
        <div
          class="task-progress-fill"
          :class="{
            done: migrationTask.status === 'succeeded',
            failed: migrationTask.status === 'failed',
            cancelled: migrationTask.status === 'cancelled',
            indeterminate: migrationTask.status === 'running' && migrationTask.progress <= 10,
          }"
          :style="{ width: `${Math.min(100, Math.max(4, migrationTask.progress))}%` }"
        />
      </div>

      <div class="task-meta">
        <span>{{ migrationTask.detail_message || migrationTask.message || '准备执行无损数据迁移…' }}</span>
        <span v-if="migrationTask.updated_at" class="task-time">{{ migrationTask.updated_at }}</span>
      </div>

      <p v-if="migrationTask.error" class="task-error">{{ migrationTask.error }}</p>

      <div v-if="showTaskLogs" class="task-logs">
        <div v-if="!migrationTask.logs.length" class="task-log-empty">暂无任务日志输出…</div>
        <div
          v-for="(entry, idx) in migrationTask.logs"
          :key="`${entry.timestamp}-${idx}`"
          class="task-log-row"
        >
          <span class="log-time">{{ entry.timestamp }}</span>
          <span class="log-level" :class="`lvl-${entry.level}`">{{ entry.level.toUpperCase() }}</span>
          <span class="log-msg">{{ entry.message }}</span>
        </div>
      </div>
    </div>

    <!-- Dry-Run Plan Preview -->
    <div v-if="plan" class="migration-plan-panel" role="region" aria-label="迁移预检计划">
      <div class="migration-plan-head">
        <div class="migration-plan-title-group">
          <h3>预检迁移计划</h3>
          <span v-if="isPlanStale" class="status-pill tone-amber">参数已变更，请重新预检</span>
          <span v-else class="status-pill tone-primary">已校验 {{ plan.file_count.toLocaleString() }} 个文件</span>
        </div>
        <span class="migration-plan-dirs tabular-num">
          新建目录 {{ plan.directory_count.toLocaleString() }} 个
        </span>
      </div>

      <p class="migration-route-line">
        <code :title="plan.source_root">{{ plan.source_root }}</code>
        <span class="migration-arrow" aria-hidden="true">→</span>
        <code :title="plan.target_root">{{ plan.target_root }}</code>
      </p>

      <!-- Stat Pills Grid -->
      <div class="migration-stat-grid">
        <div class="migration-stat-pill">
          <span class="migration-stat-label">待复制文件</span>
          <strong class="migration-stat-value tone-primary">
            {{ (plan.estimated_actions.copy ?? 0).toLocaleString() }}
          </strong>
          <span class="migration-stat-sub">
            <template v-if="(plan.estimated_actions.overwrite ?? 0) > 0">
              另含 {{ plan.estimated_actions.overwrite.toLocaleString() }} 个覆盖（自动备份）
            </template>
            <template v-else>新增写入目标目录</template>
          </span>
        </div>

        <div class="migration-stat-pill">
          <span class="migration-stat-label">已相同跳过</span>
          <strong class="migration-stat-value tone-green">
            {{ (plan.estimated_actions.skip ?? 0).toLocaleString() }}
          </strong>
          <span class="migration-stat-sub">SHA-256 完全一致</span>
        </div>

        <div class="migration-stat-pill">
          <span class="migration-stat-label">冲突文件</span>
          <strong
            class="migration-stat-value"
            :class="plan.conflicts.length > 0 ? 'tone-amber' : ''"
          >
            {{ plan.conflicts.length.toLocaleString() }}
          </strong>
          <span class="migration-stat-sub">
            {{ overwrite ? '已选自动备份并覆盖' : '默认保留目标端跳过' }}
          </span>
        </div>

        <div class="migration-stat-pill">
          <span class="migration-stat-label">预计总大小</span>
          <strong class="migration-stat-value">{{ formatBytes(plan.total_bytes) }}</strong>
          <span class="migration-stat-sub">共扫描 {{ plan.file_count.toLocaleString() }} 个文件</span>
        </div>

        <div class="migration-stat-pill">
          <span class="migration-stat-label">旧版 Web 插件跳过</span>
          <strong
            class="migration-stat-value"
            :class="plan.skipped_legacy_plugins.length > 0 ? 'tone-amber' : ''"
          >
            {{ plan.skipped_legacy_plugins.length.toLocaleString() }}
          </strong>
          <span class="migration-stat-sub">
            {{ plan.skipped_legacy_plugins.length > 0 ? '仅兼容桌面插件会被迁移' : '未发现不兼容旧插件' }}
          </span>
        </div>
      </div>

      <!-- Collapsible Conflicts List -->
      <div v-if="plan.conflicts.length > 0" class="migration-collapsible">
        <button
          type="button"
          class="migration-collapse-btn"
          :aria-expanded="showConflicts"
          @click="showConflicts = !showConflicts"
        >
          <span class="migration-collapse-left">
            <span class="migration-chevron" :class="{ open: showConflicts }" aria-hidden="true">▸</span>
            <span>冲突文件明细</span>
            <span class="status-pill tone-amber">{{ plan.conflicts.length }} 项</span>
          </span>
          <span class="migration-collapse-hint">{{ showConflicts ? '收起' : '展开查看' }}</span>
        </button>

        <ul v-if="showConflicts" class="migration-detail-list">
          <li v-for="file in plan.conflicts" :key="`${file.source}-${file.target}`" class="migration-detail-item">
            <div class="migration-detail-main">
              <code class="migration-detail-path" :title="file.target">{{ file.target }}</code>
              <span class="migration-detail-meta tabular-num">
                {{ formatBytes(file.size) }} · SHA-256 {{ file.sha256.slice(0, 10) }}
              </span>
            </div>
            <span class="status-pill" :class="actionLabel(file.action).tone">
              {{ actionLabel(file.action).label }}
            </span>
          </li>
        </ul>
      </div>

      <!-- Collapsible Skipped Legacy Plugins List -->
      <div v-if="plan.skipped_legacy_plugins.length > 0" class="migration-collapsible">
        <button
          type="button"
          class="migration-collapse-btn"
          :aria-expanded="showLegacyPlugins"
          @click="showLegacyPlugins = !showLegacyPlugins"
        >
          <span class="migration-collapse-left">
            <span class="migration-chevron" :class="{ open: showLegacyPlugins }" aria-hidden="true">▸</span>
            <span>已跳过的不兼容 / 旧版 Web 插件</span>
            <span class="status-pill tone-amber">{{ plan.skipped_legacy_plugins.length }} 项</span>
          </span>
          <span class="migration-collapse-hint">{{ showLegacyPlugins ? '收起' : '展开查看' }}</span>
        </button>

        <ul v-if="showLegacyPlugins" class="migration-detail-list">
          <li
            v-for="note in plan.skipped_legacy_plugins"
            :key="note.path"
            class="migration-detail-item"
          >
            <div class="migration-detail-main">
              <code class="migration-detail-path" :title="note.path">{{ note.path }}</code>
              <span class="migration-detail-meta">{{ note.detail }}</span>
            </div>
            <span class="status-pill tone-amber">已跳过</span>
          </li>
        </ul>
      </div>

      <!-- Plan Execution CTA Footer -->
      <div class="migration-plan-foot">
        <span class="migration-plan-note">
          <template v-if="isPlanStale">
            来源路径或覆盖选项已修改，请重新点击「预检迁移计划」后再开始迁移。
          </template>
          <template v-else-if="copyableCount === 0 && plan.conflicts.length > 0 && !overwrite">
            所有非冲突文件均已存在；如需覆盖这 {{ plan.conflicts.length }} 个冲突文件，请开启上方「覆盖冲突文件」开关并重新预检。
          </template>
          <template v-else-if="copyableCount === 0">
            目标目录中所有可迁移文件均已最新，无需重复复制。
          </template>
          <template v-else>
            本次将无损写入 {{ copyableCount.toLocaleString() }} 个文件（全程校验哈希并保留回滚回执）。
          </template>
        </span>

        <button
          type="button"
          class="primary"
          :disabled="
            isPlanStale ||
            copyableCount === 0 ||
            isMigrationRunning ||
            startingRun ||
            rollingBack ||
            planLoading
          "
          @click="startMigration"
        >
          {{ isMigrationRunning ? '迁移进行中…' : startingRun ? '正在启动…' : '开始无损迁移' }}
        </button>
      </div>
    </div>

    <!-- Latest Migration Receipt & One-Click Rollback -->
    <div v-if="status?.has_receipt && status.receipt" class="migration-receipt-panel" role="region" aria-label="最新迁移回执">
      <div class="migration-receipt-head">
        <div class="plugin-title-line">
          <h3>最近一次迁移回执</h3>
          <span class="status-pill" :class="receiptStateMeta(status.receipt.state).tone">
            {{ receiptStateMeta(status.receipt.state).label }}
          </span>
        </div>
        <button
          type="button"
          class="btn-danger-outline btn-compact"
          :disabled="!canRollback"
          :title="rollbackDisabledReason || (isInterruptedReceipt ? '继续清理并回滚上次中断的迁移' : '将上次迁移的文件完整回滚')"
          @click="requestRollback"
        >
          {{ rollingBack ? '正在回滚…' : isInterruptedReceipt ? '恢复并回滚迁移' : '回滚上次迁移' }}
        </button>
      </div>

      <dl class="migration-receipt-kv">
        <div class="migration-kv-row">
          <dt>来源目录</dt>
          <dd><code :title="status.receipt.source_root">{{ status.receipt.source_root }}</code></dd>
        </div>
        <div class="migration-kv-row">
          <dt>目标根目录</dt>
          <dd><code :title="status.receipt.target_root">{{ status.receipt.target_root }}</code></dd>
        </div>
        <div class="migration-kv-row">
          <dt>回执规模</dt>
          <dd class="tabular-num">
            {{ status.receipt.file_count.toLocaleString() }} 个文件 · {{ status.receipt.directory_count.toLocaleString() }} 个新建目录
          </dd>
        </div>
        <div class="migration-kv-row">
          <dt>回执文件</dt>
          <dd><code :title="status.receipt_path">{{ status.receipt_path }}</code></dd>
        </div>
      </dl>
    </div>

    <ConfirmDialog
      :open="rollbackConfirmOpen"
      title="确认回滚上次数据迁移？"
      message="此操作将按回执撤销最近一次 0.2.0 → 0.3.0 的数据迁移，并尽可能恢复目标目录到迁移前的状态。"
      :detail="rollbackConfirmDetail"
      confirm-text="确认回滚"
      cancel-text="取消"
      tone="danger"
      :busy="rollingBack"
      @confirm="confirmRollback"
      @cancel="rollbackConfirmOpen = false"
    />
  </section>
</template>
