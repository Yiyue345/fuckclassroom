<script setup lang="ts">
import { computed } from 'vue'
import { useTasksStore } from '../stores/tasks'
import { useUpdaterStore } from '../stores/updater'
import ConfirmDialog from './ConfirmDialog.vue'

const props = withDefaults(
  defineProps<{
    mode?: 'banner' | 'card'
  }>(),
  {
    mode: 'banner',
  },
)

const updater = useUpdaterStore()
const tasks = useTasksStore()

function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return '0 B'
  const units = ['B', 'KB', 'MB', 'GB']
  let val = bytes
  let idx = 0
  while (val >= 1024 && idx < units.length - 1) {
    val /= 1024
    idx += 1
  }
  return `${val >= 100 || idx === 0 ? val.toFixed(0) : val.toFixed(1)} ${units[idx]}`
}

const downloadProgressLabel = computed(() => {
  const { downloadedBytes, totalBytes } = updater.status
  if (totalBytes && totalBytes > 0) {
    const pct = updater.downloadPercent ?? 0
    return `${formatBytes(downloadedBytes)} / ${formatBytes(totalBytes)} (${pct}%)`
  }
  return downloadedBytes > 0 ? `已下载 ${formatBytes(downloadedBytes)}` : '正在连接更新服务器…'
})

const stateBadge = computed(() => {
  const state = updater.status.state
  if (state === 'unconfigured') return { label: '开发构建未配置', tone: 'tone-neutral' }
  if (state === 'checking') return { label: '检查中', tone: 'tone-primary' }
  if (state === 'available') return { label: '有新版本', tone: 'tone-primary' }
  if (state === 'downloading') return { label: '下载中', tone: 'tone-primary' }
  if (state === 'downloaded') return { label: '待安装', tone: 'tone-green' }
  if (state === 'installing') return { label: '安装中', tone: 'tone-amber' }
  if (state === 'up_to_date') return { label: '已是最新', tone: 'tone-green' }
  if (state === 'error') return { label: '更新异常', tone: 'tone-red' }
  return { label: '就绪', tone: 'tone-neutral' }
})

const forceDialogMessage = computed(() => {
  const count = Math.max(tasks.runningCount, updater.activeTaskCount)
  if (count > 0) {
    return `当前有 ${count} 个后台任务正在运行，建议等待完成后再安装更新；确认强制立即重启安装吗？`
  }
  return updater.forceConfirmReason || '检测到后台仍有未完成的任务，建议等待完成后再安装更新；确认强制立即重启安装吗？'
})

const forceDialogDetail = computed(() => {
  const runningTitles = tasks.tasks
    .filter((item) => item.status === 'running')
    .slice(0, 4)
    .map((item) => `• ${item.title} (${item.progress}%)`)
  if (!runningTitles.length) return ''
  return `运行中任务：\n${runningTitles.join('\n')}`
})
</script>

<template>
  <!-- Mode 1: Global Top Shell Banner (placed above stage-content so it never overlaps child WebViews) -->
  <template v-if="props.mode === 'banner'">
    <div
      v-if="updater.showTopBanner"
      class="shell-alert-banner"
      :class="{
        'tone-primary': updater.status.state === 'available' || updater.status.state === 'downloading',
        'tone-green': updater.status.state === 'downloaded',
        'tone-amber': updater.status.state === 'installing',
        'tone-red': updater.status.state === 'error',
      }"
      role="status"
      aria-live="polite"
    >
      <div class="shell-banner-main">
        <span v-if="updater.isDownloading || updater.isInstalling" class="pulse-dot" aria-hidden="true" />
        <div class="shell-banner-text">
          <template v-if="updater.status.state === 'available'">
            <strong>发现新版本 v{{ updater.status.availableVersion }}</strong>
            <span>当前版本 v{{ updater.status.currentVersion }}，支持 Ed25519 签名校验与应用内升级。</span>
          </template>
          <template v-else-if="updater.status.state === 'downloading'">
            <strong>正在下载更新 v{{ updater.status.availableVersion }}</strong>
            <span>{{ downloadProgressLabel }}</span>
          </template>
          <template v-else-if="updater.status.state === 'downloaded'">
            <strong>v{{ updater.status.availableVersion }} 已下载并验证通过</strong>
            <span>重启应用即可自动完成安装升级。</span>
          </template>
          <template v-else-if="updater.status.state === 'installing'">
            <strong>正在安装更新 v{{ updater.status.availableVersion }}…</strong>
            <span>请勿手动关闭程序，安装完成后将自动重启。</span>
          </template>
          <template v-else-if="updater.status.state === 'error'">
            <strong>应用更新遇到问题</strong>
            <span>{{ updater.status.error || '请稍后重试检查或安装。' }}</span>
          </template>
        </div>

        <div v-if="updater.isDownloading" class="updater-banner-progress">
          <div class="task-progress-track">
            <div
              class="task-progress-fill"
              :class="{ indeterminate: updater.downloadPercent === null }"
              :style="{ width: `${updater.downloadPercent ?? 45}%` }"
            />
          </div>
        </div>
      </div>

      <div class="shell-banner-actions">
        <button
          v-if="updater.status.state === 'available' || (updater.status.state === 'error' && !updater.status.readyToInstall && updater.status.availableVersion)"
          type="button"
          class="primary btn-compact"
          :disabled="updater.busy"
          @click="updater.downloadUpdate()"
        >
          立即下载
        </button>

        <button
          v-if="updater.isReadyToInstall"
          type="button"
          class="primary btn-compact"
          :disabled="updater.busy || updater.isInstalling"
          @click="updater.requestInstallUpdate()"
        >
          重启并安装更新
        </button>

        <button
          v-if="updater.status.state === 'available' || updater.status.state === 'error'"
          type="button"
          class="btn-ghost btn-compact"
          @click="updater.dismissBanner()"
        >
          稍后
        </button>
      </div>
    </div>

    <ConfirmDialog
      :open="updater.pendingForceConfirm"
      title="后台任务运行中"
      :message="forceDialogMessage"
      :detail="forceDialogDetail"
      confirm-text="强制重启并安装"
      cancel-text="等待任务完成"
      tone="danger"
      :busy="updater.busy || updater.isInstalling"
      @confirm="updater.confirmForceInstall()"
      @cancel="updater.cancelForceInstall()"
    />
  </template>

  <!-- Mode 2: Overview Card -->
  <section v-else class="card updater-card" aria-labelledby="updater-card-heading">
    <div class="card-head">
      <div>
        <div class="updater-card-title-row">
          <h2 id="updater-card-heading">应用更新与签名校验</h2>
          <span class="status-pill" :class="stateBadge.tone">{{ stateBadge.label }}</span>
        </div>
        <p>
          当前版本 <code>v{{ updater.status.currentVersion }}</code>
          <template v-if="updater.status.availableVersion">
            · 最新可用 <code>v{{ updater.status.availableVersion }}</code>
          </template>
          <template v-if="updater.status.pubDate">
            · 发布于 {{ updater.status.pubDate.slice(0, 10) }}
          </template>
        </p>
      </div>

      <div class="action-btns">
        <button
          type="button"
          class="btn-subtle btn-compact"
          :disabled="!updater.isConfigured || updater.isChecking || updater.isDownloading || updater.isInstalling || updater.busy"
          @click="updater.checkForUpdates()"
        >
          {{ updater.isChecking ? '检查中…' : '检查更新' }}
        </button>

        <button
          v-if="updater.hasAvailableUpdate || (updater.status.state === 'error' && !updater.status.readyToInstall && updater.status.availableVersion)"
          type="button"
          class="primary btn-compact"
          :disabled="updater.busy || updater.isDownloading"
          @click="updater.downloadUpdate()"
        >
          下载更新
        </button>

        <button
          v-if="updater.isReadyToInstall"
          type="button"
          class="primary btn-compact"
          :disabled="updater.busy || updater.isInstalling"
          @click="updater.requestInstallUpdate()"
        >
          重启并安装更新
        </button>
      </div>
    </div>

    <div v-if="!updater.isConfigured" class="updater-dev-note">
      当前为本地开发构建或未配置 Ed25519 更新公钥与 HTTPS 更新源；正式发行包将自动启用安全签名检查与一键更新。
    </div>

    <div v-else-if="updater.isDownloading" class="updater-progress-panel">
      <div class="inline-task-head">
        <span class="inline-task-msg">正在下载并验证 Ed25519 签名包…</span>
        <span class="inline-task-pct">{{ downloadProgressLabel }}</span>
      </div>
      <div class="task-progress-track">
        <div
          class="task-progress-fill"
          :class="{ indeterminate: updater.downloadPercent === null }"
          :style="{ width: `${updater.downloadPercent ?? 45}%` }"
        />
      </div>
    </div>

    <div v-else-if="updater.status.state === 'error' && updater.status.error" class="inline-alert" role="alert">
      <span>{{ updater.status.error }}</span>
    </div>

    <div v-else-if="updater.status.notes" class="updater-notes-box">
      <strong>v{{ updater.status.availableVersion }} 更新说明</strong>
      <p>{{ updater.status.notes }}</p>
    </div>

    <div v-else-if="updater.status.state === 'up_to_date'" class="updater-dev-note">
      当前桌面端已是最新版本，数据目录与已安装插件将在未来升级时自动保留。
    </div>
  </section>
</template>
