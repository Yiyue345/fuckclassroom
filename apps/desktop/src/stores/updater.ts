import { invoke } from '@tauri-apps/api/core'
import { listen } from '@tauri-apps/api/event'
import { defineStore } from 'pinia'
import { computed, ref, shallowRef } from 'vue'
import { errorText } from '../bridge'
import type { UpdaterStatus } from '../bridge'
import { useRuntimeStore } from './runtime'
import { useTasksStore } from './tasks'

const DEFAULT_STATUS: UpdaterStatus = {
  state: 'unconfigured',
  configured: false,
  currentVersion: '0.3.0',
  availableVersion: null,
  notes: null,
  pubDate: null,
  downloadedBytes: 0,
  totalBytes: null,
  readyToInstall: false,
  error: null,
}

export const useUpdaterStore = defineStore('updater', () => {
  const runtime = useRuntimeStore()
  const tasksStore = useTasksStore()

  const status = shallowRef<UpdaterStatus>(DEFAULT_STATUS)
  const initialized = ref(false)
  const busy = ref(false)
  const bannerDismissed = ref(false)
  const pendingForceConfirm = ref(false)
  const forceConfirmReason = ref('')

  let unlistenStatus: (() => void) | undefined
  let initPromise: Promise<void> | null = null

  const isConfigured = computed(() => status.value.configured && status.value.state !== 'unconfigured')
  const isChecking = computed(() => status.value.state === 'checking')
  const isDownloading = computed(() => status.value.state === 'downloading')
  const isInstalling = computed(() => status.value.state === 'installing')
  const hasAvailableUpdate = computed(
    () => status.value.state === 'available' && Boolean(status.value.availableVersion),
  )
  const isReadyToInstall = computed(
    () => status.value.readyToInstall && status.value.state !== 'installing',
  )

  const downloadPercent = computed<number | null>(() => {
    const total = status.value.totalBytes
    if (!total || total <= 0) return null
    return Math.min(100, Math.max(0, Math.round((status.value.downloadedBytes / total) * 100)))
  })

  const activeTaskCount = computed(() =>
    Math.max(tasksStore.runningCount, runtime.runtimeInfo?.tasks_summary.running ?? 0),
  )

  const showTopBanner = computed(() => {
    if (!isConfigured.value) return false
    const phase = status.value.state
    if (phase === 'downloading' || phase === 'downloaded' || phase === 'installing') {
      return true
    }
    if (phase === 'available' && !bannerDismissed.value) {
      return true
    }
    if (phase === 'error' && (status.value.readyToInstall || status.value.availableVersion) && !bannerDismissed.value) {
      return true
    }
    return false
  })

  function applyStatus(next: UpdaterStatus) {
    const previousState = status.value.state
    status.value = next
    if (next.state !== previousState && (next.state === 'available' || next.state === 'downloaded')) {
      bannerDismissed.value = false
    }
  }

  async function init() {
    if (initialized.value) return
    if (initPromise) return initPromise
    initPromise = (async () => {
      try {
        unlistenStatus = await listen<UpdaterStatus>('fc://updater-status', (event) => {
          if (event.payload) applyStatus(event.payload)
        })
        const snapshot = await invoke<UpdaterStatus>('get_updater_status')
        applyStatus(snapshot)
      } catch {
        // Gracefully remain unconfigured outside Tauri desktop runtime.
      } finally {
        initialized.value = true
        initPromise = null
      }
      if (isConfigured.value && status.value.state === 'idle') {
        void runBackgroundUpdateCheck()
      }
    })()
    return initPromise
  }

  async function runBackgroundUpdateCheck() {
    if (busy.value || !isConfigured.value) return
    const checked = await checkForUpdates({ silent: true })
    if (checked.state === 'available') {
      await downloadUpdate({ silent: true })
    }
  }

  function dispose() {
    unlistenStatus?.()
    unlistenStatus = undefined
    initialized.value = false
  }

  function dismissBanner() {
    bannerDismissed.value = true
  }

  async function refreshStatus(): Promise<UpdaterStatus> {
    try {
      const snapshot = await invoke<UpdaterStatus>('get_updater_status')
      applyStatus(snapshot)
    } catch {
      // Ignore outside Tauri runtime.
    }
    return status.value
  }

  async function checkForUpdates(options?: { silent?: boolean }): Promise<UpdaterStatus> {
    await init()
    if (!isConfigured.value) {
      if (!options?.silent) {
        runtime.pushToast('当前构建未配置自动更新源（开发模式）', 'info')
      }
      return status.value
    }
    busy.value = true
    bannerDismissed.value = false
    try {
      const next = await invoke<UpdaterStatus>('check_app_update')
      applyStatus(next)
      if (!options?.silent) {
        if (next.state === 'available' && next.availableVersion) {
          runtime.pushToast(`发现新版本 v${next.availableVersion}`, 'info')
        } else if (next.state === 'up_to_date') {
          runtime.pushToast(`当前已是最新版本 v${next.currentVersion}`, 'success')
        } else if (next.state === 'downloaded' && next.availableVersion) {
          runtime.pushToast(`新版本 v${next.availableVersion} 已准备就绪，可随时安装`, 'success')
        } else if (next.state === 'error' && next.error) {
          runtime.pushToast(next.error, 'error', 5000)
        }
      }
      return next
    } catch (error) {
      const msg = errorText(error)
      if (!options?.silent) {
        runtime.pushToast(`检查更新失败：${msg}`, 'error', 4800)
      }
      return status.value
    } finally {
      busy.value = false
    }
  }

  async function downloadUpdate(options?: { silent?: boolean }): Promise<UpdaterStatus> {
    await init()
    if (!isConfigured.value) return status.value
    busy.value = true
    if (!options?.silent) {
      bannerDismissed.value = false
    }
    try {
      const next = await invoke<UpdaterStatus>('download_app_update')
      applyStatus(next)
      if (!options?.silent) {
        if (next.state === 'downloaded' && next.availableVersion) {
          runtime.pushToast(`v${next.availableVersion} 下载并校验签名完成，可点击重启安装`, 'success', 4800)
        } else if (next.state === 'error' && next.error) {
          runtime.pushToast(next.error, 'error', 5200)
        }
      }
      return next
    } catch (error) {
      if (!options?.silent) {
        runtime.pushToast(`下载更新失败：${errorText(error)}`, 'error', 5000)
      }
      return status.value
    } finally {
      busy.value = false
    }
  }

  async function installUpdate(options?: { force?: boolean }): Promise<boolean> {
    await init()
    if (!isConfigured.value) return false
    const force = Boolean(options?.force)
    const hasRunningTasks = activeTaskCount.value > 0

    if (hasRunningTasks && !force) {
      forceConfirmReason.value = ''
      pendingForceConfirm.value = true
      return false
    }

    busy.value = true
    try {
      const next = await invoke<UpdaterStatus>('install_app_update', {
        hasRunningTasks,
        force,
      })
      applyStatus(next)
      pendingForceConfirm.value = false
      forceConfirmReason.value = ''
      if (next.state === 'error' && next.error) {
        runtime.pushToast(next.error, 'error', 5600)
        return false
      }
      return true
    } catch (error) {
      const msg = errorText(error)
      if (!force && (msg.includes('后台任务') || msg.includes('强制安装'))) {
        forceConfirmReason.value = msg
        pendingForceConfirm.value = true
        return false
      }
      runtime.pushToast(`安装更新失败：${msg}`, 'error', 5600)
      return false
    } finally {
      busy.value = false
    }
  }

  function requestInstallUpdate() {
    return installUpdate({ force: false })
  }

  function confirmForceInstall() {
    return installUpdate({ force: true })
  }

  function cancelForceInstall() {
    pendingForceConfirm.value = false
    forceConfirmReason.value = ''
  }

  return {
    status,
    initialized,
    busy,
    bannerDismissed,
    pendingForceConfirm,
    forceConfirmReason,
    isConfigured,
    isChecking,
    isDownloading,
    isInstalling,
    hasAvailableUpdate,
    isReadyToInstall,
    downloadPercent,
    activeTaskCount,
    showTopBanner,
    init,
    dispose,
    dismissBanner,
    refreshStatus,
    checkForUpdates,
    downloadUpdate,
    installUpdate,
    requestInstallUpdate,
    confirmForceInstall,
    cancelForceInstall,
  }
})
